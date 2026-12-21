#!/usr/bin/env python3
"""Unit tests for production radar 2653 classifier core and API merge rules."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

from radar_classifier_core import (  # noqa: E402
    BypassClassifier, CLASS_NAMES, CleanDecision, MatchDetail, Prediction,
    PredictionBuffer, RULE_VERSION, box_area, clean_objects, device_box_area_px,
    find_prediction, iou, match_devices_to_prediction, parse_event_time,
    summarize, vote_eligible,
)

TZ = timezone(timedelta(hours=8))
T0 = datetime(2026, 12, 17, 12, 0, tzinfo=TZ).timestamp()


def rect(x=1000, y=1000, w=800, h=1000):
    return [x, y, x + w, y + h]


def make_obj(video_id, sensor, cls=9, box=None, object_type="Vehicle",
             radar_id=8, fusion_id=1, lane=1, car_type=9, speed=0):
    box = box or rect()
    bbox = dict(zip(("left", "top", "right", "bottom"), box))
    return {
        "objectId": video_id, "speed": speed, "objectType": object_type,
        "subObject": 1, "lane": lane, "roadwayNumber": 0,
        "sensorType": sensor, "fusionId": fusion_id, "radarId": radar_id,
        "carType": car_type, "bbox": bbox, "drivingDirections": ["", "", ""],
    }


def make_record(index, event_ms, objects, device="2653", channel=0,
                seq=None, sha=None, received_at=None):
    et = datetime.fromtimestamp((T0 + event_ms / 1000.0), tz=TZ).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    if received_at is None:
        received_at = datetime.fromtimestamp((T0 + event_ms / 1000.0 + 1.4), tz=timezone.utc).isoformat(timespec="milliseconds")
    rec = {
        "type": "holo", "source": "DHNSS", "deviceId": device, "channel": channel,
        "name": "VehicleInOut", "eventTime": et,
        "receivedAt": et,
        "received_at": received_at,
        "sequence": index if seq is None else seq,
        "frameSequence": index if seq is None else seq,
        "objectNum": len(objects), "objects": objects,
    }
    if sha is not None:
        rec["sha256"] = sha
    return rec


def process(classifier, record, preds=None, offset=0.0, read_wall=None):
    now = time.time()
    read_wall = now if read_wall is None else read_wall
    return classifier.process_record(
        record, read_wall=read_wall, read_perf=time.perf_counter() - 0.002,
        parse_perf=time.perf_counter() - 0.001, now_wall=now + 10.0,
        offset=offset, predictions=preds or [])


def fusion_and_radar(video_id, radar_id=8, box=None, cls=9, car_type=9):
    box = box or rect()
    return [make_obj(video_id, 5, cls=cls, box=box, radar_id=radar_id, fusion_id=99, car_type=car_type),
            make_obj(0, 3, cls=cls, box=box, radar_id=radar_id, fusion_id=0, car_type=car_type)]


def make_obj_id(video_id, sensor, cls=9, box=None, object_type="Vehicle",
                radar_id=8, fusion_id=1, lane=1, car_type=9, speed=0):
    obj = make_obj(video_id, sensor, cls=cls, box=box, object_type=object_type,
                   radar_id=radar_id, fusion_id=fusion_id, lane=lane,
                   car_type=car_type, speed=speed)
    return obj


def pred(index, ms, cls=None, box=None, conf=0.9, size=(1280, 720)):
    box = box or rect()
    b = tuple(v / 8192.0 for v in box)
    if cls is None:
        return Prediction(T0 + ms / 1000.0, f"pred-{index}", [], [], [], size[0], size[1])
    return Prediction(T0 + ms / 1000.0, f"pred-{index}", [b], [cls], [conf], size[0], size[1])


class TestAByVideoStateMachine(unittest.TestCase):
    def test_A02_rebind_R991(self):
        c = BypassClassifier()
        box = rect()
        # Confirm old bus V4649 on R991 at frames 200-201.
        for i, ms in ((200, 200 * 300), (201, 201 * 300)):
            rec = make_record(i, ms, [
                make_obj(4649, 5, cls=1, box=box, radar_id=991, fusion_id=1, car_type=1),
                make_obj(0, 3, cls=1, box=box, radar_id=991, fusion_id=0, lane=2, car_type=1),
            ])
            res = process(c, rec, [pred(i, ms, cls=1, box=box)])
        self.assertEqual(res.output_record["objects"][0]["aiClass"], "Franchised Bus")
        # Rebind R991 to new white car V4777; V4649 still present without radarId.
        for n in range(202, 209):
            rec = make_record(n, n * 300, [
                make_obj(4649, 5, cls=1, box=box, radar_id=0, fusion_id=1, car_type=1),
                make_obj(4777, 5, cls=8, box=box, radar_id=991, fusion_id=2, car_type=8),
                make_obj(0, 3, cls=8, box=box, radar_id=991, fusion_id=0, lane=2, car_type=8),
            ])
            res = process(c, rec)
            objs = res.output_record["objects"]
            v4649 = [o for o in objs if o["objectId"] == 4649][0]
            self.assertEqual(v4649["aiClass"], "Franchised Bus")
            r = [o for o in objs if o["radarId"] == 991]
            self.assertEqual(len(r), 2)
            self.assertTrue(all(o["aiClass"] != "Franchised Bus" for o in r))

    def test_A03_video_continues_without_radar(self):
        c = BypassClassifier()
        box = rect()
        for i, ms in ((207, 207 * 300), (208, 208 * 300)):
            rec = make_record(i, ms, fusion_and_radar(4777, 6, box, 8))
            res = process(c, rec, [pred(i, ms, cls=8, box=box)])
        for n in range(209, 224):
            ms = n * 300
            expected_rid = 0 if 210 <= n <= 216 else 6
            objs = [make_obj(4777, 5, cls=8, box=box, radar_id=expected_rid, fusion_id=1, car_type=8),
                    make_obj(0, 3, cls=8, box=box, radar_id=expected_rid,
                             fusion_id=0, lane=2, car_type=8)]
            rec = make_record(n, ms, objs)
            res = process(c, rec)
            o = [x for x in res.output_record["objects"] if x["sensorType"] == 5 and x["objectId"] == 4777][0]
            self.assertEqual(o["aiClass"], "Private Car")
            self.assertEqual(o["radarId"], expected_rid)

    def test_A04_no_five_second_expiry_and_review(self):
        c = BypassClassifier()
        box = rect()
        for i, ms in enumerate((0, 300)):
            rec = make_record(i, ms, fusion_and_radar(4637, 993, box, 5, car_type=5))
            res = process(c, rec, [pred(i, ms, cls=5, box=box)])
        # Track stays alive >5s via continuous overlapping observations (each <1s gap).
        for k in range(7):
            ms = 900 * (k + 1)
            rec = make_record(10 + k, ms, fusion_and_radar(4637, 993, box, 5, car_type=5))
            res = process(c, rec, [pred(10 + k, ms, cls=None)])
            o = res.output_record["objects"][0]
            self.assertEqual(o["aiClass"], "MGV")
            self.assertIn(o["aiStatus"], ("confirmed", "inherited"))
        # Strong LGV candidate with smaller box: 3 votes within 1s, area ratio < 1.
        small = rect(1000, 1000, 250, 300)
        for j, ms in enumerate((7000, 7200, 7400)):
            rec = make_record(30 + j, ms, fusion_and_radar(4637, 993, small, 5, car_type=5))
            res = process(c, rec, [pred(30 + j, ms, cls=3, box=small, conf=0.9)])
        o = res.output_record["objects"][0]
        self.assertEqual(o["aiClass"], "MGV")
        self.assertEqual(o["aiStatus"], "inherited")
        self.assertTrue(any(r["videoId"] == 4637 and r["candidate"] == "LGV" and r["areaRatio"] < 1
                            for r in c.stats["reviews"]))

    def test_A05_disagreement_not_ground_truth(self):
        # Real offline sample output/radar_2653_guard is not present on this server.
        # Synthetic check of the same documented rule: under 3 strong votes keeps
        # inherited Private Car and does not turn candidate into confirmed truth.
        c = BypassClassifier()
        box = rect()
        for i, ms in enumerate((0, 300)):
            rec = make_record(i, ms, fusion_and_radar(4839, 987, box, 8, car_type=9))
            res = process(c, rec, [pred(i, ms, cls=8, box=box)])
        for j, ms in enumerate((700, 900)):
            rec = make_record(10 + j, ms, fusion_and_radar(4839, 987, box, 8, car_type=9))
            res = process(c, rec, [pred(10 + j, ms, cls=10, box=box, conf=0.95)])
            self.assertEqual(res.output_record["objects"][0]["aiClass"], "Private Car")
            self.assertEqual(res.output_record["objects"][0]["aiStatus"], "inherited")

    def test_A06_distinct_frames(self):
        c = BypassClassifier()
        box = rect()
        seq = [
            (0, 8, "new"),
            (100, None, "reuse"),
            (300, 8, "new"),
        ]
        statuses = []
        preds = []
        for i, (ms, cls, mode) in enumerate(seq):
            rec = make_record(i, ms, fusion_and_radar(101, 8, box, 9))
            if mode != "reuse":
                preds = [pred(i, ms, cls=cls, box=box)]
            res = process(c, rec, preds)
            o = res.output_record["objects"][0]
            statuses.append(o["aiStatus"])
            if i < 2:
                self.assertEqual(o["carType"], 9)
            else:
                self.assertEqual(o["carType"], "Private Car")
                self.assertEqual(o["originalCarType"], 9)
        self.assertEqual(statuses, ["provisional", "provisional", "confirmed"])

    def test_A07_loss_and_timeout(self):
        c = BypassClassifier()
        box = rect()
        sequence = [
            (0, 8, "new"), (100, None, "reuse"), (300, 8, "new"),
            (500, None, "radar"), (1300, None, "new"), (2301, None, "new"),
        ]
        statuses = []
        for i, (ms, cls, mode) in enumerate(sequence):
            if mode == "radar":
                obs = [make_obj(0, 3, cls=8, box=box, radar_id=8, fusion_id=0, lane=2)]
            else:
                obs = fusion_and_radar(101, 8, box, 9)
            rec = make_record(i, ms, obs)
            pr = [pred(i, ms, cls=None)] if mode in ("radar", "new") and cls is None else [pred(i, ms, cls=cls, box=box)]
            # For reuse keep previous prediction available in buffer.
            if i > 0 and mode == "reuse":
                pr = [pred(0, 0, cls=8, box=box)]
            res = process(c, rec, pr)
            statuses.append(res.output_record["objects"][0]["aiStatus"])
        self.assertEqual(statuses[3:6], ["inherited", "inherited", "unknown"])

    def test_A08_jump_duplicate_video(self):
        c = BypassClassifier()
        box = rect()
        jump = rect(5000, 1000, 800, 1000)
        frames = [
            (0, 8, box, "new"), (100, None, box, "reuse"), (300, 8, box, "new"),
            (500, None, box, "radar"), (1300, None, box, "new"), (2301, None, box, "new"),
            (2500, 8, box, "new"), (2700, 8, box, "new"), (2900, 8, jump, "new"),
            (3100, 8, jump, "new"), (3300, None, box, "dupV"),
        ]
        statuses = []
        preds = []
        for i, (ms, cls, bx, mode) in enumerate(frames):
            if mode == "radar":
                obs = [make_obj(0, 3, cls=8, box=box, radar_id=8, fusion_id=0, lane=2)]
            elif mode == "dupV":
                obs = [make_obj(101, 5, cls=9, box=box, radar_id=8, fusion_id=1),
                       make_obj(0, 3, cls=9, box=box, radar_id=8, fusion_id=0, lane=2),
                       make_obj(101, 5, cls=9, box=box, radar_id=10, fusion_id=2)]
            else:
                obs = fusion_and_radar(101, 8, bx, 9)
            if mode == "reuse":
                pass
            elif cls is not None:
                preds = [pred(i, ms, cls=cls, box=bx)]
            else:
                preds = [pred(i, ms, cls=None)]
            rec = make_record(i, ms, obs)
            res = process(c, rec, preds)
            statuses.append(res.output_record["objects"][0]["aiStatus"])
        self.assertEqual(statuses[7:11], ["confirmed", "provisional", "confirmed", "unknown"])

    def test_A09_duplicate_radar(self):
        c = BypassClassifier()
        box = rect()
        # Build explicit prefix from A08 up to the dupR frame (index 12).
        frames = [
            (0, 8, rect(), "new"), (100, None, rect(), "reuse"), (300, 8, rect(), "new"),
            (500, None, rect(), "radar"), (1300, None, rect(), "new"), (2301, None, rect(), "new"),
            (2500, 8, rect(), "new"), (2700, 8, rect(), "new"),
            (2900, 8, rect(5000, 1000, 800, 1000), "new"),
            (3100, 8, rect(5000, 1000, 800, 1000), "new"),
            (3300, None, rect(), "dupV"), (3500, 8, rect(), "new"), (3700, 8, rect(), "dupR"),
        ]
        preds = []
        res = None
        for i, (ms, cls, bx, mode) in enumerate(frames):
            if mode == "radar":
                obs = [make_obj(0, 3, cls=8, box=bx, radar_id=8, fusion_id=0, lane=2)]
            elif mode == "dupV":
                obs = [make_obj(101, 5, cls=9, box=bx, radar_id=8, fusion_id=1),
                       make_obj(0, 3, cls=9, box=bx, radar_id=8, fusion_id=0, lane=2),
                       make_obj(101, 5, cls=9, box=bx, radar_id=10, fusion_id=2)]
            elif mode == "dupR":
                obs = [make_obj(101, 5, cls=9, box=bx, radar_id=8, fusion_id=1),
                       make_obj(0, 3, cls=9, box=bx, radar_id=8, fusion_id=0, lane=2),
                       make_obj(0, 3, cls=9, box=bx, radar_id=8, fusion_id=0, lane=2)]
            else:
                obs = fusion_and_radar(101, 8, bx, 9)
            if mode == "reuse":
                pass
            elif cls is not None:
                preds = [pred(i, ms, cls=cls, box=bx)]
            else:
                preds = [pred(i, ms, cls=None)]
            rec = make_record(i, ms, obs)
            res = process(c, rec, preds)
        v, *rs = res.output_record["objects"]
        self.assertEqual(v["aiStatus"], "confirmed")
        self.assertTrue(all(r["aiClass"] is None and r["carType"] == 9 for r in rs))

    def test_A10_reopen_and_reconfirm(self):
        c = BypassClassifier()
        box = rect()
        statuses = []
        res = None
        # Explicit sequence matching the pilot test (indices 11..17 matter).
        sequence = [
            (3500, 8, "normal"), (3700, 8, "normal"),
            (3900, 10, "normal"), (4100, 10, "normal"),
            (4300, 10, "normal"), (4500, 10, "normal"), (4700, 10, "normal"),
        ]
        preds = []
        for j, (ms, cls, _) in enumerate(sequence):
            i = j + 11
            rec = make_record(i, ms, fusion_and_radar(101, 8, box, 9))
            preds = [pred(i, ms, cls=cls, box=box, conf=0.9)]
            res = process(c, rec, preds)
            statuses.append(res.output_record["objects"][0]["aiStatus"])
            if ms == 4700:
                self.assertEqual(res.output_record["objects"][0]["carType"], "Van")
        self.assertEqual(statuses[0], "provisional")
        self.assertEqual(statuses[1], "confirmed")
        self.assertEqual(statuses[2:7], ["inherited", "inherited", "provisional", "provisional", "confirmed"])
        self.assertEqual(c.stats["counts"]["reopened"], 1)


class TestBCleaningBoundariesIsolation(unittest.TestCase):
    def test_B01_cleaning_and_indices(self):
        objects = [
            # lane 255 excluded
            make_obj(1, 5, box=rect(), lane=255),
            # exact zero-ID source duplicate (CSV-like)
            {"devc_id": 0, "devc_type": 2, "gmt_create": "t", "speed": 10, "lane": 1},
            {"devc_id": 2893, "devc_type": 5, "gmt_create": "t", "speed": 10, "lane": 1},
            # only speed differs: must keep zero row
            {"devc_id": 0, "devc_type": 2, "gmt_create": "t", "speed": 11, "lane": 1},
            # unmatched zero row: must keep
            {"devc_id": 0, "devc_type": 3, "gmt_create": "t2", "speed": 10, "lane": 1},
        ]
        decisions = clean_objects(objects)
        self.assertEqual([d.included for d in decisions], [False, False, True, True, True])
        self.assertEqual([d.reason for d in decisions], ["invalid_lane", "duplicate_source", None, None, None])
        # JSON approximate rule: video duplicate of fusion dropped from analysis.
        jobjs = [
            make_obj(7, 5, box=rect(), fusion_id=100),
            make_obj(7, 2, box=rect(), fusion_id=0),
            make_obj(8, 5, box=rect(), lane=255),
        ]
        jd = clean_objects(jobjs)
        self.assertEqual([d.included for d in jd], [True, False, False])
        self.assertEqual(jd[1].reason, "duplicate_source")
        # Original object order/count retained by the live output.
        c = BypassClassifier()
        rec = make_record(0, 0, jobjs)
        res = process(c, rec)
        self.assertEqual(len(res.output_record["objects"]), len(jobjs))
        self.assertEqual([o["objectId"] for o in res.output_record["objects"]], [7, 7, 8])
        self.assertEqual(res.output_record["objects"][2]["filterReason"], "invalid_lane")
        self.assertEqual(jobjs[0]["carType"], 9)  # input untouched

    def test_B02_time_boundaries(self):
        buffer = PredictionBuffer()
        p = pred(0, 1000, cls=8)
        buffer.add(p)
        preds = buffer.snapshot()
        T = T0 + 1.0
        self.assertIsNotNone(find_prediction(preds, T + 0.249, 0.0))
        self.assertIsNotNone(find_prediction(preds, T + 0.250, 0.0))
        self.assertIsNone(find_prediction(preds, T + 0.251, 0.0))
        self.assertIsNone(find_prediction(preds, T - 0.001, 0.0))

    @staticmethod
    def boxes_for_iou(target, frame=1000, w=200, h=200):
        shift = w * (1 - target) / (1 + target)
        dev = (200 / frame, 200 / frame, (200 + w) / frame, (200 + h) / frame)
        pr = ((200 + shift) / frame, 200 / frame, (200 + shift + w) / frame, (200 + h) / frame)
        return dev, pr

    def _pred_box(self, pr_box, conf=0.9, size=1000):
        return Prediction(T0, "p", [pr_box], [8], [conf], size, size)

    def test_B02_iou_boundary(self):
        for target, expected in ((0.49, False), (0.50, True)):
            dev, pr = self.boxes_for_iou(target)
            self.assertAlmostEqual(iou(dev, pr), target, places=4)
            p = self._pred_box(pr)
            m = match_devices_to_prediction([{"index": 0, "box": dev}], p)
            row = make_obj(1, 5, box=[v * 8192 for v in dev])
            self.assertEqual(vote_eligible(row, m.get(0), True), expected, msg=f"iou={target}")

    def test_B02_margin_boundary(self):
        dev = (0.2, 0.2, 0.4, 0.4)
        for competitor, expected in ((0.91, False), (0.90, True)):
            _, pr2 = self.boxes_for_iou(competitor)
            # Match box exact device (IoU 1.0).
            p = Prediction(T0, "p", [dev, pr2], [8, 8], [0.9, 0.9], 1000, 1000)
            # Normalize pr2 generated around 200..400 in same frame; dev is 200..400 /1000.
            m = match_devices_to_prediction([{"index": 0, "box": dev}], p)[0]
            self.assertAlmostEqual(m.margin, 1 - competitor, places=4)
            row = make_obj(1, 5, box=[v * 8192 for v in dev])
            self.assertEqual(vote_eligible(row, m, True), expected, msg=f"margin={m.margin}")

    def test_B02_conf_and_box_boundaries(self):
        dev = (0.2, 0.2, 0.4, 0.4)
        row = make_obj(1, 5, box=[v * 8192 for v in dev])
        for conf, expected in ((0.59, False), (0.60, True)):
            p = Prediction(T0, "p", [dev], [8], [conf], 1000, 1000)
            m = match_devices_to_prediction([{"index": 0, "box": dev}], p)[0]
            self.assertEqual(vote_eligible(row, m, True), expected, msg=f"conf={conf}")
        for w_px, h_px, expected in ((15, 24, False), (16, 24, True), (16, 23, False)):
            box = (200 / 1000, 200 / 1000, (200 + w_px) / 1000, (200 + h_px) / 1000)
            r = make_obj(1, 5, box=[v * 8192 for v in box])
            p = Prediction(T0, "p", [box], [8], [0.9], 1000, 1000)
            m = match_devices_to_prediction([{"index": 0, "box": box}], p)[0]
            self.assertEqual(vote_eligible(r, m, True), expected,
                             msg=f"box={w_px}x{h_px}")

    def test_B03_identity_isolation_and_restart_rollback(self):
        c = BypassClassifier()
        box = rect()
        # Confirm class on 2653/0.
        for i, ms in enumerate((0, 300)):
            rec = make_record(i, ms, fusion_and_radar(101, 8, box, 8, car_type=9))
            res = process(c, rec, [pred(i, ms, cls=8, box=box)])
        self.assertEqual(res.output_record["objects"][0]["aiClass"], "Private Car")
        # Same V/R on another device or channel starts independent.
        for dev, ch in (("9999", 0), ("2653", 1)):
            rec = make_record(100, 1000, fusion_and_radar(101, 8, box, 8, car_type=9),
                              device=dev, channel=ch)
            res = process(c, rec, [pred(100, 1000, cls=None)])
            self.assertEqual(res.output_record["objects"][0]["aiStatus"], "unknown")
            self.assertIsNone(res.output_record["objects"][0]["aiClass"])
        # Sequence rollback with later event time creates a new session and clears old track.
        rec_reset = make_record(1, 5000, [make_obj(101, 5, box=box, radar_id=8, fusion_id=1)],
                                seq=0)
        res = process(c, rec_reset, [pred(50, 5000, cls=None)])
        self.assertEqual(res.output_record["objects"][0]["aiStatus"], "unknown")
        self.assertEqual(res.output_record["bypass"]["session"], 1)
        # Late old packet (older eventTime, old sequence) must not change new state.
        late = make_record(10, 400, fusion_and_radar(101, 8, box, 8, car_type=9), seq=10)
        res_late = process(c, late, [pred(60, 400, cls=8, box=box, conf=0.9)])
        self.assertTrue(res_late.ignored_reason == "out_of_order" or res_late.duplicate)
        # New session remains unknown unless a fresh vote happens.
        rec2 = make_record(2, 5200, [make_obj(101, 5, box=box, radar_id=8, fusion_id=1)], seq=2)
        res2 = process(c, rec2, [pred(61, 5200, cls=None)])
        self.assertEqual(res2.output_record["objects"][0]["aiStatus"], "unknown")

    def test_B05_replay_idempotency(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            c = BypassClassifier(state_path=state)
            box = rect()
            rec0 = make_record(0, 0, fusion_and_radar(101, 8, box, 8, car_type=9), sha="sha-a")
            res1 = process(c, rec0, [pred(0, 0, cls=8, box=box)])
            self.assertFalse(res1.duplicate)
            res2 = process(c, rec0, [pred(0, 0, cls=8, box=box)])
            self.assertTrue(res2.duplicate)
            # Same sequence number but a different event (different time/content) processes.
            rec_new = make_record(0, 400, fusion_and_radar(101, 8, box, 8, car_type=9), sha="sha-b")
            res3 = process(c, rec_new, [pred(1, 400, cls=8, box=box)])
            self.assertFalse(res3.duplicate)
            self.assertFalse(res3.ignored_reason)
            c.save_state()
            # Restart bypass: old event must not pollute new process.
            c2 = BypassClassifier(state_path=state)
            res_old = process(c2, rec0, [pred(0, 0, cls=8, box=box)])
            self.assertTrue(res_old.duplicate)
            rec_later = make_record(1, 900, [make_obj(101, 5, box=box, radar_id=8, fusion_id=1)])
            res_later = process(c2, rec_later, [pred(2, 900, cls=None)])
            self.assertFalse(res_later.duplicate)
            self.assertEqual(res_later.output_record["objects"][0]["aiStatus"], "unknown")

    def test_delay_queue_policy(self):
        from radar_classifier import classification_delay_seconds
        self.assertEqual(classification_delay_seconds(None), 1.5)
        self.assertEqual(classification_delay_seconds(-1.3), 1.55)
        self.assertEqual(classification_delay_seconds(-1.4), 1.65)
        self.assertEqual(classification_delay_seconds(0.5), 0.0)
        self.assertEqual(classification_delay_seconds(-30.0), 5.0)

    def test_B06_model_class_consistency(self):
        classes = {int(k): v for k, v in json.loads((ROOT / "docker/models/classes.json").read_text()).items()}
        self.assertEqual(classes, CLASS_NAMES)
        self.assertEqual(len(classes), 12)
        try:
            from ultralytics import YOLO
            model = YOLO(str(ROOT / "docker/models/best.pt"))
            self.assertEqual({int(k): v for k, v in model.names.items()}, CLASS_NAMES)
        except ImportError:
            self.skipTest("ultralytics unavailable in test environment")

    def test_C02_C03_traceability_and_latency_fields(self):
        c = BypassClassifier()
        box = rect()
        objs = fusion_and_radar(101, 8, box, 8, car_type=9) + [
            make_obj(0, 3, object_type="Human", lane=255, box=box, radar_id=0, fusion_id=0),
            make_obj(777, 2, box=box, fusion_id=0),
        ]
        rec = make_record(
            0, 0, objs, received_at=datetime.fromtimestamp(T0 + 1.4, tz=timezone.utc).isoformat(timespec="milliseconds"))
        res = process(c, rec, [pred(0, 0, cls=8, box=box)], read_wall=T0 + 1.45)
        out = res.output_record["objects"]
        self.assertEqual(len(out), len(objs))
        self.assertEqual([o["objectId"] for o in out], [o["objectId"] for o in objs])
        for o in out:
            self.assertTrue(o["aiStatus"] in ("unknown", "provisional", "confirmed", "inherited")
                            or o.get("filterReason"))
            self.assertIn("carTypeReplaced", o)
        self.assertEqual(len(res.latency_rows), len(objs))
        for row in res.latency_rows:
            self.assertGreaterEqual(row["latency_ms_parse_to_replace"], 0)
            self.assertGreaterEqual(row["latency_ms_read_to_replace"], 0)
            self.assertIsNotNone(row["latency_ms_ingest_to_replace"])
        # Input record was not mutated.
        self.assertEqual(rec["objects"][0]["carType"], 9)
        self.assertNotIn("aiStatus", rec["objects"][0])
        summary = summarize([r["latency_ms_parse_to_replace"] for r in res.latency_rows])
        self.assertEqual(summary["count"], len(objs))
        self.assertIsNotNone(summary["p95"])


class TestB04BackpressureAndBounds(unittest.TestCase):
    def test_prediction_buffer_bounded(self):
        buffer = PredictionBuffer(retention_s=1.0)
        for i in range(30):
            buffer.add(pred(i, i * 200, cls=8))
        snap = buffer.snapshot()
        self.assertLessEqual(len(snap), 6)
        self.assertTrue(all(p.raw_time >= snap[-1].raw_time - 1.0 for p in snap))

    def test_missing_video_does_not_block_holo_processing(self):
        c = BypassClassifier()
        box = rect()
        statuses = []
        for i in range(4):
            rec = make_record(i, i * 300, fusion_and_radar(101, 8, box, 8, car_type=9))
            res = process(c, rec, [])
            self.assertFalse(res.duplicate)
            self.assertEqual(len(res.output_record["objects"]), 2)
            statuses.append(res.output_record["objects"][0]["aiStatus"])
        self.assertTrue(all(s == "unknown" for s in statuses))

    def test_missing_holo_root_returns_no_lines(self):
        from radar_classifier import newest_holo_file, HoloTailer
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "missing"
            root.mkdir()
            self.assertIsNone(newest_holo_file(root))
            tailer = HoloTailer(root, start_at_end=True)
            self.assertEqual(tailer.read_lines(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
