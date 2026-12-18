#!/usr/bin/env python3
"""Import classified.jsonl records into the compact production carType index."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

TZ_HK = timezone(timedelta(hours=8))


def event_hour(event_time):
    text = str(event_time).replace("/", "-")
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ_HK)
    return dt.astimezone(TZ_HK).strftime("%Y-%m-%d-%H")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("classified", nargs="+", type=Path)
    ap.add_argument("--output-dir", type=Path, required=True)
    ap.add_argument("--model-sha256", default="")
    ap.add_argument("--rule-version", default="2653-live-bypass-20261217")
    args = ap.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    existing = {}
    written = 0
    frames = 0
    for source in args.classified:
        for line in source.open(encoding="utf-8"):
            if not line.strip():
                continue
            record = json.loads(line)
            objects = record.get("objects") or []
            hour = event_hour(record.get("eventTime"))
            path = args.output_dir / hour[:10] / f"holo-classification-{hour}.jsonl"
            key_base = (str(record.get("deviceId", "")), int(record.get("channel", 0) or 0),
                        str(record.get("frameSequence") if record.get("frameSequence") is not None
                            else record.get("sequence", "")), str(record.get("eventTime", "")))
            if hour not in existing:
                keys = set()
                if path.is_file():
                    for raw in path.open(encoding="utf-8"):
                        try:
                            entry = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(entry, dict):
                            keys.add((str(entry.get("deviceId", "")), int(entry.get("channel", 0) or 0),
                                      str(entry.get("frameSequence") if entry.get("frameSequence") is not None
                                          else entry.get("sequence", "")),
                                      str(entry.get("eventTime", "")), entry.get("object_index")))
                existing[hour] = keys
            lines = []
            for index, obj in enumerate(objects):
                if not isinstance(obj, dict) or not obj.get("carTypeReplaced"):
                    continue
                class_name = obj.get("aiClass")
                if not isinstance(class_name, str) or not class_name:
                    continue
                dedupe_key = (*key_base, index)
                if dedupe_key in existing[hour]:
                    continue
                existing[hour].add(dedupe_key)
                lines.append(json.dumps({
                    "deviceId": record.get("deviceId"),
                    "channel": record.get("channel", 0),
                    "eventTime": record.get("eventTime"),
                    "sequence": record.get("sequence"),
                    "frameSequence": record.get("frameSequence"),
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
                    "ruleVersion": args.rule_version,
                    "modelSha256": args.model_sha256,
                    "classifiedAt": record.get("bypass", {}).get("processedEpoch"),
                }, ensure_ascii=False, separators=(",", ":")) + "\n")
            if lines:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as f:
                    f.writelines(lines)
                written += len(lines)
                frames += 1
    print(json.dumps({"frames_with_replacements": frames, "entries_written": written},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
