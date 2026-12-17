"""Automatically zip Dahua event images into batches of 100 per day."""
from pathlib import Path
import json
import os
import threading
import zipfile

BATCH_SIZE = 100
INTERVAL_SECONDS = 5


def _state_path(archives_dir, day):
    return archives_dir / ".state" / f"{day}.json"


def _load(archives_dir, day):
    archived = set()
    zipped = set()
    max_batch = 0
    for path in archives_dir.glob(f"{day}-*.zip"):
        suffix = path.stem[len(day) + 1:]
        if not suffix.isdigit():
            continue
        batch_number = int(suffix)
        max_batch = max(max_batch, batch_number)
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
        except (OSError, zipfile.BadZipFile):
            continue
        zipped.update(names)
        archived.update(names)
    state_path = _state_path(archives_dir, day)
    next_batch = max_batch + 1
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = None
    if isinstance(state, dict):
        archived.update(name for name in state.get("archived", []) if isinstance(name, str))
        if isinstance(state.get("next_batch"), int):
            next_batch = max(next_batch, state["next_batch"])
    return archived, zipped, max(next_batch, 1), state_path


def _save_state(state_path, day, archived, next_batch):
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = state_path.with_name(state_path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        json.dump({"date": day, "next_batch": next_batch, "archived": sorted(archived)}, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, state_path)


def _fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _remove(path):
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as error:
        print(f"[archive] delete failed {path.name} error={type(error).__name__}", flush=True)


def archive_ready(root, day=None, batch_size=BATCH_SIZE):
    root = Path(root)
    images_root = root / "images"
    if not images_root.is_dir():
        return []
    days = [day] if day else sorted(path.name for path in images_root.iterdir() if path.is_dir())
    created = []
    for current in days:
        image_dir = images_root / current
        if not image_dir.is_dir():
            continue
        archives_dir = root / "archives"
        archives_dir.mkdir(parents=True, exist_ok=True)
        archived, zipped, next_batch, state_path = _load(archives_dir, current)
        for path in list(image_dir.glob("*.jpg")):
            if path.name in zipped:
                _remove(path)
        while True:
            candidates = [path for path in image_dir.glob("*.jpg") if path.name not in archived]
            if len(candidates) < batch_size:
                break
            candidates.sort(key=lambda path: (path.stat().st_mtime_ns, path.name))
            batch = candidates[:batch_size]
            archive_name = f"{current}-{next_batch:02d}.zip"
            archive_path = archives_dir / archive_name
            temporary = archives_dir / f".{archive_name}.tmp"
            try:
                with temporary.open("wb") as raw:
                    with zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_DEFLATED,
                                         strict_timestamps=False) as archive:
                        for path in batch:
                            archive.write(path, arcname=path.name)
                    raw.flush()
                    os.fsync(raw.fileno())
                os.replace(temporary, archive_path)
                _fsync_dir(archives_dir)
            except (OSError, zipfile.BadZipFile) as error:
                print(f"[archive] failed {archive_name} error={type(error).__name__}", flush=True)
                try:
                    temporary.unlink()
                except OSError:
                    pass
                break
            archived.update(path.name for path in batch)
            next_batch += 1
            try:
                _save_state(state_path, current, archived, next_batch)
            except OSError as error:
                print(f"[archive] state failed {archive_name} error={type(error).__name__}", flush=True)
                break
            for path in batch:
                _remove(path)
            created.append(archive_path)
            print(f"[archive] created {archive_name} count={len(batch)}", flush=True)
    return created


class ArchiveWorker(threading.Thread):
    def __init__(self, root, interval=INTERVAL_SECONDS, stop=None):
        super().__init__(name="dahua-archive", daemon=True)
        self.root = Path(root)
        self.interval = interval
        self.stop = stop or threading.Event()

    def run(self):
        while not self.stop.is_set():
            try:
                archive_ready(self.root)
            except Exception as error:
                print(f"[archive] error {type(error).__name__}", flush=True)
            self.stop.wait(self.interval)
