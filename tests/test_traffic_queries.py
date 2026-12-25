from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import quote, urlencode

import dahua_radar
from dahua_radar import HOLO_OBJECT_FIELDS, LANE_FLOW_FIELDS, RADAR_EVENT_FIELDS
from realtime_web import MJPEGHandler, serve


class TrafficQueryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.dahua = Path(self.folder.name) / "dahua-radar"
        self.dahua.mkdir(parents=True)
        self.classification = Path(self.folder.name) / "radar_classification"
        self.classification.mkdir(parents=True)
        patcher = patch.object(MJPEGHandler, "dahua_folder", self.dahua)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(MJPEGHandler, "radar_classification_dir", self.classification)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = serve("127.0.0.1", 0)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def write_hour(self, hour, items):
        path = self.dahua / hour[:10] / f"raw-events-{hour}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "\n".join(json.dumps(item, ensure_ascii=False) for item in items) + "\n",
            encoding="utf-8")

    def write_holo_hour(self, hour, items):
        path = self.dahua / hour[:10] / f"holo-events-{hour}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "\n".join(json.dumps(item, ensure_ascii=False) for item in items) + "\n",
            encoding="utf-8")

    def request(self, path):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_lane_flow_query_uses_hour_file_and_only_nine_fields(self):
        def lane(number):
            item = {name: default for name, default in LANE_FLOW_FIELDS}
            item["lane"] = number
            item.update({"vehicles": number, "averageSpeed": 40.0 + number,
                         "averageLength": 20.0, "timeOccupyRatio": 4.0,
                         "spaceOccupyRatio": 0.0, "spaceHeadway": 119.8389,
                         "timeHeadway": 9.743, "density": 0.0, "jamStateName": "通畅"})
            return item

        record = {
            "source": "DHNSS", "deviceId": "2653", "channel": 0,
            "alarmType": 281, "alarmTypeHex": "0x119",
            "eventName": "交通流量统计", "eventTypeString": "trafficFlowState",
            "event": {"eventTime": "2026/12/16 15:56:55",
                      "flowStates": [lane(1), lane(2), lane(3), lane(4)]},
            "receivedAt": "2026-12-16 15:56:56.000",
            "sha256": "query-sha",
        }
        self.write_hour("2026-12-16-15", [record])

        status, body = self.request("/api/traffic/lane-flow?hour=2026-12-16-15&lane=2")
        self.assertEqual(status, 200)
        self.assertEqual(body["hour"], "2026-12-16-15")
        self.assertEqual(body["lane"], 2)
        self.assertEqual(body["count"], 1)
        flow = body["events"][0]["trafficFlow"]
        self.assertEqual(list(flow), ["eventTime", "lane2"])
        expected_keys = ["vehicles", "averageSpeed", "averageLength", "timeOccupyRatio",
                         "spaceOccupyRatio", "spaceHeadway", "timeHeadway", "density", "jamStateName"]
        self.assertEqual(list(flow["lane2"][0]), expected_keys)
        self.assertEqual(flow["lane2"][0]["vehicles"], 2)
        self.assertNotIn("backOfQueue", flow["lane2"][0])
        self.assertNotIn("leftVehicles", flow["lane2"][0])

        status, body = self.request("/api/traffic/lane-flow?hour=2026-12-16-15")
        self.assertEqual(status, 200)
        self.assertEqual(list(body["events"][0]["trafficFlow"]),
                         ["eventTime", "lane1", "lane2", "lane3", "lane4"])

        status, body = self.request(
            "/api/traffic/lane-flow?event_time=" + quote("2026/12/16 15:56:55") + "&lane=1")
        self.assertEqual((status, body["hour"], body["count"]), (200, "2026-12-16-15", 1))
        status, body = self.request(
            "/api/traffic/lane-flow?event_time=" + quote("2026-12-16 15:56:56"))
        self.assertEqual((status, body["count"]), (200, 0))

        for query in ("hour=bad", "hour=2026-12-16-15&lane=0",
                      "hour=2026-12-16-15&foo=1", "hour=2026-12-16-15&event_time=bad"):
            status, _ = self.request("/api/traffic/lane-flow?" + query)
            self.assertEqual(status, 400, query)
        status, body = self.request("/api/traffic/lane-flow?hour=2026-12-16-15&lane=5")
        self.assertEqual((status, body["count"], body["events"]), (200, 0, []))
        status, body = self.request("/api/traffic/lane-flow?hour=2026-12-16-16")
        self.assertEqual((status, body["count"]), (200, 0))

    def test_lane_flow_range_uses_half_open_interval_and_timezone(self):
        def record(event_time, vehicles):
            return {
                "source": "DHNSS", "deviceId": "2653", "channel": 0,
                "eventName": "交通流量统计", "eventTypeString": "trafficFlowState",
                "event": {"eventName": "交通流量统计", "eventTime": event_time,
                          "flowStates": [{"lane": 1, "vehicles": vehicles}]},
            }
        rows = {
            "2026-12-16-14": [record("2026/12/16 14:59:59", 1)],
            "2026-12-16-15": [record("2026/12/16 15:30:00", 3),
                              record("2026/12/16 15:00:00", 2)],
            "2026-12-16-16": [record("2026/12/16 16:00:00", 4)],
        }
        for hour, items in rows.items():
            self.write_hour(hour, items)
        query = urlencode({"start": "2026-12-16T15:00:00+08:00",
                           "end": "2026-12-16T16:00:00+08:00", "lane": 1})
        status, body = self.request("/api/traffic/lane-flow?" + query)
        self.assertEqual(status, 200)
        self.assertEqual(list(body), ["start", "end", "lane", "count", "events"])
        self.assertEqual(body["count"], 2)
        self.assertEqual([e["trafficFlow"]["lane1"][0]["vehicles"] for e in body["events"]], [2, 3])
        self.assertEqual(body["events"][0]["eventTime"], "2026/12/16 15:00:00")

        utc = urlencode({"start": "2026-12-16T07:00:00Z", "end": "2026-12-16T08:00:00Z"})
        status, body = self.request("/api/traffic/lane-flow?" + utc)
        self.assertEqual((status, body["count"]), (200, 2))
        self.assertEqual(list(body["events"][0]["trafficFlow"]),
                         ["eventTime", "lane1"])

        boundary = urlencode({"start": "2026-12-16T15:00:00+08:00",
                              "end": "2026-12-16T15:30:00+08:00"})
        status, body = self.request("/api/traffic/lane-flow?" + boundary)
        self.assertEqual((status, body["count"]), (200, 1))

        for params in ({"start": "2026-12-16T15:00:00+08:00"},
                       {"start": "2026-12-16T16:00:00+08:00", "end": "2026-12-16T15:00:00+08:00"},
                       {"start": "2026-12-16T15:00:00", "end": "2026-12-16T16:00:00+08:00"},
                       {"hour": "2026-12-16-15", "start": "2026-12-16T15:00:00+08:00",
                        "end": "2026-12-16T16:00:00+08:00"},
                       {"start": "2026-12-16T15:00:00+08:00", "end": "2026-12-16T16:00:00+08:00",
                        "event_time": "2026/12/16 15:00:00"}):
            status, _ = self.request("/api/traffic/lane-flow?" + urlencode(params))
            self.assertEqual(status, 400, params)

    def test_lane_flow_lanes_follow_source_lane_numbers(self):
        record = {
            "source": "DHNSS", "deviceId": "2653", "channel": 0,
            "eventName": "交通流量统计", "eventTypeString": "trafficFlowState",
            "event": {"eventName": "交通流量统计", "eventTime": "2026/12/16 15:30:00",
                      "flowStates": [{"lane": 1, "vehicles": 2},
                                     {"lane": 5, "vehicles": 4, "averageSpeed": 52.5}]},
            "trafficFlow": {"eventTime": "2026/12/16 15:30:00", "lane1": [], "lane2": []},
        }
        self.write_hour("2026-12-16-15", [record])
        status, body = self.request("/api/traffic/lane-flow?hour=2026-12-16-15")
        self.assertEqual(status, 200)
        flow = body["events"][0]["trafficFlow"]
        self.assertEqual(list(flow), ["eventTime", "lane1", "lane5"])
        self.assertEqual(flow["lane5"][0]["vehicles"], 4)
        status, body = self.request("/api/traffic/lane-flow?hour=2026-12-16-15&lane=5")
        self.assertEqual(status, 200)
        self.assertEqual(list(body["events"][0]["trafficFlow"]), ["eventTime", "lane5"])
        self.assertEqual(body["events"][0]["trafficFlow"]["lane5"][0]["averageSpeed"], 52.5)
        status, body = self.request("/api/traffic/lane-flow?hour=2026-12-16-15&lane=2")
        self.assertEqual((status, body["count"], body["events"]), (200, 0, []))

    def test_holo_objects_query_only_returns_fixed_object_fields_and_time_ranges(self):
        def holo(event_time, objects, **extra):
            record = {
                "type": "holo", "source": "DHNSS", "deviceId": "2653", "channel": 0,
                "timestamp": 1797468887498, "receivedAt": "2026-12-17 08:54:47.498",
                "name": "VehicleInOut", "eventId": 0, "pts": 43033796740.0,
                "eventTime": event_time, "sequence": 4217769, "frameSequence": 4217769,
                "objectNum": len(objects), "statNum": 1, "radarInstallAngle": 0,
                "objects": objects, "stats": [{"lane": 0, "vehicleCount": 1}],
            }
            record.update(extra)
            return record

        full_object = {
            "objectId": 0, "speed": 32, "objectType": "Vehicle", "subObject": 23,
            "lane": 2, "roadwayNumber": 3, "sensorType": 3, "fusionId": 0,
            "radarId": 114, "drivingDirections": ["", "", ""], "plateNumber": "",
            "plateColor": "", "carColor": "", "longitude": 114.12633803654832,
            "latitude": 22.500053641577416, "carType": 1, "virtualCoilDirection": 0,
            "distanceToStop": 0, "carX": 2.799999952316284, "carY": 340.8999938964844,
            "carAngle": 0, "objectInVideoLane": 0, "direction": 0, "speedX": 0,
            "speedY": -9.1, "headingAngle": 0,
            "bbox": {"left": 0, "top": 0, "right": 0, "bottom": 0},
            "extraField": "must-not-return",
        }
        rows = {
            "2026-12-17-08": [
                holo("2026-12-17 08:54:47.288", [full_object, {"objectId": 99, "bbox": {"left": 5}}]),
                holo("2026-12-17 08:54:48.100", [{"objectId": 7}]),
            ],
            "2026-12-17-09": [holo("2026-12-17 09:00:01.100", [{"objectId": 1}], deviceId="2654")],
        }
        for hour, items in rows.items():
            self.write_holo_hour(hour, items)

        status, body = self.request("/api/traffic/holo-objects?hour=2026-12-17-08")
        self.assertEqual(status, 200)
        self.assertEqual(list(body), ["hour", "event_time", "count", "events"])
        self.assertEqual((body["hour"], body["event_time"], body["count"]),
                         ("2026-12-17-08", None, 2))
        frame = body["events"][0]
        self.assertEqual(list(frame), ["eventTime", "deviceId", "channel", "objects"])
        self.assertEqual((frame["eventTime"], frame["deviceId"], frame["channel"]),
                         ("2026-12-17 08:54:47.288", "2653", 0))
        self.assertNotIn("stats", frame)
        expected_keys = [name for name, _ in HOLO_OBJECT_FIELDS]
        self.assertEqual(len(expected_keys), 27)
        first, partial = frame["objects"]
        self.assertEqual(list(first), expected_keys)
        self.assertEqual(len(first), 27)
        self.assertEqual(first["objectId"], 0)
        self.assertEqual(first["speed"], 32)
        self.assertEqual(first["drivingDirections"], ["", "", ""])
        self.assertEqual(first["bbox"], {"left": 0, "top": 0, "right": 0, "bottom": 0})
        self.assertNotIn("extraField", first)
        self.assertEqual(list(partial), expected_keys)
        self.assertEqual(partial["objectType"], "")
        self.assertEqual(partial["drivingDirections"], ["", "", ""])
        self.assertEqual(partial["longitude"], 0.0)
        self.assertEqual(partial["bbox"], {"left": 5, "top": 0, "right": 0, "bottom": 0})

        status, body = self.request(
            "/api/traffic/holo-objects?event_time=" + quote("2026/12/17 08:54:47"))
        self.assertEqual((status, body["hour"], body["count"]), (200, "2026-12-17-08", 1))
        self.assertEqual(body["events"][0]["eventTime"], "2026-12-17 08:54:47.288")

        query = urlencode({"start": "2026-12-17T08:54:47+08:00",
                           "end": "2026-12-17T09:00:02+08:00"})
        status, body = self.request("/api/traffic/holo-objects?" + query)
        self.assertEqual(status, 200)
        self.assertEqual(list(body), ["start", "end", "count", "events"])
        self.assertEqual(body["count"], 3)
        self.assertEqual([e["eventTime"] for e in body["events"]],
                         ["2026-12-17 08:54:47.288", "2026-12-17 08:54:48.100",
                          "2026-12-17 09:00:01.100"])
        self.assertEqual(body["events"][-1]["deviceId"], "2654")
        query = urlencode({"start": "2026-12-17T00:54:47Z", "end": "2026-12-17T00:54:48Z"})
        status, body = self.request("/api/traffic/holo-objects?" + query)
        self.assertEqual((status, body["count"]), (200, 1))

        status, body = self.request("/api/traffic/holo-objects?hour=2026-12-17-10")
        self.assertEqual((status, body["count"], body["events"]), (200, 0, []))
        for params in ({"hour": "bad"}, {"hour": "2026-12-17-08", "unknown": "1"},
                       {"hour": "2026-12-17-08", "event_time": "bad"},
                       {"start": "2026-12-17T08:54:47+08:00"},
                       {"hour": "2026-12-17-08", "start": "2026-12-17T08:54:47+08:00",
                        "end": "2026-12-17T09:00:02+08:00"}):
            status, _ = self.request("/api/traffic/holo-objects?" + urlencode(params))
            self.assertEqual(status, 400, params)
        for query in ("", "hour=bad&hour=2026-12-17-08", "hour="):
            status, _ = self.request("/api/traffic/holo-objects?" + query)
            self.assertEqual(status, 400, query)

    def test_holo_objects_replaces_car_type_from_classification_index(self):
        first_objects = [
            {"objectId": 101, "objectType": "Vehicle", "sensorType": 5,
             "carType": 1, "radarId": 8, "bbox": {"left": 10, "top": 20, "right": 30, "bottom": 40}},
            {"objectId": 102, "objectType": "Vehicle", "sensorType": 5,
             "carType": 9, "radarId": 9, "bbox": {"left": 50, "top": 60, "right": 70, "bottom": 80}},
        ]
        second_objects = [{"objectId": 103, "objectType": "Vehicle", "sensorType": 5,
                           "carType": 4, "bbox": {"left": 1, "top": 1, "right": 2, "bottom": 2}}]
        records = [
            {"type": "holo", "name": "VehicleInOut", "deviceId": "2653", "channel": 0,
             "eventTime": "2026-12-17 18:06:19.180", "sequence": 7001, "frameSequence": 7001,
             "objects": first_objects},
            {"type": "holo", "name": "VehicleInOut", "deviceId": "2653", "channel": 0,
             "eventTime": "2026-12-17 18:06:19.480", "sequence": 7002, "frameSequence": 7002,
             "objects": second_objects},
        ]
        self.write_holo_hour("2026-12-17-18", records)
        index_path = self.classification / "2026-12-17" / "holo-classification-2026-12-17-18.jsonl"
        index_path.parent.mkdir(parents=True)
        index_path.write_text(
            json.dumps({"deviceId": "2653", "channel": 0, "eventTime": "2026-12-17 18:06:19.180",
                        "sequence": 7001, "frameSequence": 7001, "object_index": 0,
                        "carType": "Franchised Bus", "carTypeReplaced": True,
                        "originalCarType": 1, "aiClass": "Franchised Bus",
                        "aiStatus": "confirmed"}, ensure_ascii=False) + "\n" +
            "not-json\n" +
            json.dumps({"deviceId": "2653", "channel": 0, "eventTime": "2026-12-17 18:06:19.480",
                        "sequence": 7002, "frameSequence": 7002, "object_index": 0,
                        "carType": "Taxi", "carTypeReplaced": False, "originalCarType": 4},
                       ensure_ascii=False) + "\n",
            encoding="utf-8")
        status, body = self.request("/api/traffic/holo-objects?hour=2026-12-17-18")
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 2)
        replaced = body["events"][0]["objects"][0]
        self.assertEqual(replaced["carType"], "Franchised Bus")
        self.assertEqual(replaced["originalCarType"], 1)
        untouched = body["events"][0]["objects"][1]
        self.assertEqual(untouched["carType"], 9)
        self.assertNotIn("originalCarType", untouched)
        self.assertEqual(len(untouched), len(HOLO_OBJECT_FIELDS) - 1 + 1)  # 27 fixed fields
        self.assertEqual(len(untouched), 27)
        # carTypeReplaced=False entries must not change output.
        self.assertEqual(body["events"][1]["objects"][0]["carType"], 4)

    def test_holo_index_tails_late_events_and_classifications(self):
        def holo(event_time, object_id=101):
            return {
                "type": "holo", "name": "VehicleInOut", "deviceId": "2653", "channel": 0,
                "eventTime": event_time, "sequence": 8001, "frameSequence": 8001,
                "objects": [{"objectId": object_id, "objectType": "Vehicle", "carType": 1,
                             "bbox": {"left": 1, "top": 2, "right": 3, "bottom": 4}}],
            }

        hour = "2026-12-17-19"
        event_path = self.dahua / "2026-12-17" / f"holo-events-{hour}.jsonl"
        self.write_holo_hour(hour, [
            holo("2026-12-17 19:00:00.100"),
            holo("2026-12-17 19:00:02.100"),
        ])
        query = urlencode({"start": "2026-12-17T19:00:00+08:00",
                           "end": "2026-12-17T19:00:03+08:00"})
        status, body = self.request("/api/traffic/holo-objects?" + query)
        self.assertEqual((status, body["count"]), (200, 2))
        self.assertEqual(body["events"][0]["objects"][0]["carType"], 1)

        # Out-of-order late holo frame is visible on the next query.
        with event_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(holo("2026-12-17 19:00:01.100", object_id=102),
                                  ensure_ascii=False) + "\n")
        status, body = self.request("/api/traffic/holo-objects?" + query)
        self.assertEqual((status, body["count"]), (200, 3))
        self.assertEqual([item["eventTime"] for item in body["events"]],
                         ["2026-12-17 19:00:00.100", "2026-12-17 19:00:01.100",
                          "2026-12-17 19:00:02.100"])
        status, body = self.request(
            "/api/traffic/holo-objects?event_time=" + quote("2026-12-17 19:00:01"))
        self.assertEqual((status, body["count"]), (200, 1))
        self.assertEqual(body["events"][0]["objects"][0]["objectId"], 102)

        # A classification appended after the first query appears on retry and last entry wins.
        index_path = self.classification / "2026-12-17" / f"holo-classification-{hour}.jsonl"
        index_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"deviceId": "2653", "channel": 0, "eventTime": "2026-12-17 19:00:01.100",
                 "sequence": 8001, "frameSequence": 8001, "object_index": 0,
                 "carType": "Taxi", "carTypeReplaced": True, "originalCarType": 1}
        with index_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        status, body = self.request("/api/traffic/holo-objects?" + query)
        self.assertEqual(status, 200)
        late = body["events"][1]["objects"][0]
        self.assertEqual((late["carType"], late["originalCarType"]), ("Taxi", 1))
        entry["carType"] = "LGV"
        with index_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        status, body = self.request("/api/traffic/holo-objects?" + query)
        self.assertEqual(body["events"][1]["objects"][0]["carType"], "LGV")

    def test_holo_index_rebuilds_when_hour_file_changes(self):
        def holo(event_time):
            return {"type": "holo", "name": "VehicleInOut", "deviceId": "2653", "channel": 0,
                    "eventTime": event_time, "sequence": 1, "frameSequence": 1,
                    "objects": [{"objectId": 7, "carType": 1}]}

        hour = "2026-12-17-20"
        path = self.dahua / "2026-12-17" / f"holo-events-{hour}.jsonl"
        self.write_holo_hour(hour, [
            holo("2026-12-17 20:00:00.100"),
            holo("2026-12-17 20:00:00.400"),
            holo("2026-12-17 20:00:00.700"),
        ])
        status, body = self.request(f"/api/traffic/holo-objects?hour={hour}")
        self.assertEqual((status, body["count"]), (200, 3))

        # Rewritten/truncated file must invalidate the cached index.
        self.write_holo_hour(hour, [holo("2026-12-17 20:00:01.100")])
        status, body = self.request(f"/api/traffic/holo-objects?hour={hour}")
        self.assertEqual((status, body["count"]), (200, 1))
        self.assertEqual(body["events"][0]["eventTime"], "2026-12-17 20:00:01.100")

        # File replacement via rename changes the inode and must rebuild too.
        replacement = path.with_name("replacement.jsonl")
        replacement.write_text(
            json.dumps(holo("2026-12-17 20:00:02.100"), ensure_ascii=False) + "\n",
            encoding="utf-8")
        replacement.replace(path)
        status, body = self.request(f"/api/traffic/holo-objects?hour={hour}")
        self.assertEqual((status, body["count"]), (200, 1))
        self.assertEqual(body["events"][0]["eventTime"], "2026-12-17 20:00:02.100")

    def test_holo_index_concurrent_queries_are_isolated_and_consistent(self):
        rows = {}
        for hour, minute in (("2026-12-17-21", 0), ("2026-12-17-22", 0)):
            records = []
            for second in range(5):
                records.append({
                    "type": "holo", "name": "VehicleInOut", "deviceId": "2653",
                    "channel": 0, "eventTime": f"2026-12-17 {hour[-2:]}:{minute:02d}:{second:02d}.100",
                    "sequence": second, "frameSequence": second,
                    "objects": [{"objectId": second, "carType": 1}]})
            self.write_holo_hour(hour, records)
            rows[hour] = 5

        def call(hour):
            return len(dahua_radar.query_holo_objects(
                self.dahua, hour=hour, classification_dir=self.classification))

        jobs = [hour for hour in rows for _ in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            counts = list(pool.map(call, jobs))
        self.assertEqual(counts, [rows[hour] for hour in jobs])

    def test_radar_events_query_two_types_with_exact_fields_and_totals(self):
        common = {
            "eventType": 0, "eventName": "", "plateNumber": "", "plateType": "",
            "plateColor": "", "vehicleColor": "", "vehicleType": "", "vehicleSize": "",
            "vehicleLogo": "", "boundingLeft": 0, "boundingTop": 0, "boundingRight": 0,
            "boundingBottom": 0, "centerX": 0, "centerY": 0, "bboxSource": "original",
            "speed": 0, "drivingDirection": "Approach", "gpsLongitude": 0.0,
            "gpsLatitude": 0.0, "gpsAltitude": 0.0, "gpsSpeed": 0.0, "gpsBearing": 0.0,
            "lane": 1, "illegalPlace": "", "eventTime": "", "receiveTime": "",
        }
        rows = {
            "2026-12-16-12": [{
                "source": "DHNSS", "deviceId": "2653", "channel": 0,
                "alarmTypeHex": "0x106", "eventName": "超速",
                "eventTypeString": "trafficOverspeed",
                "event": {**common, "eventType": 262, "eventName": "超速",
                          "plateType": "Hongkong", "plateColor": "Yellow",
                          "vehicleColor": "Black", "vehicleType": "MPV",
                          "vehicleSize": "小型车", "vehicleLogo": "Plate",
                          "speed": 92, "eventTime": "2026/12/16 12:03:49",
                          "receiveTime": "2026-12-16 12:05:52.642"},
            }],
            "2026-12-16-16": [
                {"source": "DHNSS", "deviceId": "2653", "channel": 0,
                 "alarmTypeHex": "0x40c", "eventName": "车辆缓行",
                 "eventTypeString": "trafficSmallDisplacement",
                 "event": {**common, "eventType": 1036, "eventName": "车辆缓行",
                           "vehicleColor": "Red", "vehicleType": "MicroTruck",
                           "vehicleSize": "其他", "speed": 27,
                           "eventTime": "2026/12/16 16:02:32",
                           "receiveTime": "2026-12-16 16:02:33.286"}},
                {"source": "DHNSS", "deviceId": "2653", "channel": 0,
                 "alarmTypeHex": "0x16", "eventName": "交通事故",
                 "eventTypeString": "trafficAccident",
                 "event": {**common, "eventType": 22, "eventName": "交通事故",
                           "bboxSource": "", "drivingDirection": "",
                           "illegalPlace": "BL08CC1RAJ00187",
                           "eventTime": "2026/12/16 16:10:10",
                           "receiveTime": "2026-12-16 16:10:11.698"}},
            ],
        }
        for hour, items in rows.items():
            self.write_hour(hour, items)

        status, body = self.request("/api/traffic/radar-events?hour=2026-12-16-16")
        self.assertEqual((status, body["count"], body["overspeed"], body["accident"]),
                         (200, 1, 0, 1))
        self.assertEqual([e["eventTypeString"] for e in body["events"]], ["trafficAccident"])
        self.assertEqual(list(body["events"][0]), ["eventName", "eventTypeString", "event", "imageUrl"])
        self.assertEqual(body["events"][0]["imageUrl"], "")
        expected_event_keys = [name for name, _ in RADAR_EVENT_FIELDS]
        self.assertEqual(list(body["events"][0]["event"]), expected_event_keys)
        self.assertEqual(body["events"][0]["event"]["receiveTime"], "2026-12-16 16:10:11.698")

        status, body = self.request(
            "/api/traffic/radar-events?hour=2026-12-16-12&event_type=overspeed")
        self.assertEqual((status, body["count"], body["overspeed"], body["accident"]),
                         (200, 1, 1, 0))
        self.assertEqual(body["event_type"], "trafficOverspeed")
        self.assertEqual(body["events"][0]["event"]["speed"], 92)
        status, _ = self.request(
            "/api/traffic/radar-events?hour=2026-12-16-16&event_type=" + quote("车辆缓行"))
        self.assertEqual(status, 400)
        status, body = self.request("/api/traffic/radar-events?hour=2026-12-16-16&event_type=slow")
        self.assertEqual(status, 400)
        status, body = self.request(
            "/api/traffic/radar-events?event_time=" + quote("2026/12/16 16:10:10") + "&event_type=accident")
        self.assertEqual((status, body["hour"], body["count"]), (200, "2026-12-16-16", 1))
        self.assertEqual(body["events"][0]["event"]["illegalPlace"], "BL08CC1RAJ00187")

        for query in ("hour=bad", "hour=2026-12-16-16&event_type=foo",
                      "hour=2026-12-16-16&event_type=slow",
                      "hour=2026-12-16-16&event_time=bad",
                      "hour=2026-12-16-16&unknown=1"):
            status, _ = self.request("/api/traffic/radar-events?" + query)
            self.assertEqual(status, 400, query)
        status, body = self.request("/api/traffic/radar-events?hour=2026-12-16-17")
        self.assertEqual((status, body["count"], body["overspeed"], body["accident"]),
                         (200, 0, 0, 0))

        query = urlencode({"start": "2026-12-16T15:00:00+08:00",
                           "end": "2026-12-16T17:00:00+08:00"})
        status, body = self.request("/api/traffic/radar-events?" + query)
        self.assertEqual(status, 200)
        self.assertEqual(list(body), ["start", "end", "event_type", "count",
                                      "overspeed", "accident", "events"])
        self.assertEqual((body["count"], body["overspeed"], body["accident"]), (1, 0, 1))
        self.assertEqual([e["eventTypeString"] for e in body["events"]], ["trafficAccident"])
        status, _ = self.request("/api/traffic/radar-events?" + query + "&event_type=slow")
        self.assertEqual(status, 400)
        utc = urlencode({"start": "2026-12-16T07:00:00Z", "end": "2026-12-16T09:00:00Z",
                         "event_type": "accident"})
        status, body = self.request("/api/traffic/radar-events?" + utc)
        self.assertEqual((status, body["count"], body["overspeed"], body["accident"]),
                         (200, 1, 0, 1))
        for params in ({"start": "2026-12-16T15:00:00+08:00"},
                       {"start": "2026-12-16T17:00:00+08:00", "end": "2026-12-16T15:00:00+08:00"},
                       {"hour": "2026-12-16-16", "start": "2026-12-16T15:00:00+08:00",
                        "end": "2026-12-16T17:00:00+08:00"}):
            status, _ = self.request("/api/traffic/radar-events?" + urlencode(params))
            self.assertEqual(status, 400, params)

    def test_traffic_events_reports_overspeed_accident_and_cumulative_counts(self):
        common = {
            "eventType": 0, "eventName": "", "plateNumber": "", "plateType": "",
            "plateColor": "", "vehicleColor": "", "vehicleType": "", "vehicleSize": "",
            "vehicleLogo": "", "boundingLeft": 0, "boundingTop": 0, "boundingRight": 0,
            "boundingBottom": 0, "centerX": 0, "centerY": 0, "bboxSource": "original",
            "speed": 0, "drivingDirection": "Approach", "gpsLongitude": 0.0,
            "gpsLatitude": 0.0, "gpsAltitude": 0.0, "gpsSpeed": 0.0, "gpsBearing": 0.0,
            "lane": 1, "illegalPlace": "", "eventTime": "", "receiveTime": "",
        }
        rows = {
            "2026-12-16-12": [{
                "source": "DHNSS", "deviceId": "2653", "channel": 0,
                "alarmTypeHex": "0x106", "eventName": "超速",
                "eventTypeString": "trafficOverspeed",
                "event": {**common, "eventType": 262, "eventName": "超速", "speed": 92,
                          "eventTime": "2026/12/16 12:03:49",
                          "receiveTime": "2026-12-16 12:05:52.642"},
            }],
            "2026-12-16-16": [
                {"source": "DHNSS", "deviceId": "2653", "channel": 0,
                 "alarmTypeHex": "0x40c", "eventName": "车辆缓行",
                 "eventTypeString": "trafficSmallDisplacement",
                 "event": {**common, "eventType": 1036, "eventName": "车辆缓行", "speed": 27,
                           "eventTime": "2026/12/16 16:02:32",
                           "receiveTime": "2026-12-16 16:02:33.286"}},
                {"source": "DHNSS", "deviceId": "2653", "channel": 0,
                 "alarmTypeHex": "0x16", "eventName": "交通事故",
                 "eventTypeString": "trafficAccident",
                 "event": {**common, "eventType": 22, "eventName": "交通事故",
                           "eventTime": "2026/12/16 16:10:10",
                           "receiveTime": "2026-12-16 16:10:11.698"}},
            ],
        }
        for hour, items in rows.items():
            self.write_hour(hour, items)

        status, body = self.request("/api/traffic/events")
        self.assertEqual(status, 200)
        self.assertEqual((body["scope"], body["event_type"], body["count"],
                          body["overspeed"], body["accident"]), ("all_time", None, 2, 1, 1))
        self.assertEqual([e["eventTypeString"] for e in body["events"]],
                         ["trafficOverspeed", "trafficAccident"])

        query = urlencode({"start": "2026-12-16T16:00:00+08:00",
                           "end": "2026-12-16T17:00:00+08:00"})
        status, body = self.request("/api/traffic/events?" + query)
        self.assertEqual(status, 200)
        self.assertEqual((body["scope"], body["count"], body["overspeed"], body["accident"]),
                         ("range", 1, 0, 1))
        self.assertEqual(body["window"], {"start": "2026-12-16T16:00:00+08:00",
                                          "end": "2026-12-16T17:00:00+08:00"})
        self.assertEqual([e["eventTypeString"] for e in body["events"]], ["trafficAccident"])

        status, body = self.request(
            "/api/traffic/events?hour=2026-12-16-12&event_type=accident")
        self.assertEqual(status, 200)
        self.assertEqual((body["scope"], body["hour"], body["count"],
                          body["overspeed"], body["accident"]), ("hour", "2026-12-16-12", 0, 1, 0))
        status, body = self.request("/api/traffic/events?event_time=" + quote("2026/12/16 16:10:10"))
        self.assertEqual((status, body["scope"], body["hour"], body["accident"]),
                         (200, "hour", "2026-12-16-16", 1))
        for query in ("event_type=slow", "hour=bad", "start=2026-12-16T16:00:00%2B08:00"):
            status, _ = self.request("/api/traffic/events?" + query)
            self.assertEqual(status, 400, query)


if __name__ == "__main__":
    unittest.main()
