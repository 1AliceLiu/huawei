"""Publish cumulative count snapshots without blocking camera inference."""
from datetime import datetime, timezone
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import sqlite3
import threading
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import dahua_radar
from pcu import rolling_hour_bounds


def _normalize_now(now):
    stamp = now or datetime.now(timezone.utc)
    if isinstance(stamp, str):
        stamp = dahua_radar.parse_range_bound(stamp)
        if stamp is None:
            raise ValueError("invalid timestamp")
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class CountsPublisher(threading.Thread):
    def __init__(self, store, cameras, url, stop, token="", pcu_calculator=None, latest_bounds=None,
                 dahua_folder=None, classification_dir=None):
        super().__init__(name="counts-publisher", daemon=True)
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                or parsed.password or parsed.fragment or any(c.isspace() for c in url)
                or parsed.port == 0):
            raise ValueError("Counts webhook must be an HTTP(S) URL without credentials or fragment")
        if "\r" in token or "\n" in token:
            raise ValueError("Invalid counts webhook token")
        self.store, self.cameras, self.url, self.stop, self.token = store, cameras, url, stop, token
        self.pcu_calculator = pcu_calculator
        self.latest_bounds = latest_bounds or rolling_hour_bounds
        self.dahua_folder = (Path(dahua_folder) if dahua_folder is not None
                             else Path(os.environ.get("DAHUA_RADAR_DIR", "/dahua-radar")))
        self.classification_dir = (Path(classification_dir) if classification_dir is not None
                                   else Path(os.environ.get("RADAR_CLASSIFICATION_DIR",
                                                            "/data/radar_classification")))
        self._lane_cache_key = None
        self._lane_cache = {}
        self.destination = hashlib.sha256(url.encode()).hexdigest()
        self.client = build_opener(ProxyHandler({}), NoRedirect())

    def _resolve_bounds(self, now):
        provider = self.latest_bounds
        if now is None:
            return provider()
        try:
            return provider(now)
        except TypeError:
            return provider()

    def _add_latest_metrics(self, snapshot, now=None):
        calculator = self.pcu_calculator
        if calculator is None:
            return
        bounds = self._resolve_bounds(now)
        start = dahua_radar.parse_range_bound(bounds[0])
        end = dahua_radar.parse_range_bound(bounds[1])
        duration = (end - start).total_seconds() if start and end and end > start else 0
        series = self.store.counts(self.cameras, bounds)
        by_camera = {item["camera_id"]: item for item in series.get("cameras", [])}
        for camera in snapshot.get("cameras", []):
            name = camera.get("camera_name")
            if not calculator.capacity(name):
                continue
            source = by_camera.get(camera.get("camera_id"))
            counts = source.get("counts", []) if isinstance(source, dict) else []
            metrics = calculator.interval_metrics(name, counts, duration)
            camera["veh/h"] = metrics["veh/h"]
            camera["pcu/h"] = metrics["pcu/h"]
            camera["v/c"] = metrics["v/c"]

    def _lane_flow(self, now):
        stamp = _normalize_now(now)
        key = int(stamp.timestamp()) // 900
        if self._lane_cache_key != key:
            self._lane_cache_key = key
            self._lane_cache = dahua_radar.lane_flow_summaries(
                self.dahua_folder, now=stamp, classification_dir=self.classification_dir,
                pcu_calculator=self.pcu_calculator)
        return self._lane_cache

    def publish_once(self, now=None):
        stamp = _normalize_now(now)
        summaries = self._lane_flow(stamp)
        if summaries:
            cameras, mapping = dahua_radar.merge_lane_flow_cameras(self.cameras, summaries)
        else:
            cameras, mapping = self.cameras, {}
        snapshot = self.store.counts(cameras)
        self._add_latest_metrics(snapshot, stamp)
        if summaries:
            dahua_radar.attach_lane_flow(snapshot.get("cameras", []), summaries, mapping)
        body = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(body).hexdigest()
        if self.store.counts_push_digest(self.destination) == digest:
            return False
        headers = {"Content-Type": "application/json", "Idempotency-Key": "counts:" + digest}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        with self.client.open(Request(self.url, data=body, headers=headers, method="POST"), timeout=3) as response:
            if not 200 <= response.status < 300:
                raise HTTPError(self.url, response.status, "Webhook rejected snapshot", response.headers, None)
            status = response.status
        self.store.acknowledge_counts(self.destination, digest)
        print(f"[counts-push] revision={snapshot['revision']} status={status}", flush=True)
        return True

    def run(self):
        delay = 1
        while not self.stop.is_set():
            try:
                self.publish_once()
                delay = 1
            except (OSError, URLError, HTTPException, sqlite3.Error) as error:
                print(f"[counts-push] retry error={type(error).__name__} status={getattr(error, 'code', None)}", flush=True)
                delay = min(30, delay * 2)
            self.stop.wait(delay)
