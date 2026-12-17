#!/usr/bin/env python3
"""Decode and extract known fields from Dahua 0x40c raw structs (UNKNOWN_MEMORY_0x40c)."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct
import sys

STRUCT = "UNKNOWN_MEMORY_0x40c"
SIZE = 32768


def _cstr(data, offset, size, encodings=("ascii", "utf-8", "gbk")):
    chunk = data[offset:offset + size].split(b"\x00", 1)[0]
    if not chunk:
        return ""
    for encoding in encodings:
        try:
            return chunk.decode(encoding)
        except UnicodeDecodeError:
            continue
    return chunk.decode("latin-1")


def _datetime(data, offset):
    year, month, day, hour, minute, second, millis = struct.unpack_from("<7I", data, offset)
    try:
        dt = datetime(year, month, day, hour, minute, second,
                      millis * 1000, tzinfo=timezone.utc)
        text = dt.strftime("%Y-%m-%d %H:%M:%S.") + f"{millis:03d}"
    except ValueError:
        text = None
    return {"text": text, "year": year, "month": month, "day": day, "hour": hour,
            "minute": minute, "second": second, "millisecond": millis}


def parse_0x40c(data):
    if len(data) != SIZE:
        raise ValueError(f"expected {SIZE} bytes, got {len(data)}")
    time_main = _datetime(data, 176)
    time_copy = _datetime(data, 3612)
    time_copy2 = _datetime(data, 6524)
    parsed = {
        "struct": STRUCT,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "eventTime": time_main["text"],
        "eventTimestamp": struct.unpack_from("<I", data, 204)[0],
        "eventTimeStruct": time_main,
        "eventCategory": _cstr(data, 136, 16),
        "eventType": _cstr(data, 1764, 96),
        "eventTypeShort": _cstr(data, 1860, 64),
        "speed": struct.unpack_from("<i", data, 1760)[0],
        "vehicle": {
            "vehicleLogo": _cstr(data, 252, 64),
            "plateNumber": _cstr(data, 480, 64) or _cstr(data, 1632, 64),
            "plateType": _cstr(data, 608, 64) or _cstr(data, 1664, 64),
            "objectCategory": _cstr(data, 944, 64),
            "vehicleBrand": _cstr(data, 1172, 64),
            "vehicleType": _cstr(data, 1300, 64),
            "plateColor": _cstr(data, 1696, 64),
            "vehicleColor": _cstr(data, 1728, 64),
            "drivingDirection": _cstr(data, 2564, 64),
        },
        "deviceSerial": _cstr(data, 1988, 64),
        "locationCode": _cstr(data, 2500, 64),
        "chineseTexts": [
            _cstr(data, 2820, 64, ("gbk",)),
            _cstr(data, 3076, 64, ("gbk",)),
        ],
        "eventDescription": _cstr(data, 3692, 64, ("gbk",)),
        "secondEventTime": time_copy["text"],
        "secondEventTimeStruct": time_copy,
        "secondEventTime2": time_copy2["text"],
        "secondEventTime2Struct": time_copy2,
        "correlationId": struct.unpack_from("<I", data, 152)[0],
        "correlationIdRepeat": struct.unpack_from("<I", data, 6560)[0],
        "floatAt172": struct.unpack_from("<f", data, 172)[0],
        "candidateRects": [
            list(struct.unpack_from("<4i", data, 1080)),
            list(struct.unpack_from("<4i", data, 1520)),
        ],
        "colorTriplet": list(struct.unpack_from("<3I", data, 3596)),
    }
    return parsed


def iter_raw_0x40c(jsonl_path):
    for line_no, line in enumerate(jsonl_path.open(encoding="utf-8"), 1):
        if not line.strip():
            continue
        payload = json.loads(line)
        raw = payload.get("raw")
        if not isinstance(raw, dict) or raw.get("struct") != STRUCT:
            continue
        yield line_no, payload, base64.b64decode(raw["data"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--line", type=int, help="只输出指定 JSONL 行号")
    parser.add_argument("-o", "--output", type=Path)
    args = parser.parse_args()
    records = []
    for line_no, payload, data in iter_raw_0x40c(args.source):
        if args.line is not None and line_no != args.line:
            continue
        parsed = parse_0x40c(data)
        parsed["sourceLine"] = line_no
        parsed["envelope"] = {key: payload.get(key) for key in (
            "source", "deviceId", "channel", "alarmType", "alarmTypeHex",
            "eventName", "eventTypeString", "receivedAt", "timestamp",
            "hasImage", "imageSize", "imageFile")}
        records.append(parsed)
    text = json.dumps(records, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {len(records)} records to {args.output}")
    else:
        print(text)


if __name__ == "__main__":
    main()
