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
            "averageSpeed": 55.0, "averageLength": 9.0, "spaceOccupyRatio": 15.0,
            "jamStateName": "拥堵",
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
            "averageSpeed": 50.0, "averageLength": 6.0, "spaceOccupyRatio": 8.0,
            "jamStateName": "拥堵",
        })

    def test_default_window_stops_at_latest_15m_boundary(self):
        summaries = dahua_radar.lane_flow_summaries(
            self.root, now="2026-12-16T15:20:00+08:00")
        hour = summaries["2653"]["hours"][0]
        self.assertEqual(hour["end"], "2026-12-16T15:15:00+08:00")
        self.assertEqual(hour["lanes"]["lane1"]["averageSpeed"], 40.0)
        self.assertEqual(hour["lanes"]["lane1"]["averageLength"], 6.0)
        self.assertEqual(hour["lanes"]["lane1"]["jamStateName"], "通畅")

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

    def test_lane_flow_query_by_camera_name_and_range(self):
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
                patch.object(MJPEGHandler, "dahua_folder", self.root):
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
            self.store, [], self.url, threading.Event(), dahua_folder=self.root)
        self.assertTrue(publisher.publish_once(now="2026-12-16T15:20:00+08:00"))
        camera = self.requests[-1]["cameras"][0]
        self.assertEqual(camera["camera_name"], "radar1")
        hour = camera["laneFlow"]["hours"][0]
        self.assertEqual(hour["end"], "2026-12-16T15:15:00+08:00")
        self.assertEqual(hour["lanes"]["lane1"]["averageSpeed"], 40.0)
        self.assertFalse(publisher.publish_once(now="2026-12-16T15:29:00+08:00"))
        self.assertTrue(publisher.publish_once(now="2026-12-16T15:30:00+08:00"))
        camera = self.requests[-1]["cameras"][0]
        hour = camera["laneFlow"]["hours"][0]
        self.assertEqual(hour["end"], "2026-12-16T15:30:00+08:00")
        self.assertEqual(hour["lanes"]["lane1"]["averageSpeed"], 55.0)
        self.assertEqual(len(self.requests), 2)
        copy = json.loads(json.dumps(self.requests[-1]))
        copy["cameras"][0]["laneFlow"]["hours"][0]["lanes"]["lane1"]["averageSpeed"] = 99.0
        self.assertEqual(core_snapshot(copy), core_snapshot(self.requests[-1]))


if __name__ == "__main__":
    unittest.main()
