#!/usr/bin/env python3
"""RTSP frame-delivery stability probe for selected cameras."""
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import av

OUT = Path(__file__).resolve().parent
TESTS = [
    ("T2761", "rtsp://118.140.234.166:8554/dahua1003293", 60.0, 5.0),
    ("T2756", "rtsp://123.136.1.10:8554/dahua/13292", 30.0, 3.0),
    ("ctrl-gateway-1001305", "rtsp://118.140.234.166:8554/dahua1001305", 30.0, 3.0),
]


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run(name, url, duration, retry):
    start = time.monotonic()
    attempts = 0
    connected = 0
    frames = 0
    first_frame_s = None
    resolution = None
    codec = None
    pts = []
    walls = []
    errors = []
    events = []

    while time.monotonic() - start < duration:
        attempts += 1
        attempt_start = time.monotonic()
        container = None
        try:
            container = av.open(url, options={"rtsp_transport": "tcp"}, timeout=(8.0, 8.0))
            stream = container.streams.video[0]
            connected += 1
            resolution = [stream.codec_context.width, stream.codec_context.height]
            codec = stream.codec_context.name
            tb = float(stream.time_base)
            events.append({"event": "connected", "attempt": attempts, "at": stamp(),
                           "latency_s": round(time.monotonic() - attempt_start, 2)})
            for frame in container.decode(video=0):
                now = time.monotonic()
                if first_frame_s is None:
                    first_frame_s = now - attempt_start
                frames += 1
                pts.append(float(frame.pts * tb) if frame.pts is not None else None)
                walls.append(now)
                if now - start >= duration:
                    break
            if time.monotonic() - start < duration:
                raise EOFError("stream ended before test duration")
        except Exception as error:
            message = f"{type(error).__name__}: {error}"
            errors.append({"attempt": attempts, "at": stamp(), "error": message[:300]})
            events.append({"event": "error", "attempt": attempts, "at": stamp(),
                           "error": message[:300]})
        finally:
            if container is not None:
                try:
                    container.close()
                except Exception:
                    pass
        elapsed = time.monotonic() - start
        if elapsed < duration:
            time.sleep(min(retry, duration - elapsed))

    wall_span = walls[-1] - walls[0] if len(walls) > 1 else 0.0
    positive_pts = [b - a for a, b in zip(pts, pts[1:])
                    if a is not None and b is not None and b > a]
    wall_gaps = [b - a for a, b in zip(walls, walls[1:])]
    return {
        "camera": name,
        "url": url,
        "test_duration_s": duration,
        "started_at": stamp(),
        "attempts": attempts,
        "connected_sessions": connected,
        "frames": frames,
        "decode_fps": round(frames / wall_span, 2) if wall_span else 0.0,
        "first_frame_s": round(first_frame_s, 2) if first_frame_s is not None else None,
        "resolution": resolution,
        "codec": codec,
        "stream_span_s": round(wall_span, 2),
        "max_wall_gap_s": round(max(wall_gaps), 3) if wall_gaps else None,
        "wall_gaps_gt_0.5s": sum(1 for gap in wall_gaps if gap > 0.5),
        "max_pts_gap_s": round(max(positive_pts), 3) if positive_pts else None,
        "pts_gaps_gt_0.5s": sum(1 for gap in positive_pts if gap > 0.5),
        "errors": errors,
    }


def main():
    results = []
    for name, url, duration, retry in TESTS:
        print(f"[{stamp()}] testing {name} for {duration:g}s ...", flush=True)
        result = run(name, url, duration, retry)
        results.append(result)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    (OUT / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["# RTSP 出帧稳定性测试", "",
             f"- 时间：{stamp()}",
             "- 方法：PyAV / RTSP over TCP 直连，连续解码；失败后按间隔重连。",
             "- 判据：帧数、解码 fps、最大帧间隔（wall/PTS）、首次出帧耗时、错误。", "",
             "| 相机 | 测试时长 | 尝试 | 成功连接 | 帧数 | fps | 首帧 | 最大wall间隔 | >0.5s间隔 | 结果 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for r in results:
        ok = r["frames"] > 0 and not r["errors"]
        lines.append(
            f"| {r['camera']} | {r['test_duration_s']:g}s | {r['attempts']} | "
            f"{r['connected_sessions']} | {r['frames']} | {r['decode_fps']} | "
            f"{r['first_frame_s']}s | {r['max_wall_gap_s']}s | {r['wall_gaps_gt_0.5s']} | "
            f"{'稳定出帧' if ok else '未稳定出帧'} |")
    lines.append("")
    (OUT / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {OUT/'results.json'} and {OUT/'summary.md'}", flush=True)


if __name__ == "__main__":
    main()
