import unittest
from datetime import datetime, timedelta, timezone

from pcu import CAMERA_NAMES, PcuCalculator, rolling_hour_bounds


def counts(**values):
    return [{"class_name": name, "count": count} for name, count in values.items()]


class PcuCalculatorTests(unittest.TestCase):
    def setUp(self):
        self.logs = []
        self.pcu = PcuCalculator(log=self.logs.append)

    def test_roundabout_example_matches_weighted_sum(self):
        values = counts(**{
            "Coach": 10,
            "Franchised Bus": 43,
            "HGV": 54,
            "LGV": 128,
            "Light Bus": 15,
            "MGV": 8,
            "Motorcycle": 19,
            "PLB GMB": 21,
            "Private Car": 541,
            "Taxi": 134,
            "Van": 80,
            "Container": 1,
        })
        # 1375.35 -> round half up -> 1375
        self.assertEqual(self.pcu.pcu("3150", values), 1375)

    def test_each_set_uses_its_own_coefficients(self):
        self.assertEqual(self.pcu.pcu("2751", counts(MGV=1)), 2)       # signal 1.75
        self.assertEqual(self.pcu.pcu("3150", counts(MGV=1)), 3)       # roundabout 2.8
        self.assertEqual(self.pcu.pcu("2763", counts(MGV=1)), 2)       # urban 2.0
        self.assertEqual(self.pcu.pcu("radar1", counts(HGV=1)), 3)      # urban 2.5
        self.assertEqual(self.pcu.set_for("radar1"), "urban")
        self.assertEqual(self.pcu.pcu("2751", counts(Container=1)), 2)  # signal HGV fallback
        self.assertEqual(self.pcu.pcu("3150", counts(Container=1)), 3)  # roundabout HGV fallback
        self.assertEqual(self.pcu.pcu("2763", counts(Container=1)), 3)  # urban tractor unit

    def test_camera_name_prefix_is_ignored(self):
        self.assertEqual(self.pcu.pcu("cam3150", counts(**{"Private Car": 2})), 2)
        self.assertEqual(self.pcu.pcu("CAM3150", counts(**{"Private Car": 2})), 2)
        self.assertEqual(self.pcu.pcu("3150", counts(**{"Private Car": 2})), 2)
        self.assertEqual(self.pcu.pcu("T3150", counts(**{"Private Car": 2})), 2)
        self.assertEqual(self.pcu.pcu("13163", counts(**{"Private Car": 2})), 2)
        self.assertEqual(self.pcu.capacity("14256"), 5400)
        self.assertEqual(self.pcu.capacity("T3151"), 2000)

    def test_round_half_up_not_bankers_rounding(self):
        # 15 * 1.1 = 16.5; Python round(16.5) would be 16.
        self.assertEqual(self.pcu.pcu("3150", counts(Van=15)), 17)

    def test_rolling_hour_bounds_end_at_latest_15m_boundary(self):
        tz = timezone(timedelta(hours=8))
        self.assertEqual(
            rolling_hour_bounds(datetime(2026, 12, 16, 15, 20, tzinfo=tz)),
            ("2026-12-16T06:15:00.000+00:00", "2026-12-16T07:15:00.000+00:00"))
        self.assertEqual(
            rolling_hour_bounds(datetime(2026, 12, 16, 16, 0, tzinfo=tz)),
            ("2026-12-16T07:00:00.000+00:00", "2026-12-16T08:00:00.000+00:00"))

    def test_missing_camera_returns_zero_and_warns_once(self):
        self.assertEqual(self.pcu.pcu("not-configured", counts(**{"Private Car": 10})), 0)
        self.assertEqual(self.pcu.pcu("not-configured", counts(**{"Private Car": 10})), 0)
        self.assertEqual(len(self.logs), 1)
        self.assertIn("missing coefficient set", self.logs[0])

    def test_unmapped_class_is_skipped_and_warns(self):
        self.assertEqual(self.pcu.pcu("3150", counts(**{"Unknown": 10, "Private Car": 1})), 1)
        self.assertTrue(any("missing PCU coefficient" in line for line in self.logs))

    def test_missing_camera_list(self):
        self.assertEqual(self.pcu.missing(["3150", "9999", "cam2751"]), ["9999"])

    def test_capacity_mapping_matches_screening_values(self):
        expected = {
            "2751": 1700, "2748": 2600, "2981": 1700, "2750": 1700,
            "2743": 1700, "3149": 2000, "3151": 2000, "2756": 2000,
            "3150": 2000, "2763": 5400, "2762": 5400, "2761": 1700,
            "2744": 2600, "2760": 1700,
        }
        for name, capacity in expected.items():
            with self.subTest(camera=name):
                self.assertEqual(self.pcu.capacity(name), capacity)

    def test_all_live_streams_have_a_capacity_and_coefficient_set(self):
        self.assertEqual(len(CAMERA_NAMES), 14)
        for name in CAMERA_NAMES.values():
            with self.subTest(camera=name):
                self.assertIsNotNone(self.pcu.capacity(name))
                self.assertIsNotNone(self.pcu.set_for(name))

    def test_vc_uses_capacity_and_rounds_to_three_decimals(self):
        self.assertEqual(self.pcu.vc("2751", 600), 0.353)
        self.assertEqual(self.pcu.vc("3150", 700), 0.35)
        self.assertIsNone(self.pcu.vc("not-configured", 100))
        self.assertEqual(self.pcu.missing_capacity(["3150", "14256", "cam2751"]), [])
        self.assertEqual(self.pcu.missing_capacity(["3150", "9999"]), ["9999"])

    def test_interval_metrics_normalise_to_hourly_rates(self):
        metrics = self.pcu.interval_metrics("2751", counts(**{"Private Car": 2}), 900)
        self.assertEqual(metrics["total"], 2)
        self.assertEqual(metrics["pcu"], 2)
        self.assertEqual(metrics["veh/h"], 8)
        self.assertEqual(metrics["pcu/h"], 8)
        self.assertEqual(metrics["v/c"], 0.005)


if __name__ == "__main__":
    unittest.main()
