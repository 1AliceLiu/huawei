#!/usr/bin/env python3
"""Production radar 2653 classifier: tail holo JSONL + live RTSP YOLO.

Writes compact carType replacement index records under --output-dir for the
production worker API to merge into /api/traffic/holo-objects. No HTTP server
or listening sockets. Raw dahua-radar files are read-only.
"""
from __future__ import annotations

import argparse
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import signal
import threading
import time
from datetime import datetime

import av
import cv2
import numpy as np
import torch
from ultralytics import YOLO

from radar_classifier_core import (
    BypassClassifier, CLASS_NAMES, Prediction, PredictionBuffer,
    calibrate_offset, clean_objects, device_box_area_px, parse_event_time,
    parse_time, summarize, valid_box, box_from_object, RULE_VERSION, TZ_HK,
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class VideoSource(threading.Thread):
    """Pull RTSP with PyAV thread; keep latest decoded BGR frame with PTS-paced wall time."""

    def __init__(self, url: str, stop_event: threading.Event):
        super().__init__(daemon=True)
        self.url = url
        self.stop_event = stop_event
        self.cond = threading.Condition()
        self.latest = None
        self.frame_count = 0
        self.last_frame_wall = None
        self.connected = False
        self.errors = 0

    def run(self):
        while not self.stop_event.is_set():
            container = None
            try:
                container = av.open(self.url, options={"rtsp_transport": "tcp"},
                                    timeout=(8, 8))
                stream = container.streams.video[0]
                tb = float(stream.time_base)
                pts0 = wall0 = None
                self.connected = True
                print(f"[video] RTSP connected {stream.codec_context.name} "
                      f"{stream.codec_context.width}x{stream.codec_context.height}", flush=True)
                for frame in container.decode(video=0):
                    if self.stop_event.is_set():
                        break
                    if frame.pts is None:
                        continue
                    pts = float(frame.pts) * tb
                    now = time.time()
                    if pts0 is None:
                        pts0, wall0 = pts, now
                    frame_wall = wall0 + (pts - pts0)
                    img = frame.to_ndarray(format="bgr24")
                    with self.cond:
                        self.frame_count += 1
                        self.latest = (frame_wall, img, self.frame_count, now)
                        self.last_frame_wall = frame_wall
                        self.cond.notify_all()
            except Exception as error:
                self.errors += 1
                self.connected = False
                if not self.stop_event.is_set():
                    print(f"[video] reconnect: {type(error).__name__}: {error}", flush=True)
                    time.sleep(1.0)
            finally:
                if container is not None:
                    try:
                        container.close()
                    except Exception:
                        pass

    def wait_latest(self, last_count: int, timeout: float):
        deadline = time.monotonic() + timeout
        with self.cond:
            while self.latest is None or self.latest[2] == last_count:
                remain = deadline - time.monotonic()
                if remain <= 0:
                    return None
                self.cond.wait(remain)
            return self.latest


class LivePredictor(threading.Thread):
    def __init__(self, source: VideoSource, buffer: PredictionBuffer,
                 model_path: Path, stop_event: threading.Event, hz: float,
                 threads: int, predictions_path: Path | None = None,
                 frames_dir: Path | None = None):
        super().__init__(daemon=True)
        self.source = source
        self.buffer = buffer
        self.model_path = model_path
        self.stop_event = stop_event
        self.period = 1.0 / hz
        self.threads = threads
        self.predictions_path = predictions_path
        self.frames_dir = frames_dir
        self.pred_file = None
        self.model = None
        self.pred_count = 0
        self.infer_ms = []
        self.errors = 0
        self.last_pred_wall = None

    def load(self):
        torch.set_num_threads(self.threads)
        self.model = YOLO(str(self.model_path))
        if self.predictions_path is not None:
            self.predictions_path.parent.mkdir(parents=True, exist_ok=True)
            self.pred_file = self.predictions_path.open("w", encoding="utf-8")
        if self.frames_dir is not None:
            self.frames_dir.mkdir(parents=True, exist_ok=True)
        names = {int(k): v for k, v in self.model.names.items()}
        if names != CLASS_NAMES:
            raise RuntimeError(f"model classes mismatch: {names} != {CLASS_NAMES}")
        dummy = np.zeros((720, 1280, 3), dtype=np.uint8)
        for _ in range(2):
            self.model.predict(dummy, imgsz=640, conf=0.25, iou=0.7, verbose=False)
        print(f"[predictor] ready threads={self.threads} classes={len(names)}", flush=True)

    def run(self):
        last_count = 0
        seq = 0
        try:
            while not self.stop_event.is_set():
                started = time.monotonic()
                item = self.source.wait_latest(last_count, timeout=0.5)
                if item is None:
                    continue
                frame_wall, img, count, decode_wall = item
                last_count = count
                seq += 1
                t0 = time.perf_counter()
                try:
                    result = self.model.predict(img, imgsz=640, conf=0.25, iou=0.7,
                                                verbose=False)[0]
                except Exception as error:
                    self.errors += 1
                    print(f"[predictor] infer error: {type(error).__name__}: {error}", flush=True)
                    time.sleep(self.period)
                    continue
                elapsed = (time.perf_counter() - t0) * 1000.0
                self.infer_ms.append(elapsed)
                if len(self.infer_ms) > 100:
                    self.infer_ms.pop(0)
                h, w = img.shape[:2]
                boxes, classes, confidences = [], [], []
                if result.boxes is not None and len(result.boxes):
                    xyxy = result.boxes.xyxy.cpu().numpy()
                    cls = result.boxes.cls.cpu().numpy()
                    conf = result.boxes.conf.cpu().numpy()
                    for (x1, y1, x2, y2), c, f in zip(xyxy, cls, conf):
                        boxes.append((float(x1) / w, float(y1) / h,
                                      float(x2) / w, float(y2) / h))
                        classes.append(int(c))
                        confidences.append(float(f))
                frame_id = f"{seq}:{count}:{frame_wall:.3f}"
                pred = Prediction(raw_time=frame_wall, frame_id=frame_id,
                                  boxes=boxes, classes=classes,
                                  confidences=confidences, width=int(w), height=int(h))
                self.buffer.add(pred)
                image_rel = None
                if self.frames_dir is not None:
                    image_name = f"frame_{seq:06d}.jpg"
                    small = img
                    if w > 960:
                        small = cv2.resize(img, (960, round(h * 960 / w)), interpolation=cv2.INTER_AREA)
                    image_path = self.frames_dir / image_name
                    if cv2.imwrite(str(image_path), small, [cv2.IMWRITE_JPEG_QUALITY, 80]):
                        image_rel = f"frames/{image_name}"
                if self.pred_file is not None:
                    self.pred_file.write(json.dumps({
                        "raw_time": pred.raw_time, "frameId": pred.frame_id,
                        "boxes": pred.boxes, "classes": pred.classes,
                        "confidences": pred.confidences,
                        "width": pred.width, "height": pred.height,
                        "image": image_rel,
                    }, separators=(",", ":")) + "\n")
                    self.pred_file.flush()
                self.pred_count += 1
                self.last_pred_wall = time.time()
                remaining = self.period - (time.monotonic() - started)
                if remaining > 0:
                    self.stop_event.wait(remaining)
        except Exception as error:
            self.errors += 1
            print(f"[predictor] fatal: {type(error).__name__}: {error}", flush=True)


class OffsetCalibrator:
    def __init__(self, initial: float | None, min_offset: float, max_offset: float,
                 fixed: bool = False):
        self.lock = threading.RLock()
        self.offset = initial
        self.fixed = fixed
        self.min_offset = min_offset
        self.max_offset = max_offset
        self.samples: deque = deque(maxlen=80)
        self.samples_all: deque = deque(maxlen=80)
        self.last_calibrated = 0.0
        self.version = 0
        self.history = []
        self.last_result = None

    def current_offset(self) -> float | None:
        with self.lock:
            return self.offset

    def add_record(self, record: dict):
        try:
            event_ts = parse_event_time(record.get("eventTime"))
        except ValueError:
            return
        objects = record.get("objects")
        if not isinstance(objects, list):
            return
        decisions = clean_objects(objects)
        boxes = []
        moving = []
        for decision in decisions:
            if not decision.included:
                continue
            obj = objects[decision.index]
            if int(obj.get("sensorType", -1)) != 5 or obj.get("objectType") != "Vehicle":
                continue
            box = box_from_object(obj)
            if valid_box(box):
                boxes.append(box)
                try:
                    speed = float(obj.get("speed") or 0)
                except (TypeError, ValueError):
                    speed = 0.0
                if speed >= 5.0:
                    moving.append(box)
        if boxes:
            with self.lock:
                self.samples_all.append((event_ts, boxes))
                if moving:
                    self.samples.append((event_ts, moving))

    def maybe_calibrate(self, predictions: list[Prediction], now: float,
                        min_interval: float = 5.0) -> bool:
        with self.lock:
            if self.fixed or now - self.last_calibrated < min_interval:
                return False
            if len(predictions) < 8:
                return False
            if len(self.samples) >= 6:
                samples = list(self.samples)
            elif len(self.samples_all) >= 6:
                samples = list(self.samples_all)
            else:
                return False
            self.last_calibrated = now
        result = calibrate_offset(samples, predictions,
                                  min_offset=self.min_offset, max_offset=self.max_offset,
                                  step=0.1, max_age=0.5)
        with self.lock:
            self.last_result = result
            self.history.append({"wallTime": now, **result})
            if len(self.history) > 50:
                self.history.pop(0)
            matched = result.get("matched_boxes", 0)
            score = result.get("score", 0)
            quality = score / matched if matched else 0.0
            if matched >= 20 and score >= 8 and quality >= 0.35:
                self.offset = float(result["offset"])
                self.version += 1
                print(f"[calibrate] offset={self.offset:+.1f}s matched={matched} "
                      f"score={score} quality={quality:.2f}", flush=True)
                return True
            return False

    def snapshot(self) -> dict:
        with self.lock:
            return {"value": self.offset, "version": self.version,
                    "last": self.last_result, "history": list(self.history[-10:])}


class CalibrationWorker(threading.Thread):
    def __init__(self, calibrator: OffsetCalibrator, buffer: PredictionBuffer,
                 stop_event: threading.Event, interval: float = 5.0):
        super().__init__(daemon=True)
        self.calibrator = calibrator
        self.buffer = buffer
        self.stop_event = stop_event
        self.interval = interval

    def run(self):
        while not self.stop_event.wait(self.interval):
            try:
                self.calibrator.maybe_calibrate(self.buffer.snapshot(), time.time(),
                                                min_interval=self.interval)
            except Exception as error:
                print(f"[calibrate] error: {type(error).__name__}: {error}", flush=True)


def newest_holo_file(root: Path) -> Path | None:
    candidates = list(root.glob("*/holo-events-*.jsonl"))
    if not candidates:
        return None
    return max(candidates, key=lambda p: (p.stat().st_mtime_ns, p.name))


class HoloTailer:
    def __init__(self, root: Path, start_at_end: bool = True):
        self.root = root
        self.start_at_end = start_at_end
        self.path = None
        self.pos = None
        self.buffer = bytearray()
        self.lines = 0
        self.bytes = 0
        self.rotations = 0

    def _switch(self, path: Path, at_end: bool, reason: str):
        self.path = path
        self.buffer.clear()
        try:
            self.pos = path.stat().st_size if at_end else 0
        except OSError:
            self.pos = 0
        print(f"[holo] {reason} {path} at_end={at_end}", flush=True)

    def read_lines(self):
        if self.path is None:
            path = newest_holo_file(self.root)
            if path is None:
                return []
            self._switch(path, self.start_at_end, "tailing")
        elif self.pos is None:
            self._switch(self.path, self.start_at_end, "tailing")
        newest = newest_holo_file(self.root)
        if newest is not None and newest != self.path and newest.name > self.path.name:
            self.rotations += 1
            self._switch(newest, False, "rotate")
        out = []
        try:
            with self.path.open("rb") as f:
                end = f.seek(0, os.SEEK_END)
                if end < self.pos:
                    self.buffer.clear()
                    self.pos = 0
                    self.rotations += 1
                f.seek(self.pos)
                data = f.read()
                self.pos += len(data)
                if data:
                    self.bytes += len(data)
                    self.buffer.extend(data)
                    while True:
                        nl = self.buffer.find(b"\n")
                        if nl < 0:
                            break
                        line = bytes(self.buffer[:nl])
                        del self.buffer[:nl + 1]
                        if line.strip():
                            out.append(line)
                            self.lines += 1
        except OSError:
            pass
        return out


class StatsAccumulator:
    def __init__(self, latency_window: int = 20000):
        self.latency_window = latency_window
        self.latency_arrays: dict[str, deque] = {}
        self.counts = {
            "frames_seen": 0, "frames_processed": 0, "frames_filtered_other_device": 0,
            "frames_invalid_json": 0, "frames_duplicate": 0, "frames_ignored": 0,
            "objects_total": 0, "objects_replaced_car_type": 0,
            "objects_by_status": {}, "objects_by_sensor": {}, "filter_reasons": {},
            "objects_by_status_sensor": {},
        }
        self.started = time.time()
        self.started_iso = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.read_delays: deque = deque(maxlen=latency_window)

    def add_latency(self, key: str, value):
        if value is None:
            return
        values = self.latency_arrays.get(key)
        if values is None:
            values = self.latency_arrays[key] = deque(maxlen=self.latency_window)
        values.append(float(value))

    def add_result(self, result, record: dict, read_wall: float):
        counts = self.counts
        counts["frames_processed"] += 1
        received_epoch = parse_time(record.get("received_at")) or parse_time(record.get("receivedAt"))
        if received_epoch:
            self.add_frame_read_delay((read_wall - received_epoch) * 1000.0)
        for row in result.latency_rows:
            if "object_index" not in row:
                continue
            counts["objects_total"] += 1
            status = row.get("aiStatus")
            sensor = str(row.get("sensorType"))
            counts["objects_by_status"][status] = counts["objects_by_status"].get(status, 0) + 1
            counts["objects_by_sensor"][sensor] = counts["objects_by_sensor"].get(sensor, 0) + 1
            key_ss = f"{status}|{sensor}"
            counts["objects_by_status_sensor"][key_ss] = counts["objects_by_status_sensor"].get(key_ss, 0) + 1
            if row.get("filterReason"):
                reason = row["filterReason"]
                counts["filter_reasons"][reason] = counts["filter_reasons"].get(reason, 0) + 1
            if row.get("carTypeReplaced"):
                counts["objects_replaced_car_type"] += 1
            for metric in ("latency_ms_parse_to_replace", "latency_ms_object_process",
                           "latency_ms_read_to_replace", "latency_ms_ingest_to_replace"):
                self.add_latency(f"all.{metric}", row.get(metric))
                self.add_latency(f"sensor:{sensor}.{metric}", row.get(metric))
                self.add_latency(f"status:{status}.{metric}", row.get(metric))
                self.add_latency(f"replaced:{bool(row.get('carTypeReplaced'))}.{metric}",
                                 row.get(metric))

    def add_frame_read_delay(self, ms):
        self.read_delays.append(float(ms))
        self.add_latency("ingest_to_bypass_read_ms", ms)

    def snapshot(self) -> dict:
        latencies = {}
        for key, values in self.latency_arrays.items():
            latencies[key] = summarize(values)
        return {
            "counts": self.counts,
            "latencySummaries": latencies,
        }


def atomic_write_json(path: Path, data: dict):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


CLASSIFY_DELAY_MARGIN_S = 0.25
CLASSIFY_MAX_DELAY_S = 5.0
CLASSIFY_FALLBACK_DELAY_S = 1.5
MAX_PENDING_FRAMES = 200


def classification_delay_seconds(offset):
    if offset is None:
        return CLASSIFY_FALLBACK_DELAY_S
    return max(0.0, min(CLASSIFY_MAX_DELAY_S, -float(offset) + CLASSIFY_DELAY_MARGIN_S))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--holo-root", type=Path, default=Path("/dahua-radar"))
    parser.add_argument("--output-dir", type=Path, default=Path("/data/radar_classification"))
    parser.add_argument("--url", default="rtsp://192.168.1.19:8554/Radar_Vision_2653_sub")
    parser.add_argument("--model", type=Path, default=Path("/app/models/best.pt"))
    parser.add_argument("--classes", type=Path, default=Path("/app/models/classes.json"))
    parser.add_argument("--device-id", default="2653")
    parser.add_argument("--channel", type=int, default=0)
    parser.add_argument("--prediction-hz", type=float, default=5.0)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--url-offset", type=float, default=None,
                        help="Fixed wall->device offset seconds; default auto calibrate")
    parser.add_argument("--initial-offset", type=float, default=None)
    parser.add_argument("--offset-min", type=float, default=-30.0)
    parser.add_argument("--offset-max", type=float, default=3.0)
    parser.add_argument("--duration", type=float, default=0.0,
                        help="Stop after N seconds (0 = run until SIGTERM)")
    parser.add_argument("--poll-interval", type=float, default=0.02)
    parser.add_argument("--stats-interval", type=float, default=5.0)
    parser.add_argument("--start-at-end", action="store_true", default=True)
    parser.add_argument("--start-at-beginning", dest="start_at_end", action="store_false")
    parser.add_argument("--state-file", type=Path, default=None)
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    classes = {int(k): v for k, v in json.loads(args.classes.read_text(encoding="utf-8")).items()}
    if classes != CLASS_NAMES:
        raise SystemExit(f"classes mismatch: {classes}")
    model_hash = sha256_file(args.model)
    classes_hash = sha256_file(args.classes)
    print(f"[start] rule={RULE_VERSION} model={args.model.name} sha256={model_hash[:16]} "
          f"device={args.device_id}/{args.channel} hz={args.prediction_hz}", flush=True)

    stop_event = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())

    buffer = PredictionBuffer()
    source = VideoSource(args.url, stop_event)
    predictor = LivePredictor(source, buffer, args.model, stop_event,
                              args.prediction_hz, args.threads,
                              predictions_path=None, frames_dir=None)
    predictor.load()
    source.start()
    predictor.start()

    classifier = BypassClassifier(classes, state_path=args.state_file)
    fixed_offset = args.url_offset is not None
    initial_offset = args.url_offset if fixed_offset else args.initial_offset
    calibrator = OffsetCalibrator(initial_offset, args.offset_min, args.offset_max,
                                  fixed=fixed_offset)
    calibration_worker = CalibrationWorker(calibrator, buffer, stop_event, interval=5.0)
    calibration_worker.start()
    tailer = HoloTailer(args.holo_root, start_at_end=args.start_at_end)
    stats = StatsAccumulator()
    started_wall = time.time()
    last_stats = 0.0
    last_pred_log = 0.0
    max_poll_delay = 0.0
    stats_path = args.output_dir / "status.json"
    frame_errors = 0
    entries_written = 0
    entries_frames = 0
    last_processed_event_time = None
    pending = deque()
    pending_dropped = 0
    max_pending_depth = 0
    max_queue_wait_ms = 0.0

    def write_classification_entries(result, event_ts):
        nonlocal entries_written, entries_frames
        output_record = result.output_record or {}
        objects = output_record.get("objects") or []
        hour = datetime.fromtimestamp(event_ts, TZ_HK).strftime("%Y-%m-%d-%H")
        lines = []
        for index, obj in enumerate(objects):
            if not isinstance(obj, dict) or not obj.get("carTypeReplaced"):
                continue
            class_name = obj.get("aiClass")
            if not isinstance(class_name, str) or not class_name:
                continue
            lines.append(json.dumps({
                "deviceId": output_record.get("deviceId"),
                "channel": output_record.get("channel", 0),
                "eventTime": output_record.get("eventTime"),
                "sequence": output_record.get("sequence"),
                "frameSequence": output_record.get("frameSequence"),
                "object_index": index,
                "objectId": obj.get("objectId"),
                "sensorType": obj.get("sensorType"),
                "objectType": obj.get("objectType"),
                "fusionId": obj.get("fusionId"),
                "radarId": obj.get("radarId"),
                "originalCarType": obj.get("originalCarType"),
                "carType": class_name,
                "carTypeReplaced": True,
                "aiClass": class_name,
                "aiStatus": obj.get("aiStatus"),
                "aiConfidence": obj.get("aiConfidence"),
                "aiVideoId": obj.get("aiVideoId"),
                "aiSource": obj.get("aiSource"),
                "ruleVersion": RULE_VERSION,
                "modelSha256": model_hash,
                "classifiedAt": time.time(),
            }, ensure_ascii=False, separators=(",", ":")) + "\n")
        if not lines:
            return
        path = args.output_dir / hour[:10] / f"holo-classification-{hour}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.writelines(lines)
            file.flush()
        entries_written += len(lines)
        entries_frames += 1

    def status_payload(state_name):
        snapshot = stats.snapshot()
        return {
            "state": state_name, "ruleVersion": RULE_VERSION,
            "updatedAt": time.time(), "startedAt": started_wall,
            "config": {
                "deviceId": args.device_id, "channel": args.channel,
                "model": str(args.model), "modelSha256": model_hash,
                "classesSha256": classes_hash,
                "predictionHz": args.prediction_hz,
                "urlOffsetFixed": fixed_offset,
                "outputDir": str(args.output_dir),
            },
            **snapshot,
            "holo": {"path": str(tailer.path) if tailer.path else None,
                     "linesRead": tailer.lines, "bytesRead": tailer.bytes,
                     "rotations": tailer.rotations,
                     "lastProcessedEventTime": last_processed_event_time},
            "classification": {"entriesWritten": entries_written,
                               "framesWritten": entries_frames,
                               "outputDir": str(args.output_dir)},
            "video": {
                "connected": source.connected, "decodeFrames": source.frame_count,
                "decodeErrors": source.errors, "predictions": predictor.pred_count,
                "inferErrors": predictor.errors,
                "inferMsP50": summarize(predictor.infer_ms[-100:])["p50"],
                "inferMsP95": summarize(predictor.infer_ms[-100:])["p95"],
                "lastPredictionWall": predictor.last_pred_wall,
            },
            "offset": calibrator.snapshot(),
            "queue": {
                "depth": len(pending), "maxDepth": max_pending_depth,
                "dropped": pending_dropped,
                "maxQueueWaitMs": round(max_queue_wait_ms, 1),
                "policy": "dynamic max(0, -offset+0.25s); fallback 1.5s; cap 5s",
            },
            "maxIngestToReadMs": round(max_poll_delay, 3),
            "errors": {"frameErrors": frame_errors,
                       "predictorErrors": predictor.errors,
                       "decodeErrors": source.errors},
        }

    def process_pending_entry(entry, offset):
        nonlocal frame_errors, last_processed_event_time, max_queue_wait_ms
        record = entry["record"]
        read_wall = entry["read_wall"]
        read_perf = entry["read_perf"]
        parse_perf = entry["parse_perf"]
        now_wall = time.time()
        snap = buffer.snapshot()
        queue_wait_ms = max(0.0, (now_wall - read_wall) * 1000.0)
        max_queue_wait_ms = max(max_queue_wait_ms, queue_wait_ms)
        try:
            result = classifier.process_record(
                record, read_wall=read_wall, read_perf=read_perf,
                parse_perf=parse_perf, now_wall=now_wall,
                offset=offset, predictions=snap)
        except Exception as error:
            frame_errors += 1
            print(f"[error] process {record.get('eventTime')}: {type(error).__name__}: {error}",
                  flush=True)
            return
        if result.duplicate:
            stats.counts["frames_duplicate"] += 1
            return
        if result.ignored_reason:
            stats.counts["frames_ignored"] += 1
            return
        write_classification_entries(result, entry["event_ts"])
        last_processed_event_time = record.get("eventTime")
        stats.add_result(result, record, read_wall)
        stats.add_latency("queue.wall_wait_ms", queue_wait_ms)

    def drain_pending(force=False):
        while pending:
            offset = calibrator.current_offset()
            delay = classification_delay_seconds(offset)
            now = time.time()
            if not force and now < pending[0]["event_ts"] + delay:
                break
            entry = pending.popleft()
            process_pending_entry(entry, offset)

    atomic_write_json(stats_path, status_payload("starting"))
    while not stop_event.is_set():
        if args.duration and (time.time() - started_wall) >= args.duration:
            print("[stop] duration reached", flush=True)
            break
        lines = tailer.read_lines()
        for line in lines:
            read_wall = time.time()
            read_perf = time.perf_counter()
            stats.counts["frames_seen"] += 1
            try:
                record = json.loads(line)
            except ValueError:
                stats.counts["frames_invalid_json"] += 1
                continue
            if not isinstance(record, dict) or record.get("type") != "holo" or record.get("name") != "VehicleInOut":
                stats.counts["frames_filtered_other_device"] += 1
                continue
            if str(record.get("deviceId")) != str(args.device_id) or int(record.get("channel", 0)) != args.channel:
                stats.counts["frames_filtered_other_device"] += 1
                continue
            try:
                event_ts = parse_event_time(record.get("eventTime"))
            except Exception as error:
                frame_errors += 1
                print(f"[error] eventTime {record.get('eventTime')}: {type(error).__name__}: {error}",
                      flush=True)
                continue
            calibrator.add_record(record)
            received_epoch = parse_time(record.get("received_at")) or parse_time(record.get("receivedAt"))
            if received_epoch:
                max_poll_delay = max(max_poll_delay, (read_wall - received_epoch) * 1000.0)
            pending.append({
                "record": record, "event_ts": event_ts, "read_wall": read_wall,
                "read_perf": read_perf, "parse_perf": time.perf_counter(),
            })
            if len(pending) > MAX_PENDING_FRAMES:
                pending.popleft()
                pending_dropped += 1
            max_pending_depth = max(max_pending_depth, len(pending))
        drain_pending()
        now = time.time()
        if now - last_stats >= args.stats_interval:
            atomic_write_json(stats_path, status_payload("running"))
            last_stats = now
        if now - last_pred_log >= 10:
            current = calibrator.current_offset()
            offset_text = f"{current:+.1f}s" if current is not None else "uncalibrated"
            print(f"[progress] frames={stats.counts['frames_processed']} "
                  f"objs={stats.counts['objects_total']} "
                  f"replaced={stats.counts['objects_replaced_car_type']} "
                  f"entries={entries_written} offset={offset_text} "
                  f"qdepth={len(pending)} qdropped={pending_dropped} "
                  f"preds={predictor.pred_count} pred_connected={source.connected}", flush=True)
            last_pred_log = now
        if not lines:
            time.sleep(args.poll_interval)

    drain_pending(force=True)
    end_wall = time.time()
    payload = status_payload("stopped")
    payload["endedAt"] = end_wall
    payload["durationSec"] = round(end_wall - started_wall, 3)
    atomic_write_json(stats_path, payload)
    current = calibrator.current_offset()
    offset_text = f"{current:+.1f}s" if current is not None else "uncalibrated"
    print(f"[stop] frames={stats.counts['frames_processed']} "
          f"objects={stats.counts['objects_total']} "
          f"replaced={stats.counts['objects_replaced_car_type']} "
          f"entries={entries_written} offset={offset_text}", flush=True)
    stop_event.set()
    source.join(timeout=2)
    predictor.join(timeout=2)


if __name__ == "__main__":
    main()
