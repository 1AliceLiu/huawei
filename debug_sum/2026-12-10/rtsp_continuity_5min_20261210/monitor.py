#!/usr/bin/env python3
"""Measure 5-minute frame continuity for every RTSP source (concurrent pulls)."""
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

import av

ROOT = Path("/home/pzq/projects/huawei")
OUT_DIR = ROOT / "debug_sum/2026-12-10/rtsp_continuity_5min_20261210"
OUT_DIR.mkdir(parents=True, exist_ok=True)
DURATION = 300.0
URLS = [line.strip() for line in (ROOT / "docker/config/sources.txt").read_text().splitlines() if line.strip()]

sys.path.insert(0, str(ROOT))
from pcu import CAMERA_NAMES

results = {}


def gap_bucket(gap):
    if gap > 5:
        return "gt5"
    if gap > 2:
        return "gt2"
    if gap > 1:
        return "gt1"
    if gap > 0.5:
        return "gt0_5"
    return None


def monitor(url):
    name = CAMERA_NAMES.get(url, url.rsplit("/", 1)[-1])
    out = {
        "camera": name, "url": url, "ok": False, "frames": 0,
        "first_frame_latency_s": None, "window_s": 0.0, "avg_fps": 0.0,
        "max_arrival_gap_s": 0.0, "gap_counts": {"gt0_5": 0, "gt1": 0, "gt2": 0, "gt5": 0},
        "max_pts_gap_s": 0.0, "pts_resets": 0, "reconnects": 0, "errors": [],
        "gap_events": [],
    }
    first_at = None
    deadline = None
    last_arrival = None
    prev_pts = None
    end_at = None
    attempt = 0
    while attempt < 5:
        attempt += 1
        container = None
        stream = None
        try:
            container = av.open(
                url,
                options={"rtsp_transport": "tcp", "stimeout": "10000000"},
                timeout=15,
            )
            stream = container.streams.video[0]
            for frame in container.decode(stream):
                now = time.monotonic()
                if first_at is None:
                    first_at = now
                    out["first_frame_latency_s"] = round(now - t0, 2)
                    deadline = now + DURATION
                if last_arrival is not None:
                    gap = now - last_arrival
                    if gap > out["max_arrival_gap_s"]:
                        out["max_arrival_gap_s"] = gap
                    bucket = gap_bucket(gap)
                    if bucket:
                        out["gap_counts"][bucket] += 1
                        if len(out["gap_events"]) < 100:
                            out["gap_events"].append(
                                {"at_s": round(now - first_at, 2), "gap_s": round(gap, 2), "kind": "arrival"}
                            )
                last_arrival = now
                out["frames"] += 1
                pts = float(frame.time) if frame.time is not None else None
                if pts is not None and prev_pts is not None:
                    delta = pts - prev_pts
                    if delta < -0.1:
                        out["pts_resets"] += 1
                    elif delta > out["max_pts_gap_s"]:
                        out["max_pts_gap_s"] = delta
                        if delta > 0.5 and len(out["gap_events"]) < 100:
                            out["gap_events"].append(
                                {"at_s": round(now - first_at, 2), "gap_s": round(delta, 2), "kind": "pts"}
                            )
                if pts is not None:
                    prev_pts = pts
                if now >= deadline:
                    break
        except Exception as error:
            out["errors"].append(f"{type(error).__name__}: {error}")
        finally:
            if container is not None:
                try:
                    container.close()
                except Exception:
                    pass
        end_at = time.monotonic()
        if deadline is not None and end_at >= deadline:
            break
        out["reconnects"] += 1
        time.sleep(0.5)

    out["ok"] = out["frames"] > 0
    if first_at is not None:
        end_at = end_at or time.monotonic()
        out["window_s"] = round(max(end_at - first_at, 1e-9), 1)
        out["avg_fps"] = round(out["frames"] / max(out["window_s"], 1e-9), 2)
        out["max_arrival_gap_s"] = round(out["max_arrival_gap_s"], 2)
        out["max_pts_gap_s"] = round(out["max_pts_gap_s"], 2)
    results[name] = out
    print(json.dumps(out, ensure_ascii=False), flush=True)


def sample_health():
    path = OUT_DIR / "worker_health.jsonl"
    end = time.monotonic() + DURATION + 30
    with path.open("w", encoding="utf-8") as fh:
        while time.monotonic() < end:
            try:
                with urllib.request.urlopen("http://127.0.0.1:18096/health", timeout=3) as response:
                    body = response.read().decode("utf-8")
                fh.write(json.dumps({"at": time.time(), "body": json.loads(body)}, ensure_ascii=False) + "\n")
                fh.flush()
            except Exception as error:
                fh.write(json.dumps({"at": time.time(), "error": f"{type(error).__name__}: {error}"}) + "\n")
                fh.flush()
            time.sleep(1.0)


if __name__ == "__main__":
    t0 = time.monotonic()
    health = threading.Thread(target=sample_health, daemon=True)
    health.start()
    threads = [threading.Thread(target=monitor, args=(url,), daemon=True) for url in URLS]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(DURATION + 40)
    (OUT_DIR / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("DONE", flush=True)
