"""PCU conversion for the traffic counts query API (Phase 1).

PCU is computed only when the HTTP API builds ``/api/traffic/counts``.
``EventStore.counts()`` and the webhook publisher are intentionally left
unchanged so the pushed payload keeps its previous shape.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import threading


# Coefficients from Table 2.5.4.1 Passenger Car Units (pcu).
# Container uses the HGV value where the table's Tractor unit cell is blank.
COEFFICIENTS = {
    "signal": {
        "Private Car": 1.0,
        "Taxi": 1.0,
        "Van": 1.1,
        "LGV": 1.5,
        "MGV": 1.75,
        "HGV": 1.75,
        "Container": 1.75,
        "PLB GMB": 2.0,
        "Light Bus": 1.5,
        "Franchised Bus": 2.0,
        "Coach": 2.0,
        "Motorcycle": 0.40,
    },
    "roundabout": {
        "Private Car": 1.0,
        "Taxi": 1.0,
        "Van": 1.1,
        "LGV": 1.5,
        "MGV": 2.8,
        "HGV": 2.8,
        "Container": 2.8,
        "PLB GMB": 2.8,
        "Light Bus": 1.5,
        "Franchised Bus": 2.8,
        "Coach": 2.8,
        "Motorcycle": 0.75,
    },
    "urban": {
        "Private Car": 1.0,
        "Taxi": 1.0,
        "Van": 1.1,
        "LGV": 1.5,
        "MGV": 2.0,
        "HGV": 2.5,
        "Container": 2.5,
        "PLB GMB": 2.5,
        "Light Bus": 1.5,
        "Franchised Bus": 2.5,
        "Coach": 2.5,
        "Motorcycle": 0.75,
    },
}


# camera_name -> coefficient set.  The leading "cam" prefix is ignored.
CAMERA_SETS = {
    "2751": "signal",
    "2748": "signal",
    "2981": "signal",
    "2750": "signal",
    "2743": "signal",
    "2744": "signal",
    "2760": "signal",
    "2761": "signal",
    "3150": "roundabout",
    "3151": "roundabout",
    "2756": "roundabout",
    "3149": "roundabout",
    "2763": "urban",
    "2762": "urban",
    # Radar lane-flow (deviceId 2653) has no separate site classification yet;
    # use Urban Standard (Ave) for lane-level PCU from classified holo tracks.
    "radar1": "urban",
}


# Rough screening capacity in pcu/h.  These are the values from
# docs/camera_capacity_mapping.md; replace with measured capacity when the
# signal timing or roundabout geometry is available.
CAPACITIES = {
    # Signal, 2-lane entry
    "2751": 1700,
    "2981": 1700,
    "2750": 1700,
    "2743": 1700,
    "2761": 1700,
    "2760": 1700,
    # Signal, 3-lane entry
    "2748": 2600,
    "2744": 2600,
    # Roundabout, 2-lane entry
    "3150": 2000,
    "3151": 2000,
    "2756": 2000,
    "3149": 2000,
    # Expressway, dual 3-lane
    "2763": 5400,
    "2762": 5400,
}


# Live RTSP URL -> display name.  The display name is the real channel label.
CAMERA_NAMES = {
    "rtsp://123.136.1.10:8554/dahua/14256": "T2762",
    "rtsp://123.136.1.10:8554/dahua/14258": "T2763",
    "rtsp://118.140.234.166:8554/dahua1003293": "T2761",
    "rtsp://123.136.1.10:8554/dahua/14254": "T2760",
    "rtsp://123.136.1.10:8554/dahua/14253": "T2744",
    "rtsp://123.136.1.10:8554/dahua/14251": "T2743",
    "rtsp://118.140.234.166:8554/dahua1003243": "T2750",
    "rtsp://118.140.234.166:8554/dahua1003241": "T2751",
    "rtsp://123.136.1.10:8554/dahua/14245": "T2748",
    "rtsp://123.136.1.10:8554/dahua/1313": "T2981",
    "rtsp://123.136.1.10:8554/dahua/13214": "T3151",
    "rtsp://123.136.1.10:8554/dahua/13163": "T3150",
    "rtsp://123.136.1.10:8554/dahua/13162": "T3149",
    "rtsp://123.136.1.10:8554/dahua/13292": "T2756",
}

# Raw stream basename / T-name -> canonical numeric camera key.
CAMERA_ALIASES = {
    "14256": "2762",
    "14258": "2763",
    "dahua1003293": "2761",
    "14254": "2760",
    "14253": "2744",
    "14251": "2743",
    "dahua1003243": "2750",
    "dahua1003241": "2751",
    "14245": "2748",
    "1313": "2981",
    "13214": "3151",
    "13163": "3150",
    "13162": "3149",
    "13292": "2756",
}




def camera_key(name):
    """Normalise a camera name so ``cam3150``, ``T3150`` and ``3150`` match."""
    key = str(name).strip().lower()
    if key.startswith("cam"):
        key = key[3:]
    elif len(key) > 1 and key.startswith("t") and key[1:].isdigit():
        key = key[1:]
    return CAMERA_ALIASES.get(key, key)


def latest_interval_bounds(now=None, interval_seconds=900):
    """Last completed clock-aligned interval ending at or before now."""
    end = now or datetime.now(timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    end_epoch = int(end.timestamp())
    end_epoch -= end_epoch % interval_seconds
    end = datetime.fromtimestamp(end_epoch, timezone.utc)
    start = end - timedelta(seconds=interval_seconds)
    return (start.isoformat(timespec="milliseconds"), end.isoformat(timespec="milliseconds"))


def rolling_hour_bounds(now=None, align_seconds=900, window_seconds=3600):
    """Past-hour rolling window ending at the latest completed aligned boundary."""
    end = now or datetime.now(timezone.utc)
    if isinstance(end, str):
        end = datetime.fromisoformat(end[:-1] + "+00:00" if end.endswith("Z") else end)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    end_epoch = int(end.timestamp())
    end_epoch -= end_epoch % align_seconds
    end = datetime.fromtimestamp(end_epoch, timezone.utc)
    start = end - timedelta(seconds=window_seconds)
    return (start.isoformat(timespec="milliseconds"), end.isoformat(timespec="milliseconds"))


class PcuCalculator:
    """Weighted PCU sum plus rough capacity/v-c for one camera's counts.

    A missing camera/coefficient is a configuration error: it is logged once
    per camera and the API returns 0 so one camera cannot break the whole
    counts response.
    """

    def __init__(self, camera_sets=None, coefficients=None, capacities=None, log=print):
        self.camera_sets = {camera_key(name): value
                            for name, value in (camera_sets or CAMERA_SETS).items()}
        self.coefficients = coefficients or COEFFICIENTS
        self.capacities = {camera_key(name): value
                           for name, value in (CAPACITIES if capacities is None else capacities).items()}
        self.log = log
        self._warned = set()
        self._lock = threading.Lock()

    def set_for(self, camera_name):
        return self.camera_sets.get(camera_key(camera_name))

    def missing(self, camera_names):
        return [name for name in camera_names if self.set_for(name) is None]

    def capacity(self, camera_name):
        """Rough screening capacity in pcu/h, or None when unmapped."""
        return self.capacities.get(camera_key(camera_name))

    def missing_capacity(self, camera_names):
        return [name for name in camera_names if self.capacity(name) is None]

    def vc(self, camera_name, pcu):
        """Volume/capacity ratio, or None when no capacity is configured."""
        capacity = self.capacity(camera_name)
        if not capacity:
            return None
        return round(pcu / capacity, 3)

    def interval_metrics(self, camera_name, counts, duration_s):
        """PCU and hourly rates for one already-aggregated interval."""
        total = sum(item.get("count", 0) for item in counts)
        pcu = self.pcu(camera_name, counts)
        if not duration_s:
            return {"total": total, "pcu": pcu, "veh/h": 0, "pcu/h": 0, "v/c": None}
        veh_h = int(total * 3600 / duration_s + 0.5)
        pcu_h = int(pcu * 3600 / duration_s + 0.5)
        capacity = self.capacity(camera_name)
        return {"total": total, "pcu": pcu, "veh/h": veh_h, "pcu/h": pcu_h,
                "v/c": round(pcu_h / capacity, 3) if capacity else None}

    def pcu(self, camera_name, counts):
        set_name = self.set_for(camera_name)
        if set_name is None:
            self._warn(camera_name, "missing coefficient set")
            return 0
        coefficients = self.coefficients.get(set_name)
        if coefficients is None:
            self._warn(camera_name, f"unknown coefficient set {set_name!r}")
            return 0
        total = 0.0
        for item in counts:
            class_name = item.get("class_name")
            count = item.get("count", 0)
            coefficient = coefficients.get(class_name)
            if coefficient is None:
                self._warn(camera_name, f"missing PCU coefficient for class {class_name!r}")
                continue
            total += count * coefficient
        # PCU is exposed as an integer; use round-half-up rather than
        # Python's round-half-to-even.
        return int(total + 0.5)

    def _warn(self, camera_name, message):
        key = (camera_key(camera_name), message)
        with self._lock:
            if key in self._warned:
                return
            self._warned.add(key)
        self.log(f"[pcu] WARNING camera_name={camera_name} {message}")
