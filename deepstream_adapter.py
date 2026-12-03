"""Adapt native tracker identities and source timestamps to TrafficCamera."""
import numpy as np


class NativeTracker:
    def __init__(self):
        self.identities = {}

    def prepare(self, rows, identities):
        rows = np.asarray(rows, dtype=np.float32).reshape(-1, 6)
        if len(rows) != len(identities) or not np.isfinite(rows).all():
            raise ValueError("Invalid native tracker detections")
        self.identities = {tuple(row): int(identity) for row, identity in zip(rows, identities)}
        return rows

    def reset(self):
        # TrafficCamera resets counting state; native identities belong to nvtracker.
        pass

    def update(self, boxes, _image=None):
        return [[*row[:4], self.identities[tuple(row)], row[4], row[5], i]
                for i, row in enumerate(boxes.data)]


class SourceClock:
    def __init__(self):
        self.offset = None
        self.last_pts = None
        self.generation = 0

    def observe(self, pts, now):
        if pts < 0 or pts >= (1 << 64) - 1:
            raise ValueError("Missing source PTS")
        seconds = pts / 1e9
        if self.offset is None:
            self.offset = now - seconds
        elif pts <= self.last_pts or abs(seconds + self.offset - now) > 2:
            self.offset = now - seconds
            self.generation += 1
        self.last_pts = pts
        return seconds + self.offset, self.generation
