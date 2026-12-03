"""Persist concurrent API snapshots and classified count deltas for a bounded window."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from urllib.request import urlopen


def get(url):
    with urlopen(url, timeout=10) as response:
        return json.load(response)


def deltas(before, after):
    initial = {c["camera_id"]: c for c in before["cameras"]}
    result = []
    for camera in after["cameras"]:
        old = initial.get(camera["camera_id"], {})
        baseline = {c["class_id"]: c["count"] for c in old.get("counts", [])}
        classes = [dict(c, count=c["count"] - baseline.get(c["class_id"], 0)) for c in camera["counts"]]
        if any(c["count"] < 0 for c in classes):
            raise ValueError("Counts decreased; database changed during comparison")
        result.append({"camera_id": camera["camera_id"], "camera_name": camera["camera_name"],
                       "total": sum(c["count"] for c in classes), "counts": classes})
    return {"cameras": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=86400)
    parser.add_argument("--interval", type=float, default=60)
    args = parser.parse_args()
    if args.seconds <= 0 or args.interval <= 0:
        parser.error("Window and interval must be positive")
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output / "state.json"
    bases = {"production": "http://127.0.0.1:18093", "shadow": "http://127.0.0.1:18096"}
    if path.exists():
        state = json.loads(path.read_text())
    else:
        initial = {name: get(base + "/api/traffic/counts") for name, base in bases.items()}
        started = time.time()
        state = {"started_at": datetime.fromtimestamp(started, timezone.utc).isoformat(),
                 "deadline": started + args.seconds, "baseline": initial,
                 "cursor": {name: data["revision"] for name, data in initial.items()},
                 "samples": 0, "errors": 0, "completed": False}
    def save():
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2))
        tmp.replace(path)
    save()
    while not state["completed"]:
        snapshot = {"sample_started_at": datetime.now(timezone.utc).isoformat(), "services": {}}
        for name, base in bases.items():
            try:
                counts = get(base + "/api/traffic/counts")
                cameras = get(base + "/api/traffic/cameras")
                item = {"counts": counts, "cameras": cameras,
                        "delta": deltas(state["baseline"][name], counts)}
                if name == "shadow":
                    item["health"] = get(base + "/health")
                snapshot["services"][name] = item
                while True:
                    events = get(base + f"/api/traffic/events?after={state['cursor'][name]}&limit=1000")
                    with (args.output / f"{name}_events.jsonl").open("a") as output:
                        for event in events["events"]:
                            output.write(json.dumps(event, ensure_ascii=False) + "\n")
                    state["cursor"][name] = events["next_after"]
                    if not events["has_more"]:
                        break
            except Exception as error:
                snapshot["services"][name] = {"error": f"{type(error).__name__}: {error}"}
                state["errors"] += 1
        snapshot["sample_finished_at"] = datetime.now(timezone.utc).isoformat()
        with (args.output / "samples.jsonl").open("a") as output:
            output.write(json.dumps(snapshot, ensure_ascii=False) + "\n")
        state["samples"] += 1
        state["completed"] = time.time() >= state["deadline"]
        state["latest"] = snapshot
        save()
        (args.output / "latest.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2))
        print(json.dumps({k: state[k] for k in ("started_at", "samples", "errors", "completed")}), flush=True)
        if not state["completed"]:
            time.sleep(min(args.interval, max(0, state["deadline"] - time.time())))


if __name__ == "__main__":
    main()
