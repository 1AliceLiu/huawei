import tempfile
from pathlib import Path
import unittest

import numpy as np
from ultralytics.engine.results import Results

from deepstream_adapter import NativeTracker, SourceClock
from region_calibration import CalibrationStore
from traffic_api import EventStore, TrafficCamera
from scripts.compare_deepstream import deltas


class AdapterTests(unittest.TestCase):
    def test_identity_survives_nms_reordering_and_float32_boxes(self):
        tracker = NativeTracker()
        identity = (1 << 63) + 123
        rows = tracker.prepare([[1, 2, 30, 40, .9, 0], [2, 3, 31, 41, .8, 1]], [identity, 9])
        result = Results(np.zeros((50, 50, 3), np.uint8), path="test", names={0: "car", 1: "bus"}, boxes=rows)
        tracker.reset()
        tracks = tracker.update(result.boxes[[1, 0]].numpy())
        self.assertEqual(tracks[0][4], 9)
        self.assertEqual(tracks[1][4], identity)
        self.assertEqual(tracks[1][-1], 1)

    def test_rejects_nonfinite_and_mismatched_native_rows(self):
        for rows, ids in [([[0, 0, 1, 1, float("nan"), 0]], [1]), ([[0, 0, 1, 1, .9, 0]], [])]:
            with self.assertRaises(ValueError):
                NativeTracker().prepare(rows, ids)

    def test_native_identity_counts_one_crossing_with_existing_counter(self):
        calibration = {"roi": [[.1, .1], [.9, .1], [.9, .9], [.1, .9]],
                       "line": [[.2, .5], [.8, .5]], "direction": [[.5, .2], [.5, .8]],
                       "frame_size": [1000, 1000]}
        with tempfile.TemporaryDirectory() as folder:
            calibrations = CalibrationStore(Path(folder) / "calibration.json")
            calibrations.save("camera", calibration)
            store = EventStore(Path(folder) / "events.sqlite3", {0: "Car"})
            try:
                camera = TrafficCamera("camera", "test", calibrations, store)
                camera.tracker = NativeTracker()
                for i, bottom in enumerate([400, 430, 470, 520, 560, 590]):
                    rows = camera.tracker.prepare([[440, bottom - 180, 560, bottom, .9, 0]], [(1 << 63) + 123])
                    result = Results(np.zeros((1000, 1000, 3), np.uint8), path="test", names={0: "Car"}, boxes=rows)
                    camera.process(result, 100 + i * .1, 0)
                camera.flush(102)
                events = store.read(0, 100)["events"]
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["class_name"], "Car")
            finally:
                store.close()

    def test_source_clock_reanchors_on_reset_or_stall(self):
        clock = SourceClock()
        self.assertEqual(clock.observe(1000000000, 100), (100, 0))
        self.assertEqual(clock.observe(1100000000, 100.2), (100.1, 0))
        self.assertEqual(clock.observe(0, 101), (101, 1))
        self.assertEqual(clock.observe(100000000, 110), (110, 2))
        with self.assertRaises(ValueError):
            clock.observe((1 << 64) - 1, 111)

    def test_count_deltas_use_camera_and_class_ids(self):
        def snapshot(n):
            return {"cameras": [{"camera_id": "a", "camera_name": "13", "counts": [
                {"class_id": 8, "class_name": "Private Car", "count": n}]}]}
        self.assertEqual(deltas(snapshot(3), snapshot(7))["cameras"][0]["total"], 4)
        with self.assertRaises(ValueError):
            deltas(snapshot(7), snapshot(3))


if __name__ == "__main__":
    unittest.main()
