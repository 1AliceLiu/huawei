from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np
from ultralytics.engine.results import Results

from deepstream_adapter import NativeTracker
from deepstream_weak import WeakContinuation, continue_weak
from region_calibration import CalibrationStore
from traffic_api import EventStore, TrafficCamera
from traffic_count import LineCounter


CAL = {'roi': [[.1,.1],[.9,.1],[.9,.9],[.1,.9]], 'line': [[.2,.5],[.8,.5]],
       'direction': [[.5,.2],[.5,.8]], 'frame_size': [1000,1000]}


def feed(bridge, camera, image, now, rows, ids):
    tensor = np.zeros((300, 6), np.float32)
    native_ids = list(ids)
    additions = bridge.candidates(camera, tensor, rows, ids, now, 0, 1000, 1000)
    rows = rows + [row for _, row in additions]
    ids = ids + [identity for identity, _ in additions]
    prepared = camera.tracker.prepare(rows, ids)
    camera.process(Results(image, path='test', names={0: 'Car', 1: 'Truck'}, boxes=prepared), now, 0)
    bridge.remember(rows, ids, native_ids, now, additions, camera=camera)
    return additions


class WeakTests(unittest.TestCase):
    def test_real_weak_crossing_is_unique_and_stream_local(self):
        with tempfile.TemporaryDirectory() as folder:
            calibrations = CalibrationStore(Path(folder)/'cal.json')
            calibrations.save('a', CAL)
            store = EventStore(Path(folder)/'events.sqlite3', {0:'Car'})
            try:
                camera = TrafficCamera('a','a',calibrations,store)
                camera.tracker = NativeTracker()
                bridge, other = WeakContinuation(), WeakContinuation()
                image = np.zeros((1000,1000,3),np.uint8)
                for frame,bottom in enumerate([480,490,502.23,510]):
                    now = 100+frame*.1
                    row = [450,bottom-100,550,bottom,.9 if frame<2 else .011,0]
                    rows,ids = ([row],[1]) if frame<2 else ([],[])
                    tensor = np.zeros((300,6),np.float32)
                    tensor[0] = np.array(row)*[.64,.36,.64,.36,1,1]+[0,140,0,140,0,0]
                    native_ids = list(ids)
                    additions = bridge.candidates(camera,tensor,rows,ids,now,0,1000,1000)
                    self.assertEqual(len(additions),int(frame>=2))
                    self.assertFalse(other.candidates(camera,tensor,[],[],now,0,1000,1000))
                    rows += [r for _,r in additions]
                    ids += [i for i,_ in additions]
                    prepared = camera.tracker.prepare(rows,ids)
                    camera.process(Results(image,path='test',names={0:'Car'},boxes=prepared),now,0)
                    bridge.remember(rows,ids,native_ids,now,additions)
                    self.assertEqual(camera.counter.total,int(frame==3))
                self.assertFalse(bridge.candidates(camera,tensor,[],[],100.4,0,1000,1000))
                camera.counter.tracks[1]['counted'] = False
                self.assertFalse(bridge.candidates(camera,tensor,[],[],100.4,1,1000,1000))
                self.assertFalse(bridge.history)
                camera.flush(102)
                self.assertEqual(len(store.read(0,100)['events']),1)
            finally:
                store.close()

    def test_expiry_ambiguity_and_duplicate_class_boxes(self):
        counter = LineCounter(CAL,min_roi_observations=2)
        for identity in [1,2]:
            counter.observe(identity,[.5,.48],0,0)
            counter.observe(identity,[.5,.49],.1,0)
        camera = SimpleNamespace(counter=counter)
        old = dict(box=np.array([450,390,550,490]),previous=None,time=.1,reliable=.1)
        raw = [[450,394,550,494,.011,0]]
        self.assertEqual(len(continue_weak(camera,{1:old},raw,[],[],.2)),1)
        self.assertEqual(len(continue_weak(camera,{1:old},raw+[[451,394,551,494,.02,1]],[],[],.2)),1)
        self.assertFalse(continue_weak(camera,{1:old},raw,raw,[2],.2))
        self.assertFalse(continue_weak(camera,{1:old,2:old},raw,[],[],.2))
        self.assertFalse(continue_weak(camera,{1:old},raw,[],[],.61))
        self.assertFalse(continue_weak(camera,{1:old},[[450,380,550,480,.02,0]],[],[],.2))
        self.assertFalse(continue_weak(camera,{1:old},
            [[430,394,530,494,.02,0],[470,394,570,494,.03,0]],[],[],.2))

    def test_coordinate_mapping_and_context_reset(self):
        calibration = dict(CAL)
        camera = SimpleNamespace(counter=None, camera_id='a', last_frame=None,
            calibration_store=SimpleNamespace(get=lambda _: calibration))
        bridge = WeakContinuation()
        tensor = np.zeros((300,6),np.float32)
        tensor[0] = [150,290,180,310,.011,0]
        bridge.candidates(camera,tensor,[],[],100,0,1920,1080)
        bridge.history[1] = dict(box=np.array([450,450,540,510]),previous=None,time=100,reliable=100)
        counter = LineCounter(dict(CAL,frame_size=[1920,1080]),min_roi_observations=2)
        counter.observe(1,[.25,.48],99.9,0)
        counter.observe(1,[.25,.49],100,0)
        camera.counter = counter
        additions = bridge.candidates(camera,tensor,[],[],100.1,0,1920,1080)
        np.testing.assert_allclose(additions[0][1][:4],[450,450,540,510])
        calibration = dict(CAL,line=[[.2,.6],[.8,.6]])
        self.assertFalse(bridge.candidates(camera,tensor,[],[],100.2,0,1920,1080))
        self.assertFalse(bridge.history)
        bridge.history[1] = dict(box=np.array([450,450,540,510]),previous=None,time=100.2,reliable=100.2)
        self.assertFalse(bridge.candidates(camera,tensor,[],[],100.3,0,960,540))
        self.assertFalse(bridge.history)

    def test_occlusion_hold_recovers_same_id_and_keeps_class_vote(self):
        with tempfile.TemporaryDirectory() as folder:
            calibrations = CalibrationStore(Path(folder)/'cal.json')
            calibrations.save('a', CAL)
            store = EventStore(Path(folder)/'events.sqlite3', {0: 'Car', 1: 'Truck'})
            try:
                camera = TrafficCamera('a', 'a', calibrations, store)
                camera.tracker = NativeTracker()
                bridge = WeakContinuation(2.0)
                image = np.zeros((1000, 1000, 3), np.uint8)
                feed(bridge, camera, image, 100, [[430,380,530,482,.9,0]], [1])
                feed(bridge, camera, image, 100.1, [[430,382,530,484,.9,0]], [1])
                for now in (100.2, 100.4, 100.6, 100.8):
                    feed(bridge, camera, image, now, [[420,360,540,480,.9,1]], [2])
                    self.assertEqual(camera.counter.total, 0)
                self.assertGreaterEqual(bridge.holds, 1)
                feed(bridge, camera, image, 100.9, [[430,425,530,525,.9,1]], [1])
                self.assertEqual(camera.counter.total, 1)
                camera.flush(102)
                self.assertEqual([e['class_name'] for e in store.read(0, 100)['events']], ['Car'])
            finally:
                store.close()

    def test_occlusion_hold_recovers_new_native_id_once(self):
        with tempfile.TemporaryDirectory() as folder:
            calibrations = CalibrationStore(Path(folder)/'cal.json')
            calibrations.save('a', CAL)
            store = EventStore(Path(folder)/'events.sqlite3', {0: 'Car', 1: 'Truck'})
            try:
                camera = TrafficCamera('a', 'a', calibrations, store)
                camera.tracker = NativeTracker()
                bridge = WeakContinuation(2.0)
                image = np.zeros((1000, 1000, 3), np.uint8)
                feed(bridge, camera, image, 100, [[430,380,530,482,.9,0]], [1])
                feed(bridge, camera, image, 100.1, [[430,382,530,484,.9,0]], [1])
                for now in (100.2, 100.4, 100.6, 100.8):
                    feed(bridge, camera, image, now, [[420,360,540,480,.9,1]], [2])
                feed(bridge, camera, image, 100.9,
                     [[420,360,540,480,.9,1], [430,425,530,525,.9,1]], [2, 9])
                self.assertEqual(bridge.recoveries, 1)
                self.assertEqual(camera.counter.total, 1)
                feed(bridge, camera, image, 101.0, [[420,360,540,480,.9,1], [430,415,530,515,.9,1]], [2, 9])
                feed(bridge, camera, image, 101.1, [[420,360,540,480,.9,1], [430,425,530,525,.9,1]], [2, 9])
                self.assertEqual(camera.counter.total, 1)
            finally:
                store.close()

    def test_missing_vehicle_without_cover_keeps_half_second_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            calibrations = CalibrationStore(Path(folder)/'cal.json')
            calibrations.save('a', CAL)
            store = EventStore(Path(folder)/'events.sqlite3', {0: 'Car', 1: 'Truck'})
            try:
                camera = TrafficCamera('a', 'a', calibrations, store)
                camera.tracker = NativeTracker()
                bridge = WeakContinuation(2.0)
                image = np.zeros((1000, 1000, 3), np.uint8)
                feed(bridge, camera, image, 100, [[430,380,530,482,.9,0]], [1])
                feed(bridge, camera, image, 100.1, [[430,382,530,484,.9,0]], [1])
                for now in (100.2, 100.4, 100.6, 100.8):
                    feed(bridge, camera, image, now, [[100,360,200,480,.9,1]], [2])
                feed(bridge, camera, image, 100.9, [[430,425,530,525,.9,0]], [1])
                self.assertEqual((bridge.holds, camera.counter.total), (0, 0))
            finally:
                store.close()

    def test_zero_occlusion_hold_restores_previous_counting_behaviour(self):
        with tempfile.TemporaryDirectory() as folder:
            calibrations = CalibrationStore(Path(folder)/'cal.json')
            calibrations.save('a', CAL)
            store = EventStore(Path(folder)/'events.sqlite3', {0: 'Car', 1: 'Truck'})
            try:
                camera = TrafficCamera('a', 'a', calibrations, store)
                camera.tracker = NativeTracker()
                bridge = WeakContinuation(0)
                image = np.zeros((1000, 1000, 3), np.uint8)
                feed(bridge, camera, image, 100, [[430,380,530,482,.9,0]], [1])
                feed(bridge, camera, image, 100.1, [[430,382,530,484,.9,0]], [1])
                for now in (100.2, 100.4, 100.6, 100.8):
                    feed(bridge, camera, image, now, [[420,360,540,480,.9,1]], [2])
                feed(bridge, camera, image, 100.9, [[430,425,530,525,.9,1]], [1])
                self.assertEqual((bridge.holds, bridge.recoveries, camera.counter.total), (0, 0, 0))
            finally:
                store.close()

    def test_held_track_prediction_uses_history_velocity_once(self):
        counter = LineCounter(CAL, min_roi_observations=2, allow_prediction=True)
        counter.observe(1, [.5, .48], 0, 0)
        counter.observe(1, [.5, .49], .1, 0)
        counter.hold(1, .2, 5.0)
        camera = SimpleNamespace(counter=counter)
        bridge = WeakContinuation(5.0)
        bridge.history = {1: dict(box=np.array([450,395,550,495]), previous=np.array([450,380,550,480]),
                                   time=.1, previous_time=0.0, reliable=.1)}
        bridge.predict_held(camera, set(), .4)
        self.assertEqual((counter.total, counter.predictions, bridge.predictions), (1, 1, 1))
        bridge.predict_held(camera, set(), .5)
        self.assertEqual(counter.total, 1)

    def test_identity_recovery_requires_unique_old_track(self):
        counter = LineCounter(CAL, min_roi_observations=2)
        for identity in (1, 2):
            counter.observe(identity, [.5, .48], 0, 0)
            counter.observe(identity, [.5, .49], .1, 0)
            counter.hold(identity, .2, 2.0)
        camera = SimpleNamespace(counter=counter)
        bridge = WeakContinuation(2.0)
        bridge.history = {identity: dict(box=np.array([450,380,550,490]), previous=None,
                                        time=.1, reliable=.1) for identity in (1, 2)}
        bridge.recover_identities(camera, [[450,420,550,520,.9,0]], [9], .3)
        self.assertEqual(bridge.recoveries, 0)
        self.assertTrue(counter.holding(1, .3))
        self.assertTrue(counter.holding(2, .3))

    def test_held_track_can_continue_from_weak_detection_beyond_half_second(self):
        counter = LineCounter(CAL, min_roi_observations=2)
        counter.observe(1, [.5, .48], 0, 0)
        counter.observe(1, [.5, .49], .1, 0)
        counter.hold(1, .2, 2.0)
        camera = SimpleNamespace(counter=counter)
        old = dict(box=np.array([450,390,550,490]), previous=None, time=.1, reliable=.1)
        raw = [[450,394,550,494,.011,0]]
        self.assertEqual(continue_weak(camera, {1: old}, raw, [], [], .8, .5), [])
        self.assertEqual(len(continue_weak(camera, {1: old}, raw, [], [], .8, 2.0)), 1)

    def test_shadow_override_preserves_other_camera_refresh(self):
        from deepstream_worker import ShadowCalibrationStore
        with tempfile.TemporaryDirectory() as folder:
            base = CalibrationStore(Path(folder)/'base.json')
            base.save('258',CAL); base.save('other',CAL)
            overrides = CalibrationStore(Path(folder)/'override.json')
            moved = dict(CAL,line=[[.2,.6],[.8,.6]])
            overrides.save('258',moved)
            merged = ShadowCalibrationStore(base.path,overrides.path)
            self.assertEqual(merged.get('258'),moved)
            self.assertEqual(merged.get('other'),CAL)
            self.assertEqual(base.get('258'),CAL)
            base.save('other',moved)
            self.assertEqual(merged.get('other'),moved)
            self.assertEqual(ShadowCalibrationStore(base.path).get('258'),CAL)


if __name__ == '__main__':
    unittest.main()
