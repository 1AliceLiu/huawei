"""Persistent DeepStream shadow API; the production database is never mounted writable."""
import argparse
import ctypes as ct
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import queue
import re
import signal
import threading
import time
from urllib.parse import urlsplit

import gi
gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst
import cv2
import numpy as np
import pyds
from ultralytics.engine.results import Results

from deepstream_adapter import NativeTracker, SourceClock
from deepstream_weak import WeakContinuation
from realtime_web import FrameHub, MJPEGHandler, STOP, _encode_worker, cam_name, placeholder, put_latest
from region_calibration import CalibrationStore, camera_key
from stage_timing import METRICS
from traffic_api import EventStore, TrafficCamera
from pcu import CAMERA_NAMES, PcuCalculator

NO_FRAME_TIMEOUT_S = 180


class PreviewHandler(MJPEGHandler):
    """Preview-only HTTP listener restricted to one 7-camera group."""

    group_start = 0
    group_end = 0

    def do_GET(self):
        path = self.path.split("?")[0]
        if not (path.startswith("/stream/") or path.startswith("/snapshot/")):
            self.send_error(404)
            return
        prefix = "/stream" if path.startswith("/stream/") else "/snapshot"
        index = self._idx(path, prefix)
        if index is None or not (self.group_start <= index < self.group_end):
            self.send_error(404)
            return
        super().do_GET()

    def do_POST(self):
        self.send_error(404)


class ShadowCalibrationStore(CalibrationStore):
    def __init__(self, path, overrides=None, writable=None):
        super().__init__(path)
        self.overrides = CalibrationStore(overrides) if overrides else None
        self.writable = CalibrationStore(writable) if writable else None

    def get(self, key):
        for store in (self.writable, self.overrides):
            if store is not None:
                value = store.get(key)
                if value is not None:
                    return value
        return super().get(key)

    def save(self, key, value):
        if self.writable is None:
            raise OSError("Shadow calibration is read-only")
        self.writable.save(key, value)


