"""Store DHNSS event-passthrough messages under the dahua-radar directory."""
import base64
import binascii
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from urllib.parse import urlencode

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
    "slow": "trafficSmallDisplacement",
    "accident": "trafficAccident",
    "trafficOverspeed": "trafficOverspeed",
    "trafficSmallDisplacement": "trafficSmallDisplacement",
    "trafficAccident": "trafficAccident",
    "0x106": "trafficOverspeed",
    "0x40c": "trafficSmallDisplacement",
    "0x16": "trafficAccident",
    "超速": "trafficOverspeed",
    "车辆缓行": "trafficSmallDisplacement",
    "交通事故": "trafficAccident",
}
RADAR_EVENT_TYPE_SET = set(RADAR_EVENT_TYPE_ALIASES.values())
TZ_LOCAL = timezone(timedelta(hours=8))


def raw_events_path(root, hour):
    return Path(root) / hour[:10] / f"raw-events-{hour}.jsonl"


def holo_events_path(root, hour):
    return Path(root) / hour[:10] / f"holo-events-{hour}.jsonl"


def is_holo(payload):
    return isinstance(payload, dict) and payload.get("type") == "holo"


def traffic_flow(payload):
    """Group 交通流量统计 flowStates into four lane lists for the API push."""
    if not isinstance(payload, dict):
        return None
    event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
    if payload.get("eventName") != "交通流量统计" and event.get("eventName") != "交通流量统计":
        return None
    states = event.get("flowStates")
    if not isinstance(states, list):
        return None
    result = {"eventTime": event.get("eventTime", "")}
    result.update({f"lane{lane}": [] for lane in range(1, 5)})
    for state in states:
        if not isinstance(state, dict):
            continue
        lane = state.get("lane")
        if type(lane) is not int or lane not in (1, 2, 3, 4):
            continue
        result[f"lane{lane}"].append({field: state.get(field, default)
                                      for field, default in LANE_FLOW_FIELDS})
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


def _query_plan(hour, event_time, start, end):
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
    return {"range": False, "start": None, "end": None, "hours": [hour], "target": target}


def _event_matches_time(value, plan):
    parsed = parse_timestamp(value)
    if parsed is None:
        return False
    if plan["range"]:
        aware = parsed.replace(tzinfo=TZ_LOCAL)
        return plan["start"] <= aware < plan["end"]
    if plan["target"] is not None:
        return parsed == plan["target"]
    return True


def _time_sort_key(value):
    return parse_timestamp(value) or datetime.min


def query_radar_events(root, hour=None, event_type=None, event_time=None, start=None, end=None):
    plan = _query_plan(hour, event_time, start, end)
    resolved_type = resolve_event_type(event_type)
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
                event_type_string = payload.get("eventTypeString")
                if event_type_string not in RADAR_EVENT_TYPE_SET:
                    continue
                if resolved_type is not None and event_type_string != resolved_type:
                    continue
                event = payload.get("event")
                if not isinstance(event, dict):
                    continue
                if not _event_matches_time(event.get("eventTime"), plan):
                    continue
                image_url = ""
                if payload.get("sha256") and payload.get("imageFile"):
                    image_url = "/api/traffic/radar-events/image?" + urlencode(
                        {"hour": hour_key, "sha256": payload["sha256"]})
                results.append({
                    "eventName": payload.get("eventName", ""),
                    "eventTypeString": event_type_string,
                    "event": {field: event.get(field, default) for field, default in RADAR_EVENT_FIELDS},
                    "imageUrl": image_url,
                })
    if plan["range"]:
        results.sort(key=lambda item: _time_sort_key(item["event"].get("eventTime")))
    return results


def query_lane_flow(root, hour=None, lane=None, event_time=None, start=None, end=None):
    plan = _query_plan(hour, event_time, start, end)
    if lane is not None and lane not in (1, 2, 3, 4):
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
                flow = payload.get("trafficFlow")
                if not isinstance(flow, dict):
                    flow = traffic_flow(payload)
                if not isinstance(flow, dict):
                    continue
                event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
                flow_time = flow.get("eventTime") or event.get("eventTime")
                if not _event_matches_time(flow_time, plan):
                    continue
                keys = [f"lane{lane}"] if lane is not None else [f"lane{i}" for i in range(1, 5)]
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


def load_holo_classification(root, hour_key):
    path = holo_classification_path(root, hour_key)
    index = {}
    if not path.is_file():
        return index
    try:
        with path.open(encoding="utf-8") as file:
            for line in file:
                if not line.strip():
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
            classification_maps[hour_key] = load_holo_classification(classification_dir, hour_key)
    results = []
    for hour_key in plan["hours"]:
        path = holo_events_path(root, hour_key)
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
                if payload.get("type") != "holo" or payload.get("name") != "VehicleInOut":
                    continue
                if not _event_matches_time(payload.get("eventTime"), plan):
                    continue
                objects = payload.get("objects")
                entries = classification_maps.get(hour_key, {}).get(
                    classification_frame_key(payload), {}) if classification_maps else {}
                converted = []
                if isinstance(objects, list):
                    for index, item in enumerate(objects):
                        if not isinstance(item, dict):
                            continue
                        result = holo_object(item)
                        entry = entries.get(index)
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
