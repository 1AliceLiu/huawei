"""Per-camera tracking, ordered crossing events and a durable JSON event feed."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import torch
from torchvision.ops import nms
from ultralytics.trackers.byte_tracker import BYTETracker
from ultralytics.utils import ROOT, YAML

from region_calibration import calibration_matches_frame
from pcu import latest_interval_bounds, rolling_hour_bounds
from stage_timing import METRICS
from traffic_count import LineCounter, MultiLineCounter
import dahua_radar
import radar_image

_HOLO_QUERY_SEMAPHORE = threading.BoundedSemaphore(8)
_LANE_FLOW_CACHE = {}
_LANE_FLOW_CACHE_LOCK = threading.Lock()


def has_counting_geometry(calibration):
    return bool(calibration and calibration.get("roi") and (
        (calibration.get("line") and calibration.get("direction"))
        or (calibration.get("lines") and calibration.get("directions"))))


class CameraTracker(BYTETracker):
    @staticmethod
    def reset_id():
        # ByteTrack's counter is process-wide; resetting one camera must not reuse another camera's IDs.
        pass


def _range_bounds(query):
    if not {"start", "end"} & query.keys():
        return None
    if not {"start", "end"} <= query.keys():
        raise ValueError("start and end are required together")
    if any(re.search(r"[.,]\d{7}", query[key][0]) for key in ("start", "end")):
        raise ValueError("Fractional seconds support at most six digits")
    try:
        values = [datetime.fromisoformat(query[key][0]) for key in ("start", "end")]
        if any(value.utcoffset() is None for value in values) or values[0] >= values[1]:
            raise ValueError("A timezone-aware increasing interval is required")
        values = [value.astimezone(timezone.utc) for value in values]
        # Stored crossings have millisecond precision; ceil both bounds preserves [start, end).
        return tuple((value + timedelta(microseconds=(-value.microsecond) % 1000)).isoformat(
            timespec="milliseconds") for value in values)
    except OverflowError as error:
        raise ValueError("Time range exceeds supported dates") from error


def _latest_interval_bounds(bounds, now=None, interval_seconds=900):
    """Last completed interval within a range, or ending at now."""
    if bounds is None:
        return latest_interval_bounds(now, interval_seconds)
    start_limit, end = (datetime.fromisoformat(value) for value in bounds)
    end_epoch = int(end.timestamp())
    end_epoch -= end_epoch % interval_seconds
    end_floor = datetime.fromtimestamp(end_epoch, timezone.utc)
    start = end_floor - timedelta(seconds=interval_seconds)
    if start < start_limit:
        start = start_limit
    if start >= end_floor:
        start, end_floor = start_limit, end
    return (start.isoformat(timespec="milliseconds"), end_floor.isoformat(timespec="milliseconds"))


_INTERVAL_PATTERN = re.compile(r"^(\d+)(min|m|h)?$")


def _parse_interval(value):
    """Parse ``15min`` / ``15m`` / ``1h`` / bare minutes into seconds."""
    if value is None:
        return 900
    match = _INTERVAL_PATTERN.fullmatch(value.strip().lower())
    if not match:
        raise ValueError("查询参数无效")
    amount = int(match.group(1))
    seconds = amount * (3600 if match.group(2) == "h" else 60)
    if not 60 <= seconds <= 86400:
        raise ValueError("查询参数无效")
    return seconds


def _utcnow():
    return datetime.now(timezone.utc)


class EventStore:
    def __init__(self, path, class_names=None, counting_since=None):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = Path(path).resolve()
        self.class_names = dict(class_names or {})
        self.counting_since = counting_since
        self.lock = threading.Lock()
        self.connection = sqlite3.connect(path, check_same_thread=False)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            camera_id TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            payload TEXT NOT NULL,
            UNIQUE(camera_id, sequence))""")
        self.connection.execute("""CREATE INDEX IF NOT EXISTS idx_events_crossed_at
            ON events(json_extract(payload,'$.crossed_at'))""")
        self.connection.commit()
        with self.connection:
            self.connection.execute("""CREATE TABLE IF NOT EXISTS vehicle_counts (
                camera_id TEXT NOT NULL, class_id INTEGER NOT NULL, class_name TEXT NOT NULL,
                total INTEGER NOT NULL, first_crossed_at TEXT NOT NULL, last_crossed_at TEXT NOT NULL,
                last_event_id INTEGER NOT NULL, PRIMARY KEY(camera_id, class_id))""")
            self.connection.execute("""CREATE TABLE IF NOT EXISTS counts_push_state (
                destination TEXT PRIMARY KEY, digest TEXT NOT NULL)""")
            # Rebuild the derived totals on startup, including events written by an older deployment.
            self.connection.execute("BEGIN IMMEDIATE")
            self.connection.execute("DELETE FROM vehicle_counts")
            where = ""
            params = ()
            if self.counting_since:
                where = " WHERE json_extract(payload, '$.crossed_at') >= ?"
                params = (self.counting_since,)
            self.connection.execute(f"""INSERT INTO vehicle_counts
                SELECT camera_id, json_extract(payload, '$.class_id'), json_extract(payload, '$.class_name'),
                       COUNT(*), MIN(json_extract(payload, '$.crossed_at')),
                       MAX(json_extract(payload, '$.crossed_at')), MAX(id)
                FROM events{where} GROUP BY camera_id, json_extract(payload, '$.class_id')""", params)

    def append(self, camera_id, events):
        if not events:
            return
        with self.lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            sequence = self.connection.execute(
                "SELECT COALESCE(MAX(sequence), 0) FROM events WHERE camera_id = ?",
                (camera_id,)).fetchone()[0]
            for event in events:
                sequence += 1
                payload = json.dumps(dict(event, camera_id=camera_id, sequence=sequence),
                                     ensure_ascii=False, allow_nan=False)
                inserted = self.connection.execute(
                    "INSERT INTO events(camera_id, sequence, payload) VALUES (?, ?, ?)",
                    (camera_id, sequence, payload))
                if self.counting_since and event["crossed_at"] < self.counting_since:
                    continue
                self.connection.execute("""INSERT INTO vehicle_counts VALUES (?, ?, ?, 1, ?, ?, ?)
                    ON CONFLICT(camera_id, class_id) DO UPDATE SET
                        class_name=excluded.class_name, total=vehicle_counts.total+1,
                        first_crossed_at=MIN(vehicle_counts.first_crossed_at, excluded.first_crossed_at),
                        last_crossed_at=MAX(vehicle_counts.last_crossed_at, excluded.last_crossed_at),
                        last_event_id=excluded.last_event_id""",
                    (camera_id, event["class_id"], event["class_name"], event["crossed_at"],
                     event["crossed_at"], inserted.lastrowid))

    def counts(self, cameras, bounds=None):
        if bounds is None:
            with self.lock:
                rows = self.connection.execute("SELECT * FROM vehicle_counts").fetchall()
        else:
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as reader:
                rows = reader.execute("""SELECT camera_id, json_extract(payload,'$.class_id'),
                    json_extract(payload,'$.class_name'), COUNT(*),
                    MIN(json_extract(payload,'$.crossed_at')), MAX(json_extract(payload,'$.crossed_at')), MAX(id)
                    FROM events WHERE json_extract(payload,'$.crossed_at') >= ?
                    AND json_extract(payload,'$.crossed_at') < ?
                    GROUP BY camera_id, json_extract(payload,'$.class_id')""", bounds).fetchall()
        result = []
        for camera_id, camera_name in cameras:
            counts = {r[1]: r for r in rows if r[0] == camera_id}
            classes = sorted(set(self.class_names) | set(counts))
            result.append({"camera_id": camera_id, "camera_name": camera_name,
                "revision": max((r[6] for r in counts.values()), default=0),
                "counting_since": min((r[4] for r in counts.values()), default=None),
                "updated_at": max((r[5] for r in counts.values()), default=None),
                "total": sum(r[3] for r in counts.values()),
                "counts": [{"class_id": label,
                            "class_name": self.class_names[label] if label in self.class_names else counts[label][2],
                            "count": counts[label][3] if label in counts else 0} for label in classes]})
        scope = "since_cutover" if self.counting_since else "all_time"
        response = {"type": "vehicle_counts", "scope": scope, "baseline": self.counting_since,
                    "revision": max((c["revision"] for c in result), default=0), "cameras": result}
        if bounds is not None:
            response["scope"] = "range"
            del response["baseline"]
        return response

    def interval_counts(self, cameras, bounds, interval_seconds=900):
        """Per-camera counts in clock-aligned intervals, with partial edges included."""
        start, end = (datetime.fromisoformat(value) for value in bounds)
        start_epoch = int(start.timestamp())
        cursor = datetime.fromtimestamp(start_epoch - start_epoch % interval_seconds, timezone.utc)
        buckets = []
        while cursor < end:
            bucket_end = cursor + timedelta(seconds=interval_seconds)
            overlap_start, overlap_end = max(cursor, start), min(bucket_end, end)
            duration = (overlap_end - overlap_start).total_seconds()
            if duration > 0:
                buckets.append((int(cursor.timestamp()), int(bucket_end.timestamp()), duration))
            cursor = bucket_end
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as reader:
            rows = reader.execute(f"""SELECT camera_id,
                CAST(strftime('%s', json_extract(payload,'$.crossed_at')) AS INTEGER)
                    / {int(interval_seconds)} * {int(interval_seconds)} AS bucket,
                json_extract(payload,'$.class_id'),
                json_extract(payload,'$.class_name'),
                COUNT(*)
                FROM events WHERE json_extract(payload,'$.crossed_at') >= ?
                AND json_extract(payload,'$.crossed_at') < ?
                GROUP BY camera_id, bucket, json_extract(payload,'$.class_id')""",
                bounds).fetchall()
        by_camera = {}
        for camera_id, bucket, class_id, class_name, count in rows:
            by_camera.setdefault(camera_id, {}).setdefault(bucket, {})[class_id] = (class_name, count)
        result = []
        for camera_id, camera_name in cameras:
            bucket_rows = by_camera.get(camera_id, {})
            intervals = []
            for bucket_start, bucket_end, duration in buckets:
                classes = bucket_rows.get(bucket_start, {})
                labels = sorted(set(self.class_names) | set(classes))
                counts = [{"class_id": label,
                           "class_name": self.class_names[label] if label in self.class_names else classes[label][0],
                           "count": classes[label][1] if label in classes else 0} for label in labels]
                intervals.append({
                    "start": datetime.fromtimestamp(bucket_start, timezone.utc).isoformat(timespec="milliseconds"),
                    "end": datetime.fromtimestamp(bucket_end, timezone.utc).isoformat(timespec="milliseconds"),
                    "duration_s": round(duration, 3),
                    "partial": duration < interval_seconds,
                    "total": sum(item["count"] for item in counts),
                    "counts": counts,
                })
            result.append({"camera_id": camera_id, "camera_name": camera_name, "intervals": intervals})
        return result

    def counts_push_digest(self, destination):
        with self.lock:
            row = self.connection.execute(
                "SELECT digest FROM counts_push_state WHERE destination=?", (destination,)).fetchone()
        return row[0] if row else None

    def acknowledge_counts(self, destination, digest):
        with self.lock, self.connection:
            self.connection.execute("INSERT OR REPLACE INTO counts_push_state VALUES (?, ?)",
                                    (destination, digest))

    def read(self, after, limit, camera_id=None, bounds=None):
        sql = "SELECT id, payload FROM events WHERE id > ?"
        params = [after]
        if camera_id is not None:
            sql += " AND camera_id = ?"
            params.append(camera_id)
        if bounds is None:
            with self.lock:
                rows = self.connection.execute(sql + " ORDER BY id LIMIT ?", params + [limit + 1]).fetchall()
        else:
            sql += " AND json_extract(payload,'$.crossed_at') >= ? AND json_extract(payload,'$.crossed_at') < ?"
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as reader:
                rows = reader.execute(sql + " ORDER BY id LIMIT ?", params + list(bounds) + [limit + 1]).fetchall()
        events = [dict(json.loads(payload), event_id=event_id) for event_id, payload in rows[:limit]]
        return {"events": events, "next_after": events[-1]["event_id"] if events else after,
                "has_more": len(rows) > limit}

    def close(self):
        with self.lock:
            self.connection.close()


