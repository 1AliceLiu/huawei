"""Real-time holo carType bypass: matching, state machine, cleaning, latency helpers.

Reference: debug_sum/2026-12-17/2653-vehicle-classification.md
All functions operate on in-memory copies; they never write to production data.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import time
from typing import Any, Optional

TZ_HK = timezone(timedelta(hours=8))
SENSOR_VIDEO = 2
SENSOR_RADAR = 3
SENSOR_FUSION = 5

CLASS_NAMES = {
    0: "Coach", 1: "Franchised Bus", 2: "HGV", 3: "LGV", 4: "Light Bus",
    5: "MGV", 6: "Motorcycle", 7: "PLB GMB", 8: "Private Car", 9: "Taxi",
    10: "Van", 11: "Container",
}

MAX_PAIR_AGE_S = 0.25
MIN_MATCH_BOX_PX = 12.0
MIN_CANDIDATE_CONF = 0.25
MIN_MATCH_IOU = 0.30
MIN_VOTE_IOU = 0.50
MIN_VOTE_MARGIN = 0.10
MIN_VOTE_CONF = 0.60
MIN_VOTE_BOX_W = 16.0
MIN_VOTE_BOX_H = 24.0
MIN_STRONG_CONF = 0.80
STRONG_VOTES_REQUIRED = 3
STRONG_WINDOW_S = 1.0
TRACK_TIMEOUT_S = 1.0
CONFIRM_WINDOW_S = 1.0
RULE_VERSION = "2653-live-bypass-20261217"


def parse_time(value: Any, default_tz: timezone = TZ_HK) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        # Device timestamps in milliseconds if large.
        return v / 1000.0 if v > 1e11 else v
    text = str(value).strip()
    if not text:
        return None
    # Normalize common Dahua formats: 2026/12/17 17:41:18.481
    text = text.replace("/", "-")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt.timestamp()


def parse_event_time(value: Any) -> float:
    ts = parse_time(value, TZ_HK)
    if ts is None:
        raise ValueError(f"invalid eventTime: {value!r}")
    return ts


def box_from_object(obj: dict) -> Optional[tuple[float, float, float, float]]:
    bbox = obj.get("bbox")
    if not isinstance(bbox, dict):
        return None
    try:
        left = float(bbox.get("left", 0)) / 8192.0
        top = float(bbox.get("top", 0)) / 8192.0
        right = float(bbox.get("right", 0)) / 8192.0
        bottom = float(bbox.get("bottom", 0)) / 8192.0
    except (TypeError, ValueError):
        return None
    if right < left or bottom < top:
        return None
    return (left, top, right, bottom)


def valid_box(box: Optional[tuple[float, float, float, float]]) -> bool:
    if box is None:
        return False
    return box[2] > box[0] and box[3] > box[1]


def box_area(box: tuple[float, float, float, float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    union = box_area(a) + box_area(b) - inter
    return inter / union if union > 0 else 0.0


def boxes_overlap(a: tuple[float, float, float, float],
                  b: tuple[float, float, float, float]) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


@dataclass
class Prediction:
    raw_time: float
    frame_id: str
    boxes: list[tuple[float, float, float, float]]  # normalized 0..1
    classes: list[int]
    confidences: list[float]
    width: int
    height: int


class PredictionBuffer:
    """Thread-safe bounded store of live video prediction frames."""

    def __init__(self, retention_s: float = 60.0):
        self.retention_s = retention_s
        self.items: list[Prediction] = []
        import threading
        self.lock = threading.Lock()

    def add(self, pred: Prediction):
        with self.lock:
            self.items.append(pred)
            self.items.sort(key=lambda p: p.raw_time)
            cutoff = pred.raw_time - self.retention_s
            self.items = [p for p in self.items if p.raw_time >= cutoff]

    def snapshot(self) -> list[Prediction]:
        with self.lock:
            return list(self.items)


def find_prediction(predictions: list[Prediction], event_ts: float, offset: float,
                    max_age: float = MAX_PAIR_AGE_S,
                    now_wall: Optional[float] = None) -> Optional[Prediction]:
    """Nearest prediction at or before event_ts (after offset), age <= max_age."""
    best = None
    best_time = -math.inf
    for pred in predictions:
        if now_wall is not None and pred.raw_time > now_wall + 1e-3:
            continue
        aligned = pred.raw_time + offset
        if aligned > event_ts + 1e-9:
            continue
        age = event_ts - aligned
        if age > max_age + 1e-9:
            continue
        if aligned > best_time or (aligned == best_time and best is not None and pred.raw_time > best.raw_time):
            best, best_time = pred, aligned
    return best


@dataclass
class MatchDetail:
    dev_index: int
    pred_index: int
    match_iou: float
    margin: float
    class_id: int
    confidence: float
    device_box_px: tuple[float, float]
    pred_box_px: tuple[float, float]
    margin_detail: dict = field(default_factory=dict)


def device_box_px(box: tuple[float, float, float, float],
                  width: int, height: int) -> tuple[float, float]:
    return ((box[2] - box[0]) * width, (box[3] - box[1]) * height)


def match_devices_to_prediction(device_entries: list[dict], pred: Prediction) -> dict[int, MatchDetail]:
    """One-to-one greedy IoU matching between fusion vehicle boxes and a prediction frame.

    device_entries: [{'index': obj_index, 'box': normalized tuple}, ...]
    """
    width, height = pred.width, pred.height
    # Candidate prediction boxes.
    pred_candidates = []
    for pi, (box, conf) in enumerate(zip(pred.boxes, pred.confidences)):
        if conf < MIN_CANDIDATE_CONF - 1e-12:
            continue
        pw, ph = device_box_px(box, width, height)
        if pw < MIN_MATCH_BOX_PX - 1e-9 or ph < MIN_MATCH_BOX_PX - 1e-9:
            continue
        pred_candidates.append((pi, box, conf))

    dev_candidates = []
    for entry in device_entries:
        box = entry.get("box")
        if not valid_box(box):
            continue
        dw, dh = device_box_px(box, width, height)
        if dw < MIN_MATCH_BOX_PX - 1e-9 or dh < MIN_MATCH_BOX_PX - 1e-9:
            continue
        dev_candidates.append((entry["index"], box))

    pair_ious: dict[tuple[int, int], float] = {}
    pairs = []
    for di, dbox in dev_candidates:
        for pi, pbox, conf in pred_candidates:
            value = iou(dbox, pbox)
            pair_ious[(di, pi)] = value
            if value >= MIN_MATCH_IOU - 1e-12:
                pairs.append((value, di, pi, conf))
    pairs.sort(key=lambda item: (-item[0], item[1], item[2]))
    used_dev: set[int] = set()
    used_pred: set[int] = set()
    result: dict[int, MatchDetail] = {}
    dev_map = {entry["index"]: entry["box"] for entry in device_entries if valid_box(entry.get("box"))}
    pred_map = {pi: box for pi, box, _ in pred_candidates}
    pred_conf = {pi: conf for pi, _, conf in pred_candidates}
    for value, di, pi, conf in pairs:
        if di in used_dev or pi in used_pred:
            continue
        used_dev.add(di)
        used_pred.add(pi)
        # Margin against strongest competing box on either side.
        other_dev = [iou(dev_map[di], pbox) for pj, pbox in pred_map.items() if pj != pi]
        other_pred = [iou(dev_box, pred_map[pi]) for dj, dev_box in dev_map.items() if dj != di]
        competitor = max(other_dev + other_pred + [0.0])
        margin = value - competitor
        dw, dh = device_box_px(dev_map[di], width, height)
        pw, ph = device_box_px(pred_map[pi], width, height)
        result[di] = MatchDetail(
            dev_index=di, pred_index=pi, match_iou=value, margin=margin,
            class_id=int(pred.classes[pi]), confidence=float(pred_conf[pi]),
            device_box_px=(dw, dh), pred_box_px=(pw, ph),
            margin_detail={"competitor_iou": competitor},
        )
    return result


def vote_eligible(row: dict, match: Optional[MatchDetail], video_unique: bool) -> bool:
    if not video_unique:
        return False
    if int(row.get("sensorType", -1)) != SENSOR_FUSION:
        return False
    if row.get("objectType") != "Vehicle":
        return False
    vid = row.get("objectId")
    if not isinstance(vid, int) or vid <= 0:
        return False
    if match is None:
        return False
    if match.match_iou < MIN_VOTE_IOU - 1e-12:
        return False
    if match.margin < MIN_VOTE_MARGIN - 1e-12:
        return False
    if match.confidence < MIN_VOTE_CONF - 1e-12:
        return False
    if match.device_box_px[0] < MIN_VOTE_BOX_W - 1e-9:
        return False
    if match.device_box_px[1] < MIN_VOTE_BOX_H - 1e-9:
        return False
    return True


@dataclass
class CleanDecision:
    index: int
    included: bool
    reason: Optional[str] = None


def clean_objects(objects: list[dict]) -> list[CleanDecision]:
    """Analysis-copy cleaning; original indices and objects are never changed."""
    decisions = {i: CleanDecision(i, True, None) for i in range(len(objects))}
    for i, obj in enumerate(objects):
        if not isinstance(obj, dict):
            decisions[i] = CleanDecision(i, False, "invalid_object")
            continue
        lane = obj.get("lane") if "lane" in obj else obj.get("lane_id")
        if lane in (255, "255"):
            decisions[i] = CleanDecision(i, False, "invalid_lane")

    has_devc = any(isinstance(o, dict) and "devc_id" in o for o in objects)
    if has_devc:
        # CSV-like rule: remove only devc_id=0 rows with a matching nonzero different-source row.
        for i, obj in enumerate(objects):
            if not decisions[i].included:
                continue
            did = obj.get("devc_id")
            if did not in (0, "0", None):
                continue
            for j, other in enumerate(objects):
                if i == j or j >= len(objects) or not decisions[j].included or not isinstance(other, dict):
                    continue
                odid = other.get("devc_id")
                if odid in (0, "0", None):
                    continue
                if obj.get("devc_type") == other.get("devc_type"):
                    continue
                keys = (set(obj) | set(other)) - {"devc_id", "devc_type"}
                if all(obj.get(k) == other.get(k) for k in keys):
                    decisions[i] = CleanDecision(i, False, "duplicate_source")
                    break
    else:
        # JSON approximate rule from the manual: drop video duplicate paired with fusion,
        # using fusionId/sensorType approximation and exact equality of all other fields.
        for i, obj in enumerate(objects):
            if not decisions[i].included or int(obj.get("sensorType", -1)) != SENSOR_VIDEO:
                continue
            for j, other in enumerate(objects):
                if i == j or j >= len(objects) or not decisions[j].included or not isinstance(other, dict):
                    continue
                if int(other.get("sensorType", -1)) != SENSOR_FUSION:
                    continue
                if not obj.get("objectId") or obj.get("objectId") != other.get("objectId"):
                    continue
                keys = (set(obj) | set(other)) - {"sensorType", "fusionId"}
                if all(obj.get(k) == other.get(k) for k in keys):
                    decisions[i] = CleanDecision(i, False, "duplicate_source")
                    break
    return [decisions[i] for i in range(len(objects))]


@dataclass
class TrackState:
    video_id: int
    status: str = "unknown"
    ai_class: Optional[str] = None
    confidence: Optional[float] = None
    provisional_class: Optional[str] = None
    vote_times: list[float] = field(default_factory=list)
    last_vote_pred_key: Optional[str] = None
    locked: bool = False
    confirmed_area: Optional[float] = None
    last_observed_time: Optional[float] = None
    last_box: Optional[tuple[float, float, float, float]] = None
    strong_class: Optional[str] = None
    strong_votes: list[tuple[float, str]] = field(default_factory=list)
    reopen_count: int = 0


@dataclass
class StreamState:
    session_generation: int = 0
    last_sequence: Optional[int] = None
    last_event_ts: Optional[float] = None
    tracks: dict[int, TrackState] = field(default_factory=dict)
    radar_map: dict[int, dict] = field(default_factory=dict)

    def reset_session(self, keep_generation: bool = False):
        if not keep_generation:
            self.session_generation += 1
        self.tracks.clear()
        self.radar_map.clear()
        self.last_sequence = None
        self.last_event_ts = None


@dataclass
class ProcessResult:
    output_record: Optional[dict]
    latency_rows: list[dict]
    frame_meta: dict
    duplicate: bool = False
    ignored_reason: Optional[str] = None


class BypassClassifier:
    """Stateful video-first classifier with radar association and latency annotations."""

    def __init__(self, class_names: Optional[dict[int, str]] = None,
                 state_path: Optional[Path] = None, max_seen: int = 50000):
        self.class_names = dict(class_names or CLASS_NAMES)
        self.streams: dict[tuple[str, int], StreamState] = {}
        self.seen_keys: OrderedDict[str, None] = OrderedDict()
        self.max_seen = max_seen
        self.state_path = Path(state_path) if state_path else None
        self.stats = {
            "counts": {"reopened": 0, "reviews": 0, "duplicates_ignored": 0,
                       "out_of_order_ignored": 0, "sessions": 0},
            "reviews": [],
        }
        self._seen_device_meta: dict[str, dict] = {}
        if self.state_path and self.state_path.exists():
            self._load_state()

    def _stream_key(self, device: str, channel: int) -> tuple[str, int]:
        return (str(device), int(channel))

    def _load_state(self):
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for key in data.get("seen", []):
            self.seen_keys[str(key)] = None
        self._seen_device_meta = data.get("devices", {}) or {}
        for key, meta in self._seen_device_meta.items():
            device, _, channel = key.rpartition("|")
            stream = self.streams.setdefault(self._stream_key(device, channel),
                                             StreamState())
            stream.session_generation = int(meta.get("generation", 0))
            stream.last_sequence = meta.get("last_sequence")
            stream.last_event_ts = meta.get("last_event_ts")
            self.stats["counts"]["sessions"] = max(self.stats["counts"]["sessions"],
                                                   stream.session_generation)

    def save_state(self):
        if not self.state_path:
            return
        devices = {}
        for stream_key, stream in self.streams.items():
            devices[f"{stream_key[0]}|{stream_key[1]}"] = {
                "generation": stream.session_generation,
                "last_sequence": stream.last_sequence,
                "last_event_ts": stream.last_event_ts,
            }
        data = {"seen": list(self.seen_keys.keys())[-self.max_seen:], "devices": devices}
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.state_path)

    def _remember(self, key: str):
        self.seen_keys[key] = None
        while len(self.seen_keys) > self.max_seen:
            self.seen_keys.popitem(last=False)

    def _event_key(self, record: dict) -> str:
        digest = record.get("sha256")
        if not digest:
            canonical = {
                "deviceId": record.get("deviceId"), "channel": record.get("channel"),
                "sequence": record.get("sequence"), "frameSequence": record.get("frameSequence"),
                "eventTime": record.get("eventTime"), "objects": record.get("objects", []),
            }
            digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False,
                                               separators=(",", ":")).encode()).hexdigest()
        return "|".join(str(x) for x in (
            record.get("deviceId"), record.get("channel"), record.get("sequence"),
            record.get("frameSequence"), record.get("eventTime"), digest))

    @staticmethod
    def _reset_track(track: TrackState):
        track.status = "unknown"
        track.ai_class = None
        track.confidence = None
        track.provisional_class = None
        track.vote_times = []
        track.last_vote_pred_key = None
        track.locked = False
        track.confirmed_area = None
        track.strong_class = None
        track.strong_votes = []

    def _apply_frame_evidence(self, track: TrackState, row: dict, match: Optional[MatchDetail],
                              pred: Optional[Prediction], event_ts: float,
                              video_unique: bool, device_area: float,
                              reviews: list[dict]) -> dict:
        """Apply one frame of video evidence to a track; return output state."""
        eligible = vote_eligible(row, match, video_unique)
        pred_key = f"{pred.frame_id}" if pred is not None else None
        confidence = match.confidence if (eligible and match is not None) else None
        class_name = None
        if eligible and match is not None:
            class_name = self.class_names.get(match.class_id)

        new_vote = False
        if eligible and pred_key is not None and pred_key != track.last_vote_pred_key:
            new_vote = True
            track.last_vote_pred_key = pred_key

        if track.locked:
            # First, default status is inherited unless current same-class vote confirms it.
            if new_vote and class_name == track.ai_class:
                track.strong_class = None
                track.strong_votes = []
                track.status = "confirmed"
                track.confidence = confidence
                return {"aiStatus": "confirmed", "aiClass": track.ai_class,
                        "aiConfidence": confidence, "aiSource": "video_track"}
            if new_vote and class_name and class_name != track.ai_class:
                # Strong counter-evidence accumulation (only conf >= 0.80 contributes).
                if confidence is not None and confidence >= MIN_STRONG_CONF - 1e-12:
                    if track.strong_class != class_name:
                        track.strong_class = class_name
                        track.strong_votes = []
                    track.strong_votes = [
                        (t, k) for t, k in track.strong_votes
                        if event_ts - t <= STRONG_WINDOW_S + 1e-9
                    ]
                    if all(k != pred_key for _, k in track.strong_votes):
                        track.strong_votes.append((event_ts, pred_key))
                    if len(track.strong_votes) >= STRONG_VOTES_REQUIRED:
                        ratio = (device_area / track.confirmed_area
                                 if track.confirmed_area and track.confirmed_area > 0 else 1.0)
                        if ratio < 1.0:
                            reviews.append({
                                "videoId": track.video_id, "eventTime": event_ts,
                                "lockedClass": track.ai_class, "candidate": class_name,
                                "areaRatio": ratio, "confidence": confidence,
                                "predictionFrame": pred_key,
                            })
                            self.stats["counts"]["reviews"] = len(reviews)
                            track.strong_class = None
                            track.strong_votes = []
                        else:
                            # Unlock; current strong vote is not counted as first provisional vote.
                            track.locked = False
                            track.reopen_count += 1
                            self.stats["counts"]["reopened"] += 1
                            track.ai_class = class_name
                            track.provisional_class = class_name
                            track.vote_times = []
                            track.strong_class = None
                            track.strong_votes = []
                            track.confirmed_area = None
                            track.status = "provisional"
                            track.confidence = confidence
                            return {"aiStatus": "provisional", "aiClass": class_name,
                                    "aiConfidence": confidence, "aiSource": "video_track"}
                else:
                    # Valid vote that is not strong interrupts counter-evidence accumulation.
                    track.strong_class = None
                    track.strong_votes = []
            elif not new_vote and eligible:
                # Same prediction frame reused: valid current match, but not a new vote.
                pass
            track.status = "inherited"
            track.confidence = None
            return {"aiStatus": "inherited", "aiClass": track.ai_class,
                    "aiConfidence": None, "aiSource": "video_track"}

        # Unlocked (unknown / provisional) path.
        if new_vote and class_name:
            if track.status == "provisional" and track.provisional_class == class_name:
                previous = track.vote_times[-1] if track.vote_times else None
                if previous is not None and event_ts - track.vote_times[0] <= CONFIRM_WINDOW_S + 1e-9:
                    track.vote_times.append(event_ts)
                    track.ai_class = class_name
                    track.provisional_class = class_name
                    track.locked = True
                    track.status = "confirmed"
                    track.confirmed_area = device_area
                    track.confidence = confidence
                    track.strong_class = None
                    track.strong_votes = []
                    return {"aiStatus": "confirmed", "aiClass": class_name,
                            "aiConfidence": confidence, "aiSource": "video_track"}
                # Too late: restart provisional window with this vote.
                track.vote_times = [event_ts]
                track.provisional_class = class_name
                track.ai_class = class_name
                track.status = "provisional"
                track.confidence = confidence
                return {"aiStatus": "provisional", "aiClass": class_name,
                        "aiConfidence": confidence, "aiSource": "video_track"}
            if track.status == "provisional" and track.provisional_class != class_name:
                track.vote_times = [event_ts]
                track.provisional_class = class_name
                track.ai_class = class_name
                track.status = "provisional"
                track.confidence = confidence
                return {"aiStatus": "provisional", "aiClass": class_name,
                        "aiConfidence": confidence, "aiSource": "video_track"}
            # Unknown -> first reliable vote -> provisional.
            track.vote_times = [event_ts]
            track.provisional_class = class_name
            track.ai_class = class_name
            track.status = "provisional"
            track.confidence = confidence
            return {"aiStatus": "provisional", "aiClass": class_name,
                    "aiConfidence": confidence, "aiSource": "video_track"}

        # No new vote on this frame.
        if track.status == "provisional" and track.provisional_class:
            track.ai_class = track.provisional_class
            track.confidence = None
            return {"aiStatus": "provisional", "aiClass": track.provisional_class,
                    "aiConfidence": None, "aiSource": "video_track"}
        track.status = "unknown"
        track.ai_class = None
        track.confidence = None
        return {"aiStatus": "unknown", "aiClass": None,
                "aiConfidence": None, "aiSource": None}

    def process_record(self, record: dict, *, read_wall: float, read_perf: float,
                       parse_perf: float, now_wall: Optional[float] = None,
                       offset: Optional[float] = 0.0,
                       predictions: Optional[list[Prediction]] = None,
                       state_save: bool = False) -> ProcessResult:
        event_ts = parse_event_time(record.get("eventTime"))
        device = str(record.get("deviceId", ""))
        channel = int(record.get("channel", 0))
        stream_key = self._stream_key(device, channel)
        event_key = self._event_key(record)
        if event_key in self.seen_keys:
            self.stats["counts"]["duplicates_ignored"] += 1
            return ProcessResult(None, [], {"duplicate": True}, duplicate=True)

        stream = self.streams.setdefault(stream_key, StreamState())
        seq = record.get("sequence", record.get("frameSequence"))
        try:
            seq = int(seq) if seq is not None else None
        except (TypeError, ValueError):
            seq = None
        if stream.last_event_ts is not None:
            if event_ts < stream.last_event_ts - 1e-6:
                self.stats["counts"]["out_of_order_ignored"] += 1
                self._remember(event_key)
                return ProcessResult(None, [], {"ignored": "out_of_order"},
                                     ignored_reason="out_of_order")
            if (seq is not None and stream.last_sequence is not None
                    and seq < stream.last_sequence):
                if event_ts > stream.last_event_ts + 1e-6:
                    stream.reset_session(keep_generation=False)
                    self.stats["counts"]["sessions"] = max(self.stats["counts"]["sessions"],
                                                           stream.session_generation)
                else:
                    self.stats["counts"]["out_of_order_ignored"] += 1
                    self._remember(event_key)
                    return ProcessResult(None, [], {"ignored": "sequence_rollback_late"},
                                         ignored_reason="sequence_rollback_late")
        stream.last_sequence = seq
        stream.last_event_ts = event_ts
        # Bound long-running memory: prune tracks/radar bindings idle over 10 s.
        for vid, track in list(stream.tracks.items()):
            if track.last_observed_time is not None and event_ts - track.last_observed_time > 10.0:
                stream.tracks.pop(vid, None)
        for rid, binding in list(stream.radar_map.items()):
            last_seen = binding.get("last_seen")
            if isinstance(last_seen, (int, float)) and event_ts - last_seen > 10.0:
                stream.radar_map.pop(rid, None)

        objects = record.get("objects") if isinstance(record.get("objects"), list) else []
        clean_decisions = clean_objects(objects)
        excluded = {d.index: d.reason for d in clean_decisions if not d.included}
        # Frame-level duplicate video ID conflict clears those tracks.
        fusion_vehicle_rows = []
        for i, obj in enumerate(objects):
            if i in excluded or not isinstance(obj, dict):
                continue
            if int(obj.get("sensorType", -1)) == SENSOR_FUSION and obj.get("objectType") == "Vehicle":
                fusion_vehicle_rows.append((i, obj))
        video_counts: dict[int, int] = {}
        for _, obj in fusion_vehicle_rows:
            vid = obj.get("objectId")
            if isinstance(vid, int) and vid > 0:
                video_counts[vid] = video_counts.get(vid, 0) + 1
        duplicate_video_ids = {vid for vid, count in video_counts.items() if count > 1}
        for vid in duplicate_video_ids:
            stream.tracks.pop(vid, None)

        # Freeze time alignment using prediction available at/before now_wall.
        preds = predictions or []
        pred = (find_prediction(preds, event_ts, offset, now_wall=now_wall)
                if offset is not None else None)
        fusion_entries = []
        for i, obj in fusion_vehicle_rows:
            box = box_from_object(obj)
            if valid_box(box) and obj.get("objectId") not in duplicate_video_ids:
                fusion_entries.append({"index": i, "box": box})
        matches = match_devices_to_prediction(fusion_entries, pred) if pred is not None else {}

        video_results: dict[int, dict] = {}
        output_objects: list[dict] = [dict(o) if isinstance(o, dict) else o for o in objects]
        decisions_by_index: list[dict] = [{} for _ in objects]

        # Update tracks and record per-video classification result.
        for i, obj in fusion_vehicle_rows:
            vid = obj.get("objectId")
            box = box_from_object(obj)
            if not isinstance(vid, int) or vid <= 0:
                excluded[i] = "invalid_video_id"
                continue
            if vid in duplicate_video_ids:
                excluded[i] = "duplicate_video_id"
                continue
            if i in excluded:
                continue
            track = stream.tracks.get(vid)
            if track is not None:
                if track.last_observed_time is not None and event_ts - track.last_observed_time > TRACK_TIMEOUT_S + 1e-6:
                    track = None
                elif track.last_box is not None and box is not None and not boxes_overlap(track.last_box, box):
                    track = None
                if track is None:
                    stream.tracks.pop(vid, None)
            if track is None:
                track = TrackState(video_id=vid)
                stream.tracks[vid] = track
            if valid_box(box):
                track.last_observed_time = event_ts
                track.last_box = box
            match = matches.get(i)
            area = device_box_area_px(box, pred.width, pred.height) if (box and pred) else 0.0
            result_state = self._apply_frame_evidence(
                track, obj, match, pred, event_ts, video_counts.get(vid, 0) == 1,
                area, self.stats["reviews"])
            result_state["aiVideoId"] = vid
            result_state["track"] = track
            video_results[vid] = result_state

        # Radar association maps.
        fusion_radar_counts: dict[int, int] = {}
        fusion_radar_video: dict[int, int] = {}
        for i, obj in fusion_vehicle_rows:
            if i in excluded:
                continue
            rid = obj.get("radarId")
            vid = obj.get("objectId")
            if isinstance(rid, int) and rid > 0:
                fusion_radar_counts[rid] = fusion_radar_counts.get(rid, 0) + 1
                if isinstance(vid, int) and vid > 0 and vid not in duplicate_video_ids:
                    fusion_radar_video[rid] = vid
        pure_radar_counts: dict[int, int] = {}
        for i, obj in enumerate(objects):
            if i in excluded or not isinstance(obj, dict):
                continue
            if int(obj.get("sensorType", -1)) == SENSOR_RADAR and obj.get("objectType") == "Vehicle":
                rid = obj.get("radarId")
                if isinstance(rid, int) and rid > 0:
                    pure_radar_counts[rid] = pure_radar_counts.get(rid, 0) + 1
        valid_assoc: dict[int, int] = {}
        for rid, count in fusion_radar_counts.items():
            if count != 1:
                if count > 1:
                    stream.radar_map.pop(rid, None)
                continue
            if pure_radar_counts.get(rid, 0) > 1:
                stream.radar_map.pop(rid, None)
                continue
            vid = fusion_radar_video.get(rid)
            if not isinstance(vid, int) or vid <= 0:
                stream.radar_map.pop(rid, None)
                continue
            track = stream.tracks.get(vid)
            if track is None:
                stream.radar_map.pop(rid, None)
                continue
            valid_assoc[rid] = vid
            stream.radar_map[rid] = {"video_id": vid, "last_seen": event_ts}

        # Assemble per-object decisions.
        present_fusion_videos = {obj.get("objectId") for _, obj in fusion_vehicle_rows
                                 if isinstance(obj.get("objectId"), int)}
        for i, obj in enumerate(objects):
            if not isinstance(obj, dict):
                decisions_by_index[i] = {"aiStatus": "unknown", "aiClass": None,
                                         "filterReason": "invalid_object"}
                continue
            sensor = int(obj.get("sensorType", -1))
            object_type = obj.get("objectType")
            vid = obj.get("objectId")
            rid = obj.get("radarId")
            decision = None
            if i in excluded:
                if excluded[i] == "duplicate_video_id":
                    if sensor == SENSOR_FUSION and object_type == "Vehicle":
                        decision = {"aiStatus": "unknown", "aiClass": None,
                                    "aiSource": None, "aiVideoId": vid,
                                    "filterReason": "duplicate_video_id"}
                if decision is None:
                    decision = {"aiStatus": "unknown", "aiClass": None,
                                "aiSource": None, "aiVideoId": vid,
                                "filterReason": excluded[i]}
            elif sensor == SENSOR_FUSION and object_type == "Vehicle" and isinstance(vid, int) and vid > 0:
                if vid in video_results:
                    res = video_results[vid]
                    decision = {"aiStatus": res["aiStatus"], "aiClass": res["aiClass"],
                                "aiConfidence": res.get("aiConfidence"),
                                "aiSource": res["aiSource"], "aiVideoId": vid,
                                "filterReason": None}
                else:
                    decision = {"aiStatus": "unknown", "aiClass": None,
                                "aiSource": None, "aiVideoId": vid,
                                "filterReason": "no_video_result"}
            elif sensor == SENSOR_RADAR and object_type == "Vehicle" and isinstance(rid, int) and rid > 0:
                if rid in valid_assoc:
                    av = valid_assoc[rid]
                    res = video_results.get(av)
                    if res is not None and res["aiClass"] is not None:
                        decision = {"aiStatus": res["aiStatus"], "aiClass": res["aiClass"],
                                    "aiConfidence": None, "aiSource": "radar_association",
                                    "aiVideoId": av, "filterReason": None}
                    else:
                        decision = {"aiStatus": "unknown", "aiClass": None,
                                    "aiSource": "radar_association", "aiVideoId": av,
                                    "filterReason": None}
                elif pure_radar_counts.get(rid, 0) == 1 and fusion_radar_counts.get(rid, 0) == 0:
                    binding = stream.radar_map.get(rid)
                    if binding and isinstance(binding.get("video_id"), int):
                        av = binding["video_id"]
                        track = stream.tracks.get(av)
                        cache_valid = (
                            track is not None and track.ai_class is not None
                            and track.last_observed_time is not None
                            and event_ts - track.last_observed_time <= TRACK_TIMEOUT_S + 1e-6
                            and track.status in ("confirmed", "inherited")
                            and av not in present_fusion_videos
                        )
                        if cache_valid:
                            decision = {"aiStatus": "inherited", "aiClass": track.ai_class,
                                        "aiConfidence": None, "aiSource": "radar_short_transfer",
                                        "aiVideoId": av, "filterReason": None}
                    if decision is None:
                        decision = {"aiStatus": "unknown", "aiClass": None,
                                    "aiSource": "radar_association", "aiVideoId": binding.get("video_id") if binding else None,
                                    "filterReason": "no_valid_radar_cache"}
                else:
                    if pure_radar_counts.get(rid, 0) > 1:
                        stream.radar_map.pop(rid, None)
                    decision = {"aiStatus": "unknown", "aiClass": None,
                                "aiSource": None, "aiVideoId": None,
                                "filterReason": "radar_conflict" if pure_radar_counts.get(rid, 0) > 1 else None}
            elif sensor in (SENSOR_VIDEO, SENSOR_FUSION, SENSOR_RADAR) and object_type != "Vehicle":
                decision = {"aiStatus": "unknown", "aiClass": None, "aiSource": None,
                            "aiVideoId": vid, "filterReason": "non_vehicle"}
            elif sensor == SENSOR_VIDEO:
                decision = {"aiStatus": "unknown", "aiClass": None, "aiSource": None,
                            "aiVideoId": vid, "filterReason": "video_source_not_voted"}
            else:
                decision = {"aiStatus": "unknown", "aiClass": None, "aiSource": None,
                            "aiVideoId": vid, "filterReason": "unclassified_source"}
            decisions_by_index[i] = decision

        latency_rows = []
        for i, obj in enumerate(objects):
            t_start = time.perf_counter()
            if not isinstance(obj, dict):
                latency_rows.append({"object_index": i, "error": "invalid_object"})
                continue
            decision = decisions_by_index[i]
            original_car_type = obj.get("carType")
            ai_status = decision.get("aiStatus", "unknown")
            ai_class = decision.get("aiClass")
            replace = ai_status in ("confirmed", "inherited") and ai_class is not None
            out_obj = output_objects[i]
            out_obj["originalCarType"] = original_car_type
            out_obj["aiClass"] = ai_class
            out_obj["aiStatus"] = ai_status
            out_obj["aiVideoId"] = decision.get("aiVideoId")
            out_obj["aiConfidence"] = decision.get("aiConfidence")
            out_obj["aiSource"] = decision.get("aiSource")
            if decision.get("filterReason"):
                out_obj["filterReason"] = decision["filterReason"]
            else:
                out_obj.pop("filterReason", None)
            if replace:
                out_obj["carType"] = ai_class
            out_obj["carTypeReplaced"] = replace
            t_end = time.perf_counter()
            # Latency from after-record-parse to each object's replacement decision.
            process_ms = (t_end - parse_perf) * 1000.0
            object_ms = (t_end - t_start) * 1000.0
            read_ms = (t_end - read_perf) * 1000.0
            read_epoch = read_wall + (t_end - read_perf)
            received_epoch = parse_time(record.get("received_at")) or parse_time(record.get("receivedAt"))
            ingest_ms = (read_epoch - received_epoch) * 1000.0 if received_epoch else None
            out_obj["bypassProcessMs"] = round(process_ms, 4)
            latency_rows.append({
                "eventTime": record.get("eventTime"),
                "sequence": record.get("sequence"),
                "frameSequence": record.get("frameSequence"),
                "deviceId": device, "channel": channel,
                "session": stream.session_generation,
                "object_index": i,
                "objectId": obj.get("objectId"),
                "sensorType": obj.get("sensorType"),
                "objectType": obj.get("objectType"),
                "radarId": obj.get("radarId"), "fusionId": obj.get("fusionId"),
                "originalCarType": original_car_type,
                "carType": out_obj.get("carType"),
                "carTypeReplaced": replace,
                "aiStatus": ai_status, "aiClass": ai_class,
                "filterReason": decision.get("filterReason"),
                "aiVideoId": decision.get("aiVideoId"),
                "latency_ms_parse_to_replace": round(process_ms, 4),
                "latency_ms_object_process": round(object_ms, 4),
                "latency_ms_read_to_replace": round(read_ms, 4),
                "latency_ms_ingest_to_replace": round(ingest_ms, 3) if ingest_ms is not None else None,
                "read_epoch": read_epoch,
            })

        output_record = dict(record)
        output_record["objects"] = output_objects
        output_record["bypass"] = {
            "ruleVersion": RULE_VERSION,
            "session": stream.session_generation,
            "offset": offset,
            "predictionFrame": pred.frame_id if pred is not None else None,
            "predictionAlignedTime": (pred.raw_time + offset) if (pred is not None and offset is not None) else None,
            "predictionAgeMs": ((event_ts - (pred.raw_time + offset)) * 1000.0) if (pred is not None and offset is not None) else None,
            "inputObjectCount": len(objects),
            "outputObjectCount": len(output_objects),
            "readEpoch": read_wall,
            "processedEpoch": time.time(),
        }
        self._remember(event_key)
        self.stats["counts"]["sessions"] = max(self.stats["counts"]["sessions"],
                                               stream.session_generation)
        if state_save:
            self.save_state()
        frame_meta = {
            "duplicate": False, "eventTime": record.get("eventTime"), "event_ts": event_ts,
            "predictionFrame": pred.frame_id if pred is not None else None,
            "predictionAgeMs": ((event_ts - (pred.raw_time + offset)) * 1000.0) if (pred is not None and offset is not None) else None,
            "inputObjectCount": len(objects), "outputObjectCount": len(output_objects),
        }
        return ProcessResult(output_record, latency_rows, frame_meta)


def device_box_area_px(box: tuple[float, float, float, float],
                       width: int, height: int) -> float:
    w = max(0.0, box[2] - box[0]) * width
    h = max(0.0, box[3] - box[1]) * height
    return w * h


def summarize(values: list[float]) -> dict:
    import statistics
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return {"count": 0, "min": None, "p50": None, "p90": None, "p95": None,
                "p99": None, "max": None, "mean": None}
    def pct(p):
        if len(vals) == 1:
            return vals[0]
        k = (len(vals) - 1) * p
        f = math.floor(k)
        c = math.ceil(k)
        if f == c:
            return vals[int(k)]
        return vals[f] + (vals[c] - vals[f]) * (k - f)
    return {
        "count": len(vals), "min": vals[0], "p50": pct(0.50), "p90": pct(0.90),
        "p95": pct(0.95), "p99": pct(0.99), "max": vals[-1],
        "mean": statistics.fmean(vals),
    }


def calibrate_offset(holo_samples: list[tuple[float, list[tuple[float, float, float, float]]]],
                     predictions: list[Prediction], *, min_offset: float = -30.0,
                     max_offset: float = 3.0, step: float = 0.1, max_age: float = 0.5) -> dict:
    """Estimate wall-to-device time offset from recent paired data (past only)."""
    if not holo_samples or not predictions:
        return {"offset": 0.0, "score": 0.0, "matched_boxes": 0, "samples": len(holo_samples)}
    import bisect
    sorted_preds = sorted(predictions, key=lambda p: p.raw_time)
    pred_times = [p.raw_time for p in sorted_preds]
    offsets = []
    v = min_offset
    while v <= max_offset + 1e-9:
        offsets.append(round(v, 3))
        v += step
    best = None
    for offset in offsets:
        score = 0.0
        matched_boxes = 0
        for event_ts, boxes in holo_samples:
            target_raw = event_ts - offset
            pi = bisect.bisect_right(pred_times, target_raw + 1e-9) - 1
            if pi < 0:
                continue
            pred = sorted_preds[pi]
            if event_ts - (pred.raw_time + offset) > max_age + 1e-9:
                continue
            for dbox in boxes:
                best_iou = max((iou(dbox, pbox) for pbox in pred.boxes), default=0.0)
                if best_iou >= MIN_MATCH_IOU:
                    matched_boxes += 1
                    score += best_iou - MIN_MATCH_IOU + 0.05
        if best is None or score > best["score"]:
            best = {"offset": offset, "score": round(score, 3),
                    "matched_boxes": matched_boxes, "samples": len(holo_samples)}
    return best or {"offset": 0.0, "score": 0.0, "matched_boxes": 0, "samples": len(holo_samples)}
