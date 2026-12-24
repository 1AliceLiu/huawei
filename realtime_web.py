"""实时视频流预测 + 浏览器 MJPEG 预览（多路）。

用法示例：
    python realtime_web.py \
        --model runs/detect/yolo26m_merged12_20261013_0935/weights/best.pt \
        --sources-file huawei-rtsp.txt \
        --imgsz 960 --half --device 0 --port 8000

huawei-rtsp.txt 每行一个 RTSP 地址（# 开头为注释）。单路也可用 --source。

然后浏览器打开： http://<本机IP>:8000  （网格页显示所有摄像头）
按 Ctrl+C 退出。
"""
import argparse
import html
import os
from pathlib import Path
import queue
import socket
import threading
import time
from urllib.parse import urlsplit

# RTSP 走 TCP，降低花屏/丢包概率（需在创建 VideoCapture 之前设置）
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

import cv2
import numpy as np
import torch

# OpenCV's default thread pool multiplies across ten preview/recording threads.
cv2.setNumThreads(1)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ultralytics import YOLO
from region_calibration import (
    CalibrationHandlerMixin, CalibrationStore, calibration_matches_frame, camera_key,
)
from stage_timing import METRICS
from traffic_api import EventStore, TrafficCamera, TrafficHandlerMixin
from pcu import CAMERA_NAMES, PcuCalculator
from video_recorder import VideoRecorder
from traffic_push import CountsPublisher

try:
    import av
    _HAS_AV = True
except Exception:
    _HAS_AV = False

STOP = threading.Event()