class TrafficCamera:
    def __init__(self, camera_id, name, calibration_store, event_store, allow_prediction=False):
        self.camera_id, self.name = camera_id, name
        self.allow_prediction = allow_prediction
        self.calibration_store, self.event_store = calibration_store, event_store
        self.lock = threading.Lock()
        self.tracker = CameraTracker(SimpleNamespace(**YAML.load(ROOT / "cfg/trackers/bytetrack.yaml")))
        self.calibration = None
        self.counter = None
        self.frame_size = None
        self.last_frame = None
        self.generation = None
        self.resets = 0
        self.reset_reasons = {}
        self.last_reset_reason = None
        self.gaps = 0
        self.last_gap = None
        self.state = "waiting_for_frame"
        self.pending_events = []
        self.clock_offset = time.time() - time.monotonic()

    def _publish(self, watermark):
        ready = sorted((event for event in self.pending_events if event["time"] < watermark),
                       key=lambda event: (event["time"], event["track_id"]))
        if not ready:
            return
        started = time.perf_counter()
        self.event_store.append(self.camera_id, [event["payload"] for event in ready])
        METRICS.add("db", time.perf_counter() - started, len(ready))
        self.pending_events = [event for event in self.pending_events if event["time"] >= watermark]

    def process(self, result, received_at, generation):
        with self.lock:
            return self._process(result, received_at, generation)

    def _process(self, result, received_at, generation):
        height, width = result.orig_shape
        if len(result.boxes) > 1:
            # End-to-end detections can contain the same vehicle under different class labels.
            boxes = torch.as_tensor(result.boxes.cpu().data, dtype=torch.float32)
            keep = nms(boxes[:, :4], boxes[:, -2], .8)
            result.update(boxes=boxes[keep])
        try:
            calibration = self.calibration_store.get(self.camera_id)
        except (OSError, ValueError):
            calibration = None
            self.state = "calibration_error"
        else:
            if not has_counting_geometry(calibration):
                self.state = "needs_calibration"
            elif not calibration_matches_frame(calibration, [width, height]):
                self.state = "frame_size_mismatch"
            else:
                self.state = "active"
        gap = None if self.last_frame is None else received_at - self.last_frame
        if gap is not None and gap > .5:
            self.gaps += 1
            self.last_gap = round(gap, 3)
        reset_reason = None
        if self.last_frame is None:
            reset_reason = "initial_frame"
        elif calibration != self.calibration:
            reset_reason = "calibration_changed"
        elif self.frame_size != [width, height]:
            reset_reason = "frame_size_changed"
        elif generation != self.generation:
            reset_reason = "stream_reconnected"
        elif gap <= 0:
            reset_reason = "clock_discontinuity"
        elif gap > 2:
            reset_reason = "frame_gap"
        # Short stalls keep identities and counted flags; LineCounter still rejects crossings across gaps > 0.5 s.
        if reset_reason:
            self._publish(math.inf)
            self.tracker.reset()
            self.counter = None
            if self.last_frame is not None:
                self.resets += 1
                self.last_reset_reason = reset_reason
                self.reset_reasons[reset_reason] = self.reset_reasons.get(reset_reason, 0) + 1
                print(f"[tracking-reset] {self.name} reason={reset_reason} gap_s={gap:.3f}", flush=True)
        self.calibration = calibration
        self.frame_size = [width, height]
        self.last_frame, self.generation = received_at, generation
        tracks = self.tracker.update(result.boxes.cpu().numpy(), result.orig_img)
        if self.state == "active":
            if self.counter is None:
                if calibration.get("lines"):
                    self.counter = MultiLineCounter(dict(calibration, frame_size=[width, height]),
                                                    keep_history=False, min_roi_observations=2)
                else:
                    self.counter = LineCounter(dict(calibration, frame_size=[width, height]),
                                               keep_history=False, min_roi_observations=2,
                                               allow_prediction=self.allow_prediction)
            self.counter.expire(received_at)
            boxes = result.boxes.cpu().numpy()
            for track in tracks:
                track_id, detection_index = int(track[4]), int(track[-1])
                x1, y1, x2, y2 = boxes.xyxy[detection_index].tolist()
                point = [min(1, max(0, (x1 + x2) / 2 / (width - 1))),
                         min(1, max(0, y2 / (height - 1)))]
                class_id = int(boxes.cls[detection_index])
                quality = math.sqrt(max(0, (x2 - x1) * (y2 - y1)) / (width * height))
                if x1 <= 2 or y1 <= 2 or x2 >= width - 2 or y2 >= height - 2:
                    quality *= .25
                event = self.counter.observe(track_id, point, received_at, class_id,
                                             float(boxes.conf[detection_index]), quality)
                if event:
                    chosen = event["label"]
                    class_id, class_name = ((-1, "Unknown") if chosen is None
                                            else (int(chosen), result.names[int(chosen)]))
                    crossed_at = datetime.fromtimestamp(event["crossing_time_s"] + self.clock_offset,
                                                        timezone.utc).isoformat(timespec="milliseconds")
                    self.pending_events.append({"time": event["crossing_time_s"], "track_id": track_id,
                        "payload": {"camera_name": self.name, "crossed_at": crossed_at,
                                    "class_id": class_id, "class_name": class_name,
                                    "track_id": track_id, "tracking_epoch": event["tracking_epoch"],
                                    "crossing_x": event["crossing_x"], "crossing_y": event["crossing_y"],
                                    "video_time_s": event["video_time_s"],
                                    "predicted": bool(event.get("predicted"))}})
            self._flush(received_at)
        return tracks

    def _flush(self, now):
        watermark = now - .5
        if self.counter:
            self.counter.expire(now)
            candidates = [state["pending"]["crossing_time_s"] for state in self.counter.tracks.values()
                          if state["pending"] is not None and not state["counted"]]
            if candidates:
                watermark = min(watermark, min(candidates))
        self._publish(watermark)

    def flush(self, now):
        with self.lock:
            self._flush(now)

    def status(self):
        with self.lock:
            age = None if self.last_frame is None else max(0, time.monotonic() - self.last_frame)
            state = self.state
            try:
                saved = self.calibration_store.get(self.camera_id)
                if not has_counting_geometry(saved):
                    state = "needs_calibration"
                elif age is not None and age > 2:
                    state = "stream_stale"
            except (OSError, ValueError):
                state = "calibration_error"
            return {"camera_id": self.camera_id, "camera_name": self.name, "status": state,
                    "last_frame_age_s": None if age is None else round(age, 3),
                    "tracking_resets": self.resets, "tracking_reset_reasons": dict(self.reset_reasons),
                    "last_reset_reason": self.last_reset_reason,
                    "tracking_gaps": self.gaps, "last_tracking_gap_s": self.last_gap,
                    "pending_events": len(self.pending_events),
                    "dedup_suppressed": self.counter.duplicates if self.counter else 0,
                    "predicted_events": getattr(self.counter, "predictions", 0) if self.counter else 0}


