import http.client
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import zipfile

from PIL import Image

from realtime_web import MJPEGHandler, serve


class RadarImageTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.dahua = Path(self.folder.name) / "dahua-radar"
        self.dahua.mkdir(parents=True)
        self.sha = "a" * 64
        image = Image.new("RGB", (400, 300), (120, 120, 120))
        for y in range(56):
            for x in range(400):
                image.putpixel((x, y), (0, 0, 0))
        path = self.dahua / "images" / "2026-12-16" / f"{self.sha}.jpg"
        path.parent.mkdir(parents=True)
        image.save(path, format="JPEG", quality=95)
        self.image_path = path
        event = {
            "eventType": 1036, "eventName": "车辆缓行",
            "boundingLeft": 2000, "boundingTop": 1000,
            "boundingRight": 4000, "boundingBottom": 3000,
            "eventTime": "2026/12/16 16:02:32", "receiveTime": "2026-12-16 16:02:33.286",
        }
        record = {
            "source": "DHNSS", "deviceId": "2653", "channel": 0,
            "alarmTypeHex": "0x40c", "eventName": "车辆缓行",
            "eventTypeString": "trafficSmallDisplacement",
            "event": event,
            "receivedAt": "2026-12-16 16:02:33.000",
            "hasImage": True, "imageFile": f"images/2026-12-16/{self.sha}.jpg",
            "sha256": self.sha,
        }
        event_file = self.dahua / "2026-12-16" / "raw-events-2026-12-16-16.jsonl"
        event_file.parent.mkdir(parents=True)
        event_file.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
        patcher = patch.object(MJPEGHandler, "dahua_folder", self.dahua)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = serve("127.0.0.1", 0)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()
        finally:
            connection.close()

    def test_event_query_includes_image_url_and_image_has_bbox(self):
        status, _, body = self.get("/api/traffic/radar-events?hour=2026-12-16-16")
        self.assertEqual(status, 200)
        data = json.loads(body)
        image_url = data["events"][0]["imageUrl"]
        self.assertEqual(urlsplit(image_url).path, "/api/traffic/radar-events/image")
        status, content_type, image_bytes = self.get(image_url)
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "image/jpeg")
        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        self.assertEqual(image.size, (400, 300))
        # content top=56, content height=244; x=2000/8192*400=98..195, y=56+1000/8192*244=86
        pixel = image.getpixel((140, 86))
        self.assertGreater(pixel[0], 200)
        self.assertLess(pixel[1], 50)
        self.assertLess(pixel[2], 50)

    def test_image_falls_back_to_archive_zip(self):
        raw = self.image_path.read_bytes()
        self.image_path.unlink()
        archive_dir = self.dahua / "archives"
        archive_dir.mkdir()
        with zipfile.ZipFile(archive_dir / "2026-12-16-30.zip", "w") as archive:
            archive.writestr(f"{self.sha}.jpg", raw)
        status, content_type, _ = self.get(
            f"/api/traffic/radar-events/image?hour=2026-12-16-16&sha256={self.sha}")
        self.assertEqual((status, content_type), (200, "image/jpeg"))

    def test_image_errors(self):
        for path, expected in (
                ("/api/traffic/radar-events/image?hour=bad&sha256=" + self.sha, 400),
                ("/api/traffic/radar-events/image?hour=2026-12-16-16&sha256=bad", 400),
                ("/api/traffic/radar-events/image?hour=2026-12-16-16&sha256=" + "b" * 64, 404),
                ("/api/traffic/radar-events/image?hour=2026-12-16-17&sha256=" + self.sha, 404)):
            status, _, _ = self.get(path)
            self.assertEqual(status, expected, path)


if __name__ == "__main__":
    unittest.main()
