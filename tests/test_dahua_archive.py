import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import zipfile

from dahua_archive import ArchiveWorker, archive_ready

DAY = "2026-12-16"


class DahuaArchiveTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)

    def make_images(self, start, count, day=DAY):
        folder = self.root / "images" / day
        folder.mkdir(parents=True, exist_ok=True)
        names = []
        for index in range(start, start + count):
            name = f"{index:064x}.jpg"
            path = folder / name
            path.write_bytes(b"\xff\xd8" + bytes([index % 256]) + b"\xff\xd9")
            timestamp = 1_700_000_000 + index
            os.utime(path, (timestamp, timestamp))
            names.append(name)
        return names

    def names_in(self, name):
        with zipfile.ZipFile(self.root / "archives" / name) as archive:
            return archive.namelist()

    def test_archives_every_100_images_and_removes_originals(self):
        first = self.make_images(0, 250)
        created = archive_ready(self.root)
        self.assertEqual([path.name for path in created], [f"{DAY}-01.zip", f"{DAY}-02.zip"])
        self.assertEqual(self.names_in(f"{DAY}-01.zip"), first[:100])
        self.assertEqual(self.names_in(f"{DAY}-02.zip"), first[100:200])
        self.assertEqual(sorted(path.name for path in (self.root / "images" / DAY).glob("*.jpg")),
                         first[200:250])

        second = self.make_images(250, 50)
        created = archive_ready(self.root)
        self.assertEqual([path.name for path in created], [f"{DAY}-03.zip"])
        self.assertEqual(self.names_in(f"{DAY}-03.zip"), first[200:250] + second)
        self.assertEqual(list((self.root / "images" / DAY).glob("*.jpg")), [])
        state = json.loads((self.root / "archives" / ".state" / f"{DAY}.json").read_text())
        self.assertEqual(state["next_batch"], 4)

    def test_multiple_days_archive_independently(self):
        first = self.make_images(0, 100, "2026-12-16")
        second = self.make_images(0, 100, "2026-12-17")
        created = archive_ready(self.root)
        self.assertEqual([path.name for path in created],
                         ["2026-12-16-01.zip", "2026-12-17-01.zip"])
        self.assertEqual(self.names_in("2026-12-16-01.zip"), first)
        self.assertEqual(self.names_in("2026-12-17-01.zip"), second)
        self.assertEqual(list((self.root / "images" / "2026-12-16").glob("*.jpg")), [])
        self.assertEqual(list((self.root / "images" / "2026-12-17").glob("*.jpg")), [])
        for day in ("2026-12-16", "2026-12-17"):
            state = json.loads((self.root / "archives" / ".state" / f"{day}.json").read_text())
            self.assertEqual(state["next_batch"], 2)

    def test_removes_originals_already_present_in_existing_zip(self):
        names = self.make_images(0, 100)
        archive_dir = self.root / "archives"
        archive_dir.mkdir()
        with zipfile.ZipFile(archive_dir / f"{DAY}-01.zip", "w") as archive:
            for name in names:
                archive.write(self.root / "images" / DAY / name, arcname=name)
        self.assertEqual(archive_ready(self.root), [])
        self.assertEqual(list((self.root / "images" / DAY).glob("*.jpg")), [])

    def test_existing_zip_prevents_duplicate_or_renumbered_batch_after_state_loss(self):
        self.make_images(0, 100)
        self.assertEqual([path.name for path in archive_ready(self.root)], [f"{DAY}-01.zip"])
        (self.root / "archives" / ".state" / f"{DAY}.json").unlink()
        later = self.make_images(100, 100)
        self.assertEqual([path.name for path in archive_ready(self.root)], [f"{DAY}-02.zip"])
        self.assertEqual(self.names_in(f"{DAY}-02.zip"), later)

    def test_fewer_than_100_images_is_not_archived(self):
        self.make_images(0, 99)
        self.assertEqual(archive_ready(self.root), [])
        self.assertEqual(list((self.root / "archives").glob("*.zip")), [])

    def test_worker_starts_archiving_without_manual_trigger(self):
        self.make_images(0, 100)
        stop = threading.Event()
        worker = ArchiveWorker(self.root, interval=0.05, stop=stop)
        worker.start()
        try:
            deadline = time.monotonic() + 2
            archive_path = self.root / "archives" / f"{DAY}-01.zip"
            while not archive_path.is_file() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(archive_path.is_file())
        finally:
            stop.set()
            worker.join(timeout=2)

    def test_recreated_zip_file_is_valid(self):
        self.make_images(0, 100)
        archive_ready(self.root)
        with zipfile.ZipFile(self.root / "archives" / f"{DAY}-01.zip") as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(len(archive.namelist()), 100)


if __name__ == "__main__":
    unittest.main()
