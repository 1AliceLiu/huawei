import base64
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from dahua_archive import archive_ready
from dahua_radar import LANE_FLOW_FIELDS, traffic_flow
from ingest_push import MAX_BODY, PATH, create_server

JPEG = b"\xff\xd8\xff\xe0tiny-jpeg\xff\xd9"


class IngestPushTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.dahua = Path(self.folder.name) / "dahua-radar"
        self.server = create_server(self.folder.name, "127.0.0.1", 0, self.dahua)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type"), json.loads(response.read())
        finally:
            connection.close()

    def post(self, body, key=None):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        return self.request("POST", PATH, body, headers)

    def records(self):
        lines = []
        for path in sorted(Path(self.folder.name).glob("*.jsonl")):
            lines.extend(path.read_text(encoding="utf-8").splitlines())
        return [json.loads(line) for line in lines]

    def dhnss_records(self, hour="2026-12-14-18"):
        path = self.dahua / hour[:10] / f"raw-events-{hour}.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def holo_records(self, hour="2026-12-17-08"):
        path = self.dahua / hour[:10] / f"holo-events-{hour}.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def holo_event(self, **overrides):
        payload = {
            "type": "holo",
            "source": "DHNSS",
            "deviceId": "2653",
            "channel": 0,
            "timestamp": 1797458418482,
            "receivedAt": "2026-12-17 08:00:00.500",
            "name": "VehicleInOut",
            "eventId": 0,
            "pts": 43023327840.0,
            "eventTime": "2026-12-17 08:00:00.229",
            "sequence": 3694490,
            "frameSequence": 3694490,
            "objectNum": 1,
            "statNum": 1,
            "radarInstallAngle": 0.0,
            "objects": [{
                "objectId": 40146, "speed": 18, "objectType": "Vehicle",
                "subObject": 1, "lane": 255, "roadwayNumber": 0,
                "sensorType": 5, "fusionId": 5669, "radarId": 0,
                "drivingDirections": ["", "", ""], "plateNumber": "未知",
                "plateColor": "未知", "carColor": "黑",
                "longitude": 114.12884137042595, "latitude": 22.498847373380794,
                "carType": 1, "virtualCoilDirection": 0, "distanceToStop": 0.0,
                "carX": 9.646252632141113, "carY": 52.797245025634766,
                "carAngle": 0.0, "objectInVideoLane": 0, "direction": 1,
                "speedX": -1.302, "speedY": -4.893,
                "headingAngle": 133.79676818847656,
                "bbox": {"left": 7368, "top": 3248, "right": 7984, "bottom": 4232},
            }],
            "stats": [{
                "lane": 0, "roadwayNumber": 1, "status": 1,
                "headCoil": 0, "tailCoil": 0, "speed": 0,
                "queueLen": 0, "carsInQueue": 0, "sensorType": 5,
                "spaceHeadway": 0.0, "timeHeadway": 0.0,
                "spaceOccRatio": 0.0, "vehicleCount": 1,
            }],
        }
        payload.update(overrides)
        return payload

    def dhnss_event(self, **overrides):
        payload = {
            "source": "DHNSS",
            "deviceId": "1523",
            "channel": 0,
            "alarmType": 262,
            "alarmTypeHex": "0x106",
            "eventName": "超速",
            "eventTypeString": "trafficOverspeed",
            "event": {
                "eventType": 262,
                "eventName": "超速",
                "plateNumber": "浙A88888",
                "eventTime": "2026-12-14 18:00:00",
                "speed": 96,
            },
            "timestamp": 1765706722000,
            "receivedAt": "2026-12-14 18:05:22.887",
            "hasImage": True,
            "imageSize": len(JPEG),
            "imageBase64": base64.b64encode(JPEG).decode(),
        }
        payload.update(overrides)
        return payload

    def test_dhnss_stale_backlog_is_ignored_without_disk_write(self):
        self.server.RequestHandlerClass.max_event_age_s = 300
        hk = timezone(timedelta(hours=8))
        now_hk = datetime.now(hk)
        stale_time = (now_hk - timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        fresh_time = now_hk.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        stale_holo = self.holo_event(eventTime=stale_time, receivedAt=stale_time,
                                     sequence=9001, frameSequence=9001)
        status, _, body = self.post(json.dumps(stale_holo, ensure_ascii=False).encode(),
                                    key="stale-holo-1")
        self.assertEqual(status, 200)
        self.assertTrue(body["ignored"])
        self.assertEqual(body["reason"], "stale_event_time")
        # Zero disk writes: no holo JSONL, no .seen marker, no key marker.
        self.assertEqual(list(self.dahua.rglob("*")) if self.dahua.exists() else [], [])
        self.assertEqual(list(Path(self.folder.name).rglob("*.json")), [])
        stale_alert = self.dhnss_event()
        stale_alert["event"]["eventTime"] = stale_time
        status, _, body = self.post(json.dumps(stale_alert, ensure_ascii=False).encode())
        self.assertEqual((status, body.get("ignored")), (200, True))
        self.assertEqual(list(self.dahua.rglob("*")) if self.dahua.exists() else [], [])
        # Current-time DHNSS holo is accepted and written normally.
        fresh = self.holo_event(eventTime=fresh_time, receivedAt=fresh_time,
                                sequence=9002, frameSequence=9002)
        status, _, body = self.post(json.dumps(fresh, ensure_ascii=False).encode())
        self.assertEqual(status, 201)
        hour = now_hk.strftime("%Y-%m-%d-%H")
        self.assertEqual(len(self.holo_records(hour)), 1)

    def test_holo_frame_is_saved_to_separate_file_and_not_raw_events(self):
        body = json.dumps(self.holo_event(), ensure_ascii=False).encode()
        status, _, first = self.post(body)
        self.assertEqual(status, 201)
        self.assertFalse(first["duplicate"])

        records = self.holo_records("2026-12-17-08")
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["type"], "holo")
        self.assertEqual(record["name"], "VehicleInOut")
        self.assertEqual(record["eventTime"], "2026-12-17 08:00:00.229")
        self.assertEqual(record["objects"][0]["objectId"], 40146)
        self.assertEqual(record["objects"][0]["bbox"],
                         {"left": 7368, "top": 3248, "right": 7984, "bottom": 4232})
        self.assertEqual(record["stats"][0]["vehicleCount"], 1)
        self.assertEqual(record["sha256"], first["sha256"])
        self.assertEqual(record["imageFile"], "")
        self.assertIn("received_at", record)
        self.assertNotIn("trafficFlow", record)
        self.assertEqual(self.dhnss_records("2026-12-17-08"), [])
        marker = self.dahua / ".seen" / "2026-12-17" / (first["sha256"] + ".json")
        self.assertTrue(marker.is_file())
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8"))["date"], "2026-12-17")

        status, _, second = self.post(body)
        self.assertEqual(status, 200)
        self.assertTrue(second["duplicate"])
        self.assertEqual(len(self.holo_records("2026-12-17-08")), 1)

    def test_holo_uses_top_level_event_time_and_alerts_stay_in_raw_events(self):
        holo = self.holo_event()
        holo["eventTime"] = "2026-12-17 08:59:59.999"
        holo["receivedAt"] = "2026-12-17 09:00:01.000"
        self.assertEqual(self.post(json.dumps(holo, ensure_ascii=False).encode())[0], 201)

        alert = self.dhnss_event()
        alert["event"]["eventTime"] = "2026-12-17 09:00:02"
        alert["receivedAt"] = "2026-12-17 09:00:03.000"
        self.assertEqual(self.post(json.dumps(alert, ensure_ascii=False).encode())[0], 201)

        self.assertEqual([r["type"] for r in self.holo_records("2026-12-17-08")], ["holo"])
        self.assertEqual(self.holo_records("2026-12-17-09"), [])
        self.assertEqual(self.dhnss_records("2026-12-17-08"), [])
        alerts = self.dhnss_records("2026-12-17-09")
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["event"]["eventName"], "超速")
        self.assertNotIn("type", alerts[0])

    def test_holo_invalid_event_time_falls_back_to_received_hour(self):
        holo = self.holo_event()
        holo["eventTime"] = "not-a-time"
        holo["receivedAt"] = "2026-12-17 10:22:33.000"
        self.assertEqual(self.post(json.dumps(holo, ensure_ascii=False).encode())[0], 201)
        self.assertEqual(len(self.holo_records("2026-12-17-10")), 1)
        self.assertEqual(self.holo_records("2026-12-17-08"), [])

    def test_dhnss_event_is_saved_with_decoded_image_and_deduplicated(self):
        body = json.dumps(self.dhnss_event(), ensure_ascii=False).encode()
        status, _, first = self.post(body)
        self.assertEqual(status, 201)
        self.assertFalse(first["duplicate"])

        status, _, second = self.post(body)
        self.assertEqual(status, 200)
        self.assertTrue(second["duplicate"])

        records = self.dhnss_records()
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["deviceId"], "1523")
        self.assertEqual(record["event"]["plateNumber"], "浙A88888")
        self.assertNotIn("trafficFlow", record)
        self.assertNotIn("imageBase64", record)
        self.assertEqual(record["imageFile"], f"images/2026-12-14/{first['sha256']}.jpg")
        self.assertEqual((self.dahua / record["imageFile"]).read_bytes(), JPEG)
        self.assertEqual(self.records(), [])
        marker = self.dahua / ".seen" / "2026-12-14" / (first["sha256"] + ".json")
        self.assertTrue(marker.is_file())
        self.assertFalse((self.dahua / ".seen" / (first["sha256"] + ".json")).exists())
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8"))["date"], "2026-12-14")

    def test_dhnss_retry_after_image_archive_does_not_append_again(self):
        body = json.dumps(self.dhnss_event(), ensure_ascii=False).encode()
        status, _, first = self.post(body)
        self.assertEqual(status, 201)
        image = self.dahua / self.dhnss_records()[0]["imageFile"]
        self.assertTrue(image.is_file())
        archives = archive_ready(self.dahua, day="2026-12-14", batch_size=1)
        self.assertEqual(len(archives), 1)
        self.assertTrue(archives[0].is_file())
        self.assertFalse(image.exists())

        status, _, retry = self.post(body)
        self.assertEqual(status, 200)
        self.assertTrue(retry["duplicate"])
        self.assertEqual(retry["sha256"], first["sha256"])
        self.assertEqual(len(self.dhnss_records()), 1)
        self.assertFalse(image.exists())

    def test_dhnss_unknown_event_uses_received_date_and_keeps_missing_event(self):
        payload = {
            "source": "DHNSS",
            "deviceId": "1523",
            "channel": 0,
            "alarmType": 561,
            "alarmTypeHex": "0x231",
            "eventName": "未知事件(0x231)",
            "eventTypeString": "traffic",
            "timestamp": 1765706722000,
            "receivedAt": "2026-12-15 01:02:03.456",
            "hasImage": True,
            "imageSize": len(JPEG),
            "imageBase64": base64.b64encode(JPEG).decode(),
        }
        status, _, _ = self.post(json.dumps(payload).encode())
        self.assertEqual(status, 201)
        records = self.dhnss_records("2026-12-15-01")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["alarmTypeHex"], "0x231")
        self.assertNotIn("event", records[0])
        self.assertTrue((self.dahua / records[0]["imageFile"]).is_file())

    def test_dhnss_groups_by_event_hour_with_slash_and_late_events(self):
        late = self.dhnss_event(deviceId="late")
        late["event"]["eventTime"] = "2026/12/16 08:59:00"
        self.assertEqual(self.post(json.dumps(late, ensure_ascii=False).encode())[0], 201)
        normal = self.dhnss_event(deviceId="normal")
        normal["event"]["eventTime"] = "2026/12/16 09:05:00"
        self.assertEqual(self.post(json.dumps(normal, ensure_ascii=False).encode())[0], 201)
        self.assertEqual([r["deviceId"] for r in self.dhnss_records("2026-12-16-08")], ["late"])
        self.assertEqual([r["deviceId"] for r in self.dhnss_records("2026-12-16-09")], ["normal"])

    def test_dhnss_invalid_event_time_falls_back_to_received_hour(self):
        payload = self.dhnss_event()
        payload["event"]["eventTime"] = "not-a-time"
        payload["receivedAt"] = "2026-12-16 11:22:33.000"
        self.assertEqual(self.post(json.dumps(payload, ensure_ascii=False).encode())[0], 201)
        self.assertEqual(len(self.dhnss_records("2026-12-16-11")), 1)
        self.assertEqual(self.dhnss_records("2026-12-14-18"), [])

    def test_dhnss_without_image_and_invalid_image_base64_are_accepted(self):
        no_image = self.dhnss_event(hasImage=False, imageSize=0)
        del no_image["imageBase64"]
        self.assertEqual(self.post(json.dumps(no_image, ensure_ascii=False).encode())[0], 201)
        bad_image = self.dhnss_event(deviceId="1524", imageBase64="not-base64!!!")
        self.assertEqual(self.post(json.dumps(bad_image, ensure_ascii=False).encode())[0], 201)
        records = self.dhnss_records()
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["imageFile"], "")
        self.assertNotIn("imageBase64", records[0])
        self.assertEqual(records[1]["imageFile"], "")
        self.assertEqual(records[1]["imageError"], "invalid_base64")
        self.assertEqual(records[1]["imageBase64"], "not-base64!!!")

    def test_dhnss_duplicate_remembers_new_idempotency_key(self):
        body = json.dumps(self.dhnss_event(), ensure_ascii=False).encode()
        self.assertEqual(self.post(body)[0], 201)
        status, _, response = self.post(body, key="late-key")
        self.assertEqual(status, 200)
        self.assertTrue(response["duplicate"])
        other = json.dumps(self.dhnss_event(deviceId="other"), ensure_ascii=False).encode()
        status, _, response = self.post(other, key="late-key")
        self.assertEqual(status, 409)
        self.assertEqual(response["error"], "idempotency_key_reused")
        self.assertEqual(len(self.dhnss_records()), 1)

    def test_dhnss_non_string_image_is_preserved_with_error(self):
        payload = self.dhnss_event(deviceId="1525", imageBase64=["not-a-string"])
        self.assertEqual(self.post(json.dumps(payload, ensure_ascii=False).encode())[0], 201)
        record = self.dhnss_records()[0]
        self.assertEqual(record["imageFile"], "")
        self.assertEqual(record["imageError"], "invalid_image_type")
        self.assertEqual(record["imageBase64"], ["not-a-string"])

    def test_dhnss_lone_surrogate_is_rejected_without_files(self):
        payload = self.dhnss_event(deviceId="1526")
        payload["event"]["plateNumber"] = "\ud800"
        body = json.dumps(payload, ensure_ascii=True).encode()
        self.assertEqual(self.post(body)[0], 400)
        self.assertEqual(self.dhnss_records(), [])
        self.assertFalse((self.dahua / "images").exists())

    def test_dhnss_traffic_flow_event_adds_lane_lists(self):
        def lane(number, values):
            state = {
                "lane": number, "state": 3, "flow": 0, "period": 1,
                "vehicles": 0, "averageSpeed": 0.0, "averageLength": 0.0,
                "timeOccupyRatio": 1.9, "spaceOccupyRatio": 0.0,
                "spaceHeadway": 0.0, "timeHeadway": 0.0, "density": 0.0,
                "backOfQueue": 0, "backOfQueueEx": 0.0, "jamStateName": "通畅",
                "leftVehicles": 0, "rightVehicles": 0, "straightVehicles": 0,
            }
            state.update(values)
            return state

        payload = {
            "source": "DHNSS",
            "deviceId": "2653",
            "channel": 0,
            "alarmType": 281,
            "alarmTypeHex": "0x119",
            "eventName": "交通流量统计",
            "eventTypeString": "trafficFlowState",
            "event": {
                "eventType": 281,
                "eventName": "交通流量统计",
                "eventTime": "2026/12/16 10:40:01",
                "flowStates": [
                    lane(1, {}),
                    lane(2, {"vehicles": 1, "averageSpeed": 41.706, "averageLength": 10.0,
                             "timeOccupyRatio": 2.3, "spaceOccupyRatio": 17.5}),
                    lane(3, {"vehicles": 2, "averageSpeed": 38.896202, "averageLength": 19.0,
                             "timeOccupyRatio": 3.8333335, "spaceOccupyRatio": 0.0,
                             "spaceHeadway": 93.38329, "timeHeadway": 8.643, "density": 0.0,
                             "backOfQueue": 0, "backOfQueueEx": 0.0, "jamStateName": "通畅",
                             "leftVehicles": 0, "rightVehicles": 0, "straightVehicles": 0}),
                    lane(4, {"vehicles": 10, "averageSpeed": 26.06544, "averageLength": 92.0,
                             "timeOccupyRatio": 30.01, "spaceHeadway": 28.037243,
                             "timeHeadway": 3.8723333}),
                ],
            },
            "timestamp": 1765706722000,
            "receivedAt": "2026-12-16 10:40:01.000",
            "hasImage": False,
            "imageSize": 0,
        }
        status, _, _ = self.post(json.dumps(payload, ensure_ascii=False).encode())
        self.assertEqual(status, 201)
        record = self.dhnss_records("2026-12-16-10")[0]
        flow = record["trafficFlow"]
        self.assertEqual(flow["eventTime"], "2026/12/16 10:40:01")
        self.assertEqual(list(flow), ["eventTime", "lane1", "lane2", "lane3", "lane4"])
        expected_fields = [field for field, _ in LANE_FLOW_FIELDS]
        for lane_key in ("lane1", "lane2", "lane3", "lane4"):
            self.assertEqual(len(flow[lane_key]), 1)
            self.assertEqual(list(flow[lane_key][0]), expected_fields)
        self.assertEqual(flow["lane3"][0], {
            "vehicles": 2, "averageSpeed": 38.896202, "averageLength": 19.0,
            "timeOccupyRatio": 3.8333335, "spaceOccupyRatio": 0.0,
            "spaceHeadway": 93.38329, "timeHeadway": 8.643, "density": 0.0,
            "backOfQueue": 0, "backOfQueueEx": 0.0, "jamStateName": "通畅",
            "leftVehicles": 0, "rightVehicles": 0, "straightVehicles": 0,
        })
        self.assertEqual(flow["lane2"][0]["vehicles"], 1)
        self.assertEqual(flow["lane4"][0]["vehicles"], 10)

    def test_traffic_flow_groups_lanes_present_and_ignores_invalid_lane(self):
        payload = {
            "eventName": "交通流量统计",
            "event": {
                "eventTime": "2026/12/16 10:40:01",
                "flowStates": [
                    {"lane": 1, "vehicles": 1},
                    {"lane": 1, "vehicles": 2},
                    {"lane": 9, "vehicles": 3},
                    {"lane": True, "vehicles": 4},
                ],
            },
        }
        flow = traffic_flow(payload)
        self.assertEqual(list(flow), ["eventTime", "lane1", "lane9"])
        self.assertEqual([item["vehicles"] for item in flow["lane1"]], [1, 2])
        self.assertEqual([item["vehicles"] for item in flow["lane9"]], [3])
        self.assertEqual(traffic_flow({"eventName": "超速", "event": {}}), None)

    def test_payload_limit_is_10_mib(self):
        self.assertEqual(MAX_BODY, 10 * 1024 * 1024)
        body = json.dumps({"pad": "x" * (1 << 20)}).encode()
        self.assertEqual(self.post(body)[0], 201)
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            connection.putrequest("POST", PATH)
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", str(MAX_BODY + 1))
            connection.endheaders()
            response = connection.getresponse()
            self.assertEqual(response.status, 413)
            self.assertEqual(json.loads(response.read())["error"], "payload_too_large")
        finally:
            connection.close()

    def test_accepts_json_content_type_with_charset(self):
        status, _, _ = self.request("POST", PATH, b'{"ok":true}',
                                    {"Content-Type": "application/json;charset=UTF-8"})
        self.assertEqual(status, 201)

    def test_non_dhnss_payload_still_uses_generic_ingest(self):
        self.assertEqual(self.post(b'{"source":"OTHER","value":1}')[0], 201)
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(self.dhnss_records(), [])

    def test_stores_json_and_deduplicates_by_idempotency_key(self):
        body = b'{"camera_id":"cam-1","count":3}'
        status, content_type, response = self.post(body, key="push-1")
        self.assertEqual(status, 201)
        self.assertEqual(content_type, "application/json")
        self.assertFalse(response["duplicate"])
        self.assertEqual(response["sha256"], hashlib.sha256(body).hexdigest())

        status, _, response = self.post(body, key="push-1")
        self.assertEqual(status, 200)
        self.assertTrue(response["duplicate"])
        self.assertEqual(len(self.records()), 1)
        record = self.records()[0]
        self.assertEqual(record["payload"], {"camera_id": "cam-1", "count": 3})
        self.assertEqual(record["idempotency_key"], "push-1")

    def test_rejects_reused_key_with_different_payload(self):
        self.assertEqual(self.post(b'{"value":1}', key="push-1")[0], 201)
        status, _, response = self.post(b'{"value":2}', key="push-1")
        self.assertEqual(status, 409)
        self.assertEqual(response["error"], "idempotency_key_reused")
        self.assertEqual(len(self.records()), 1)

    def test_concurrent_retry_with_same_key_stores_once(self):
        barrier = threading.Barrier(2)
        results = []

        def send():
            barrier.wait()
            results.append(self.post(b'{"concurrent":true}', key="push-concurrent"))

        threads = [threading.Thread(target=send) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(status for status, _, _ in results), [200, 201])
        self.assertEqual(len(self.records()), 1)

    def test_rejects_non_standard_json(self):
        self.assertEqual(self.post(b'{"value":NaN}')[0], 400)
        self.assertEqual(self.post(b'{"value":"\\ud800"}')[0], 400)
        self.assertEqual(self.records(), [])

    def test_rejects_invalid_requests_without_storing_them(self):
        self.assertEqual(self.request("POST", PATH, b"{}")[0], 400)
        self.assertEqual(self.request("POST", PATH, b"not-json",
                                     {"Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.request("POST", "/other", b"{}",
                                     {"Content-Type": "application/json"})[0], 404)
        self.assertEqual(self.records(), [])

    def test_health_and_ingest_are_get_guarded(self):
        self.assertEqual(self.request("GET", "/health")[0], 200)
        self.assertEqual(self.request("GET", PATH)[0], 404)


if __name__ == "__main__":
    unittest.main()
