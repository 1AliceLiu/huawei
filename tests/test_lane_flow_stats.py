import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import dahua_radar
from pcu import PcuCalculator
from region_calibration import CalibrationStore
from realtime_web import MJPEGHandler, serve
from scripts.receive_traffic_counts import core_snapshot
from traffic_api import EventStore, TrafficCamera
from traffic_push import CountsPublisher

NAMES = {0: "Car"}


def lane_state(number, **values):
    state = {
        "lane": number, "vehicles": 0, "averageSpeed": 0.0, "averageLength": 0.0,
        "timeOccupyRatio": 0.0, "spaceOccupyRatio": 0.0, "spaceHeadway": 0.0,
        "timeHeadway": 0.0, "density": 0.0, "jamStateName": "通畅",
    }
    state.update(values)
    return state


def lane_flow_record(event_time, states, device_id="2653"):
    return {
        "source": "DHNSS", "deviceId": device_id, "channel": 0,
        "eventName": "交通流量统计", "eventTypeString": "trafficFlowState",
        "event": {"eventName": "交通流量统计", "eventTime": event_time, "flowStates": states},
    }


def write_hour(root, hour, records):
    path = root / hour[:10] / f"raw-events-{hour}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in records) + "\n",
                    encoding="utf-8")


def holo_object(object_id, lane, car_type=1, sensor_type=5):
    return {
        "objectId": object_id, "objectType": "Vehicle", "sensorType": sensor_type,
        "lane": lane - 1, "roadwayNumber": lane, "carType": car_type,
    }


def holo_record(event_time, objects, sequence, device_id="2653"):
    return {
        "type": "holo", "source": "DHNSS", "deviceId": device_id, "channel": 0,
        "name": "VehicleInOut", "eventTime": event_time, "sequence": sequence,
        "frameSequence": sequence, "objects": objects,
    }


def write_holo_hour(root, hour, records):
    path = root / hour[:10] / f"holo-events-{hour}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in records) + "\n",
                    encoding="utf-8")


def write_classifications(root, hour, entries):
    path = root / hour[:10] / f"holo-classification-{hour}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in entries) + "\n",
                    encoding="utf-8")


def classification_entry(device_id, event_time, sequence, object_index, car_type, **extra):
    return {
        "deviceId": device_id, "channel": 0, "eventTime": event_time,
        "sequence": sequence, "frameSequence": sequence, "object_index": object_index,
        "carType": car_type, "carTypeReplaced": True, **extra,
    }


def write_pcu_fixture(root, classification):
    records = [
        holo_record("2026-12-16 15:05:00.000", [
            holo_object(101, 1, 1),
            holo_object(101, 1, 1, sensor_type=2),
            holo_object(102, 1, 3),
            holo_object(103, 2, 1),
        ], 1),
        holo_record("2026-12-16 15:05:00.300", [
            holo_object(101, 1, 1),
            holo_object(101, 1, 1, sensor_type=2),
            holo_object(102, 1, 3),
            holo_object(103, 2, 1),
        ], 2),
        holo_record("2026-12-16 15:16:00.000", [
            holo_object(104, 1, 3),
        ], 3),
    ]
    write_holo_hour(root, "2026-12-16-15", records)
    entries = []
    for sequence, event_time in ((1, "2026-12-16 15:05:00.000"), (2, "2026-12-16 15:05:00.300")):
        entries.extend([
            classification_entry("2653", event_time, sequence, 0, "Private Car"),
            classification_entry("2653", event_time, sequence, 2, "Franchised Bus"),
            classification_entry("2653", event_time, sequence, 3, "LGV"),
        ])
    entries.append(classification_entry("2653", "2026-12-16 15:16:00.000", 3, 0, "LGV"))
    write_classifications(classification, "2026-12-16-15", entries)


class LaneFlowSummaryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name) / "dahua-radar"
        write_hour(self.root, "2026-12-16-15", [
            lane_flow_record("2026/12/16 15:00:27", [
                lane_state(1, vehicles=1, averageSpeed=40.0, averageLength=6.0,
                           spaceOccupyRatio=10.0, jamStateName="通畅"),
                lane_state(2, jamStateName="拥堵"),
            ]),
            lane_flow_record("2026/12/16 15:16:27", [
                lane_state(1, vehicles=3, averageSpeed=60.0, averageLength=30.0,
                           spaceOccupyRatio=20.0, jamStateName="拥堵"),
                lane_state(2, jamStateName="拥堵"),
            ]),
        ])

    def test_hourly_summary_names_device_radar1_and_uses_weighted_metrics(self):
        summaries = dahua_radar.lane_flow_summaries(
            self.root, start="2026-12-16T15:00:00+08:00", end="2026-12-16T16:00:00+08:00")
        self.assertEqual(list(summaries), ["2653"])
        summary = summaries["2653"]
        self.assertEqual((summary["device_id"], summary["camera_name"]), ("2653", "radar1"))
        hour = summary["hours"][0]
        self.assertEqual(list(hour), ["hour", "start", "end", "lanes"])
        self.assertEqual((hour["hour"], hour["start"], hour["end"]),
                         ("2026-12-16-15", "2026-12-16T15:00:00+08:00",
                          "2026-12-16T16:00:00+08:00"))
        self.assertEqual(hour["lanes"]["lane1"], {
            "veh": 4, "pcu": 0, "averageSpeed": 55.0, "averageLength": 9.0,
            "spaceOccupyRatio": 15.0, "jamStateName": "拥堵",
        })
        self.assertEqual(hour["lanes"]["lane2"]["jamStateName"], "拥堵")
        self.assertEqual(list(hour["lanes"]), ["lane1", "lane2"])

    def test_hourly_summary_lanes_follow_source_lane_numbers(self):
        write_hour(self.root, "2026-12-16-16", [
            lane_flow_record("2026/12/16 16:00:27", [
                lane_state(1, vehicles=1, averageSpeed=30.0),
                lane_state(5, vehicles=2, averageSpeed=50.0, averageLength=12.0,
                           spaceOccupyRatio=8.0, jamStateName="拥堵"),
            ]),
        ])
        summaries = dahua_radar.lane_flow_summaries(
            self.root, start="2026-12-16T16:00:00+08:00", end="2026-12-16T17:00:00+08:00")
        lanes = summaries["2653"]["hours"][0]["lanes"]
        self.assertEqual(list(lanes), ["lane1", "lane5"])
        self.assertEqual(lanes["lane5"], {
            "veh": 2, "pcu": 0, "averageSpeed": 50.0, "averageLength": 6.0,
            "spaceOccupyRatio": 8.0, "jamStateName": "拥堵",
        })

    def test_default_window_stops_at_latest_15m_boundary(self):
        summaries = dahua_radar.lane_flow_summaries(
            self.root, now="2026-12-16T15:20:00+08:00")
        hour = summaries["2653"]["hours"][0]
        self.assertEqual((hour["start"], hour["end"]),
                         ("2026-12-16T14:15:00+08:00", "2026-12-16T15:15:00+08:00"))
        self.assertEqual(hour["lanes"]["lane1"]["averageSpeed"], 40.0)
        self.assertEqual(hour["lanes"]["lane1"]["averageLength"], 6.0)
        self.assertEqual(hour["lanes"]["lane1"]["jamStateName"], "通畅")

    def test_default_window_rolls_past_hour_across_clock_hours(self):
        classification = Path(self.folder.name) / "radar_classification"
        write_pcu_fixture(self.root, classification)
        write_hour(self.root, "2026-12-16-14", [
            lane_flow_record("2026/12/16 14:10:27", [
                lane_state(1, vehicles=9, averageSpeed=10.0)]),
            lane_flow_record("2026/12/16 14:50:27", [
                lane_state(1, vehicles=2, averageSpeed=50.0, averageLength=12.0),
                lane_state(2, vehicles=1, averageSpeed=30.0)]),
        ])
        write_holo_hour(self.root, "2026-12-16-14", [
            holo_record("2026-12-16 14:10:00.000", [holo_object(201, 1, 1)], 10),
            holo_record("2026-12-16 14:50:00.000", [holo_object(202, 1, 1)], 11),
        ])
        write_classifications(classification, "2026-12-16-14", [
            classification_entry("2653", "2026-12-16 14:10:00.000", 10, 0, "HGV"),
            classification_entry("2653", "2026-12-16 14:50:00.000", 11, 0, "Private Car"),
        ])
        summaries = dahua_radar.lane_flow_summaries(
            self.root, now="2026-12-16T15:20:00+08:00",
            classification_dir=classification)
        hour = summaries["2653"]["hours"][0]
        self.assertEqual((hour["start"], hour["end"]),
                         ("2026-12-16T14:15:00+08:00", "2026-12-16T15:15:00+08:00"))
        lane1, lane2 = hour["lanes"]["lane1"], hour["lanes"]["lane2"]
        self.assertEqual((lane1["veh"], lane1["pcu"], lane1["averageSpeed"]),
                         (3, 5, 46.667))
        self.assertEqual((lane2["veh"], lane2["pcu"]), (1, 2))

    def test_range_clips_partial_hours_and_keeps_empty_hours(self):
        summaries = dahua_radar.lane_flow_summaries(
            self.root, start="2026-12-16T15:10:00+08:00", end="2026-12-16T17:00:00+08:00")
        hours = summaries["2653"]["hours"]
        self.assertEqual([h["hour"] for h in hours], ["2026-12-16-15", "2026-12-16-16"])
        self.assertEqual((hours[0]["start"], hours[0]["end"]),
                         ("2026-12-16T15:10:00+08:00", "2026-12-16T16:00:00+08:00"))
        self.assertEqual(hours[0]["lanes"]["lane1"]["averageSpeed"], 60.0)
        self.assertEqual(hours[0]["lanes"]["lane1"]["averageLength"], 10.0)
        self.assertEqual(hours[1]["lanes"]["lane1"]["jamStateName"], "未知")
        self.assertEqual(hours[1]["start"], "2026-12-16T16:00:00+08:00")

    def test_hourly_pcu_uses_classified_holo_tracks_per_lane_and_15m_window(self):
        classification = Path(self.folder.name) / "radar_classification"
        write_pcu_fixture(self.root, classification)
        summaries = dahua_radar.lane_flow_summaries(
            self.root, now="2026-12-16T15:20:00+08:00",
            classification_dir=classification)
        hour = summaries["2653"]["hours"][0]
        self.assertEqual((hour["start"], hour["end"], hour["lanes"]["lane1"]["veh"],
                          hour["lanes"]["lane1"]["pcu"], hour["lanes"]["lane2"]["pcu"]),
                         ("2026-12-16T14:15:00+08:00", "2026-12-16T15:15:00+08:00",
                          1, 4, 2))
        summaries = dahua_radar.lane_flow_summaries(
            self.root, now="2026-12-16T15:35:00+08:00",
            classification_dir=classification)
        hour = summaries["2653"]["hours"][0]
        self.assertEqual((hour["end"], hour["lanes"]["lane1"]["veh"],
                          hour["lanes"]["lane1"]["pcu"], hour["lanes"]["lane2"]["pcu"]),
                         ("2026-12-16T15:30:00+08:00", 4, 5, 2))
        summaries = dahua_radar.lane_flow_summaries(
            self.root, start="2026-12-16T15:00:00+08:00", end="2026-12-16T16:00:00+08:00",
            classification_dir=classification)
        hour = summaries["2653"]["hours"][0]
        self.assertEqual((hour["lanes"]["lane1"]["veh"], hour["lanes"]["lane1"]["pcu"]),
                         (4, 5))

    def test_fast_holo_parsers_match_canonical_records_and_fall_back(self):
        payload = {
            "type": "holo", "source": "DHNSS", "deviceId": "2653", "channel": 0,
            "name": "VehicleInOut", "eventTime": "2026-12-17 19:00:00.100",
            "sequence": 77, "frameSequence": 77, "objectNum": 1,
            "objects": [{
                "objectId": 101, "speed": 2, "objectType": "Vehicle", "subObject": 0,
                "lane": 0, "roadwayNumber": 2, "sensorType": 5, "fusionId": 9,
                "radarId": 0, "drivingDirections": ["", "", ""], "plateNumber": "",
                "plateColor": "", "carColor": "", "longitude": 114.0, "latitude": 22.5,
                "carType": 1, "bbox": {"left": 0, "top": 0, "right": 0, "bottom": 0},
            }],
        }
        raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        parsed = dahua_radar._fast_holo_payload(raw)
        self.assertIsNotNone(parsed)
        device_id, channel, event_time, frame_sequence, objects = parsed
        self.assertEqual((device_id, channel, event_time, frame_sequence),
                         ("2653", 0, "2026-12-17 19:00:00.100", 77))
        self.assertEqual(objects, [(101, "Vehicle", 2, 0, None)])

        legacy = json.dumps({"type": "holo", "name": "VehicleInOut", "deviceId": "2653",
                             "eventTime": "2026-12-17 19:00:00.100", "objects": []}).encode()
        self.assertIsNone(dahua_radar._fast_holo_payload(legacy))

        entry = {
            "deviceId": "2653", "channel": 0, "eventTime": "2026-12-17 19:00:00.100",
            "sequence": 77, "frameSequence": 77, "object_index": 0, "objectId": 101,
            "originalCarType": 1, "carType": "Taxi", "carTypeReplaced": True,
        }
        raw = (json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        self.assertEqual(dahua_radar._fast_classification_row(raw),
                         (("2653", 0, "77", "2026-12-17 19:00:00.100"), 0,
                          {"carType": "Taxi", "originalCarType": 1}))

    def test_lane_flow_query_by_camera_name_and_range(self):
        classification = Path(self.folder.name) / "radar_classification"
        write_pcu_fixture(self.root, classification)
        self.store = EventStore(Path(self.folder.name) / "events.sqlite3", NAMES)
        self.addCleanup(self.store.close)
        calibrations = CalibrationStore(Path(self.folder.name) / "regions.json")
        radar = TrafficCamera("radar-id", "Radar_Vision_2653_sub", calibrations, self.store)
        other = TrafficCamera("other-id", "T2751", calibrations, self.store)
        pcu = PcuCalculator(log=lambda *_: None)
        query = urlencode({"camera_name": "radar1", "start": "2026-12-16T15:00:00+08:00",
                           "end": "2026-12-16T16:00:00+08:00"})
        with patch.object(MJPEGHandler, "event_store", self.store), \
                patch.object(MJPEGHandler, "pcu_calculator", pcu), \
                patch.object(MJPEGHandler, "traffic_cameras", [radar, other]), \
                patch.object(MJPEGHandler, "dahua_folder", self.root), \
                patch.object(MJPEGHandler, "radar_classification_dir", classification):
            server = serve("127.0.0.1", 0)
            try:
                connection = http.client.HTTPConnection(*server.server_address, timeout=5)
                connection.request("GET", "/api/traffic/counts?" + query)
                response = connection.getresponse()
                body = json.loads(response.read())
                connection.close()
                self.assertEqual(response.status, 200)
                self.assertEqual(len(body["cameras"]), 1)
                camera = body["cameras"][0]
                self.assertEqual((camera["camera_id"], camera["camera_name"]),
                                 ("radar-id", "radar1"))
                self.assertEqual(camera["laneFlow"]["device_id"], "2653")
                hour = camera["laneFlow"]["hours"][0]
                self.assertEqual(hour["lanes"]["lane1"]["averageSpeed"], 55.0)
                self.assertEqual((hour["lanes"]["lane1"]["veh"], hour["lanes"]["lane1"]["pcu"],
                                  hour["lanes"]["lane2"]["pcu"]), (4, 5, 2))
                for path in ("/api/traffic/counts?" + urlencode({"camera_name": "missing"}),
                             "/api/traffic/counts?" + urlencode({"camera_name": "missing",
                                                                 "start": "2026-12-16T15:00:00+08:00",
                                                                 "end": "2026-12-16T16:00:00+08:00"})):
                    connection = http.client.HTTPConnection(*server.server_address, timeout=5)
                    connection.request("GET", path)
                    response = connection.getresponse()
                    response.read()
                    connection.close()
                    self.assertEqual(response.status, 404)
            finally:
                server.shutdown()
                server.server_close()

class LaneFlowPushTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name) / "dahua-radar"
        write_hour(self.root, "2026-12-16-15", [
            lane_flow_record("2026/12/16 15:00:27", [
                lane_state(1, vehicles=1, averageSpeed=40.0, averageLength=6.0,
                           spaceOccupyRatio=10.0)]),
            lane_flow_record("2026/12/16 15:16:27", [
                lane_state(1, vehicles=3, averageSpeed=60.0, averageLength=30.0,
                           spaceOccupyRatio=20.0)]),
        ])
        self.classification = Path(self.folder.name) / "radar_classification"
        write_pcu_fixture(self.root, self.classification)
        self.store = EventStore(Path(self.folder.name) / "events.sqlite3", NAMES)
        self.addCleanup(self.store.close)
        self.requests = []
        test = self

        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                test.requests.append(json.loads(body))
                self.send_response(201)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/counts"

    def test_push_includes_hourly_lane_stats_and_refreshes_every_15m(self):
        publisher = CountsPublisher(
            self.store, [], self.url, threading.Event(), dahua_folder=self.root,
            classification_dir=self.classification)
        self.assertTrue(publisher.publish_once(now="2026-12-16T15:20:00+08:00"))
        camera = self.requests[-1]["cameras"][0]
        self.assertEqual(camera["camera_name"], "radar1")
        hour = camera["laneFlow"]["hours"][0]
        self.assertEqual(hour["end"], "2026-12-16T15:15:00+08:00")
        self.assertEqual(hour["lanes"]["lane1"]["averageSpeed"], 40.0)
        self.assertEqual((hour["lanes"]["lane1"]["veh"], hour["lanes"]["lane1"]["pcu"]), (1, 4))
        self.assertFalse(publisher.publish_once(now="2026-12-16T15:29:00+08:00"))
        self.assertTrue(publisher.publish_once(now="2026-12-16T15:30:00+08:00"))
        camera = self.requests[-1]["cameras"][0]
        hour = camera["laneFlow"]["hours"][0]
        self.assertEqual(hour["end"], "2026-12-16T15:30:00+08:00")
        self.assertEqual(hour["lanes"]["lane1"]["averageSpeed"], 55.0)
        self.assertEqual((hour["lanes"]["lane1"]["veh"], hour["lanes"]["lane1"]["pcu"]), (4, 5))
        self.assertEqual(len(self.requests), 2)
        copy = json.loads(json.dumps(self.requests[-1]))
        copy["cameras"][0]["laneFlow"]["hours"][0]["lanes"]["lane1"]["averageSpeed"] = 99.0
        self.assertEqual(core_snapshot(copy), core_snapshot(self.requests[-1]))


if __name__ == "__main__":
    unittest.main()
