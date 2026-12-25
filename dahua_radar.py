"""Store DHNSS event-passthrough messages under the dahua-radar directory."""
import base64
import bisect
from collections import Counter, OrderedDict
import binascii
from datetime import datetime, timedelta, timezone
import json
import math
import mmap
import os
from pathlib import Path
import re
import threading
from urllib.parse import urlencode

from pcu import PcuCalculator

_TIMESTAMP = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?")
LANE_FLOW_FIELDS = (
    ("vehicles", 0),
    ("averageSpeed", 0.0),
    ("averageLength", 0.0),
    ("timeOccupyRatio", 0.0),
    ("spaceOccupyRatio", 0.0),
    ("spaceHeadway", 0.0),
    ("timeHeadway", 0.0),
    ("density", 0.0),
    ("backOfQueue", 0),
    ("backOfQueueEx", 0.0),
    ("jamStateName", ""),
    ("leftVehicles", 0),
    ("rightVehicles", 0),
    ("straightVehicles", 0),
)
LANE_FLOW_QUERY_FIELDS = (
    ("vehicles", 0),
    ("averageSpeed", 0.0),
    ("averageLength", 0.0),
    ("timeOccupyRatio", 0.0),
    ("spaceOccupyRatio", 0.0),
    ("spaceHeadway", 0.0),
    ("timeHeadway", 0.0),
    ("density", 0.0),
    ("jamStateName", ""),
)
RADAR_EVENT_FIELDS = (
    ("eventType", 0),
    ("eventName", ""),
    ("plateNumber", ""),
    ("plateType", ""),
    ("plateColor", ""),
    ("vehicleColor", ""),
    ("vehicleType", ""),
    ("vehicleSize", ""),
    ("vehicleLogo", ""),
    ("boundingLeft", 0),
    ("boundingTop", 0),
    ("boundingRight", 0),
    ("boundingBottom", 0),
    ("centerX", 0),
    ("centerY", 0),
    ("bboxSource", ""),
    ("speed", 0),
    ("drivingDirection", ""),
    ("gpsLongitude", 0.0),
    ("gpsLatitude", 0.0),
    ("gpsAltitude", 0.0),
    ("gpsSpeed", 0.0),
    ("gpsBearing", 0.0),
    ("lane", 0),
    ("illegalPlace", ""),
    ("eventTime", ""),
    ("receiveTime", ""),
)
HOLO_OBJECT_FIELDS = (
    ("objectId", 0),
    ("speed", 0),
    ("objectType", ""),
    ("subObject", 0),
    ("lane", 0),
    ("roadwayNumber", 0),
    ("sensorType", 0),
    ("fusionId", 0),
    ("radarId", 0),
    ("drivingDirections", ("", "", "")),
    ("plateNumber", ""),
    ("plateColor", ""),
    ("carColor", ""),
    ("longitude", 0.0),
    ("latitude", 0.0),
    ("carType", 0),
    ("virtualCoilDirection", 0),
    ("distanceToStop", 0.0),
    ("carX", 0.0),
    ("carY", 0.0),
    ("carAngle", 0.0),
    ("objectInVideoLane", 0),
    ("direction", 0),
    ("speedX", 0.0),
    ("speedY", 0.0),
    ("headingAngle", 0.0),
    ("bbox", None),
)
HOLO_BBOX_FIELDS = ("left", "top", "right", "bottom")
RADAR_EVENT_TYPE_ALIASES = {
    "overspeed": "trafficOverspeed",
    "accident": "trafficAccident",
    "trafficOverspeed": "trafficOverspeed",
    "trafficAccident": "trafficAccident",
    "0x106": "trafficOverspeed",
    "0x16": "trafficAccident",
    "超速": "trafficOverspeed",
    "交通事故": "trafficAccident",
}
RADAR_EVENT_TYPE_SET = set(RADAR_EVENT_TYPE_ALIASES.values())
TZ_LOCAL = timezone(timedelta(hours=8))
LANE_FLOW_CAMERA_NAMES = {"2653": "radar1"}
_JAM_PRIORITY = {"通畅": 0, "未知": 1, "拥堵": 2}
_EVENT_TIME_FIELD = re.compile(r'"eventTime"\s*:\s*"([^"]+)"')
_EVENT_TIME_FIELD_BYTES = re.compile(rb'"eventTime"\s*:\s*"([^"]+)"')
_HOLO_EVENT_INDEX_LIMIT = 32
_HOLO_CLASS_INDEX_LIMIT = 32
# Fast paths for the compact JSON written by the ingest and classifier services;
# any line that does not match the canonical layout falls back to json.loads.
_HOLO_HEADER_FAST = re.compile(
    rb'^\{"type":"holo","source":"(?:[^"\\]|\\.)*","deviceId":"([^"\\]*)","channel":(-?\d+),'
    rb'.*?"name":"VehicleInOut".*?"eventTime":"([^"\\]*)","sequence":(\d+),"frameSequence":(\d+),"objectNum":(\d+)')
_HOLO_OBJECT_FAST = re.compile(
    rb'\{"objectId":(-?\d+),"speed":[-0-9.eE+]+,"objectType":"((?:[^"\\]|\\.)*)","subObject":-?\d+,'
    rb'"lane":(-?\d+),"roadwayNumber":(-?\d+),"sensorType":-?\d+,"fusionId":-?\d+,"radarId":(-?\d+),'
    rb'"drivingDirections":\[[^\]]*\],"plateNumber":"(?:[^"\\]|\\.)*","plateColor":"(?:[^"\\]|\\.)*",'
    rb'"carColor":"(?:[^"\\]|\\.)*","longitude":[-0-9.eE+]+,"latitude":[-0-9.eE+]+,'
    rb'"carType":(?:"((?:[^"\\]|\\.)*)"|(-?\d+))(?:,|\})')
