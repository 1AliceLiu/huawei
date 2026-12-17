import json
from pathlib import Path
import tempfile
import unittest

from scripts.split_dahua_hourly import split_file


class SplitDahuaHourlyTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.daily = self.root / "2026-12-16" / "raw-events-2026-12-16.jsonl"
        self.daily.parent.mkdir()

    def record(self, device, event_time=None, received_at="2026-12-16 10:00:00.000"):
        payload = {"source": "DHNSS", "deviceId": device, "receivedAt": received_at,
                   "sha256": f"{device}-sha"}
        if event_time is not None:
            payload["event"] = {"eventTime": event_time}
        return payload

    def test_splits_by_hour_with_slash_and_fallback_without_deleting_source(self):
        rows = [
            self.record("a", "2026/12/16 09:05:00"),
            self.record("b", "2026-12-16 08:59:00"),
            self.record("c", "bad-time", "2026-12-16 11:22:33.000"),
        ]
        self.daily.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        original = self.daily.read_bytes()
        appended, skipped = split_file(self.daily, self.root)
        self.assertEqual(skipped, 0)
        self.assertEqual(sum(appended.values()), 3)
        self.assertEqual(self.daily.read_bytes(), original)

        expected = {
            "raw-events-2026-12-16-09.jsonl": ["a"],
            "raw-events-2026-12-16-08.jsonl": ["b"],
            "raw-events-2026-12-16-11.jsonl": ["c"],
        }
        for name, devices in expected.items():
            target = self.root / "2026-12-16" / name
            lines = target.read_text(encoding="utf-8").splitlines()
            self.assertEqual([json.loads(line)["deviceId"] for line in lines], devices)

        appended, skipped = split_file(self.daily, self.root)
        self.assertEqual((appended, skipped), ({}, 0))
        self.assertEqual(
            (self.root / "2026-12-16" / "raw-events-2026-12-16-09.jsonl").read_text(encoding="utf-8").count("\n"), 1)

    def test_skips_invalid_json_lines(self):
        self.daily.write_text('{"deviceId":"ok","receivedAt":"2026-12-16 10:00:00"}\nnot-json\n', encoding="utf-8")
        appended, skipped = split_file(self.daily, self.root)
        self.assertEqual(skipped, 1)
        self.assertEqual(sum(appended.values()), 1)


if __name__ == "__main__":
    unittest.main()
