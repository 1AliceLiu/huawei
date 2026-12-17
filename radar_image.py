"""Render Dahua radar event images with bounding boxes for customer retrieval."""
from datetime import datetime
import io
import json
from pathlib import Path
import re
import zipfile

import numpy as np
from PIL import Image, ImageDraw

from dahua_radar import RADAR_EVENT_TYPE_SET, raw_events_path

_HOUR = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{2}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_IMAGE_REL = re.compile(r"^images/(\d{4}-\d{2}-\d{2})/([0-9a-f]{64})\.jpg$")


def find_event(root, hour, sha256):
    if not isinstance(hour, str) or not _HOUR.fullmatch(hour):
        raise ValueError("invalid hour")
    datetime.strptime(hour, "%Y-%m-%d-%H")
    if not isinstance(sha256, str) or not _SHA.fullmatch(sha256):
        raise ValueError("invalid sha256")
    path = raw_events_path(root, hour)
    if not path.is_file():
        raise LookupError("event not found")
    with path.open(encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if (payload.get("sha256") == sha256
                    and payload.get("eventTypeString") in RADAR_EVENT_TYPE_SET
                    and isinstance(payload.get("event"), dict)):
                return payload
    raise LookupError("event not found")


def load_image_bytes(root, payload, hour, sha256):
    root = Path(root)
    date = hour[:10]
    rel = payload.get("imageFile") or ""
    match = _IMAGE_REL.fullmatch(rel)
    if match and match.group(2) == sha256:
        date = match.group(1)
    direct = root / "images" / date / f"{sha256}.jpg"
    if direct.is_file():
        return direct.read_bytes()
    target = f"{sha256}.jpg"
    archive_dir = root / "archives"
    candidates = []
    if archive_dir.is_dir():
        candidates.extend(sorted(archive_dir.glob(f"{date}-*.zip")))
        candidates.extend(sorted(archive_dir.glob("*.zip")))
    seen = set()
    for archive_path in candidates:
        if archive_path in seen:
            continue
        seen.add(archive_path)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                if target in archive.namelist():
                    return archive.read(target)
        except (OSError, zipfile.BadZipFile):
            continue
    raise LookupError("image not found")


def _content_top(image):
    array = np.asarray(image.convert("L"))
    if array.ndim != 2 or len(array) < 20:
        return 0
    dark = (array < 10).mean(axis=1)
    if dark[:10].mean() < 0.8:
        return 0
    for row in range(10, min(300, len(dark) - 5)):
        if (dark[row:row + 5] < 0.6).all():
            return row
    return 0


def render(root, hour, sha256):
    payload = find_event(root, hour, sha256)
    data = load_image_bytes(root, payload, hour, sha256)
    try:
        image = Image.open(io.BytesIO(data)).convert("RGB")
    except OSError as error:
        raise LookupError("invalid image") from error
    event = payload["event"]
    width, height = image.size
    top_offset = _content_top(image)
    content_height = height - top_offset
    left = event.get("boundingLeft")
    top = event.get("boundingTop")
    right = event.get("boundingRight")
    bottom = event.get("boundingBottom")
    if all(isinstance(value, (int, float)) and not isinstance(value, bool)
           for value in (left, top, right, bottom)):
        x1 = max(0, min(width - 1, round(left * width / 8192)))
        x2 = max(0, min(width - 1, round(right * width / 8192)))
        y1 = max(0, min(height - 1, top_offset + round(top * content_height / 8192)))
        y2 = max(0, min(height - 1, top_offset + round(bottom * content_height / 8192)))
        if x2 > x1 and y2 > y1:
            draw = ImageDraw.Draw(image)
            draw.rectangle([x1, y1, x2, y2], outline=(255, 0, 0),
                           width=max(4, round(width / 512)))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    return buffer.getvalue(), f"{sha256}_bbox.jpg"