_CLASSIFICATION_FAST = re.compile(
    rb'^\{"deviceId":"([^"\\]*)","channel":(-?\d+),"eventTime":"([^"\\]*)",'
    rb'"sequence":(\d+),"frameSequence":(\d+),"object_index":(\d+),.*?'
    rb'"originalCarType":(-?\d+),"carType":"((?:[^"\\]|\\.)*)","carTypeReplaced":(true|false)')
_holo_index_lock = threading.Lock()
_holo_index_locks = {}
_holo_event_indexes = OrderedDict()
_holo_class_indexes = OrderedDict()


def _hour_lock(kind, key):
    with _holo_index_lock:
        lock = _holo_index_locks.get((kind, key))
        if lock is None:
            lock = threading.Lock()
            _holo_index_locks[(kind, key)] = lock
        return lock


def _fast_holo_payload(raw):
    header = _HOLO_HEADER_FAST.match(raw)
    if header is None:
        return None
    if b"\\" in header.group(1) or b"\\" in header.group(3):
        return None
    expected = int(header.group(6))
    rows = _HOLO_OBJECT_FAST.findall(raw)
    if len(rows) != expected:
        return None
    objects = []
    try:
        for oid, object_type, lane, road, radar_id, car_string, car_number in rows:
            if b"\\" in object_type or (car_string and b"\\" in car_string):
                return None
            source_class = None
            if car_string:
                source_class = car_string.decode("utf-8")
            elif car_number:
                int(car_number)
            objects.append((int(oid), object_type.decode("utf-8"),
                            _holo_lane_numbers(int(road), int(lane)),
                            int(radar_id), source_class))
        return (header.group(1).decode("utf-8"), int(header.group(2)),
                header.group(3).decode("utf-8"), int(header.group(5)), objects)
    except (UnicodeDecodeError, ValueError):
        return None


def _fast_classification_row(raw):
    match = _CLASSIFICATION_FAST.match(raw)
    if match is None:
        return None
    if match.group(9) != b"true":
        return ()
    if b"\\" in match.group(8):
        return None
    try:
        frame_key = (match.group(1).decode("utf-8"), int(match.group(2)),
                     match.group(5).decode("ascii"), match.group(3).decode("utf-8"))
        return (frame_key, int(match.group(6)),
                {"carType": match.group(8).decode("utf-8"),
                 "originalCarType": int(match.group(7))})
    except (UnicodeDecodeError, ValueError):
        return None


def lane_flow_lane_number(key):
    if not isinstance(key, str):
        return None
    match = re.fullmatch(r"lane([1-9]\d*)", key)
    return int(match.group(1)) if match else None


def lane_flow_keys(flow):
    return sorted((key for key in flow if lane_flow_lane_number(key) is not None),
                  key=lane_flow_lane_number)


def raw_events_path(root, hour):
    return Path(root) / hour[:10] / f"raw-events-{hour}.jsonl"


def holo_events_path(root, hour):
    return Path(root) / hour[:10] / f"holo-events-{hour}.jsonl"


def is_holo(payload):
    return isinstance(payload, dict) and payload.get("type") == "holo"


def traffic_flow(payload):
    """Group 交通流量统计 flowStates by the lane numbers present in the source."""
    if not isinstance(payload, dict):
        return None
    event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
    if payload.get("eventName") != "交通流量统计" and event.get("eventName") != "交通流量统计":
        return None
    states = event.get("flowStates")
    if not isinstance(states, list):
        return None
    grouped = {}
    for state in states:
        if not isinstance(state, dict):
            continue
        lane = state.get("lane")
        if type(lane) is not int or lane <= 0:
            continue
        grouped.setdefault(lane, []).append({field: state.get(field, default)
                                             for field, default in LANE_FLOW_FIELDS})
    result = {"eventTime": event.get("eventTime", "")}
    result.update((f"lane{lane}", grouped[lane]) for lane in sorted(grouped))
    return result


def parse_timestamp(value):
    if not isinstance(value, str):
        return None
    match = _TIMESTAMP.match(value.strip())
    if not match:
        return None
    year, month, day, hour, minute, second = match.groups()
    try:
        return datetime(int(year), int(month), int(day), int(hour), int(minute),
                        int(second or 0))
    except ValueError:
        return None


def event_datetime(payload):
    event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
    for value in (event.get("eventTime"), payload.get("eventTime"), payload.get("receivedAt")):
        parsed = parse_timestamp(value)
        if parsed is not None:
            return parsed
    return datetime.now(timezone.utc)


def event_date(payload):
    return event_datetime(payload).strftime("%Y-%m-%d")


def event_hour(payload):
    return event_datetime(payload).strftime("%Y-%m-%d-%H")


def resolve_event_type(value):
    if value is None:
        return None
    key = value.strip()
    if key in RADAR_EVENT_TYPE_ALIASES:
        return RADAR_EVENT_TYPE_ALIASES[key]
    lowered = key.lower()
    for alias, target in RADAR_EVENT_TYPE_ALIASES.items():
        if alias.lower() == lowered:
            return target
    raise ValueError("invalid event_type")


