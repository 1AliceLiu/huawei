import unittest

from traffic_count import LineCounter


CALIBRATION = {
    "roi": [[.1, .1], [.9, .1], [.9, .9], [.1, .9]],
    "line": [[.2, .5], [.8, .5]],
    "direction": [[.5, .2], [.5, .8]],
    "frame_size": [1000, 1000],
}

CLASS_CALIBRATION = dict(CALIBRATION, class_roi=[[.1, .1], [.4, .1], [.4, .45], [.1, .45]])


class LineCounterTests(unittest.TestCase):
    def test_forward_crossing_counts_once_per_track(self):
        counter = LineCounter(CALIBRATION)
        self.assertIsNone(counter.observe(7, [.5, .4], 0, 'Truck'))
        event = counter.observe(7, [.5, .6], .04, 'Truck')
        self.assertEqual(event['track_id'], 7)
        self.assertEqual(event['label'], 'Truck')
        self.assertEqual(counter.total, 1)
        counter.observe(7, [.5, .4], .08, 'Truck')
        counter.observe(7, [.5, .6], .12, 'Truck')
        self.assertEqual(counter.total, 1)

    def test_reverse_traffic_and_line_extensions_do_not_count(self):
        counter = LineCounter(CALIBRATION)
        for track_id, points in ((1, [[.5, .6], [.5, .4]]),
                                 (2, [[.85, .4], [.85, .6]]),
                                 (3, [[.95, .4], [.95, .6]])):
            for i, point in enumerate(points):
                counter.observe(track_id, point, i * .04, 'Car')
        self.assertEqual(counter.total, 0)

    def test_deadband_prevents_line_jitter_from_counting(self):
        counter = LineCounter(CALIBRATION)
        for i, y in enumerate([.49, .501, .499, .502, .498]):
            counter.observe(1, [.5, y], i * .04, 'Car')
        self.assertEqual(counter.total, 0)
        counter.observe(1, [.5, .51], .2, 'Car')
        self.assertEqual(counter.total, 1)

    def test_curve_around_line_endpoint_does_not_invent_a_crossing(self):
        counter = LineCounter(CALIBRATION)
        for i, point in enumerate([[.15, .49], [.15, .502], [.5, .502], [.5, .51]]):
            counter.observe(1, point, i * .04, 'Car')
        self.assertEqual(counter.total, 0)

    def test_crossing_candidate_preserves_actual_intersection_through_deadband(self):
        counter = LineCounter(CALIBRATION)
        for i, point in enumerate([[.5, .49], [.5, .502], [.85, .502], [.85, .51]]):
            counter.observe(1, point, i * .04, 'Car')
        self.assertEqual(counter.total, 1)
        self.assertEqual(counter.events[0]['crossing_x'], .5)

    def test_exact_line_touch_requires_continuing_to_opposite_side(self):
        counter = LineCounter(CALIBRATION)
        for i, y in enumerate([.49, .5, .49]):
            counter.observe(1, [.5, y], i * .04, 'Car')
        self.assertEqual(counter.total, 0)
        counter.observe(1, [.5, .5], .12, 'Car')
        counter.observe(1, [.5, .51], .16, 'Car')
        self.assertEqual(counter.total, 1)

    def test_tracker_reset_does_not_suppress_new_vehicle_reusing_numeric_id(self):
        counter = LineCounter(CALIBRATION)
        counter.observe(1, [.5, .4], 0, 'Car')
        counter.observe(1, [.5, .6], .04, 'Car')
        counter.new_segment()
        counter.observe(1, [.5, .4], 10, 'Car')
        counter.observe(1, [.5, .6], 10.04, 'Car')
        self.assertEqual(counter.total, 2)
        self.assertEqual([event['tracking_epoch'] for event in counter.events], [0, 1])

    def test_long_tracking_gap_does_not_invent_a_crossing(self):
        counter = LineCounter(CALIBRATION)
        counter.observe(1, [.5, .4], 0, 'Car')
        counter.observe(1, [.5, .6], 1, 'Car')
        self.assertEqual(counter.total, 0)

    def test_switched_id_at_same_crossing_point_is_suppressed(self):
        counter = LineCounter(CALIBRATION)
        counter.observe(1, [.5, .49], 0, 'Car')
        self.assertEqual(counter.observe(1, [.5, .51], .04, 'Car')['number'], 1)
        counter.observe(2, [.5, .49], .1, 'Truck')
        self.assertIsNone(counter.observe(2, [.5, .51], .14, 'Truck'))
        self.assertEqual((counter.total, counter.duplicates), (1, 1))
        counter.observe(3, [.4, .49], .2, 'Car')
        counter.observe(3, [.4, .51], .24, 'Car')
        counter.observe(4, [.6, .49], .2, 'Car')
        counter.observe(4, [.6, .51], .24, 'Car')
        self.assertEqual(counter.total, 3)

    def test_predicted_crossing_counts_only_held_track_inside_geometry(self):
        counter = LineCounter(CALIBRATION, min_roi_observations=2, allow_prediction=True)
        counter.observe(1, [.5, .48], 0, 'Truck', .9)
        counter.observe(1, [.5, .49], .1, 'Truck', .9)
        self.assertTrue(counter.hold(1, .2, 5.0))
        event = counter.predict(1, [.5, .52], .4)
        self.assertTrue(event['predicted'])
        self.assertEqual((event['track_id'], event['label']), (1, 'Truck'))
        self.assertEqual(counter.total, 1)
        self.assertEqual(counter.predictions, 1)

    def test_prediction_is_disabled_or_rejected_outside_held_geometry(self):
        disabled = LineCounter(CALIBRATION, min_roi_observations=2)
        disabled.observe(1, [.5, .48], 0, 'Truck')
        disabled.observe(1, [.5, .49], .1, 'Truck')
        disabled.hold(1, .2, 5.0)
        self.assertIsNone(disabled.predict(1, [.5, .52], .4))
        self.assertEqual(disabled.total, 0)

        counter = LineCounter(CALIBRATION, min_roi_observations=2, allow_prediction=True)
        counter.observe(1, [.5, .48], 0, 'Truck')
        counter.observe(1, [.5, .49], .1, 'Truck')
        self.assertIsNone(counter.predict(1, [.5, .52], .4))
        self.assertTrue(counter.hold(1, .2, 5.0))
        self.assertIsNone(counter.predict(1, [.5, .48], .4))
        self.assertEqual(counter.total, 0)

        edge = LineCounter(CALIBRATION, min_roi_observations=2, allow_prediction=True)
        edge.observe(1, [.78, .48], 0, 'Truck')
        edge.observe(1, [.78, .49], .1, 'Truck')
        edge.hold(1, .2, 5.0)
        self.assertIsNone(edge.predict(1, [.85, .52], .4))

    def test_occlusion_hold_keeps_state_and_counts_after_real_recovery(self):
        counter = LineCounter(CALIBRATION, min_roi_observations=2)
        counter.observe(1, [.5, .48], 0, 'Truck', .9)
        counter.observe(1, [.5, .49], .1, 'Truck', .9)
        self.assertTrue(counter.hold(1, .2, 2.0))
        counter.expire(.9)
        self.assertEqual(counter.total, 0)
        event = counter.observe(1, [.5, .51], .95, 'Car', .9)
        self.assertEqual((event['track_id'], event['label']), (1, 'Truck'))
        self.assertEqual(counter.total, 1)
        counter.observe(1, [.5, .49], 1.1, 'Car')
        counter.observe(1, [.5, .51], 1.2, 'Car')
        self.assertEqual(counter.total, 1)

    def test_occlusion_hold_expiry_and_zero_seconds_keep_normal_gap_behaviour(self):
        for seconds, at in ((.5, 1.0), (0, .9)):
            with self.subTest(seconds=seconds):
                counter = LineCounter(CALIBRATION, min_roi_observations=2)
                counter.observe(1, [.5, .48], 0, 'Truck', .9)
                counter.observe(1, [.5, .49], .1, 'Truck', .9)
                self.assertEqual(counter.hold(1, .2, seconds), seconds > 0)
                counter.expire(at)
                self.assertIsNone(counter.observe(1, [.5, .51], at, 'Car'))
                self.assertEqual(counter.total, 0)

    def test_occluded_identity_recovery_requires_unique_new_id(self):
        counter = LineCounter(CALIBRATION, min_roi_observations=2)
        counter.observe(1, [.5, .48], 0, 'Truck', .9)
        counter.observe(1, [.5, .49], .1, 'Truck', .9)
        counter.observe(8, [.5, .48], .1, 'Car', .9)
        self.assertTrue(counter.hold(1, .2, 2.0))
        self.assertFalse(counter.recover(1, 8, .3))
        self.assertFalse(counter.recover(1, 1, .3))
        self.assertTrue(counter.recover(1, 9, .3))
        event = counter.observe(9, [.5, .51], .4, 'Car', .9)
        self.assertEqual((event['track_id'], event['label']), (9, 'Truck'))
        self.assertEqual(counter.total, 1)
        self.assertNotIn(1, counter.tracks)
        self.assertIsNone(counter.observe(9, [.5, .49], .6, 'Car', .9))
        self.assertEqual(counter.total, 1)

    def test_crossing_is_valid_when_vehicle_exits_roi_just_after_line(self):
        counter = LineCounter(CALIBRATION)
        counter.observe(1, [.5, .4], 0, 'Car')
        counter.observe(1, [.5, .95], .04, 'Car')
        self.assertEqual(counter.total, 1)

    def test_tracking_jump_from_outside_roi_does_not_count(self):
        counter = LineCounter(CALIBRATION)
        counter.observe(1, [.5, .05], 0, 'Car')
        counter.observe(1, [.5, .6], .04, 'Car')
        self.assertEqual(counter.total, 0)

    def test_direction_can_be_reversed_in_calibration(self):
        calibration = dict(CALIBRATION, direction=list(reversed(CALIBRATION['direction'])))
        counter = LineCounter(calibration)
        counter.observe(1, [.5, .6], 0, 'Car')
        counter.observe(1, [.5, .4], .04, 'Car')
        self.assertEqual(counter.total, 1)

    def test_incomplete_calibration_is_rejected(self):
        with self.assertRaises(ValueError):
            LineCounter(dict(CALIBRATION, line=[], direction=[]))

    def test_real_crossing_falls_back_to_count_votes_when_class_roi_is_empty(self):
        counter = LineCounter(CLASS_CALIBRATION, min_roi_observations=2)
        counter.observe(1, [.6, .48], 0, 'Truck', .9)
        counter.observe(1, [.6, .49], .1, 'Truck', .9)
        event = counter.observe(1, [.6, .52], .2, 'Truck', .9)
        self.assertEqual(event['label'], 'Truck')

    def test_predicted_crossing_falls_back_to_count_votes_when_class_roi_is_empty(self):
        counter = LineCounter(CLASS_CALIBRATION, min_roi_observations=2, allow_prediction=True)
        counter.observe(1, [.6, .48], 0, 'Truck', .9)
        counter.observe(1, [.6, .49], .1, 'Truck', .9)
        self.assertTrue(counter.hold(1, .2, 5.0))
        event = counter.predict(1, [.6, .52], .4)
        self.assertEqual(event['label'], 'Truck')

    def test_class_roi_votes_take_priority_over_count_votes(self):
        counter = LineCounter(CLASS_CALIBRATION, min_roi_observations=2, allow_prediction=True)
        counter.observe(1, [.3, .40], 0, 'Taxi', .9)
        counter.observe(1, [.3, .42], .1, 'Taxi', .9)
        counter.observe(1, [.6, .48], .2, 'Truck', .9)
        counter.observe(1, [.6, .49], .3, 'Truck', .9)
        self.assertTrue(counter.hold(1, .4, 5.0))
        event = counter.predict(1, [.6, .52], .6)
        self.assertEqual(event['label'], 'Taxi')

    def test_no_class_or_count_votes_remains_unknown(self):
        counter = LineCounter(CLASS_CALIBRATION, min_roi_observations=2, allow_prediction=True)
        counter.observe(1, [.6, .48], 0, 'Truck', 0)
        counter.observe(1, [.6, .49], .1, 'Truck', 0)
        self.assertTrue(counter.hold(1, .2, 5.0))
        event = counter.predict(1, [.6, .52], .4)
        self.assertIsNone(event['label'])


if __name__ == '__main__':
    unittest.main()