class FrameHub:
    """保存最新一帧 JPEG，供 HTTP 流读取。"""

    def __init__(self, quality=80):
        self.quality = quality
        self.lock = threading.Lock()
        self.jpeg = None
        self.seq = 0
        self.raw_frame = None
        self.viewers = 0

    def viewer_enter(self):
        with self.lock:
            self.viewers += 1

    def viewer_leave(self):
        with self.lock:
            self.viewers = max(0, self.viewers - 1)

    def has_viewers(self):
        with self.lock:
            return self.viewers > 0

    def set_raw(self, frame):
        with self.lock:
            self.raw_frame = frame

    def get_raw(self):
        with self.lock:
            frame = self.raw_frame
        if frame is None:
            return None
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        return buf.tobytes() if ok else None

    def set(self, img_bgr):
        # 预览缩图降低十路 JPEG 编码和浏览器开销；推理和标定底图保留原尺寸。
        h, w = img_bgr.shape[:2]
        if w > 960:
            img_bgr = cv2.resize(img_bgr, (960, max(1, round(h * 960 / w))), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", img_bgr, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        if not ok:
            return
        with self.lock:
            self.jpeg = buf.tobytes()
            self.seq += 1

    def get(self):
        with self.lock:
            return self.jpeg

    def get_with_seq(self):
        with self.lock:
            return self.seq, self.jpeg


class AVStreamReader:
    """PyAV 抓流，可使用 CUDA/NVDEC 解码；后台只保留最新帧。"""

    def __init__(self, url, hwaccel=None, sample_fps=0):
        self.url = url
        self.hwaccel = hwaccel
        self.sample_interval = 1.0 / float(sample_fps) if sample_fps and sample_fps > 0 else 0.0
        self.last_sample = 0.0
        self.container = None
        self.lock = threading.Lock()
        self.frame = None
        self.ok = False
        self.n = 0
        self.received_at = None
        self.generation = 0
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _open(self):
        if self.container is not None:
            try:
                self.container.close()
            except Exception:
                pass
        try:
            self.container = av.open(self.url, options={"rtsp_transport": "tcp"}, timeout=(8.0, 8.0),
                                     hwaccel=self.hwaccel)
            decoder = "CUDA/NVDEC" if self.container.streams.video[0].codec_context.is_hwaccel else "CPU"
            print(f"[PyAV] RTSP 已连接: {self.url}，解码: {decoder}")
            return True
        except Exception as e:
            print(f"[PyAV 连接失败] {self.url}: {e}，2s 后重试...")
            self.container = None
            return False

    def _loop(self):
        while not STOP.is_set():
            if self.container is None:
                if not self._open():
                    time.sleep(2.0)
                    continue
            try:
                for f in self.container.decode(video=0):
                    if STOP.is_set():
                        break
                    if self.sample_interval:
                        now = time.monotonic()
                        if now - self.last_sample < self.sample_interval:
                            continue
                        self.last_sample = now
                    started = time.perf_counter()
                    img = f.to_ndarray(format="bgr24")
                    METRICS.add("ndarray", time.perf_counter() - started)
                    with self.lock:
                        self.frame = img
                        self.ok = True
                        self.n += 1
                        self.received_at = time.monotonic()
                if not STOP.is_set():
                    raise EOFError("stream ended")
            except Exception as e:
                print(f"[PyAV 解码中断] {self.url}: {e}，尝试重连...")
                with self.lock:
                    self.ok = False
                    self.generation += 1
                self._open()
                time.sleep(1.0)

    def read(self):
        with self.lock:
            if self.ok and self.frame is not None:
                return True, self.frame.copy()
            return False, None

    def stop(self):
        if self.container is not None:
            try:
                self.container.close()
            except Exception:
                pass
        if self.thread.is_alive():
            self.thread.join(timeout=2.0)


class StreamReader:
    """OpenCV 抓流（文件/摄像头/RTSP），后台线程只保留最新一帧。"""

    def __init__(self, source, sample_fps=0):
        self.source = source
        self.sample_interval = 1.0 / float(sample_fps) if sample_fps and sample_fps > 0 else 0.0
        self.last_sample = 0.0
        self.cap = None
        self.lock = threading.Lock()
        self.frame = None
        self.ok = False
        self.n = 0
        self.received_at = None
        self.generation = 0
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _open(self):
        cap = cv2.VideoCapture(self.source, cv2.CAP_FFMPEG)
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        if not cap.isOpened():
            cap.release()
            return None
        return cap

    def _loop(self):
        while not STOP.is_set():
            if self.cap is None:
                self.cap = self._open()
                if self.cap is None:
                    print(f"[连接失败] {self.source}，2s 后重试...")
                    time.sleep(2.0)
                    continue
            ret, frame = self.cap.read()
            if not ret or frame is None:
                print("[解码中断] 尝试重连...")
                with self.lock:
                    self.ok = False
                    self.generation += 1
                try:
                    self.cap.release()
                except Exception:
                    pass
                self.cap = None
                time.sleep(1.0)
                continue
            if self.sample_interval:
                now = time.monotonic()
                if now - self.last_sample < self.sample_interval:
                    continue
                self.last_sample = now
            with self.lock:
                self.frame = frame
                self.ok = True
                self.n += 1
                self.received_at = time.monotonic()

    def read(self):
        with self.lock:
            if self.ok and self.frame is not None:
                return True, self.frame.copy()
            return False, None

    def stop(self):
        if self.cap is not None:
            try:
                self.cap.release()
            except Exception:
                pass
        if self.thread.is_alive():
            self.thread.join(timeout=2.0)


def read_sample(reader):
    """Read frame, sequence and receive time under the same lock."""
    with reader.lock:
        frame = reader.frame.copy() if reader.ok and reader.frame is not None else None
        return frame, reader.n, reader.received_at, reader.generation


def grid_page(count, host_header="127.0.0.1:8000", names=None, group_size=7):
    host, _, port = host_header.partition(":")
    try:
        base_port = int(port or 8000)
    except ValueError:
        base_port = 8000
    host = html.escape(host, quote=True)
    cells = "".join(
        f'<section class="cam"><div class="cam-bar"><span>{html.escape(names[i] if names else f"Camera {i + 1}")}</span>'
        f'<a href="/calibrate/{i}" target="_blank" rel="noopener">区域标定</a>'
        f'<a href="/class-roi/{i}" target="_blank" rel="noopener" style="margin-left:8px">分类 ROI</a></div>'
        f'<div class="video"><img alt="摄像头实时预览" src="//{host}:{base_port + 1 + i // group_size}/stream/{i}"></div></section>'
        for i in range(count))
    return ("<!doctype html><html><head><meta charset='utf-8'><title>YOLO Multi-Cam</title><style>"
            "html,body{margin:0;background:#111}"
            ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(480px,1fr));gap:2px;padding:2px}"
            ".cam{position:relative;background:#000;min-width:0}.video{aspect-ratio:16/9}"
            ".cam-bar{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:8px 12px;"
            "color:#e5edf7;font:14px system-ui;background:#1b2533}.cam-bar span{overflow-wrap:anywhere}"
            ".cam-bar a{color:#bfdbfe;white-space:nowrap;padding:4px 10px;border:1px solid #52647e;border-radius:5px;text-decoration:none}"
            ".cam img{width:100%;height:100%;object-fit:contain;display:block}"
            "</style></head><body><div class='grid'>" + cells + "</div></body></html>")


