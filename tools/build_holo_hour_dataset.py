#!/usr/bin/env python3
"""Build window.HOLO_DATA static JS from holo-events JSONL for a time window.

Example:
  python3 tools/build_holo_hour_dataset.py \
    --input dahua-radar/2026-12-18/holo-events-2026-12-18-14.jsonl \
    --classification docker/data/radar_classification/2026-12-18/holo-classification-2026-12-18-14.jsonl \
    --start '2026-12-18 14:00:00' --end '2026-12-18 15:00:00' \
    --out logs/2026-12-18/holo_api_web_20261218/data-1218-14.js
"""
import argparse
import json
import math
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ_HK = ZoneInfo("Asia/Hong_Kong")


def frame_key(payload):
    device = str(payload.get("deviceId", ""))
    try:
        channel = int(payload.get("channel", 0))
    except (TypeError, ValueError):
        channel = 0
    sequence = payload.get("frameSequence")
    if sequence is None:
        sequence = payload.get("sequence")
    if sequence is None:
        sequence = ""
    return (device, channel, str(sequence), str(payload.get("eventTime", "")))


def load_classifications(path):
    entries = {}
    if not path:
        return entries
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or not entry.get("carTypeReplaced"):
                continue
            index = entry.get("object_index")
            if not isinstance(index, int):
                continue
            entries.setdefault(frame_key(entry), {})[index] = entry
    return entries


def round_num(value, digits):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    if not math.isfinite(value):
        return 0
    result = round(float(value), digits)
    if digits == 0:
        return int(result)
    return result


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def clean_text(value):
    return str(value).replace("|", "/").replace("\n", " ").replace("\r", " ")


def pack_object(rec):
    bb = rec.get("bb")
    fields = [
        rec["oid"], rec["fid"], rec["rid"], rec["st"], clean_text(rec["ot"]), rec["sub"],
        clean_text(rec["ct"]), 1 if rec["replaced"] else 0, clean_text(rec.get("orig", "")),
        rec["x"], rec["y"], rec["sp"], rec["lane"], rec["rw"], rec["dir"],
        rec["sx"], rec["sy"], rec["h"], rec["vl"],
        clean_text(rec.get("plate", "")), clean_text(rec.get("pcolor", "")),
        clean_text(rec.get("ccolor", "")), ",".join(str(x) for x in bb) if bb else ""
    ]
    return "|".join(str(x) for x in fields)


