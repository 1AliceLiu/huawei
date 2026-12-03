"""Short continuation of existing NvDCF IDs using real model detections."""
from collections import Counter

import numpy as np
import torch
from torchvision.ops import nms


def iou(a, b):
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return intersection / max(1e-6, (a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - intersection)


def _predicted(old, now):
    predicted = np.array(old['box'], dtype=float)
    if old['previous'] is not None and old['time'] > old['previous_time']:
        ratio = (now-old['time']) / (old['time']-old['previous_time'])
        displacement = (old['box'][:2] + old['box'][2:] - old['previous'][:2] - old['previous'][2:]) / 2
        predicted += np.tile(displacement * ratio, 2)
    return predicted


def _forward(counter, movement):
    directions = getattr(counter, "directions", None)
    if directions:
        best = float("-inf")
        for start, end in directions:
            direction = (np.array(end)-start) * [counter.width-1, counter.height-1]
            norm = np.linalg.norm(direction)
            if norm > 0:
                best = max(best, float(movement @ direction / norm))
        return best
    start, end = counter.calibration['direction']
    direction = (np.array(end)-start) * [counter.width-1, counter.height-1]
    return movement @ direction / np.linalg.norm(direction)


def _covered(box, row):
    # Heuristic cover: at least 30% overlap and a comparable detection area.
    area = (box[2]-box[0]) * (box[3]-box[1])
    cover_area = (row[2]-row[0]) * (row[3]-row[1])
    intersection = (max(0, min(box[2], row[2])-max(box[0], row[0]))
                    * max(0, min(box[3], row[3])-max(box[1], row[1])))
    return area > 0 and cover_area >= .3*area and intersection >= .3*area


def continue_weak(camera, history, raw, rows, identities, now, hold_s=.5):
    if camera.counter is None:
        return []
    if len(raw) > 1:
        boxes = torch.as_tensor(raw, dtype=torch.float32)
        raw = [raw[i] for i in nms(boxes[:, :4], boxes[:, 4], .8).tolist()]
    choices, uses = {}, Counter()
    for identity, old in history.items():
        state = camera.counter.tracks.get(identity)
        if not state or state['counted'] or state['roi_observations'] < 2:
            continue
        held = state.get('occluded_at') is not None and state['last_seen'] <= now <= state.get('hold_until', 0)
        limit = hold_s if held else .5
        if (identity in identities or not 0 < now-old['time'] <= limit
                or not 0 <= now-old['reliable'] <= limit):
            continue
        predicted = _predicted(old, now)
        eligible = []
        for index, row in enumerate(raw):
            if any(iou(row, r) > .5 for r in rows) or iou(predicted, row) < .5:
                continue
            movement = (np.array(row[:2])+row[2:4]-old['box'][:2]-old['box'][2:]) / 2
            if _forward(camera.counter, movement) >= -3:
                eligible.append(index)
        uses.update(eligible)
        if len(eligible) == 1:
            choices[identity] = eligible[0]
    return [(identity, raw[index]) for identity, index in choices.items() if uses[index] == 1]


class WeakContinuation:
    def __init__(self, hold_s=2.0):
        self.history = {}
        self.context = None
        self.observations = 0
        self.hold_s = hold_s
        self.holds = 0
        self.recoveries = 0
        self.predictions = 0

    def candidates(self, camera, values, rows, identities, now, generation, width, height):
        try:
            calibration = camera.calibration_store.get(camera.camera_id)
        except (OSError, ValueError):
            calibration = None
        context = (generation, width, height, calibration)
        if context != self.context:
            self.history.clear()
            self.context = context
        if camera.last_frame is not None and not 0 < now-camera.last_frame <= .5:
            self.history.clear()
        raw = np.asarray(values, dtype=np.float32).reshape(300, 6).copy()
        # nvinfer letterboxes the fixed 1920x1080 mux, then boxes map to source size.
        raw[:, [0, 2]] = np.clip(raw[:, [0, 2]] * width / 640, 0, width)
        raw[:, [1, 3]] = np.clip((raw[:, [1, 3]]-140) * height / 360, 0, height)
        raw = raw[np.isfinite(raw).all(axis=1) & (raw[:, 4] >= .01) & (raw[:, 4] <= 1)
                  & (raw[:, 5] >= 0) & (raw[:, 5] < 12) & (raw[:, 5] == np.floor(raw[:, 5]))
                  & (raw[:, 2] > raw[:, 0]) & (raw[:, 3] > raw[:, 1])].tolist()
        additions = continue_weak(camera, self.history, raw, rows, identities, now, self.hold_s)
        visible = set(identities) | {identity for identity, _ in additions}
        self.recover_identities(camera, rows, identities, now)
        self.hold_covered(camera, rows, visible, now)
        self.predict_held(camera, visible, now)
        return additions

    def recover_identities(self, camera, rows, identities, now):
        counter = camera.counter
        if counter is None or not self.hold_s:
            return
        missing = []
        for identity, state in counter.tracks.items():
            old = self.history.get(identity)
            if identity not in identities and old is not None and counter.holding(identity, now):
                missing.append((identity, _predicted(old, now), old['box']))
        new = [(identity, row) for identity, row in zip(identities, rows)
               if identity not in self.history and identity not in counter.tracks]
        choices, uses = {}, Counter()
        for old_id, predicted, old_box in missing:
            eligible = []
            for index, (_, row) in enumerate(new):
                if iou(predicted, row) < .3:
                    continue
                movement = (np.array(row[:2]) + row[2:4] - old_box[:2] - old_box[2:]) / 2
                if _forward(counter, movement) >= -3:
                    eligible.append(index)
            uses.update(eligible)
            if len(eligible) == 1:
                choices[old_id] = eligible[0]
        for old_id, index in choices.items():
            if uses[index] != 1:
                continue
            new_id = new[index][0]
            if counter.recover(old_id, new_id, now):
                self.history.pop(old_id, None)
                self.recoveries += 1

    def hold_covered(self, camera, rows, visible, now):
        counter = camera.counter
        if counter is None or not self.hold_s:
            return
        for identity, old in self.history.items():
            state = counter.tracks.get(identity)
            if (identity in visible or not state or state.get('occluded_at') is not None
                    or not (state['counted'] or state['side'] != counter.forward)
                    or state['roi_observations'] < 2 or not 0 < now-old['time'] <= self.hold_s
                    or not 0 <= now-old['reliable'] <= self.hold_s):
                continue
            if old['previous'] is not None:
                movement = (old['box'][:2] + old['box'][2:] - old['previous'][:2] - old['previous'][2:]) / 2
                if _forward(counter, movement) < -3:
                    continue
            predicted = _predicted(old, now)
            remaining = old['time'] + self.hold_s - now
            if any(_covered(predicted, row) for row in rows) and counter.hold(identity, now, remaining):
                self.holds += 1

    def predict_held(self, camera, visible, now):
        counter = camera.counter
        if (counter is None or not self.hold_s or not getattr(counter, 'allow_prediction', False)):
            return
        for identity, old in self.history.items():
            state = counter.tracks.get(identity)
            if (identity in visible or not state or state['counted']
                    or not counter.holding(identity, now) or now - old['time'] < .3):
                continue
            box = _predicted(old, now)
            point = [min(1, max(0, (box[0] + box[2]) / 2 / (counter.width - 1))),
                     min(1, max(0, box[3] / (counter.height - 1)))]
            if counter.predict(identity, point, now):
                self.predictions += 1

    def remember(self, rows, identities, native_ids, now, additions, camera=None):
        native_ids = set(native_ids)
        for identity, row in zip(identities, rows):
            old = self.history.get(identity)
            self.history[identity] = dict(box=np.array(row[:4]), time=now,
                previous=old['box'] if old else None, previous_time=old['time'] if old else now,
                reliable=now if identity in native_ids else old['reliable'])
        kept = {}
        for identity, old in self.history.items():
            state = camera.counter.tracks.get(identity) if camera and camera.counter else None
            limit = self.hold_s if state and state.get('occluded_at') is not None else .5
            if 0 <= now-old['reliable'] <= limit:
                kept[identity] = old
        self.history = kept
        self.observations += len(additions)