def parse_range_bound(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _query_plan(hour, event_time, start, end, all_time=False):
    if all_time:
        if any(value is not None for value in (hour, event_time, start, end)):
            raise ValueError("invalid range")
        return {"range": False, "all_time": True, "start": None, "end": None,
                "hours": None, "target": None}
    if start is not None or end is not None:
        if start is None or end is None or hour is not None or event_time is not None:
            raise ValueError("invalid range")
        start_dt = parse_range_bound(start)
        end_dt = parse_range_bound(end)
        if start_dt is None or end_dt is None or start_dt >= end_dt:
            raise ValueError("invalid range")
        cursor = start_dt.astimezone(TZ_LOCAL).replace(minute=0, second=0, microsecond=0)
        end_local = end_dt.astimezone(TZ_LOCAL)
        hours = []
        while cursor < end_local:
            hours.append(cursor.strftime("%Y-%m-%d-%H"))
            cursor += timedelta(hours=1)
        return {"range": True, "start": start_dt, "end": end_dt, "hours": hours, "target": None}
    if hour is None:
        if event_time is None:
            raise ValueError("invalid hour")
        parsed_hour = parse_timestamp(event_time)
        if parsed_hour is None:
            raise ValueError("invalid event_time")
        hour = parsed_hour.strftime("%Y-%m-%d-%H")
    if not isinstance(hour, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}-\d{2}", hour):
        raise ValueError("invalid hour")
    datetime.strptime(hour, "%Y-%m-%d-%H")
    target = None
    if event_time is not None:
        target = parse_timestamp(event_time)
        if target is None:
            raise ValueError("invalid event_time")
    return {"range": False, "all_time": False, "start": None, "end": None,
            "hours": [hour], "target": target}


def _event_matches_time(value, plan):
    parsed = parse_timestamp(value)
    if parsed is None:
        return False
    if plan.get("all_time"):
        return True
    if plan["range"]:
        aware = parsed.replace(tzinfo=TZ_LOCAL)
        return plan["start"] <= aware < plan["end"]
    if plan["target"] is not None:
        return parsed == plan["target"]
    return True


def _time_sort_key(value):
    return parse_timestamp(value) or datetime.min


def radar_hour_keys(root):
    root = Path(root)
    if not root.is_dir():
        return []
    keys = set()
    for path in root.glob("*/*.jsonl"):
        if not path.is_file():
            continue
        name = path.name
        if not (name.startswith("raw-events-") and name.endswith(".jsonl")):
            continue
        hour_key = name[len("raw-events-"):-len(".jsonl")]
        if (re.fullmatch(r"\d{4}-\d{2}-\d{2}-\d{2}", hour_key)
                and path.parent.name == hour_key[:10]):
            keys.add(hour_key)
    return sorted(keys)


_RADAR_FILE_CACHE = {}
_RADAR_FILE_CACHE_LOCK = threading.Lock()


def _load_radar_file_events(path):
    try:
        stat = path.stat()
    except OSError:
        return []
    signature = (stat.st_mtime_ns, stat.st_size)
    key = str(path)
    with _RADAR_FILE_CACHE_LOCK:
        cached = _RADAR_FILE_CACHE.get(key)
        if cached is not None and cached[0] == signature:
            return cached[1]
    records = []
    if stat.st_size > 0:
        try:
            with path.open("rb") as file, mmap.mmap(file.fileno(), 0,
                                                    access=mmap.ACCESS_READ) as data:
                size = len(data)
                cursor = 0
                while cursor < size:
                    first = data.find(b"trafficOverspeed", cursor)
                    second = data.find(b"trafficAccident", cursor)
                    if first == -1:
                        hit = second
                    elif second == -1:
                        hit = first
                    else:
                        hit = min(first, second)
                    if hit == -1:
                        break
                    start = data.rfind(b"\n", 0, hit) + 1
                    end = data.find(b"\n", hit)
                    if end == -1:
                        end = size
                    raw = data[start:end]
                    cursor = end + 1
                    if not raw.strip():
                        continue
                    try:
                        payload = json.loads(raw)
                    except ValueError:
                        continue
                    event_type_string = payload.get("eventTypeString")
                    if event_type_string not in RADAR_EVENT_TYPE_SET:
                        continue
                    event = payload.get("event")
                    if not isinstance(event, dict):
                        continue
                    records.append((
                        event_type_string,
                        payload.get("eventName", ""),
                        {field: event.get(field, default) for field, default in RADAR_EVENT_FIELDS},
                        payload.get("sha256"),
                        payload.get("imageFile"),
                    ))
        except OSError:
            pass
    with _RADAR_FILE_CACHE_LOCK:
        _RADAR_FILE_CACHE[key] = (signature, records)
    return records


def _scan_radar_events(root, plan, resolved_type):
    results = []
    totals = {"overspeed": 0, "accident": 0}
    hours = radar_hour_keys(root) if plan.get("all_time") else plan["hours"]
    for hour_key in hours:
        path = raw_events_path(root, hour_key)
        if not path.is_file():
            continue
        for (event_type_string, event_name, event, sha256, image_file) in _load_radar_file_events(path):
            if not _event_matches_time(event.get("eventTime"), plan):
                continue
            totals["overspeed" if event_type_string == "trafficOverspeed" else "accident"] += 1
            if resolved_type is not None and event_type_string != resolved_type:
                continue
            image_url = ""
            if sha256 and image_file:
                image_url = "/api/traffic/radar-events/image?" + urlencode(
                    {"hour": hour_key, "sha256": sha256})
            results.append({
                "eventName": event_name,
                "eventTypeString": event_type_string,
                "event": event,
                "imageUrl": image_url,
            })
    if plan["range"] or plan.get("all_time"):
        results.sort(key=lambda item: _time_sort_key(item["event"].get("eventTime")))
    return results, totals


def query_radar_events_with_counts(root, hour=None, event_type=None, event_time=None,
                                   start=None, end=None, all_time=False):
    plan = _query_plan(hour, event_time, start, end, all_time=all_time)
    resolved_type = resolve_event_type(event_type)
    return _scan_radar_events(root, plan, resolved_type)


def query_radar_events(root, hour=None, event_type=None, event_time=None, start=None, end=None):
    events, _ = query_radar_events_with_counts(
        root, hour=hour, event_type=event_type, event_time=event_time, start=start, end=end)
    return events


def query_lane_flow(root, hour=None, lane=None, event_time=None, start=None, end=None):
    plan = _query_plan(hour, event_time, start, end)
    if lane is not None and (type(lane) is not int or lane <= 0):
        raise ValueError("invalid lane")
    results = []
    for hour_key in plan["hours"]:
        path = raw_events_path(root, hour_key)
        if not path.is_file():
            continue
        with path.open(encoding="utf-8") as file:
            for line in file:
                if not line.strip():
                    continue
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                flow = traffic_flow(payload)
                if not isinstance(flow, dict):
                    flow = payload.get("trafficFlow")
                if not isinstance(flow, dict):
                    continue
                event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
                flow_time = flow.get("eventTime") or event.get("eventTime")
                if not _event_matches_time(flow_time, plan):
                    continue
                if lane is not None:
                    key = f"lane{lane}"
                    if key not in flow:
                        continue
                    keys = [key]
                else:
                    keys = lane_flow_keys(flow)
                lanes = {}
                for key in keys:
                    items = flow.get(key, [])
                    if not isinstance(items, list):
                        items = []
                    lanes[key] = [
                        {field: item.get(field, default) for field, default in LANE_FLOW_QUERY_FIELDS}
                        for item in items if isinstance(item, dict)
                    ]
                results.append({
                    "eventTime": flow.get("eventTime", ""),
                    "deviceId": payload.get("deviceId", ""),
                    "channel": payload.get("channel", 0),
                    "trafficFlow": {"eventTime": flow.get("eventTime", ""), **lanes},
                })
    if plan["range"]:
        results.sort(key=lambda item: _time_sort_key(item.get("eventTime")))
    return results


def lane_flow_camera_name(device_id):
    return LANE_FLOW_CAMERA_NAMES.get(str(device_id), str(device_id))


def lane_flow_device_for_camera_name(camera_name):
    for device_id, name in LANE_FLOW_CAMERA_NAMES.items():
        if name == camera_name:
            return device_id
    return None


def _aware_local(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("invalid range")
        return value.astimezone(TZ_LOCAL)
    parsed = parse_range_bound(value)
    if parsed is None:
        raise ValueError("invalid range")
    return parsed.astimezone(TZ_LOCAL)


def _lane_flow_windows(start=None, end=None, now=None, align_seconds=900):
    if start is not None or end is not None:
        if start is None or end is None:
            raise ValueError("invalid range")
        start_local, end_local = _aware_local(start), _aware_local(end)
        if start_local >= end_local:
            raise ValueError("invalid range")
        windows = []
        cursor = start_local.replace(minute=0, second=0, microsecond=0)
        while cursor < end_local:
            clock_end = cursor + timedelta(hours=1)
            window_start, window_end = max(start_local, cursor), min(end_local, clock_end)
            if window_start < window_end:
                windows.append({"hour": cursor.strftime("%Y-%m-%d-%H"),
                                "start": window_start, "end": window_end})
            cursor = clock_end
        return windows
    stamp = now or datetime.now(timezone.utc)
    if isinstance(stamp, str):
        stamp = _aware_local(stamp).astimezone(timezone.utc)
    elif stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    epoch = int(stamp.timestamp())
    cutoff = datetime.fromtimestamp(epoch - epoch % align_seconds, timezone.utc).astimezone(TZ_LOCAL)
    start = cutoff - timedelta(hours=1)
    return [{"hour": cutoff.strftime("%Y-%m-%d-%H"), "start": start, "end": cutoff}]


def _lane_flow_number(item, key):
    value = item.get(key, 0)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return 0.0


def _lane_flow_summary(items, pcu=0):
    samples = len(items)
    vehicles = weighted_speed = length_sum = space_sum = 0.0
    jam_counts = {}
    for item in items:
        count = _lane_flow_number(item, "vehicles")
        vehicles += count
        weighted_speed += _lane_flow_number(item, "averageSpeed") * count
        length_sum += _lane_flow_number(item, "averageLength")
        space_sum += _lane_flow_number(item, "spaceOccupyRatio")
        name = item.get("jamStateName")
        if isinstance(name, str) and name:
            jam_counts[name] = jam_counts.get(name, 0) + 1
    # averageLength from the device is a vehicle-length total for the sample,
    # so the hourly mean length per vehicle is total length / total vehicles.
    average_speed = weighted_speed / vehicles if vehicles else 0.0
    average_length = length_sum / vehicles if vehicles else 0.0
    space_ratio = space_sum / samples if samples else 0.0
    jam_state = (max(jam_counts, key=lambda name: (jam_counts[name], _JAM_PRIORITY.get(name, 1)))
                 if jam_counts else "未知")
    return {"veh": int(vehicles + 0.5),
            "pcu": int(pcu),
            "averageSpeed": round(average_speed, 3),
            "averageLength": round(average_length, 3),
            "spaceOccupyRatio": round(space_ratio, 3),
            "jamStateName": jam_state}


def _holo_lane_numbers(road, lane):
    if type(road) is int and road > 0:
        return road
    if type(lane) is int and lane != 255:
        if lane == 0:
            return 1
        if lane > 0:
            return lane
    return None


def _holo_lane_number(item):
    return _holo_lane_numbers(item.get("roadwayNumber"), item.get("lane"))


def _holo_lane_class_counts(root, windows, classification_dir=None):
    """Unique classified holo Vehicle tracks per device/window/lane."""
    result = {}
    for window_index, window in enumerate(windows):
        if window["start"] >= window["end"]:
            continue
        source_hours = []
        cursor = window["start"].replace(minute=0, second=0, microsecond=0)
        while cursor < window["end"]:
            source_hours.append(cursor.strftime("%Y-%m-%d-%H"))
            cursor += timedelta(hours=1)
        start_local = window["start"].astimezone(TZ_LOCAL).replace(tzinfo=None)
        end_local = window["end"].astimezone(TZ_LOCAL).replace(tzinfo=None)
        tracks = {}
        for hour_key in source_hours:
            path = holo_events_path(root, hour_key)
            if not path.is_file():
                continue
            entries_index = _holo_hour_entries(root, hour_key)
            low = bisect.bisect_left(entries_index, (start_local, -1, -1))
            high = bisect.bisect_left(entries_index, (end_local, -1, -1))
            if low >= high:
                continue
            classification = (_holo_classification_index(classification_dir, hour_key)
                              if classification_dir is not None else {})
            try:
                file = path.open("rb")
            except OSError:
                continue
            with file:
                for _short_time, offset, length in entries_index[low:high]:
                    file.seek(offset)
                    raw = file.read(length)
                    fast = _fast_holo_payload(raw)
                    if fast is not None:
                        device_id, channel, event_time, frame_sequence, objects = fast
                        frame_key = (device_id, channel, str(frame_sequence), event_time)
                        parsed = parse_timestamp(event_time)
                    else:
                        try:
                            payload = json.loads(raw.decode("utf-8"))
                        except (UnicodeDecodeError, ValueError):
                            continue
                        if payload.get("type") != "holo" or payload.get("name") != "VehicleInOut":
                            continue
                        device_id = str(payload.get("deviceId", ""))
                        frame_key = classification_frame_key(payload)
                        parsed = parse_timestamp(payload.get("eventTime"))
                        raw_objects = payload.get("objects")
                        objects = None
                        if isinstance(raw_objects, list):
                            objects = []
                            for item in raw_objects:
                                if not isinstance(item, dict):
                                    objects.append(None)
                                    continue
                                car_type = item.get("carType")
                                objects.append((
                                    item.get("objectId"), item.get("objectType"),
                                    _holo_lane_number(item), item.get("radarId"),
                                    car_type if isinstance(car_type, str) and car_type else None))
                    if parsed is None or parsed.strftime("%Y-%m-%d-%H") != hour_key:
                        continue
                    if not window["start"] <= parsed.replace(tzinfo=TZ_LOCAL) < window["end"]:
                        continue
                    if objects is None or not device_id:
                        continue
                    entries = classification.get(frame_key, {}) if classification else {}
                    radar_classes = {}
                    for index, item in enumerate(objects):
                        if item is None or item[1] != "Vehicle":
                            continue
                        entry = entries.get(index)
                        class_name = None
                        if (isinstance(entry, dict)
                                and isinstance(entry.get("carType"), str) and entry["carType"]):
                            class_name = entry["carType"]
                        elif item[4]:
                            class_name = item[4]
                        if class_name and not item[0] and item[3]:
                            radar_classes[item[3]] = class_name
                    frame_tracks = {}
                    for index, item in enumerate(objects):
                        if item is None or item[1] != "Vehicle":
                            continue
                        oid = item[0]
                        if not isinstance(oid, int) or isinstance(oid, bool) or oid <= 0:
                            continue
                        entry = entries.get(index)
                        class_name = None
                        if (isinstance(entry, dict)
                                and isinstance(entry.get("carType"), str) and entry["carType"]):
                            class_name = entry["carType"]
                        elif item[4]:
                            class_name = item[4]
                        if class_name is None and item[3] in radar_classes:
                            class_name = radar_classes[item[3]]
                        record = frame_tracks.setdefault((device_id, oid), [None, None])
                        if item[2] is not None and record[0] is None:
                            record[0] = item[2]
                        if class_name and record[1] is None:
                            record[1] = class_name
                    for (device_key, oid), record in frame_tracks.items():
                        device_tracks = tracks.setdefault(device_key, {})
                        track = device_tracks.get(oid)
                        if track is None:
                            track = {"lanes": Counter(), "classes": Counter()}
                            device_tracks[oid] = track
                        if record[0] is not None:
                            track["lanes"][record[0]] += 1
                        if record[1]:
                            track["classes"][record[1]] += 1
        for device_id, device_tracks in tracks.items():
            window_result = result.setdefault(device_id, {}).setdefault(window_index, {})
            for track in device_tracks.values():
                if not track["lanes"] or not track["classes"]:
                    continue
                lane = max(track["lanes"].items(), key=lambda item: (item[1], -item[0]))[0]
                class_name = max(track["classes"].items(), key=lambda item: (item[1], item[0]))[0]
                window_result.setdefault(f"lane{lane}", Counter())[class_name] += 1
    return result

def lane_flow_summaries(root, start=None, end=None, now=None, ensure_devices=(),
                        classification_dir=None, pcu_calculator=None):
    """Per-lane summaries from lane-flow data, keyed by device/camera name."""
    windows = _lane_flow_windows(start, end, now)
    if start is not None or end is not None:
        events = query_lane_flow(root, start=_aware_local(start).isoformat(),
                                 end=_aware_local(end).isoformat())
    elif windows and windows[0]["start"] < windows[0]["end"]:
        events = query_lane_flow(root, start=windows[0]["start"].isoformat(),
                                 end=windows[0]["end"].isoformat())
    else:
        events = []
    holo_classes = _holo_lane_class_counts(root, windows, classification_dir) if windows else {}
    buckets, device_lanes = {}, {}
    for device_id in ensure_devices:
        device_id = str(device_id)
        buckets[device_id] = {index: {} for index in range(len(windows))}
        device_lanes[device_id] = {}
    for event in events:
        parsed = parse_timestamp(event.get("eventTime"))
        if parsed is None:
            continue
        aware = parsed.replace(tzinfo=TZ_LOCAL)
        window_index = next((index for index, window in enumerate(windows)
                             if window["start"] <= aware < window["end"]), None)
        if window_index is None:
            continue
        device_id = event.get("deviceId")
        if device_id is None or str(device_id) == "":
            continue
        device_id = str(device_id)
        flow = event.get("trafficFlow")
        if not isinstance(flow, dict):
            continue
        device_buckets = buckets.setdefault(
            device_id, {index: {} for index in range(len(windows))})
        lanes_seen = device_lanes.setdefault(device_id, {})
        for lane_key in lane_flow_keys(flow):
            lanes_seen[lane_flow_lane_number(lane_key)] = lane_key
            items = flow.get(lane_key)
            bucket = device_buckets[window_index].setdefault(lane_key, [])
            if isinstance(items, list):
                bucket.extend(item for item in items if isinstance(item, dict))
    calculator = pcu_calculator or PcuCalculator()
    result = {}
    for device_id in sorted(buckets):
        lane_keys = [device_lanes[device_id][number]
                     for number in sorted(device_lanes.get(device_id, {}))]
        entries = []
        for window_index, window in enumerate(windows):
            buckets_by_lane = buckets[device_id][window_index]
            window_classes = holo_classes.get(device_id, {}).get(window_index, {})
            lanes = {}
            for lane_key in lane_keys:
                class_counts = window_classes.get(lane_key, {})
                pcu = 0
                if class_counts:
                    pcu = calculator.pcu(
                        lane_flow_camera_name(device_id),
                        [{"class_name": name, "count": count}
                         for name, count in sorted(class_counts.items())])
                lanes[lane_key] = _lane_flow_summary(buckets_by_lane.get(lane_key, []), pcu)
            entries.append({
                "hour": window["hour"],
                "start": window["start"].isoformat(timespec="seconds"),
                "end": window["end"].isoformat(timespec="seconds"),
                "lanes": lanes})
        result[device_id] = {"device_id": device_id,
                             "camera_name": lane_flow_camera_name(device_id),
                             "hours": entries}
    return result

def _name_has_device(name, device_id):
    return bool(name and device_id and re.search(
        rf"(?<![0-9]){re.escape(str(device_id))}(?![0-9])", str(name)))


def merge_lane_flow_cameras(cameras, summaries):
    """Return cameras with radar source names applied, plus device -> (id, name)."""
    mapping = {}
    existing_ids = {camera_id for camera_id, _ in cameras}
    for device_id, summary in summaries.items():
        display_name = summary["camera_name"]
        index = next((i for i, (_, name) in enumerate(cameras) if name == display_name), None)
        if index is None:
            index = next((i for i, (_, name) in enumerate(cameras)
                          if name == device_id or _name_has_device(name, device_id)), None)
        if index is not None:
            camera_id = cameras[index][0]
        else:
            camera_id = display_name if display_name not in existing_ids else f"{display_name}-{device_id}"
            existing_ids.add(camera_id)
        mapping[device_id] = (camera_id, display_name)
    by_id = {camera_id: device_id for device_id, (camera_id, _) in mapping.items()}
    merged = []
    for camera_id, name in cameras:
        device_id = by_id.get(camera_id)
        merged.append((camera_id, summaries[device_id]["camera_name"] if device_id else name))
    merged_ids = {camera_id for camera_id, _ in merged}
    for device_id, (camera_id, display_name) in mapping.items():
        if camera_id not in merged_ids:
            merged.append((camera_id, display_name))
    return merged, mapping


def attach_lane_flow(cameras_body, summaries, mapping):
    by_id = {camera_id: device_id for device_id, (camera_id, _) in mapping.items()}
    for camera in cameras_body:
        device_id = by_id.get(camera.get("camera_id"))
        if device_id is not None:
            camera["camera_name"] = summaries[device_id]["camera_name"]
            camera["laneFlow"] = {"device_id": device_id,
                                  "hours": summaries[device_id]["hours"]}


def holo_object(item):
    result = {}
    for field, default in HOLO_OBJECT_FIELDS:
        if field == "bbox":
            bbox = item.get("bbox") if isinstance(item.get("bbox"), dict) else {}
            result["bbox"] = {name: bbox.get(name, 0) for name in HOLO_BBOX_FIELDS}
        elif field == "drivingDirections":
            directions = item.get(field)
            result[field] = list(directions) if isinstance(directions, list) else list(default)
        else:
            result[field] = item.get(field, default)
    return result


def classification_frame_key(payload):
    device = str(payload.get("deviceId", ""))
    channel = payload.get("channel", 0)
    try:
        channel = int(channel)
    except (TypeError, ValueError):
        channel = 0
    sequence = payload.get("frameSequence")
    if sequence is None:
        sequence = payload.get("sequence")
    if sequence is None:
        sequence = ""
    return (device, channel, str(sequence), str(payload.get("eventTime", "")))


def holo_classification_path(root, hour_key):
    return Path(root) / hour_key[:10] / f"holo-classification-{hour_key}.jsonl"


def _holo_hour_entries(root, hour_key):
    """Incrementally index one holo hour by (event time, byte offset, line length)."""
    key = (str(root), hour_key)
    path = holo_events_path(root, hour_key)
    with _hour_lock("events", key):
        with _holo_index_lock:
            index = _holo_event_indexes.get(key)
        try:
            stat = path.stat()
        except OSError:
            stat = None
        if stat is None:
            if index is not None:
                with _holo_index_lock:
                    _holo_event_indexes.pop(key, None)
            return ()
        replaced = (index is None or index["inode"] != stat.st_ino
                    or stat.st_size < index["offset"])
        if replaced:
            index = {"inode": stat.st_ino, "offset": 0, "entries": []}
        if stat.st_size > index["offset"]:
            offset = index["offset"]
            changed = False
            try:
                with path.open("rb") as file:
                    file.seek(offset)
                    while True:
                        raw = file.readline()
                        if not raw or not raw.endswith(b"\n"):
                            break
                        match = _EVENT_TIME_FIELD_BYTES.search(raw[:2048])
                        if match is None:
                            match = _EVENT_TIME_FIELD_BYTES.search(raw)
                        if match is not None:
                            parsed = parse_timestamp(match.group(1).decode("utf-8", "replace"))
                            if parsed is not None:
                                index["entries"].append((parsed, offset, len(raw)))
                                changed = True
                        offset += len(raw)
                index["offset"] = offset
            except OSError:
                pass
            if changed:
                # Late events may be appended out of order; keep time lookup ordered.
                index["entries"].sort(key=lambda item: (item[0], item[1]))
        with _holo_index_lock:
            _holo_event_indexes[key] = index
            _holo_event_indexes.move_to_end(key)
            while len(_holo_event_indexes) > _HOLO_EVENT_INDEX_LIMIT:
                _holo_event_indexes.popitem(last=False)
        return tuple(index["entries"])


def _holo_classification_index(root, hour_key):
    """Incrementally index classification rows for the fields used by the query API."""
    key = (str(root), hour_key)
    path = holo_classification_path(root, hour_key)
    with _hour_lock("classification", key):
        with _holo_index_lock:
            index = _holo_class_indexes.get(key)
        try:
            stat = path.stat()
        except OSError:
            stat = None
        if stat is None:
            if index is not None:
                with _holo_index_lock:
                    _holo_class_indexes.pop(key, None)
            return {}
        replaced = (index is None or index["inode"] != stat.st_ino
                    or stat.st_size < index["offset"])
        if replaced:
            index = {"inode": stat.st_ino, "offset": 0, "index": {}}
        if stat.st_size > index["offset"]:
            offset = index["offset"]
            try:
                with path.open("rb") as file:
                    file.seek(offset)
                    while True:
                        raw = file.readline()
                        if not raw or not raw.endswith(b"\n"):
                            break
                        fast = _fast_classification_row(raw)
                        if fast is None:
                            try:
                                entry = json.loads(raw.decode("utf-8"))
                            except (UnicodeDecodeError, ValueError):
                                entry = None
                            if isinstance(entry, dict) and entry.get("carTypeReplaced"):
                                object_index = entry.get("object_index")
                                if isinstance(object_index, int):
                                    frame_key = classification_frame_key(entry)
                                    index["index"].setdefault(frame_key, {})[object_index] = {
                                        "carType": entry.get("carType"),
                                        "originalCarType": entry.get("originalCarType", 0),
                                    }
                        elif fast:
                            frame_key, object_index, row = fast
                            index["index"].setdefault(frame_key, {})[object_index] = row
                        offset += len(raw)
                index["offset"] = offset
            except OSError:
                pass
        with _holo_index_lock:
            _holo_class_indexes[key] = index
            _holo_class_indexes.move_to_end(key)
            while len(_holo_class_indexes) > _HOLO_CLASS_INDEX_LIMIT:
                _holo_class_indexes.popitem(last=False)
        return index["index"]



def load_holo_classification(root, hour_key, start=None, end=None):
    path = holo_classification_path(root, hour_key)
    index = {}
    if not path.is_file():
        return index
    windowed = start is not None or end is not None
    try:
        with path.open(encoding="utf-8") as file:
            for line in file:
                if not line.strip():
                    continue
                if windowed:
                    match = _EVENT_TIME_FIELD.search(line[:2048])
                    if match:
                        parsed = parse_timestamp(match.group(1))
                        if parsed is not None:
                            aware = parsed.replace(tzinfo=TZ_LOCAL)
                            if (start is not None and aware < start) or (end is not None and aware >= end):
                                continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or not entry.get("carTypeReplaced"):
                    continue
                object_index = entry.get("object_index")
                if not isinstance(object_index, int):
                    continue
                key = classification_frame_key(entry)
                index.setdefault(key, {})[object_index] = entry
    except OSError:
        return {}
    return index


def query_holo_objects(root, hour=None, event_time=None, start=None, end=None,
                       classification_dir=None):
    plan = _query_plan(hour, event_time, start, end)
    classification_maps = {}
    if classification_dir is not None:
        for hour_key in plan["hours"]:
            classification_maps[hour_key] = _holo_classification_index(
                classification_dir, hour_key)
    results = []
    for hour_key in plan["hours"]:
        entries = _holo_hour_entries(root, hour_key)
        if not entries:
            continue
        if plan["range"]:
            start_local = plan["start"].astimezone(TZ_LOCAL).replace(tzinfo=None)
            end_local = plan["end"].astimezone(TZ_LOCAL).replace(tzinfo=None)
            low = bisect.bisect_left(entries, (start_local, -1, -1))
            high = bisect.bisect_left(entries, (end_local, -1, -1))
            selected = entries[low:high]
        elif plan["target"] is not None:
            target = plan["target"]
            cursor = bisect.bisect_left(entries, (target, -1, -1))
            selected = []
            while cursor < len(entries) and entries[cursor][0] == target:
                selected.append(entries[cursor])
                cursor += 1
            selected.sort(key=lambda item: item[1])
        else:
            selected = sorted(entries, key=lambda item: item[1])
        path = holo_events_path(root, hour_key)
        try:
            with path.open("rb") as file:
                for _event_time, offset, length in selected:
                    file.seek(offset)
                    raw = file.read(length)
                    try:
                        payload = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        continue
                    if payload.get("type") != "holo" or payload.get("name") != "VehicleInOut":
                        continue
                    if not _event_matches_time(payload.get("eventTime"), plan):
                        continue
                    objects = payload.get("objects")
                    entries_map = classification_maps.get(hour_key, {}).get(
                        classification_frame_key(payload), {}) if classification_maps else {}
                    converted = []
                    if isinstance(objects, list):
                        for index, item in enumerate(objects):
                            if not isinstance(item, dict):
                                continue
                            result = holo_object(item)
                            entry = entries_map.get(index)
                            if entry and isinstance(entry.get("carType"), str) and entry["carType"]:
                                result["originalCarType"] = item.get(
                                    "carType", entry.get("originalCarType", 0))
                                result["carType"] = entry["carType"]
                            converted.append(result)
                    results.append({
                        "eventTime": payload.get("eventTime", ""),
                        "deviceId": payload.get("deviceId", ""),
                        "channel": payload.get("channel", 0),
                        "objects": converted,
                    })
        except OSError:
            continue
    if plan["range"]:
        results.sort(key=lambda item: _time_sort_key(item.get("eventTime")))
    return results


def _append_line(path, line):
    with path.open("ab") as file:
        start = file.tell()
        try:
            file.write(line)
            file.flush()
            os.fsync(file.fileno())
        except OSError:
            file.truncate(start)
            raise


def _replace_file(path, data, binary):
    temporary = path.with_name("." + path.name + ".tmp")
    mode = "wb" if binary else "w"
    kwargs = {} if binary else {"encoding": "utf-8"}
    with temporary.open(mode, **kwargs) as file:
        if binary:
            file.write(data)
        else:
            json.dump(data, file, ensure_ascii=False)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


def seen_marker_path(root, date, digest):
    return Path(root) / ".seen" / date / f"{digest}.json"


def store_event(root, payload, digest, received_at, remote_addr="", idempotency_key=""):
    root = Path(root)
    stamp = event_datetime(payload)
    date = stamp.strftime("%Y-%m-%d")
    hour = stamp.strftime("%Y-%m-%d-%H")
    marker = seen_marker_path(root, date, digest)
    try:
        saved = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = None
    if isinstance(saved, dict) and saved.get("sha256") == digest:
        image_file = saved.get("imageFile", "")
        # The marker is committed after the event. Archiving removes the JPG,
        # but does not make an already persisted event eligible for another append.
        return {"duplicate": True, "received_at": saved.get("received_at", received_at),
                "imageFile": image_file}

    record = {key: value for key, value in payload.items() if key != "imageBase64"}
    image_rel = ""
    image_bytes = None
    image_base64 = payload.get("imageBase64")
    if isinstance(image_base64, str):
        if image_base64.strip():
            try:
                image_bytes = base64.b64decode("".join(image_base64.split()), validate=True)
                if not image_bytes:
                    raise ValueError("empty image")
            except (ValueError, binascii.Error):
                record["imageBase64"] = image_base64
                record["imageError"] = "invalid_base64"
                image_bytes = None
    elif image_base64 is not None:
        record["imageBase64"] = image_base64
        record["imageError"] = "invalid_image_type"
    if image_bytes is not None:
        image_rel = f"images/{date}/{digest}.jpg"
    flow = traffic_flow(payload)
    if flow is not None and "trafficFlow" not in record:
        record["trafficFlow"] = flow
    record["imageFile"] = image_rel
    record["sha256"] = digest
    record["received_at"] = received_at
    record["remote_addr"] = remote_addr
    record["idempotency_key"] = idempotency_key

    # Serialize first so an invalid payload cannot leave an orphan image behind.
    line = json.dumps(record, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8") + b"\n"
    root.mkdir(parents=True, exist_ok=True)
    if image_bytes is not None:
        image_dir = root / "images" / date
        image_dir.mkdir(parents=True, exist_ok=True)
        _replace_file(image_dir / (digest + ".jpg"), image_bytes, binary=True)
    path = (holo_events_path if is_holo(payload) else raw_events_path)(root, hour)
    path.parent.mkdir(parents=True, exist_ok=True)
    _append_line(path, line)
    marker.parent.mkdir(parents=True, exist_ok=True)
    _replace_file(marker, {"sha256": digest, "received_at": received_at, "date": date,
                           "imageFile": image_rel}, binary=False)
    return {"duplicate": False, "received_at": received_at, "imageFile": image_rel}