def meta_items(node, cast):
    while node:
        yield cast(node.data)
        try:
            node = node.next
        except StopIteration:
            break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources-file", type=Path, required=True)
    parser.add_argument("--calibration-file", type=Path, required=True)
    parser.add_argument("--calibration-overrides", type=Path)
    parser.add_argument("--calibration-writable", type=Path)
    parser.add_argument("--occlusion-hold-s", type=float, default=2.0,
                        help="Seconds to retain a covered track; 0 restores the pre-occlusion behaviour")
    parser.add_argument("--allow-predicted-crossing", action="store_true",
                        help="Count a held occluded track when its extrapolated bottom-center crosses the line")
    parser.add_argument("--events-db", type=Path, required=True)
    parser.add_argument("--counting-since", type=str, default=None,
                        help="Only include crossings at/after this UTC timestamp in counts")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    urls = [line.strip() for line in args.sources_file.read_text(encoding="utf-8-sig").splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    if not urls or len(set(urls)) != len(urls):
        parser.error("Sources must be nonempty and unique")
    if not 0 <= args.occlusion_hold_s <= 5:
        parser.error("Occlusion hold must be between 0 and 5 seconds")
    if args.events_db.resolve().is_relative_to(Path("/production")):
        parser.error("The shadow worker cannot write to /production")
    names = {int(k): v for k, v in json.loads(Path("/app/models/classes.json").read_text()).items()}
    calibrations = ShadowCalibrationStore(args.calibration_file, args.calibration_overrides,
                                          args.calibration_writable)
    store = EventStore(args.events_db, names, counting_since=args.counting_since)
    started = time.monotonic()
    streams = []
    for url in urls:
        key = camera_key(url, None)
        name = CAMERA_NAMES.get(url, cam_name(url))
        camera = TrafficCamera(key, name, calibrations, store,
                               allow_prediction=args.allow_predicted_crossing)
        camera.tracker = NativeTracker()
        hub = FrameHub()
        hub.set(placeholder("Waiting for DeepStream"))
        st = dict(url=url, name=name, camera_key=key, traffic=camera, hub=hub,
                  calibration_store=calibrations, q=queue.Queue(maxsize=1), clock=SourceClock(),
                  weak=WeakContinuation(args.occlusion_hold_s),
                  frames=0, detections=0, last_seen=None, preview_at=0, fps=0, report_frames=0,
                  image=np.zeros((1080, 1920, 3), np.uint8))
        st["encoder"] = threading.Thread(target=_encode_worker, args=(st,), daemon=True)
        st["encoder"].start()
        streams.append(st)

    Gst.init(None)
    pipeline = Gst.Pipeline.new("deepstream-shadow")
    loop = GLib.MainLoop()
    errors = []
    state = {"playing": False, "tensor_frames": 0, "nonfinite": 0, "source_errors": 0}

    def camera_status(st):
        result = st["traffic"].status()
        age = None if st["last_seen"] is None else time.monotonic() - st["last_seen"]
        result["last_frame_age_s"] = None if age is None else round(age, 3)
        if result["status"] == "active" and (age is None or age > 2):
            result["status"] = "stream_stale"
        result.update(frames=st["frames"], detections=st["detections"], fps=st["fps"],
                      source_clock_resets=st["clock"].generation,
                      weak_observations=st["weak"].observations,
                      occlusion_holds=st["weak"].holds, identity_recoveries=st["weak"].recoveries,
                      predicted_crossings=st["weak"].predictions,
                      occlusion_hold_s=st["weak"].hold_s)
        return result

    class Handler(MJPEGHandler):
        stream_group_size = 7

        def do_GET(self):
            if self.path.split("?")[0] == "/health":
                cameras = [camera_status(st) for st in streams]
                recent = any(c["last_frame_age_s"] is not None and c["last_frame_age_s"] < 10 for c in cameras)
                ok = state["playing"] and recent and not errors
                self._calibration_response(200 if ok else 503, dict(
                    backend="deepstream", tracker="NvDCF", shadow=True, healthy=ok,
                    uptime_s=round(time.monotonic() - started, 3), total_frames=sum(st["frames"] for st in streams),
                    **state, errors=errors[-5:], cameras=cameras))
                return
            super().do_GET()

        def do_POST(self):
            path = self.path.split("?")[0]
            class_match = re.fullmatch(r"/api/class-roi/(\d+)", path)
            calibration_match = re.fullmatch(r"/api/calibration/(\d+)", path)
            match = class_match or calibration_match
            if not match:
                self._calibration_response(403, {"error": "Shadow calibration is read-only"})
                return
            index = int(match.group(1))
            if not 0 <= index < len(self.camera_keys):
                self._calibration_response(404, {"error": "摄像头不存在"})
                return
            origin = self.headers.get("Origin")
            if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                self._calibration_response(403, {"error": "不允许跨站保存标定"})
                return
            if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                self._calibration_response(415, {"error": "请使用 JSON 数据保存"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 32768:
                    raise ValueError("标定请求大小无效")
                data = json.loads(self.rfile.read(length))
                current = self.calibration_store.get(self.camera_keys[index])
                if class_match:
                    if current is None:
                        raise ValueError("当前摄像头还没有计数标定")
                    if not isinstance(data, dict) or set(data) != {"class_roi"}:
                        raise ValueError("分类 ROI 请求需要只包含 class_roi")
                    updated = dict(current, class_roi=data["class_roi"])
                else:
                    if not isinstance(data, dict):
                        raise ValueError("标定请求格式无效")
                    updated = dict(data)
                    if current is not None:
                        if "class_roi" not in updated and current.get("class_roi"):
                            updated["class_roi"] = current["class_roi"]
                        updated["frame_size"] = current["frame_size"]
                self.calibration_store.save(self.camera_keys[index], updated)
            except (ValueError, UnicodeDecodeError) as error:
                self._calibration_response(400, {"error": str(error)})
            except OSError:
                self._calibration_response(500, {"error": "保存失败，请检查标定文件的写入权限和磁盘空间"})
            else:
                self._calibration_response(200, {"saved": True})

    Handler.hubs = [st["hub"] for st in streams]
    Handler.names = [st["name"] for st in streams]
    Handler.camera_keys = [st["camera_key"] for st in streams]
    Handler.calibration_store = calibrations
    Handler.traffic_cameras = [st["traffic"] for st in streams]
    Handler.event_store = store
    pcu_calculator = PcuCalculator()
    missing_pcu = pcu_calculator.missing([st["name"] for st in streams])
    if missing_pcu:
        print(f"[pcu] WARNING missing coefficient set for camera_name: {', '.join(missing_pcu)}", flush=True)
    missing_capacity = pcu_calculator.missing_capacity([st["name"] for st in streams])
    if missing_capacity:
        print(f"[vc] WARNING missing capacity mapping for camera_name: {', '.join(missing_capacity)}", flush=True)
    Handler.pcu_calculator = pcu_calculator
    httpd = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    preview_servers = []
    for port, start, end in ((args.port + 1, 0, 7), (args.port + 2, 7, 14)):
        preview_type = type(f"PreviewHandler{port}", (PreviewHandler,), {
            "hubs": Handler.hubs,
            "names": Handler.names,
            "camera_keys": Handler.camera_keys,
            "group_start": start,
            "group_end": end,
        })
        server = ThreadingHTTPServer(("0.0.0.0", port), preview_type)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        preview_servers.append(server)
    print(f"[preview] groups 0-6 on {args.port + 1}, 7-13 on {args.port + 2}", flush=True)

    def element(kind, name):
        item = Gst.ElementFactory.make(kind, name)
        if item is None:
            raise RuntimeError(f"Missing GStreamer element: {kind}")
        pipeline.add(item)
        return item

    mux = element("nvstreammux", "mux")
    for key, value in {"batch-size": min(10, len(urls)), "width": 1920, "height": 1080,
                       "live-source": True, "batched-push-timeout": 40000,
                       "nvbuf-memory-type": 3}.items():
        mux.set_property(key, value)
    sources = []
    for index, url in enumerate(urls):
        source = element("nvurisrcbin", f"source{index}")
        for key, value in {"uri": url, "gpu-id": 0, "source-id": index,
                           "rtsp-reconnect-interval": 10, "init-rtsp-reconnect-interval": 10,
                           "rtsp-reconnect-attempts": -1, "select-rtp-protocol": 4,
                           "latency": 200, "drop-on-latency": True, "disable-audio": True}.items():
            source.set_property(key, value)
        sources.append(source)
        convert = element("nvvideoconvert", f"convert{index}")
        caps = element("capsfilter", f"caps{index}")
        caps.set_property("caps", Gst.Caps.from_string("video/x-raw(memory:NVMM),format=RGBA"))
        assert convert.link(caps)
        assert caps.get_static_pad("src").link(mux.request_pad_simple(f"sink_{index}")) == Gst.PadLinkReturn.OK

        def on_pad(_source, pad, target=convert.get_static_pad("sink")):
            caps = pad.get_current_caps() or pad.query_caps(None)
            if caps and caps.get_structure(0).get_name().startswith("video"):
                if not target.is_linked() and pad.link(target) != Gst.PadLinkReturn.OK:
                    errors.append("Cannot link decoded source")
                    loop.quit()
        source.connect("pad-added", on_pad)

    infer = element("nvinfer", "infer")
    infer.set_property("config-file-path", "/app/deploy/deepstream/primary.txt")
    tracker = element("nvtracker", "tracker")
    for key, value in {"tracker-width": 640, "tracker-height": 384,
                       "ll-lib-file": "/opt/nvidia/deepstream/deepstream/lib/libnvds_nvmultiobjecttracker.so",
                       "ll-config-file": "/app/deploy/deepstream/tracker.yml", "gpu-id": 0}.items():
        tracker.set_property(key, value)
    sink = element("fakesink", "sink")
    sink.set_property("sync", False)
    assert mux.link(infer) and infer.link(tracker) and tracker.link(sink)

    def probe(_pad, info):
        try:
            buffer = info.get_buffer()
            batch = pyds.gst_buffer_get_nvds_batch_meta(hash(buffer))
            for frame in meta_items(batch.frame_meta_list, pyds.NvDsFrameMeta.cast):
                st = streams[int(frame.pad_index)]
                now = time.monotonic()
                found_tensor = False
                for user in meta_items(frame.frame_user_meta_list, pyds.NvDsUserMeta.cast):
                    if user.base_meta.meta_type != pyds.NvDsMetaType.NVDSINFER_TENSOR_OUTPUT_META:
                        continue
                    tensor = pyds.NvDsInferTensorMeta.cast(user.user_meta_data)
                    layer = pyds.get_nvds_LayerInfo(tensor, 0)
                    if layer.layerName != "output0" or int(layer.dataType) != 0:
                        raise ValueError("Unexpected inference output")
                    if [layer.dims.d[i] for i in range(layer.dims.numDims)] != [300, 6]:
                        raise ValueError("Unexpected output dimensions")
                    ptr = ct.cast(pyds.get_ptr(tensor.out_buf_ptrs_host), ct.POINTER(ct.c_void_p))[0]
                    if not ptr:
                        raise ValueError("Missing inference host buffer")
                    values = np.ctypeslib.as_array(ct.cast(ptr, ct.POINTER(ct.c_float)), (1800,))
                    if not np.isfinite(values).all():
                        state["nonfinite"] += 1
                        raise ValueError("Non-finite inference output")
                    found_tensor = True
                    state["tensor_frames"] += 1
                if not found_tensor:
                    raise ValueError("Missing inference tensor metadata")
                width, height = int(frame.source_frame_width), int(frame.source_frame_height)
                if not 2 <= width <= 32768 or not 2 <= height <= 32768:
                    raise ValueError("Invalid decoded frame dimensions")
                scale_x, scale_y = width / 1920, height / 1080
                rows, identities = [], []
                for obj in meta_items(frame.obj_meta_list, pyds.NvDsObjectMeta.cast):
                    identity = int(obj.object_id)
                    if identity == (1 << 64) - 1 or obj.confidence < 0:
                        continue
                    rect = obj.detector_bbox_info.org_bbox_coords
                    left, top = max(0, rect.left * scale_x), max(0, rect.top * scale_y)
                    right = min(width, (rect.left + rect.width) * scale_x)
                    bottom = min(height, (rect.top + rect.height) * scale_y)
                    if right <= left or bottom <= top:
                        continue
                    if not 0 <= obj.class_id < 12 or not 0 <= obj.confidence <= 1:
                        raise ValueError("Invalid detection class or confidence")
                    rows.append([left, top, right, bottom, obj.confidence, obj.class_id])
                    identities.append(identity)
                timestamp, generation = st["clock"].observe(int(frame.buf_pts), now)
                native_ids = list(identities)
                additions = st["weak"].candidates(st["traffic"], values, rows, identities,
                                                  timestamp, generation, width, height)
                rows += [row for _, row in additions]
                identities += [identity for identity, _ in additions]
                prepared = st["traffic"].tracker.prepare(rows, identities)
                if st["image"].shape[:2] != (height, width):
                    st["image"] = np.zeros((height, width, 3), np.uint8)
                image = st["image"]
                preview = st["hub"].has_viewers() and now - st.get("copy_at", 0) >= .1
                if preview:
                    rgba = np.array(pyds.get_nvds_buf_surface(hash(buffer), frame.batch_id), copy=True)
                    image = cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)
                    if image.shape[:2] != (height, width):
                        image = cv2.resize(image, (width, height))
                    st["copy_at"] = now
                result = Results(image, path=st["name"], names=names, boxes=prepared)
                st["traffic"].process(result, timestamp, generation)
                st["weak"].remember(rows, identities, native_ids, timestamp, additions,
                                    camera=st["traffic"])
                st["last_seen"] = now
                st["frames"] += 1
                st["detections"] += len(rows)
                if preview:
                    put_latest(st["q"], (None, result,
                                         f"DeepStream NvDCF {st['fps']:.1f} FPS"))
        except Exception as error:
            errors.append(f"{type(error).__name__}: {error}")
            print(f"[fatal] {errors[-1]}", flush=True)
            loop.quit()
        return Gst.PadProbeReturn.OK

    tracker.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, probe)

    def message(_bus, msg):
        if msg.type == Gst.MessageType.ERROR:
            if any(msg.src == source or msg.src.has_as_ancestor(source) for source in sources):
                state["source_errors"] += 1
                print(f"[source-reconnect] {msg.src.get_name()}", flush=True)
            else:
                error, _debug = msg.parse_error()
                errors.append(str(error))
                loop.quit()
        elif msg.type == Gst.MessageType.EOS:
            errors.append("Unexpected pipeline EOS")
            loop.quit()

    bus = pipeline.get_bus()
    bus.add_signal_watch()
    bus.connect("message", message)
    reported = [started]

    def tick():
        now = time.monotonic()
        for st in streams:
            st["traffic"].flush(now)
        if now - reported[0] >= 10:
            for st in streams:
                st["fps"] = round((st["frames"] - st["report_frames"]) / (now - reported[0]), 2)
                st["report_frames"] = st["frames"]
            print(json.dumps({"type": "deepstream_metrics", "frames": sum(st["frames"] for st in streams),
                              "fps": {st["name"]: st["fps"] for st in streams}, **state}), flush=True)
            METRICS.report()
            reported[0] = now
        latest = max((st["last_seen"] or started for st in streams), default=started)
        if now - latest > NO_FRAME_TIMEOUT_S:
            errors.append(f"No decoded frames for {NO_FRAME_TIMEOUT_S} seconds")
            loop.quit()
        return True

    GLib.timeout_add_seconds(1, tick)
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: loop.quit())
    try:
        status = pipeline.set_state(Gst.State.PLAYING)
        if status == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("Cannot start DeepStream pipeline")
        state["playing"] = True
        print("[ready] DeepStream shadow API listening", flush=True)
        loop.run()
    finally:
        state["playing"] = False
        pipeline.set_state(Gst.State.NULL)
        STOP.set()
        httpd.shutdown()
        for server in preview_servers:
            server.shutdown()
        for st in streams:
            st["encoder"].join(timeout=2)
            st["traffic"].flush(float("inf"))
        store.close()
    if errors:
        raise RuntimeError(errors[-1])


if __name__ == "__main__":
    main()
