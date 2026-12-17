#!/usr/bin/env python3
"""Sequential 30s RTSP frame-delivery stability test for all configured cameras."""
import json
import threading
import time
from datetime import datetime
from pathlib import Path

import av
import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
SNAP = OUT / "snapshots"
DURATION = 30.0
RETRY_S = 5.0
NAMES = {}

# Map direct source URLs to the production camera names used in pcu.py.
import sys
sys.path.insert(0, str(ROOT))
from pcu import CAMERA_NAMES  # noqa: E402

SOURCES = [line.strip() for line in (ROOT / "docker/config/sources.txt").read_text(
    encoding="utf-8-sig").splitlines() if line.strip() and not line.startswith("#")]


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def run(name, url):
    start = time.monotonic()
    deadline = start + DURATION
    attempts = 0
    connected = 0
    reconnects = 0
    frames = 0
    first_frame_s = None
    resolution = None
    codec = None
    errors = []
    samples = []  # (session, wall_time, pts)
    sessions = 0
    saved = False

    while time.monotonic() < deadline:
        attempts += 1
        attempt_start = time.monotonic()
        holder = {}
        kill = threading.Event()

        def watchdog():
            if not kill.wait(max(0.0, deadline - time.monotonic())):
                container = holder.get("c")
                if container is not None:
                    try:
                        container.close()
                    except Exception:
                        pass

        watcher = threading.Thread(target=watchdog, daemon=True)
        watcher.start()
        container = None
        session_ok = False
        try:
            container = av.open(url, options={"rtsp_transport": "tcp"}, timeout=(8.0, 8.0))
            holder["c"] = container
            stream = container.streams.video[0]
            connected += 1
            sessions += 1
            resolution = [stream.codec_context.width, stream.codec_context.height]
            codec = stream.codec_context.name
            tb = float(stream.time_base)
            for frame in container.decode(video=0):
                wall = time.monotonic()
                if wall >= deadline:
                    break
                if first_frame_s is None:
                    first_frame_s = wall - attempt_start
                frames += 1
                samples.append((sessions, wall,
                                float(frame.pts * tb) if frame.pts is not None else None))
                if not saved and frames == 1:
                    img = frame.to_ndarray(format="bgr24")
                    img = cv2.resize(img, (640, 360), interpolation=cv2.INTER_AREA)
                    cv2.imwrite(str(SNAP / f"{name}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    saved = True
            if time.monotonic() < deadline:
                raise EOFError("stream ended before test deadline")
        except Exception as error:
            if time.monotonic() < deadline:
                errors.append(f"{type(error).__name__}: {str(error)[:200]}")
        finally:
            kill.set()
            if container is not None:
                try:
                    container.close()
                except Exception:
                    pass
        if time.monotonic() < deadline:
            if connected:
                reconnects += 1
            time.sleep(min(RETRY_S, max(0.0, deadline - time.monotonic())))

    wall_span = samples[-1][1] - samples[0][1] if len(samples) > 1 else 0.0
    wall_gaps = [b[1] - a[1] for a, b in zip(samples, samples[1:])
                 if a[0] == b[0]]
    pts_gaps = [b[2] - a[2] for a, b in zip(samples, samples[1:])
                if a[0] == b[0] and a[2] is not None and b[2] is not None and b[2] > a[2]]
    max_wall = max(wall_gaps) if wall_gaps else None
    max_pts = max(pts_gaps) if pts_gaps else None
    if frames == 0:
        verdict = "不可用"
    elif reconnects or errors or (max_wall is not None and max_wall > 0.5) or (
            frames / wall_span if wall_span else 0) < 20:
        verdict = "不稳定"
    else:
        verdict = "稳定"
    return {
        "camera": name,
        "url": url,
        "test_duration_s": DURATION,
        "attempts": attempts,
        "connected_sessions": connected,
        "reconnects": reconnects,
        "frames": frames,
        "decode_fps": round(frames / wall_span, 2) if wall_span else 0.0,
        "first_frame_s": round(first_frame_s, 2) if first_frame_s is not None else None,
        "resolution": resolution,
        "codec": codec,
        "max_wall_gap_s": round(max_wall, 3) if max_wall is not None else None,
        "max_pts_gap_s": round(max_pts, 3) if max_pts is not None else None,
        "wall_gaps_gt_0.5s": sum(1 for gap in wall_gaps if gap > 0.5),
        "errors": errors,
        "verdict": verdict,
    }


def contact_sheet(results):
    tiles = []
    for result in results:
        path = SNAP / f"{result['camera']}.jpg"
        if not path.exists():
            continue
        img = cv2.imread(str(path))
        cv2.rectangle(img, (0, 0), (640, 26), (0, 0, 0), -1)
        cv2.putText(img, f"{result['camera']}  {result['decode_fps']}fps", (6, 19),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        tiles.append(img)
    if not tiles:
        return
    while len(tiles) % 4:
        tiles.append(np.zeros_like(tiles[0]))
    rows = [np.hstack(tiles[i:i + 4]) for i in range(0, len(tiles), 4)]
    cv2.imwrite(str(OUT / "contact_sheet.jpg"), np.vstack(rows),
                [cv2.IMWRITE_JPEG_QUALITY, 85])


def write_results(results):
    (OUT / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    contact_sheet(results)

    lines = ["# 全部 RTSP 出帧稳定性测试", "",
             f"- 时间：{now()}",
             f"- 范围：`docker/config/sources.txt` 全部 {len(SOURCES)} 路",
             f"- 方法：PyAV / RTSP over TCP 直连，每路连续测试 {DURATION:g}s；失败每 {RETRY_S:g}s 重连。",
             "- 判据：帧数、解码 fps、最大帧间隔（wall/PTS）、首次出帧耗时、重连/错误。",
             "- 稳定：有帧、无重连/错误、无 >0.5s wall 间隔、fps≥20。", "",
             "| 相机 | 时长 | 帧数 | fps | 首帧 | 最大wall间隔 | >0.5s | 重连 | 结果 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for r in results:
        first = f"{r['first_frame_s']}s" if r["first_frame_s"] is not None else "-"
        gap = f"{r['max_wall_gap_s']}s" if r["max_wall_gap_s"] is not None else "-"
        lines.append(
            f"| {r['camera']} | {r['test_duration_s']:g}s | {r['frames']} | "
            f"{r['decode_fps']} | {first} | {gap} | {r['wall_gaps_gt_0.5s']} | "
            f"{r['reconnects']} | {r['verdict']} |")
    lines += ["", "## 明细", "",
              "完整每路错误、分辨率、编码、PTS 间隔见 `results.json`；有帧相机的截图见 `snapshots/`，拼接图见 `contact_sheet.jpg`。"]
    (OUT / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {OUT / 'summary.md'}", flush=True)


def main():
    SNAP.mkdir(exist_ok=True)
    results = []
    for index, url in enumerate(SOURCES):
        name = CAMERA_NAMES.get(url, f"cam{index}")
        print(f"[{now()}] ({index + 1}/{len(SOURCES)}) {name} {url}", flush=True)
        result = run(name, url)
        results.append(result)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    write_results(results)


if __name__ == "__main__":
    main()
