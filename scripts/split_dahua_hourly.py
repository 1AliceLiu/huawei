#!/usr/bin/env python3
"""Split daily raw-events-YYYY-MM-DD.jsonl files into hourly files without deleting sources."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dahua_radar import event_hour, raw_events_path

DAILY_NAME = re.compile(r"^raw-events-\d{4}-\d{2}-\d{2}\.jsonl$")


def _line_hashes(path):
    seen = set()
    if path.exists():
        with path.open("rb") as source:
            for raw in source:
                line = raw.strip()
                if line:
                    seen.add(hashlib.sha256(line).hexdigest())
    return seen


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def split_file(daily_path, out_dir):
    daily_path = Path(daily_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    owner = out_dir.stat()
    seen = {}
    handles = {}
    appended = {}
    skipped = 0
    try:
        with daily_path.open("rb") as source:
            for raw in source:
                line = raw.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except ValueError:
                    skipped += 1
                    continue
                hour = event_hour(payload)
                target = raw_events_path(out_dir, hour)
                name = target.name
                if name not in seen:
                    seen[name] = _line_hashes(target)
                digest = hashlib.sha256(line).hexdigest()
                if digest in seen[name]:
                    continue
                if name not in handles:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        os.chmod(target.parent, 0o755)
                        if hasattr(os, "chown"):
                            os.chown(target.parent, owner.st_uid, owner.st_gid)
                    except OSError:
                        pass
                    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
                    try:
                        if hasattr(os, "fchown"):
                            os.fchown(fd, owner.st_uid, owner.st_gid)
                    except OSError:
                        pass
                    handles[name] = fd
                _write_all(handles[name], line + b"\n")
                seen[name].add(digest)
                appended[name] = appended.get(name, 0) + 1
        for fd in handles.values():
            os.fsync(fd)
    finally:
        for fd in handles.values():
            os.close(fd)
    return appended, skipped


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path, nargs="?", default=Path("dahua-radar"))
    args = parser.parse_args()
    folder = args.folder
    total = {}
    skipped = 0
    candidates = [*folder.glob("raw-events-*.jsonl"),
                  *folder.glob("????-??-??/raw-events-*.jsonl")]
    for daily in sorted(candidates):
        if not DAILY_NAME.fullmatch(daily.name):
            continue
        appended, bad = split_file(daily, folder)
        skipped += bad
        print(f"[split] {daily.name} appended={sum(appended.values())} files={len(appended)}")
        for name, count in sorted(appended.items()):
            total[name] = total.get(name, 0) + count
    print(f"[split] total_appended={sum(total.values())} target_files={len(total)} skipped={skipped}")


if __name__ == "__main__":
    main()
