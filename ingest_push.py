"""Append-only HTTP sink for JSON data pushed by external systems."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

import dahua_archive
import dahua_radar

MAX_BODY = 10 << 20
PATH = "/api/traffic/ingest"


def reject_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


TZ_HK = timezone(timedelta(hours=8))


class IngestHandler(BaseHTTPRequestHandler):
    folder = Path("/data/ingest")
    dahua_folder = Path("/dahua-radar")
    lock = threading.Lock()
    timeout = 10
    # Reject DHNSS backlog older than this many seconds; 0/None disables.
    max_event_age_s = None

    def log_message(self, *args):
        pass

    def _reply(self, status, body):
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/health":
            self._reply(200, {"status": "ok"})
        else:
            self._reply(404, {"error": "not_found"})

    def _marker(self, key):
        return self.folder / "keys" / (hashlib.sha256(key.encode()).hexdigest() + ".json")

    def _saved_key(self, key):
        try:
            saved = json.loads(self._marker(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return saved if isinstance(saved, dict) else None

    def _save_key(self, key, digest, received_at):
        keys = self.folder / "keys"
        keys.mkdir(parents=True, exist_ok=True)
        marker = self._marker(key)
        temporary = marker.with_suffix(f".{threading.get_ident()}.tmp")
        with temporary.open("w", encoding="utf-8") as file:
            json.dump({"sha256": digest, "received_at": received_at}, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, marker)

    def do_POST(self):
        if self.path.split("?", 1)[0] != PATH:
            return self._reply(404, {"error": "not_found"})
        try:
            if self.headers.get_content_type() != "application/json":
                raise ValueError("Content-Type must be application/json")
            length = int(self.headers.get("Content-Length", ""))
            if length <= 0:
                raise ValueError("Content-Length is required")
            if length > MAX_BODY:
                return self._reply(413, {"error": "payload_too_large"})
            body = self.rfile.read(length)
            payload = json.loads(body, parse_constant=reject_constant)
        except (ValueError, TypeError, RecursionError):
            return self._reply(400, {"error": "invalid_json"})

        now = datetime.now(timezone.utc)
        received_at = now.isoformat(timespec="milliseconds")
        digest = hashlib.sha256(body).hexdigest()
        key = self.headers.get("Idempotency-Key", "").strip()
        remote_addr = self.headers.get("X-Real-IP") or self.client_address[0]
        # Serialize marker checks and writes so concurrent retries store once.
        with self.lock:
            if key:
                saved = self._saved_key(key)
                if saved is not None:
                    if saved.get("sha256") != digest:
                        return self._reply(409, {"error": "idempotency_key_reused"})
                    return self._reply(200, {"accepted": True, "duplicate": True,
                                             "sha256": digest, "received_at": saved.get("received_at")})
            if isinstance(payload, dict) and payload.get("source") == "DHNSS":
                max_age = self.max_event_age_s
                if max_age:
                    event_dt = dahua_radar.event_datetime(payload)
                    if event_dt.tzinfo is None:
                        event_dt = event_dt.replace(tzinfo=TZ_HK)
                    else:
                        event_dt = event_dt.astimezone(TZ_HK)
                    age_s = (now.astimezone(TZ_HK) - event_dt).total_seconds()
                    if age_s > max_age:
                        return self._reply(200, {
                            "accepted": True, "duplicate": False, "ignored": True,
                            "reason": "stale_event_time",
                            "event_age_s": round(age_s, 3),
                            "sha256": digest,
                        })
                try:
                    result = dahua_radar.store_event(
                        self.dahua_folder, payload, digest, received_at,
                        remote_addr=remote_addr, idempotency_key=key)
                    if key:
                        self._save_key(key, digest, result.get("received_at", received_at))
                except UnicodeError:
                    return self._reply(400, {"error": "invalid_unicode"})
                except OSError:
                    return self._reply(503, {"error": "storage_unavailable"})
                if result["duplicate"]:
                    return self._reply(200, {"accepted": True, "duplicate": True,
                                             "sha256": digest,
                                             "received_at": result.get("received_at", received_at)})
                return self._reply(201, {"accepted": True, "duplicate": False,
                                         "sha256": digest, "received_at": received_at})
            record = {"received_at": received_at, "remote_addr": remote_addr,
                      "idempotency_key": key, "sha256": digest, "payload": payload}
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                path = self.folder / (now.strftime("%Y-%m-%d") + ".jsonl")
                line = json.dumps(record, ensure_ascii=False, allow_nan=False,
                                  separators=(",", ":")).encode("utf-8") + b"\n"
                with path.open("ab") as file:
                    start = file.tell()
                    try:
                        file.write(line)
                        file.flush()
                        os.fsync(file.fileno())
                    except OSError:
                        file.truncate(start)
                        raise
                if key:
                    self._save_key(key, digest, received_at)
            except UnicodeError:
                return self._reply(400, {"error": "invalid_unicode"})
            except OSError:
                return self._reply(503, {"error": "storage_unavailable"})
        return self._reply(201, {"accepted": True, "duplicate": False,
                                 "sha256": digest, "received_at": received_at})


def create_server(folder, host="127.0.0.1", port=0, dahua_folder=None,
                  max_event_age_s=None):
    if dahua_folder is None:
        dahua_folder = Path(folder) / "dahua-radar"
    if max_event_age_s is None:
        raw_age = os.environ.get("DHNSS_MAX_EVENT_AGE_S", "").strip()
        if raw_age:
            try:
                max_event_age_s = int(raw_age)
            except ValueError:
                max_event_age_s = None
    if max_event_age_s is not None and max_event_age_s <= 0:
        max_event_age_s = None
    handler = type("Handler", (IngestHandler,),
                   {"folder": Path(folder), "dahua_folder": Path(dahua_folder),
                    "max_event_age_s": max_event_age_s})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", type=Path, default=Path("/data/ingest"))
    parser.add_argument("--dahua-folder", type=Path, default=Path("/dahua-radar"))
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    worker = dahua_archive.ArchiveWorker(args.dahua_folder)
    worker.start()
    try:
        with create_server(args.folder, args.host, args.port, args.dahua_folder) as server:
            print(f"INGEST_READY port={server.server_port} folder={args.folder} "
                  f"dahua={args.dahua_folder}", flush=True)
            server.serve_forever()
    finally:
        worker.stop.set()