def cam_name(url):
    source = urlsplit(url)
    return source.path.rstrip("/").replace("\\", "/").split("/")[-1] or source.hostname or "Camera"


def load_sources(args):
    if args.sources_file:
        urls = [ln.strip() for ln in open(args.sources_file, encoding="utf-8-sig")
                if ln.strip() and not ln.strip().startswith("#")]
        if not urls:
            raise SystemExit(f"{args.sources_file} 里没有有效的流地址")
    elif args.source:
        urls = [args.source]
    else:
        raise SystemExit("需要 --source 或 --sources-file")
    return [int(u) if str(u).isdigit() else u for u in urls]


def placeholder(text):
    img = np.full((720, 1280, 3), 25, dtype=np.uint8)
    cv2.putText(img, text, (40, 360), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 200, 255), 3, cv2.LINE_AA)
    return img


def put_latest(pending, item):
    """单生产者预览队列：编码繁忙时替换旧帧，不阻塞推理。"""
    try:
        pending.put_nowait(item)
    except queue.Full:
        try:
            pending.get_nowait()
        except queue.Empty:
            pass
        pending.put_nowait(item)


def annotate_result(result, calibration, info, width=960):
    """Draw boxes on a downscaled frame; recording and preview use this cheaper path."""
    img = result.orig_img
    height, source_width = img.shape[:2]
    if source_width > width:
        scale = width / source_width
        annotated = cv2.resize(img, (width, max(1, round(height * scale))),
                               interpolation=cv2.INTER_AREA)
    else:
        scale = 1.0
        annotated = img.copy()
    boxes = result.boxes
    if boxes is not None and len(boxes):
        def as_numpy(value):
            return value.cpu().numpy() if hasattr(value, "cpu") else np.asarray(value)
        xyxy = as_numpy(boxes.xyxy)
        confidences = as_numpy(boxes.conf)
        classes = as_numpy(boxes.cls)
        for (x1, y1, x2, y2), confidence, class_id in zip(xyxy, confidences, classes):
            p1 = (int(x1 * scale), int(y1 * scale))
            p2 = (int(x2 * scale), int(y2 * scale))
            cv2.rectangle(annotated, p1, p2, (0, 255, 0), 2)
            label = f"{result.names[int(class_id)]} {float(confidence):.2f}"
            (tw, th), baseline = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, .6, 2)
            top = max(th + baseline, p1[1] - 5)
            cv2.rectangle(annotated, (p1[0], top - th - baseline),
                          (p1[0] + tw + 2, top + baseline), (0, 0, 0), -1)
            cv2.putText(annotated, label, (p1[0] + 1, top),
                        cv2.FONT_HERSHEY_SIMPLEX, .6, (0, 255, 0), 2, cv2.LINE_AA)
    draw_calibration(annotated, calibration)
    cv2.rectangle(annotated, (0, 0), (330, 26), (0, 0, 0), -1)
    cv2.putText(annotated, info, (6, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                (0, 255, 0), 2, cv2.LINE_AA)
    return annotated


def _encode_worker(st):
    """每路一个画框+JPEG编码线程；队列满丢旧帧（预览宁缺不滞）。"""
    try:
        while not STOP.is_set():
            try:
                item = st["q"].get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            frame, result, info = item
            st["hub"].set_raw(result.orig_img)
            recorder = st.get("recorder")
            need_preview = st["hub"].has_viewers()
            if recorder is None and not need_preview:
                METRICS.bump("preview_skip")
                continue
            now = time.monotonic()
            preview_due = need_preview and now - st.get("preview_at", 0.0) >= 1 / 10
            record_due = (recorder is not None
                          and now - st.get("record_at", 0.0) >= 1 / st.get("record_fps", 10))
            if not preview_due and not record_due:
                METRICS.bump("preview_skip")
                continue
            if preview_due:
                st["preview_at"] = now
            if record_due:
                st["record_at"] = now
            started = time.perf_counter()
            calibration = st["calibration_store"].get(st["camera_key"])
            annotated = annotate_result(result, calibration, info)
            METRICS.add("annotate", time.perf_counter() - started)
            if record_due:
                started = time.perf_counter()
                try:
                    recorder.write(annotated)
                except Exception as error:
                    print(f"[录像失败] {st.get('url')}: {error}", flush=True)
                    recorder.close()
                    st["recorder"] = None
                METRICS.add("record", time.perf_counter() - started)
            if preview_due:
                started = time.perf_counter()
                st["hub"].set(annotated)
                METRICS.add("preview", time.perf_counter() - started)
    finally:
        recorder = st.get("recorder")
        if recorder is not None:
            recorder.close()


def draw_calibration(frame, calibration):
    h, w = frame.shape[:2]
    if not calibration_matches_frame(calibration, [w, h]):
        return
    scale = max(1, w / 960)
    stroke = max(2, round(2 * scale))
    points = lambda values: np.rint(np.asarray(values) * [w - 1, h - 1]).astype(np.int32)
    roi = points(calibration["roi"])
    cv2.polylines(frame, [roi], True, (110, 231, 183), stroke, cv2.LINE_AA)
    cv2.putText(frame, "ROI", tuple(roi[0]), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (110, 231, 183), 2, cv2.LINE_AA)
    lines = calibration.get("lines") or ([calibration["line"]] if calibration.get("line") else [])
    if lines:
        line_stroke = max(3, round(3 * scale))
        font_scale = .6 * scale
        for index, line in enumerate(lines):
            a, b = points(line)
            cv2.line(frame, tuple(a), tuple(b), (0, 0, 0), line_stroke + 2 * stroke, cv2.LINE_AA)
            cv2.line(frame, tuple(a), tuple(b), (36, 191, 251), line_stroke, cv2.LINE_AA)
            label = "FINISH" if len(lines) == 1 else f"L{index + 1}"
            (tw, th), baseline = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, stroke)
            tx = max(0, min(w - tw - 1, int((a[0] + b[0]) / 2 - tw / 2)))
            ty = max(th + baseline, min(h - baseline - 1, int((a[1] + b[1]) / 2 - 10 * scale)))
            cv2.rectangle(frame, (tx, ty - th - baseline), (tx + tw, ty + baseline), (0, 0, 0), -1)
            cv2.putText(frame, label, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX,
                        font_scale, (36, 191, 251), stroke, cv2.LINE_AA)
            for name, point in zip(("A", "B"), (a, b)):
                cv2.circle(frame, tuple(point), round(4 * scale), (36, 191, 251), -1)
                if len(lines) == 1:
                    cv2.putText(frame, name, tuple(point), cv2.FONT_HERSHEY_SIMPLEX, font_scale,
                                (36, 191, 251), stroke, cv2.LINE_AA)
    directions = calibration.get("directions") or ([calibration["direction"]] if calibration.get("direction") else [])
    palette = [(249, 232, 103), (255, 0, 255), (0, 255, 255), (255, 128, 0), (180, 105, 255)]
    font_scale = .6 * scale
    for index, direction in enumerate(directions):
        a, b = points(direction)
        color = palette[index % len(palette)] if len(directions) > 1 else (249, 232, 103)
        cv2.arrowedLine(frame, tuple(a), tuple(b), color, stroke, cv2.LINE_AA, tipLength=0.2)
        if len(directions) > 1:
            cv2.putText(frame, f"D{index + 1}", (int(a[0]) + 6, int(a[1]) - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, font_scale, color, stroke, cv2.LINE_AA)


def parse_crop(s):
    s = (s or "none").strip().lower()
    if s in ("none", "full"):
        return None
    if s in ("left", "l"):
        return (0.0, 0.0, 0.5, 1.0)
    if s in ("right", "r"):
        return (0.5, 0.0, 1.0, 1.0)
    parts = s.replace(",", " ").split()
    if len(parts) == 4:
        return tuple(float(x) for x in parts)
    raise SystemExit(f"无法解析 --crop: {s!r}（用 none/left/right 或 4 个归一化数字）")


def local_ip():
    try:
        ips = socket.gethostbyname_ex(socket.gethostname())[2]
        lan = [i for i in ips if i.startswith("192.168.")] or ips
        return lan[-1]
    except Exception:
        return "127.0.0.1"


class MJPEGHandler(TrafficHandlerMixin, CalibrationHandlerMixin, BaseHTTPRequestHandler):
    hubs = []
    names = []
    camera_keys = []
    # Browsers cap concurrent connections per origin; keep each stream group below it.
    stream_group_size = 6

    def log_message(self, *args):
        pass

    def _send_jpeg(self, data):
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _idx(self, path, prefix):
        rest = path[len(prefix):]
        if rest in ("", "/"):
            return 0
        if rest.startswith("/"):
            try:
                return int(rest[1:])
            except ValueError:
                return None
        return None

    def do_GET(self):
        if self.traffic_get():
            return
        path = self.path.split("?")[0]
        if self.calibration_get(path):
            return
        if path in ("/", "/index.html"):
            body = grid_page(len(self.hubs), self.headers.get("Host", "127.0.0.1:8000"),
                             self.names, self.stream_group_size).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif path == "/snapshot" or path.startswith("/snapshot/"):
            idx = self._idx(path, "/snapshot")
            if idx is None or not (0 <= idx < len(self.hubs)):
                self.send_error(404)
                return
            data = self.hubs[idx].get_raw()
            if data is None:
                self.send_error(503, "no frame yet")
            else:
                self._send_jpeg(data)
        elif path == "/stream" or path.startswith("/stream/"):
            idx = self._idx(path, "/stream")
            if idx is None or not (0 <= idx < len(self.hubs)):
                self.send_error(404)
                return
            hub = self.hubs[idx]
            self.send_response(200)
            self.send_header("Age", "0")
            self.send_header("Cache-Control", "no-cache, private")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            hub.viewer_enter()
            try:
                last_seq, last_sent = -1, 0.0
                while not STOP.is_set():
                    seq, data = hub.get_with_seq()
                    if data is None:
                        time.sleep(0.02)
                        continue
                    now = time.time()
                    # 只发新帧，并限制到 25fps，避免同一张 JPEG 被 3ms 循环刷爆带宽
                    if seq == last_seq or now - last_sent < 1 / 25:
                        time.sleep(0.005)
                        continue
                    last_seq, last_sent = seq, now
                    self.wfile.write(b"--frame\r\n")
                    self.wfile.write(b"Content-Type: image/jpeg\r\n")
                    self.wfile.write(b"Content-Length: %d\r\n\r\n" % len(data))
                    self.wfile.write(data)
                    self.wfile.write(b"\r\n")
                    time.sleep(0.003)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                hub.viewer_leave()
        else:
            self.send_error(404)


def serve(host, port):
    ThreadingHTTPServer.allow_reuse_address = False  # Windows 下 SO_REUSEADDR 会让两个实例静默抢占同一端口、互踢 RTSP
    httpd = ThreadingHTTPServer((host, port), MJPEGHandler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="best.pt 路径")
    ap.add_argument("--source", default=None, help="单路：RTSP URL / 视频文件 / 摄像头序号")
    ap.add_argument("--sources-file", default=None, help="多路：每行一个流地址的文本文件（# 为注释）")
    ap.add_argument("--imgsz", type=int, default=960)
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--iou", type=float, default=0.7)
    ap.add_argument("--device", default="0", help="0 / 0,1 / cpu")
    ap.add_argument("--half", action="store_true", help="FP16（需 CUDA）")
    ap.add_argument("--track", action="store_true", help="预览显示 ByteTrack ID（事件 API 始终启用逐路追踪）")
    ap.add_argument("--classes", type=int, nargs="*", default=None, help="只保留的类别 id")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--calibration-file", type=Path,
                    default=Path(__file__).with_name("camera_regions.json"))
    ap.add_argument("--events-db", type=Path,
                    default=Path(__file__).parent / "output" / "traffic_events.sqlite3")
    ap.add_argument("--counts-webhook-url", default=os.environ.get("COUNTS_WEBHOOK_URL", ""),
                    help="累计车辆数量的 HTTP POST 接收地址；也可设置 COUNTS_WEBHOOK_URL")
    ap.add_argument("--jpeg-quality", type=int, default=80)
    ap.add_argument("--backend", choices=["auto", "av", "cv2"], default="auto",
                    help="抓流后端：auto=有 av 就优先用 PyAV（RTSP 更稳），否则 cv2")
    ap.add_argument("--crop", default="none",
                    help='裁剪后推理：none | left | right | "x1 y1 x2 y2"(归一化比例，如 "0 0 0.5 1")')
    ap.add_argument("--sample-fps", type=float, default=10.0,
                    help="每路主动抽帧后的处理帧率；0 表示不限制")
    ap.add_argument("--batch-size", type=int, default=8,
                    help="每轮推理尽量凑齐的帧数")
    ap.add_argument("--batch-wait-ms", type=float, default=0,
                    help="队列为空时等待第一帧的时间；0 表示不等待")
    ap.add_argument("--queue-size", type=int, default=32,
                    help="异步抽帧队列最大帧数")
    ap.add_argument("--record-dir", default="", help="带预测框的抽帧 MP4 保存目录；空表示不录像")
    ap.add_argument("--record-fps", type=float, default=0, help="录像帧率；默认跟随 --sample-fps")
    ap.add_argument("--record-segment-minutes", type=float, default=10)
    ap.add_argument("--record-keep-segments", type=int, default=6)
    args = ap.parse_args()
    if args.sample_fps < 0:
        ap.error("--sample-fps 必须 >= 0")
    if args.batch_size < 1 or args.batch_wait_ms < 0 or args.queue_size < args.batch_size:
        ap.error("--batch-size 必须 >= 1，--batch-wait-ms 必须 >= 0，--queue-size 必须 >= --batch-size")
    if args.record_fps <= 0:
        args.record_fps = args.sample_fps or 10.0
    if args.record_segment_minutes <= 0 or args.record_keep_segments < 1:
        ap.error("录像分段和保留数量必须为正数")

    urls = load_sources(args)

    crop = parse_crop(args.crop)
    calibration_path = args.calibration_file
    try:
        calibration_store = CalibrationStore(calibration_path)
    except (OSError, ValueError) as error:
        raise SystemExit(f"无法读取标定文件 {calibration_path}: {error}") from error

    use_cuda = torch.cuda.is_available() and str(args.device) != "cpu"
    use_half = bool(args.half) and use_cuda
    if args.half and not use_half:
        print("[警告] 当前无可用 CUDA 或 device=cpu，已自动关闭 FP16。")

    print(f"加载模型: {args.model}")
    model = YOLO(args.model, task="detect")

    # 新版 ultralytics 用 quantize=16 表示 FP16，旧版用 half=True；预热顺便探测参数名
    prec = {"quantize": 16} if use_half else {}
    dummy = np.zeros((args.imgsz, args.imgsz, 3), dtype=np.uint8)
    try:
        model.predict(dummy, imgsz=args.imgsz, device=args.device, verbose=False, **prec)
    except TypeError:
        prec = {"half": True} if use_half else {}
        try:
            model.predict(dummy, imgsz=args.imgsz, device=args.device, verbose=False, **prec)
        except Exception as e:
            print(f"[警告] 预热失败（可忽略）: {e}")
    except Exception as e:
        print(f"[警告] 预热失败（可忽略）: {e}")

    is_rtsp = all(isinstance(u, str) and u.lower().startswith(("rtsp", "rtmp", "http")) for u in urls)
    backend = args.backend
    if backend == "auto":
        backend = "av" if (_HAS_AV and is_rtsp) else "cv2"
    if backend == "av" and not _HAS_AV:
        print("[提示] 未安装 av 模块，改用 cv2 后端。")
        backend = "cv2"
    print(f"[抓流后端] {backend}，共 {len(urls)} 路流")

    hwaccel = None
    if backend == "av" and use_cuda:
        hwaccel = av.codec.hwaccel.HWAccel("cuda", device=str(args.device).split(",")[0],
                                          allow_software_fallback=True)
        print("[视频解码] CUDA/NVDEC；不支持硬解的编码使用 CPU。")

    streams = []
    event_store = EventStore(args.events_db, model.names)
    pcu_calculator = PcuCalculator()
    missing_pcu = pcu_calculator.missing([cam_name(str(u)) for u in urls])
    if missing_pcu:
        print(f"[pcu] WARNING missing coefficient set for camera_name: {', '.join(missing_pcu)}", flush=True)
    missing_capacity = pcu_calculator.missing_capacity([cam_name(str(u)) for u in urls])
    if missing_capacity:
        print(f"[vc] WARNING missing capacity mapping for camera_name: {', '.join(missing_capacity)}", flush=True)
    publisher = (CountsPublisher(event_store, [(camera_key(u, crop), CAMERA_NAMES.get(str(u), cam_name(str(u)))) for u in urls],
                                 args.counts_webhook_url, STOP, os.environ.get("COUNTS_WEBHOOK_TOKEN", ""),
                                 pcu_calculator=pcu_calculator,
                                 dahua_folder=Path(os.environ.get("DAHUA_RADAR_DIR", "/dahua-radar")),
                                 classification_dir=Path(os.environ.get(
                                     "RADAR_CLASSIFICATION_DIR", "/data/radar_classification")))
                 if args.counts_webhook_url else None)
    for u in urls:
        reader = (AVStreamReader(u, hwaccel=hwaccel, sample_fps=args.sample_fps)
                  if backend == "av" else StreamReader(u, sample_fps=args.sample_fps))
        hub = FrameHub(quality=args.jpeg_quality)
        hub.set(placeholder("等待视频流..."))
        name = CAMERA_NAMES.get(str(u), cam_name(str(u)))
        st = {"url": u, "reader": reader, "hub": hub, "seen": -1,
              "camera_key": camera_key(u, crop), "calibration_store": calibration_store,
              "fps": 0.0, "t_prev": time.time(), "q": queue.Queue(maxsize=1),
              "record_fps": args.record_fps,
              "recorder": (VideoRecorder(args.record_dir, name, fps=args.record_fps,
                                         segment_seconds=args.record_segment_minutes * 60,
                                         keep_segments=args.record_keep_segments)
                           if args.record_dir else None)}
        st["traffic"] = TrafficCamera(st["camera_key"], name, calibration_store, event_store)
        st["worker"] = threading.Thread(target=_encode_worker, args=(st,), daemon=True)
        st["worker"].start()
        streams.append(st)
    MJPEGHandler.hubs = [s["hub"] for s in streams]
    MJPEGHandler.names = [cam_name(str(u)) for u in urls]
    MJPEGHandler.camera_keys = [s["camera_key"] for s in streams]
    MJPEGHandler.calibration_store = calibration_store
    MJPEGHandler.traffic_cameras = [s["traffic"] for s in streams]
    MJPEGHandler.event_store = event_store
    MJPEGHandler.pcu_calculator = pcu_calculator
    try:
        httpd = serve(args.host, args.port)
    except OSError as e:
        print(f"[错误] 无法监听 {args.host}:{args.port} —— {e}\n"
              f"        端口可能被占用，请换 --port（如 --port 8080）。")
        return
    extra = []
    # 视频长连接独立分流，主端口保留给页面和标定请求，避免浏览器连接池被占满。
    for off in range(1, (len(urls) + 5) // 6 + 1):
        try:
            extra.append(serve(args.host, args.port + off))
        except OSError:
            print(f"[提示] 端口 {args.port + off} 被占用，该分组画面可能加载失败。")
    print("=" * 60)
    print(f"  本机浏览器打开:  http://127.0.0.1:{args.port}")
    if args.host in ("0.0.0.0", "::"):
        print(f"  局域网其它设备:  http://{local_ip()}:{args.port}")
    print("=" * 60)
    for s in streams:
        print(f"连接视频流: {s['url']}")

    common = dict(conf=args.conf, iou=args.iou, imgsz=args.imgsz,
                  device=args.device, verbose=False, classes=args.classes, **prec)
    last_warn_t = 0.0
    last_timing_t = time.monotonic()
    frame_queue = queue.Queue(maxsize=args.queue_size)

    def collect_frames():
        while not STOP.is_set():
            added = False
            for st in streams:
                frame, sequence, received_at, generation = read_sample(st["reader"])
                if frame is None or st["seen"] == sequence:
                    continue
                st["seen"] = sequence
                if crop is not None:
                    h, w = frame.shape[:2]
                    x1f, y1f, x2f, y2f = crop
                    frame = frame[int(y1f * h):int(y2f * h), int(x1f * w):int(x2f * w)]
                item = (st, frame, received_at, generation)
                try:
                    frame_queue.put_nowait(item)
                except queue.Full:
                    try:
                        frame_queue.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        frame_queue.put_nowait(item)
                    except queue.Full:
                        pass
                added = True
            if not added:
                time.sleep(0.002)

    producer = threading.Thread(target=collect_frames, daemon=True)
    producer.start()
    if publisher:
        publisher.start()
    try:
        with torch.no_grad():
            while not STOP.is_set():
                # 异步队列让采集/抽帧和当前批次推理重叠；每批尽量取满。
                jobs = []
                try:
                    timeout = args.batch_wait_ms / 1000 if args.batch_wait_ms else 0.001
                    jobs.append(frame_queue.get(timeout=timeout))
                    while len(jobs) < args.batch_size:
                        try:
                            jobs.append(frame_queue.get_nowait())
                        except queue.Empty:
                            break
                except queue.Empty:
                    pass

                if jobs:
                    now = time.time()
                    started = time.perf_counter()
                    try:
                        # ByteTrack needs low-confidence detections to reconnect existing tracks.
                        results = model.predict([job[1] for job in jobs], **dict(common, conf=min(args.conf, .1)))
                    except Exception as e:
                        print(f"[推理异常] {e}")
                        results = None
                    if results is not None:
                        METRICS.add("infer", time.perf_counter() - started, len(jobs))
                        for (st, _, received_at, generation), res in zip(jobs, results):
                            started = time.perf_counter()
                            tracks = st["traffic"].process(res, received_at, generation)
                            METRICS.add("track", time.perf_counter() - started)
                            if args.track and len(tracks):
                                res = res[tracks[:, -1].astype(int)]
                                res.update(boxes=tracks[:, :-1])
                            res = res[res.boxes.conf >= args.conf]
                            dt = now - st["t_prev"]
                            st["t_prev"] = now
                            if dt > 0:
                                st["fps"] = 0.9 * st["fps"] + 0.1 * (1.0 / dt)
                            info = f"FPS {st['fps']:4.1f}  imgsz {args.imgsz}  conf {args.conf}"
                            # shortcut: fps 统计送检速率；显示速率需以实际收到的 JPEG 为准。
                            put_latest(st["q"], (None, res, info))
                    last_warn_t = time.time()
                else:
                    now = time.time()
                    if now - last_warn_t > 5:
                        last_warn_t = now
                        print("[等待中] 所有流都还没有新帧；浏览器显示占位图。")
                    time.sleep(0.01)
                for st in streams:
                    st["traffic"].flush(time.monotonic())
                if time.monotonic() - last_timing_t >= 10:
                    METRICS.report()
                    last_timing_t = time.monotonic()
    except KeyboardInterrupt:
        pass
    finally:
        STOP.set()
        producer.join(timeout=2)
        if publisher:
            publisher.join()
        for st in streams:
            st["reader"].stop()
            put_latest(st["q"], None)
        httpd.shutdown()
        for h in extra:
            h.shutdown()
        for st in streams:
            st["traffic"].flush(float("inf"))
        event_store.close()
        print("已退出。")


if __name__ == "__main__":
    main()