class TrafficHandlerMixin:
    traffic_cameras = []
    event_store = None
    pcu_calculator = None
    dahua_folder = Path(os.environ.get("DAHUA_RADAR_DIR", "/dahua-radar"))
    radar_classification_dir = Path(os.environ.get(
        "RADAR_CLASSIFICATION_DIR", "/data/radar_classification"))

    def _add_pcu(self, body, counts_source=None):
        """Attach pcu to each camera in a counts response."""
        calculator = self.pcu_calculator
        for camera in body.get("cameras", []):
            source = (counts_source.get(camera.get("camera_id"))
                      if counts_source is not None else camera)
            counts = source.get("counts", []) if isinstance(source, dict) else []
            camera["pcu"] = (calculator.pcu(camera.get("camera_name"), counts)
                             if calculator is not None else 0)

    def _add_window_metrics(self, body, counts_source, duration_s=3600):
        """Attach rolling-window veh/h, pcu/h and v/c from the window counts."""
        calculator = self.pcu_calculator
        if calculator is None:
            return
        for camera in body.get("cameras", []):
            name = camera.get("camera_name")
            if not calculator.capacity(name):
                continue
            source = counts_source.get(camera.get("camera_id"))
            counts = source.get("counts", []) if isinstance(source, dict) else []
            metrics = calculator.interval_metrics(name, counts, duration_s)
            camera["veh/h"] = metrics["veh/h"]
            camera["pcu/h"] = metrics["pcu/h"]
            camera["v/c"] = metrics["v/c"]

    def _add_latest_metrics(self, body, cameras, bounds, interval_seconds=900):
        """Attach the latest completed interval's veh/h, pcu/h and v/c."""
        calculator = self.pcu_calculator
        if calculator is None:
            return
        if not any(calculator.capacity(camera.get("camera_name"))
                   for camera in body.get("cameras", [])):
            return
        latest_bounds = _latest_interval_bounds(bounds, interval_seconds=interval_seconds)
        series = self.event_store.interval_counts(cameras, latest_bounds, interval_seconds)
        intervals = {item["camera_id"]: item["intervals"][0]
                     for item in series if item["intervals"]}
        for camera in body.get("cameras", []):
            if not calculator.capacity(camera.get("camera_name")):
                continue
            interval = intervals.get(camera.get("camera_id"))
            if interval is None:
                continue
            metrics = calculator.interval_metrics(camera.get("camera_name"),
                                                  interval["counts"], interval["duration_s"])
            camera["veh/h"] = metrics["veh/h"]
            camera["pcu/h"] = metrics["pcu/h"]
            camera["v/c"] = metrics["v/c"]

    def _add_intervals(self, body, cameras, bounds, interval_seconds):
        """Attach 15-minute buckets with veh/h, pcu/h and v/c."""
        calculator = self.pcu_calculator
        series = self.event_store.interval_counts(cameras, bounds, interval_seconds)
        intervals_by_camera = {item["camera_id"]: item["intervals"] for item in series}
        for camera in body.get("cameras", []):
            name = camera.get("camera_name")
            intervals = intervals_by_camera.get(camera.get("camera_id"), [])
            for interval in intervals:
                metrics = (calculator.interval_metrics(name, interval.get("counts", []),
                                                       interval["duration_s"])
                           if calculator is not None else
                           {"pcu": 0, "veh/h": 0, "pcu/h": 0, "v/c": None})
                interval["pcu"] = metrics["pcu"]
                interval["veh/h"] = metrics["veh/h"]
                interval["pcu/h"] = metrics["pcu/h"]
                if metrics["v/c"] is not None:
                    interval["v/c"] = metrics["v/c"]
                interval.pop("counts", None)
            camera["intervals"] = intervals

    def _lane_flow_summaries(self, start=None, end=None, now=None, ensure_devices=()):
        if start is not None or end is not None or now is None:
            return dahua_radar.lane_flow_summaries(
                self.dahua_folder, start=start, end=end, now=now,
                ensure_devices=ensure_devices,
                classification_dir=self.radar_classification_dir,
                pcu_calculator=self.pcu_calculator)
        cutoff = int(now.timestamp()) // 900
        key = (str(self.dahua_folder), str(self.radar_classification_dir), cutoff,
               tuple(sorted(str(item) for item in ensure_devices)), id(self.pcu_calculator))
        with _LANE_FLOW_CACHE_LOCK:
            cached = _LANE_FLOW_CACHE.get(key)
            if cached is not None:
                return cached
            summaries = dahua_radar.lane_flow_summaries(
                self.dahua_folder, now=now, ensure_devices=ensure_devices,
                classification_dir=self.radar_classification_dir,
                pcu_calculator=self.pcu_calculator)
            _LANE_FLOW_CACHE[key] = summaries
            while len(_LANE_FLOW_CACHE) > 4:
                _LANE_FLOW_CACHE.pop(next(iter(_LANE_FLOW_CACHE)))
            return summaries

    def _lane_flow_get(self, url):
        query = parse_qs(url.query, keep_blank_values=True, max_num_fields=10)
        if (set(query) - {"hour", "lane", "event_time", "start", "end"}
                or any(len(values) != 1 or not values[0] for values in query.values())):
            raise ValueError("查询参数无效")
        hour = query.get("hour", [None])[0]
        event_time = query.get("event_time", [None])[0]
        start = query.get("start", [None])[0]
        end = query.get("end", [None])[0]
        range_requested = start is not None or end is not None
        if range_requested:
            if start is None or end is None or hour is not None or event_time is not None:
                raise ValueError("查询参数无效")
        else:
            if hour is None and event_time is not None:
                parsed_time = dahua_radar.parse_timestamp(event_time)
                if parsed_time is None:
                    raise ValueError("查询参数无效")
                hour = parsed_time.strftime("%Y-%m-%d-%H")
        lane_raw = query.get("lane", [None])[0]
        lane = None
        if lane_raw is not None:
            if not lane_raw.isdigit() or int(lane_raw) <= 0:
                raise ValueError("查询参数无效")
            lane = int(lane_raw)
        events = dahua_radar.query_lane_flow(
            self.dahua_folder, hour=hour, lane=lane, event_time=event_time,
            start=start, end=end)
        if range_requested:
            return {"start": start, "end": end, "lane": lane,
                    "count": len(events), "events": events}
        return {"hour": hour, "lane": lane, "event_time": event_time,
                "count": len(events), "events": events}

    def _radar_events_get(self, url):
        query = parse_qs(url.query, keep_blank_values=True, max_num_fields=10)
        if (set(query) - {"hour", "event_type", "event_time", "start", "end"}
                or any(len(values) != 1 or not values[0] for values in query.values())):
            raise ValueError("查询参数无效")
        hour = query.get("hour", [None])[0]
        event_time = query.get("event_time", [None])[0]
        start = query.get("start", [None])[0]
        end = query.get("end", [None])[0]
        range_requested = start is not None or end is not None
        if range_requested:
            if start is None or end is None or hour is not None or event_time is not None:
                raise ValueError("查询参数无效")
            _range_bounds(query)
        else:
            if hour is None and event_time is not None:
                parsed_time = dahua_radar.parse_timestamp(event_time)
                if parsed_time is None:
                    raise ValueError("查询参数无效")
                hour = parsed_time.strftime("%Y-%m-%d-%H")
        event_type = dahua_radar.resolve_event_type(query.get("event_type", [None])[0])
        events, totals = dahua_radar.query_radar_events_with_counts(
            self.dahua_folder, hour=hour, event_type=event_type, event_time=event_time,
            start=start, end=end)
        if range_requested:
            return {"start": start, "end": end, "event_type": event_type,
                    "count": len(events), **totals, "events": events}
        return {"hour": hour, "event_type": event_type, "event_time": event_time,
                "count": len(events), **totals, "events": events}

    def _events_radar_get(self, query):
        if "start" in query or "end" in query:
            _range_bounds(query)
        hour = query.get("hour", [None])[0]
        event_time = query.get("event_time", [None])[0]
        start = query.get("start", [None])[0]
        end = query.get("end", [None])[0]
        range_requested = start is not None or end is not None
        if range_requested:
            if start is None or end is None or hour is not None or event_time is not None:
                raise ValueError("查询参数无效")
        elif hour is None and event_time is not None:
            parsed_time = dahua_radar.parse_timestamp(event_time)
            if parsed_time is None:
                raise ValueError("查询参数无效")
            hour = parsed_time.strftime("%Y-%m-%d-%H")
        all_time = not range_requested and hour is None
        event_type = dahua_radar.resolve_event_type(query.get("event_type", [None])[0])
        events, totals = dahua_radar.query_radar_events_with_counts(
            self.dahua_folder, hour=hour, event_type=event_type, event_time=event_time,
            start=start, end=end, all_time=all_time)
        body = {"event_type": event_type, "count": len(events), **totals, "events": events}
        generated_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        if all_time:
            body.update(scope="all_time", generated_at=generated_at)
        elif range_requested:
            body.update(scope="range", start=start, end=end,
                        window={"start": start, "end": end}, generated_at=generated_at)
        else:
            body.update(scope="hour", hour=hour, event_time=event_time)
        return body

    def _holo_objects_get(self, url):
        query = parse_qs(url.query, keep_blank_values=True, max_num_fields=10)
        if (set(query) - {"hour", "event_time", "start", "end"}
                or any(len(values) != 1 or not values[0] for values in query.values())):
            raise ValueError("查询参数无效")
        hour = query.get("hour", [None])[0]
        event_time = query.get("event_time", [None])[0]
        start = query.get("start", [None])[0]
        end = query.get("end", [None])[0]
        range_requested = start is not None or end is not None
        if range_requested:
            if start is None or end is None or hour is not None or event_time is not None:
                raise ValueError("查询参数无效")
        else:
            if hour is None and event_time is not None:
                parsed_time = dahua_radar.parse_timestamp(event_time)
                if parsed_time is None:
                    raise ValueError("查询参数无效")
                hour = parsed_time.strftime("%Y-%m-%d-%H")
        frames = dahua_radar.query_holo_objects(
            self.dahua_folder, hour=hour, event_time=event_time, start=start, end=end,
            classification_dir=self.radar_classification_dir)
        if range_requested:
            return {"start": start, "end": end, "count": len(frames), "events": frames}
        return {"hour": hour, "event_time": event_time,
                "count": len(frames), "events": frames}

    def _radar_image_get(self, url):
        try:
            query = parse_qs(url.query, keep_blank_values=True, max_num_fields=5)
            if (set(query) != {"hour", "sha256"}
                    or any(len(values) != 1 or not values[0] for values in query.values())):
                raise ValueError("查询参数无效")
            image, filename = radar_image.render(
                self.dahua_folder, query["hour"][0], query["sha256"][0])
        except ValueError:
            self._calibration_response(400, {"error": "查询参数无效"})
            return
        except LookupError:
            self._calibration_response(404, {"error": "图片不存在"})
            return
        except OSError:
            self._calibration_response(503, {"error": "查询数据暂时不可用"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(image)))
        self.send_header("Content-Disposition", f'inline; filename="{filename}"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(image)

    def traffic_get(self):
        url = urlsplit(self.path)
        if not url.path.startswith("/api/traffic/"):
            return False
        if url.path == "/api/traffic/radar-events/image":
            self._radar_image_get(url)
            return True
        status, body = 200, {}
        bounds = None
        try:
            if url.path == "/api/traffic/lane-flow":
                body = self._lane_flow_get(url)
            elif url.path == "/api/traffic/radar-events":
                body = self._radar_events_get(url)
            elif url.path == "/api/traffic/holo-objects":
                if not _HOLO_QUERY_SEMAPHORE.acquire(timeout=5):
                    status, body = 503, {"error": "查询服务繁忙，请稍后重试"}
                else:
                    try:
                        body = self._holo_objects_get(url)
                    finally:
                        _HOLO_QUERY_SEMAPHORE.release()
            elif url.path == "/api/traffic/events":
                query = parse_qs(url.query, keep_blank_values=True, max_num_fields=7)
                if any(len(v) != 1 for v in query.values()):
                    raise ValueError("查询参数无效")
                if set(query) & {"after", "limit", "camera_id"}:
                    if set(query) - {"after", "limit", "camera_id", "start", "end"}:
                        raise ValueError("查询参数无效")
                    bounds = _range_bounds(query)
                    if self.event_store is None:
                        status, body = 503, {"error": "车辆事件服务尚未启动"}
                    else:
                        after = int(query.get("after", ["0"])[0])
                        limit = int(query.get("limit", ["100"])[0])
                        if not 0 <= after <= 9223372036854775807 or not 1 <= limit <= 1000:
                            raise ValueError("after 必须为非负整数，limit 必须为 1 至 1000")
                        camera_id = query.get("camera_id", [None])[0]
                        if camera_id is not None and camera_id not in {
                                c.camera_id for c in self.traffic_cameras}:
                            status, body = 404, {"error": "摄像头不存在"}
                        else:
                            body = self.event_store.read(after, limit, camera_id, bounds)
                else:
                    if (set(query) - {"hour", "event_time", "start", "end", "event_type"}
                            or any(not values[0] for values in query.values())):
                        raise ValueError("查询参数无效")
                    body = self._events_radar_get(query)
            elif self.event_store is None:
                status, body = 503, {"error": "车辆事件服务尚未启动"}
            elif url.path == "/api/traffic/cameras":
                body = {"cameras": [camera.status() for camera in self.traffic_cameras]}
            elif url.path == "/api/traffic/counts":
                query = parse_qs(url.query, keep_blank_values=True, max_num_fields=7)
                if (set(query) - {"camera_id", "camera_name", "start", "end", "interval", "intervals"}
                        or any(len(v) != 1 for v in query.values())):
                    raise ValueError("查询参数无效")
                requested = [query.get(key, [None])[0] for key in ("interval", "intervals")]
                parsed = [_parse_interval(value) for value in requested if value is not None]
                if len(parsed) == 2 and parsed[0] != parsed[1]:
                    raise ValueError("查询参数无效")
                interval_requested = bool(parsed)
                interval_seconds = parsed[0] if parsed else 900
                bounds = _range_bounds(query)
                rolling_now = _utcnow() if bounds is None else None
                camera_id = query.get("camera_id", [None])[0]
                camera_name = query.get("camera_name", [None])[0]
                ensure_devices = []
                if camera_name is not None:
                    device_id = dahua_radar.lane_flow_device_for_camera_name(camera_name)
                    if device_id is not None:
                        ensure_devices.append(device_id)
                summaries = self._lane_flow_summaries(
                    start=bounds[0] if bounds else None,
                    end=bounds[1] if bounds else None,
                    now=rolling_now,
                    ensure_devices=ensure_devices)
                all_cameras, lane_mapping = dahua_radar.merge_lane_flow_cameras(
                    [(c.camera_id, c.name) for c in self.traffic_cameras], summaries)
                cameras = [
                    (cid, name) for cid, name in all_cameras
                    if (camera_id is None or cid == camera_id)
                    and (camera_name is None or name == camera_name)]
                if (camera_id is not None or camera_name is not None) and not cameras:
                    status, body = 404, {"error": "摄像头不存在"}
                else:
                    body = self.event_store.counts(cameras, bounds)
                    if bounds is None:
                        rolling_bounds = rolling_hour_bounds(rolling_now)
                        rolling_body = self.event_store.counts(cameras, rolling_bounds)
                        rolling_cameras = {item["camera_id"]: item
                                           for item in rolling_body.get("cameras", [])}
                        self._add_pcu(body, rolling_cameras)
                        self._add_window_metrics(body, rolling_cameras, 3600)
                    else:
                        self._add_pcu(body)
                        self._add_latest_metrics(body, cameras, bounds, interval_seconds)
                    if interval_requested:
                        interval_bounds = (bounds if bounds is not None else
                                           rolling_hour_bounds(rolling_now))
                        self._add_intervals(body, cameras, interval_bounds, interval_seconds)
                    dahua_radar.attach_lane_flow(body.get("cameras", []), summaries, lane_mapping)
            else:
                status, body = 404, {"error": "接口不存在"}
        except ValueError:
            status, body = 400, {"error": "查询参数无效"}
        except sqlite3.Error:
            status, body = 503, {"error": "事件存储暂时不可用"}
        except OSError:
            status, body = 503, {"error": "查询数据暂时不可用"}
        if status == 200 and bounds is not None:
            body.update(scope="range", window={key: query[key][0] for key in ("start", "end")},
                        generated_at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"))
        self._calibration_response(status, body)
        return True
