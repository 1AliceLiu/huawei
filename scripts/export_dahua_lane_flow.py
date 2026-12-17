#!/usr/bin/env python3
"""Export 交通流量统计 events from raw-events JSONL as lane-grouped trafficFlow JSON."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from dahua_radar import traffic_flow


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", "--output", type=Path)
    parser.add_argument("--event-time", help="只导出指定 eventTime 的事件")
    args = parser.parse_args()

    events = []
    with args.source.open(encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            flow = traffic_flow(payload)
            if flow is None:
                continue
            if args.event_time and flow["eventTime"] != args.event_time:
                continue
            events.append({
                "deviceId": payload.get("deviceId", ""),
                "channel": payload.get("channel", 0),
                "trafficFlow": flow,
            })
    text = json.dumps(events, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {len(events)} events to {args.output}")
    else:
        print(text)


if __name__ == "__main__":
    main()
