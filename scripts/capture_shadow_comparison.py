"""Capture all annotated previews and classified count/event changes in one window."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import time

from record_traffic import ReceiveTimeline, inspect_video_timing
from scripts.compare_deepstream import deltas, get


def record_preview(url, path, deadline_ns, start_ns):
    import av
    path.parent.mkdir(exist_ok=True)
    partial = path.with_suffix(".partial.mp4")
    clock = ReceiveTimeline()
    clock.first_ns = start_ns
    received = []
    errors = []
    target = None
    with av.open(str(partial), "w", options={"movflags": "+faststart"}) as output:
        with path.with_suffix(".frames.csv").open("w", newline="") as frame_log:
            writer = csv.writer(frame_log)
            writer.writerow(["frame", "window_receive_s", "output_pts"])
            while time.perf_counter_ns() < deadline_ns:
                try:
                    with av.open(url, format="mpjpeg", timeout=(5, 5),
                                 options={"analyzeduration": "0", "probesize": "32768"}) as source:
                        for decoded in source.decode(video=0):
                            now = time.perf_counter_ns()
                            if now >= deadline_ns:
                                break
                            if target is None:
                                target = output.add_stream("libx264", rate=25)
                                target.width, target.height = decoded.width, decoded.height
                                target.pix_fmt = "yuv420p"
                                target.options = {"preset": "ultrafast", "crf": "23", "tune": "zerolatency"}
                                target.codec_context.max_b_frames = 0
                                target.codec_context.thread_count = 2
                                target.codec_context.time_base = target.time_base = clock.time_base
                            if (decoded.width, decoded.height) != (target.width, target.height):
                                decoded = decoded.reformat(width=target.width, height=target.height)
                            frame = av.VideoFrame.from_ndarray(decoded.to_ndarray(format="bgr24"), format="bgr24")
                            frame.pts, frame.time_base = clock.timestamp(now), clock.time_base
                            elapsed = (now - start_ns) / 1e9
                            writer.writerow([len(received), elapsed, frame.pts])
                            received.append(elapsed)
                            for packet in target.encode(frame):
                                output.mux(packet)
                except (OSError, av.error.FFmpegError) as error:
                    errors.append(f"{type(error).__name__}: {error}")
                    time.sleep(.25)
            if target is not None:
                for packet in target.encode():
                    output.mux(packet)
    if len(received) < 2:
        raise ValueError("No usable preview frames received during the window")
    partial.rename(path)
    timing = inspect_video_timing(path)
    assert timing["frames"] == len(received)
    assert all(a < b for a, b in zip(received, received[1:])), "Non-monotonic capture clock"
    timing.update(first_frame_window_s=round(received[0], 3), last_frame_window_s=round(received[-1], 3),
                  read_reconnects=len(errors), read_errors=errors, requested_seconds=(deadline_ns - start_ns) / 1e9,
                  clock="shared capture-window monotonic clock")
    path.with_suffix(".timing.json").write_text(json.dumps(timing, indent=2))
    return timing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=180)
    args = parser.parse_args()
    if args.seconds <= 0 or args.output.exists():
        parser.error("Use a positive duration and a new output directory")
    args.output.mkdir(parents=True)
    bases = {"production": "http://127.0.0.1:18093", "shadow": "http://127.0.0.1:18096"}
    snapshots = {name: {"counts": get(base + "/api/traffic/counts"),
                        "cameras": get(base + "/api/traffic/cameras")}
                 for name, base in bases.items()}
    start = time.time()
    start_ns = time.perf_counter_ns()
    deadline_ns = start_ns + args.seconds * 1000000000
    summary = {"started_at": datetime.fromtimestamp(start, timezone.utc).isoformat(),
               "requested_seconds": args.seconds, "before": snapshots, "videos": {}}
    (args.output / "before.json").write_text(json.dumps(summary, indent=2))

    def record(service, index, camera):
        name = camera["camera_name"]
        path = args.output / service / f"{name}.mp4"
        path.parent.mkdir(exist_ok=True)
        if camera["last_frame_age_s"] is None or camera["last_frame_age_s"] > 10:
            return service, name, {"status": "no_live_frames", "camera_status": camera}
        launched = datetime.now(timezone.utc).isoformat()
        try:
            report = record_preview(bases[service] + f"/stream/{index}", path, deadline_ns, start_ns)
            return service, name, {"status": "recorded", "path": str(path.relative_to(args.output)),
                                   "launched_at": launched, "timing": report}
        except Exception as error:
            return service, name, {"status": "recording_error", "launched_at": launched,
                                   "error": f"{type(error).__name__}: {error}"}

    with ThreadPoolExecutor(max_workers=24) as pool:
        videos = [pool.submit(record, name, i, camera)
                  for name, data in snapshots.items() for i, camera in enumerate(data["cameras"]["cameras"])]
        samples = []
        while time.time() - start < args.seconds:
            sample = {"captured_at": datetime.now(timezone.utc).isoformat()}
            for name, base in bases.items():
                try:
                    sample[name] = get(base + "/api/traffic/cameras")
                    if name == "shadow":
                        sample["shadow_health"] = get(base + "/health")
                except Exception as error:
                    sample[name] = {"error": str(error)}
            samples.append(sample)
            time.sleep(min(5, max(0, args.seconds - (time.time() - start))))
        summary["finished_at"] = datetime.now(timezone.utc).isoformat()
        summary["elapsed_s"] = round(time.time() - start, 3)
        summary["after"] = {}
        for name, base in bases.items():
            counts = get(base + "/api/traffic/counts")
            summary["after"][name] = {"counts": counts, "cameras": get(base + "/api/traffic/cameras"),
                                      "delta": deltas(snapshots[name]["counts"], counts)}
            cursor = snapshots[name]["counts"]["revision"]
            final = counts["revision"]
            with (args.output / f"{name}_events.jsonl").open("w") as output:
                while cursor < final:
                    result = get(base + f"/api/traffic/events?after={cursor}&limit=1000")
                    for event in result["events"]:
                        if event["event_id"] <= final:
                            output.write(json.dumps(event, ensure_ascii=False) + "\n")
                    if result["next_after"] <= cursor:
                        break
                    cursor = result["next_after"]
        (args.output / "camera_health_samples.json").write_text(json.dumps(samples, indent=2))
        for future in videos:
            service, camera, result = future.result()
            summary["videos"].setdefault(camera, {})[service] = result

    counts = {name: {c["camera_id"]: c for c in data["delta"]["cameras"]}
              for name, data in summary["after"].items()}
    rows = []
    for key, camera in counts["production"].items():
        shadow = counts["shadow"].get(key)
        if shadow is None:
            raise ValueError(f"Missing shadow camera: {camera['camera_name']}")
        shadow_classes = {c["class_id"]: c["count"] for c in shadow["counts"]}
        for category in camera["counts"]:
            value = shadow_classes.get(category["class_id"], 0)
            rows.append({"camera_name": camera["camera_name"], "class_id": category["class_id"],
                         "class_name": category["class_name"], "production": category["count"],
                         "shadow": value, "shadow_minus_production": value - category["count"]})
    with (args.output / "classification_comparison.csv").open("w", newline="", encoding="utf-8-sig") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (args.output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))

    body = ["<!doctype html><meta charset='utf-8'><title>Three-minute classification comparison</title>",
            "<style>body{font:16px sans-serif;margin:24px}video{width:46%;max-width:720px}table{border-collapse:collapse}td,th{padding:6px;border:1px solid #ccc}</style>",
            "<h1>Three-minute classification comparison</h1>",
            f"<p>{html.escape(summary['started_at'])} — {html.escape(summary['finished_at'])} (UTC)</p>",
            "<p>Production on the left, DeepStream shadow on the right. Counts are crossing events, not detections summed over frames. Preview videos use receive-clock timing; per-video startup offsets are recorded in summary.json.</p>"]
    for camera, results in summary["videos"].items():
        body.append(f"<h2>{html.escape(camera)}</h2>")
        for service in bases:
            result = results.get(service, {})
            if result.get("status") == "recorded":
                body.append(f"<video controls preload='none' src='{html.escape(result['path'])}'></video>")
            else:
                body.append(f"<p>{service}: {html.escape(result.get('status', 'missing'))}</p>")
    body.append("<h2>Classified crossing counts</h2><table><tr><th>Camera</th><th>Class</th><th>Production</th><th>Shadow</th><th>Difference</th></tr>")
    for row in rows:
        body.append("<tr>" + "".join(f"<td>{html.escape(str(row[key]))}</td>" for key in
                                   ("camera_name", "class_name", "production", "shadow", "shadow_minus_production")) + "</tr>")
    body.append("</table>")
    (args.output / "index.html").write_text("\n".join(body), encoding="utf-8")
    print(json.dumps({"output": str(args.output), "videos": summary["videos"]}), flush=True)


if __name__ == "__main__":
    main()