def compact_object(item, classified):
    rec = {
        "oid": as_int(item.get("objectId")),
        "fid": as_int(item.get("fusionId")),
        "rid": as_int(item.get("radarId")),
        "st": as_int(item.get("sensorType")),
        "ot": item.get("objectType") or "",
        "sub": as_int(item.get("subObject")),
        "ct": item.get("carType", 0),
        "replaced": False,
        "x": round_num(item.get("carX", 0), 2),
        "y": round_num(item.get("carY", 0), 2),
        "sp": item.get("speed", 0),
        "lane": item.get("lane", 0),
        "rw": item.get("roadwayNumber", 0),
        "dir": item.get("direction", 0),
        "sx": round_num(item.get("speedX", 0), 2),
        "sy": round_num(item.get("speedY", 0), 2),
        "h": round_num(item.get("headingAngle", 0), 1),
        "vl": item.get("objectInVideoLane", 0),
    }
    if classified:
        rec["orig"] = classified.get("originalCarType", item.get("carType", 0))
        rec["ct"] = classified.get("carType")
        rec["replaced"] = True
    # longitude/latitude are not used by the static page (map derives them from carX/carY).
    if item.get("plateNumber"):
        rec["plate"] = item.get("plateNumber")
    if item.get("plateColor"):
        rec["pcolor"] = item.get("plateColor")
    if item.get("carColor"):
        rec["ccolor"] = item.get("carColor")
    bbox = item.get("bbox") if isinstance(item.get("bbox"), dict) else {}
    bb = [bbox.get("left", 0), bbox.get("top", 0), bbox.get("right", 0), bbox.get("bottom", 0)]
    if any(bb):
        rec["bb"] = bb
    return rec


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--classification")
    parser.add_argument("--start", required=True, help="HK time, inclusive, YYYY-MM-DD HH:MM:SS")
    parser.add_argument("--end", required=True, help="HK time, exclusive, YYYY-MM-DD HH:MM:SS")
    parser.add_argument("--out", required=True)
    parser.add_argument("--title", default="2653 雷视全息数据可视化")
    parser.add_argument("--source-file")
    args = parser.parse_args()

    start = datetime.strptime(args.start, "%Y-%m-%d %H:%M:%S")
    end = datetime.strptime(args.end, "%Y-%m-%d %H:%M:%S")
    window_seconds = int((end - start).total_seconds())
    trend_unit = "minute" if window_seconds > 300 else "second"
    if trend_unit == "minute":
        bucket_fmt = "%H:%M"
        bucket_start = start.replace(second=0, microsecond=0)
        bucket_step = timedelta(minutes=1)
    else:
        bucket_fmt = "%H:%M:%S"
        bucket_start = start
        bucket_step = timedelta(seconds=1)
    buckets = {}
    cursor = bucket_start
    while cursor < end:
        buckets[cursor.strftime(bucket_fmt)] = {"sec": cursor.strftime(bucket_fmt), "frames": 0, "objects": 0, "replaced": 0}
        cursor += bucket_step

    classifications = load_classifications(args.classification)
    frame_times = []
    frame_packeds = []
    cat_counts = Counter()
    unreplaced_counts = Counter()
    sensor_counts = Counter()
    type_counts = Counter()
    total_objects = 0
    total_replaced = 0
    replaced_frames = 0
    first_replaced = None
    last_replaced = None
    xmin = ymin = math.inf
    xmax = ymax = -math.inf
    first_time = None
    last_time = None

    with open(args.input, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if payload.get("type") != "holo" or payload.get("name") != "VehicleInOut":
                continue
            time_text = str(payload.get("eventTime", ""))
            try:
                event_dt = datetime.strptime(time_text[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                time_text = str(payload.get("receivedAt", ""))
                try:
                    event_dt = datetime.strptime(time_text[:19], "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    continue
            if event_dt < start or event_dt >= end:
                continue
            if first_time is None:
                first_time = time_text
            last_time = time_text
            key = frame_key(payload)
            entries = classifications.pop(key, {})
            packed_lines = []
            frame_replaced = 0
            for index, item in enumerate(payload.get("objects") or []):
                if not isinstance(item, dict):
                    continue
                rec = compact_object(item, entries.get(index))
                packed_lines.append(pack_object(rec))
                total_objects += 1
                sensor_counts[str(rec["st"])] += 1
                type_counts[str(rec["ot"])] += 1
                x = rec["x"]
                y = rec["y"]
                if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                    xmin = min(xmin, x)
                    xmax = max(xmax, x)
                    ymin = min(ymin, y)
                    ymax = max(ymax, y)
                if rec["replaced"]:
                    total_replaced += 1
                    frame_replaced += 1
                    cat_counts[str(rec["ct"])] += 1
                    if first_replaced is None:
                        first_replaced = time_text
                    last_replaced = time_text
                else:
                    unreplaced_counts[str(rec["ct"])] += 1
            if frame_replaced:
                replaced_frames += 1
            frame_times.append(time_text)
            frame_packeds.append("\n".join(packed_lines))
            bucket = buckets.get(event_dt.strftime(bucket_fmt))
            if bucket is not None:
                bucket["frames"] += 1
                bucket["objects"] += len(packed_lines)
                bucket["replaced"] += frame_replaced

    seconds = list(buckets.values())
    active_buckets = sum(1 for b in seconds if b["replaced"] > 0)
    max_per_bucket = max((b["replaced"] for b in seconds), default=0)
    date_text = start.strftime("%Y-%m-%d")
    end_display = end - timedelta(microseconds=1)
    meta = {
        "title": args.title,
        "sourceFile": args.source_file or args.input,
        "classificationFile": args.classification or "",
        "generatedAt": datetime.now(TZ_HK).isoformat(timespec="seconds"),
        "startIso": start.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "endIso": end.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "windowText": date_text + " " + start.strftime("%H:%M:%S") + " – " + end_display.strftime("%H:%M:%S") + "（香港时间）",
        "deviceId": "2653",
        "channel": 0,
        "windowSeconds": window_seconds,
        "frameCount": len(frame_times),
        "objectCount": total_objects,
        "replacedCount": total_replaced,
        "replacedPct": round(total_replaced * 100.0 / total_objects, 2) if total_objects else 0,
        "replacedFrames": replaced_frames,
        "firstReplaced": first_replaced,
        "lastReplaced": last_replaced,
        "categories": [{"name": name, "count": count} for name, count in cat_counts.most_common()],
        "unreplacedCounts": [[code, count] for code, count in unreplaced_counts.most_common()],
        "sensorCounts": dict(sensor_counts),
        "objectTypeCounts": dict(type_counts),
        "trendUnit": trend_unit,
        "seconds": seconds,
        "secondsWithReplacement": str(active_buckets) + "/" + str(len(seconds)),
        "maxReplacedPerSec": max_per_bucket,
        "xMin": -12,
        "xMax": 14,
        "yMin": 0,
        "yMax": 400,
    }
    if xmin is not math.inf:
        meta["xMin"] = min(meta["xMin"], math.floor(xmin))
        meta["xMax"] = max(meta["xMax"], math.ceil(xmax))
        meta["yMin"] = min(meta["yMin"], math.floor(ymin))
        meta["yMax"] = max(meta["yMax"], math.ceil(ymax))

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    data = {"meta": meta, "encoding": "packed-v1", "times": frame_times, "frames": frame_packeds}
    with open(out_path, "w", encoding="utf-8") as out:
        out.write("window.HOLO_DATA = ")
        json.dump(data, out, ensure_ascii=False, separators=(",", ":"))
        out.write(";\n")

    print(json.dumps({
        "out": str(out_path),
        "bytes": out_path.stat().st_size,
        "frames": len(frame_times),
        "objects": total_objects,
        "replaced": total_replaced,
        "replacedPct": meta["replacedPct"],
        "firstTime": first_time,
        "lastTime": last_time,
        "unmatchedClassificationFrames": len(classifications),
        "xMin": meta["xMin"], "xMax": meta["xMax"], "yMin": meta["yMin"], "yMax": meta["yMax"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
