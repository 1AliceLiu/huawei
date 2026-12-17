"""Run the actual offline replay in a disposable copy. No network or API writes."""
from pathlib import Path
import json
import shutil
import subprocess
import sys
import tempfile
import unittest

OUTPUT = Path(__file__).resolve().parents[2] / "output"
GUARD = OUTPUT / "radar_2653_guard"
SRC = OUTPUT / "radar_2653_validation_20261217_1330"
OLD = OUTPUT / "radar_2653_stateful_replay_20261217"


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]


def run_copy(sequence=None):
    with tempfile.TemporaryDirectory(prefix="2653-check-") as tmp:
        dest = Path(tmp)
        guard, src, old = [dest / x.name for x in (GUARD, SRC, OLD)]
        out = guard / "video_first"
        out.mkdir(parents=True)
        src.mkdir()
        (old / "frames").mkdir(parents=True)
        shutil.copy2(GUARD / "video_first/replay.py", out)
        for name in ("classes.json", "analyze.py", "time_alignment.json"):
            shutil.copy2(SRC / name, src)
        if sequence is None:
            shutil.copy2(GUARD / "classified.jsonl", guard)
            shutil.copy2(OLD / "predictions_5hz.jsonl", old)
            shutil.copytree(OLD / "frames", old / "frames", dirs_exist_ok=True)
        else:
            from datetime import datetime, timedelta, timezone
            import cv2
            import numpy as np
            start = datetime(2026, 12, 17, 12, tzinfo=timezone(timedelta(hours=8)))
            (src / "time_alignment.json").write_text(json.dumps(dict(
                anchor_epoch=start.timestamp(), offset_add_to_video_epoch=0)))
            frames, preds = [], []
            for i, (ms, cls, flag) in enumerate(sequence):
                x = 5000 if flag == "jump" else 1000
                rect = [x, 1000, x + 800, 2000]
                obj = dict(objectType="Vehicle", sensorType=5, objectId=101, radarId=8,
                           carType=9, bbox=dict(zip(("left","top","right","bottom"), rect)))
                radar = dict(obj, sensorType=3, objectId=0)
                obs = [obj, radar]
                if flag == "dupR":
                    obs.append(radar.copy())
                if flag == "dupV":
                    obs.append(dict(obj, radarId=10))
                if flag == "radar":
                    obs = [radar]
                frames.append(dict(deviceId="2653", channel=0, objects=obs,
                    eventTime=(start + timedelta(milliseconds=ms)).isoformat()))
                if flag == "reuse":
                    continue
                preds.append(dict(index=i, time=ms/1000, width=1280, height=720,
                    boxes=[[a/8192 for a in rect]] if cls else [],
                    classes=[cls] if cls else [], confidence=[.9] if cls else []))
                assert cv2.imwrite(str(old/"frames"/f"{i:06}.jpg"), np.zeros((720,1280,3),dtype="uint8"))
            for path, data in [(guard/"classified.jsonl", frames), (old/"predictions_5hz.jsonl", preds)]:
                path.write_text("\n".join(map(json.dumps, data)), encoding="utf8")
        result = subprocess.run([sys.executable, "-B", str(out/"replay.py")],
                                capture_output=True, timeout=100)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace")[-600:])
        return rows(out/"classified.jsonl"), json.loads((out/"stats.json").read_text())


class Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a, cls.stats = run_copy()
        cls.synthetic, cls.s = run_copy([
            (0,8,''),(100,None,'reuse'),(300,8,''),(500,None,'radar'),
            (1300,None,''),(2301,None,''),(2500,8,''),(2700,8,''),
            (2900,8,'jump'),(3100,8,'jump'),(3300,None,'dupV'),
            (3500,8,''),(3700,8,'dupR'),(3900,10,''),(4100,10,''),
            (4300,10,''),(4500,10,''),(4700,10,'')])

    def video(self,n,v):
        (obj,) = [o for o in self.a[n]["objects"] if o["sensorType"]==5 and o["objectId"]==v]
        return obj

    def test_A01_reproducible(self):
        self.assertEqual((len(self.a),len(self.stats["images"])),(579,242))
        self.assertTrue(self.a == rows(GUARD/"video_first/classified.jsonl"))
        self.assertTrue(self.stats == json.loads((GUARD/"video_first/stats.json").read_text()))

    def test_A02_rebind(self):
        for n in range(202,209):
            self.assertEqual(self.video(n,4649)["aiClass"],"Franchised Bus")
            r=[o for o in self.a[n]["objects"] if o["radarId"]==991]
            self.assertEqual(len(r),2)
            self.assertTrue(all(o["aiClass"]!="Franchised Bus" for o in r))

    def test_A03_video_continues(self):
        for n in range(209,224):
            o=self.video(n,4777)
            self.assertEqual((o["radarId"],o["carType"]),(0 if 210<=n<=216 else 6,"Private Car"))

    def test_A04_no_five_second_expiry(self):
        for n in range(167,174):
            self.assertEqual(self.video(n,4637)["aiClass"],"MGV")
        self.assertTrue(any(r["videoId"]==4637 and r["candidate"]=="LGV" and r["areaRatio"]<1
                            for r in self.stats["reviews"]))

    def test_A05_disagreement_not_ground_truth(self):
        self.assertEqual(self.video(312,4839)["radarId"],987)
        o=self.video(318,4839)
        self.assertEqual((o["aiStatus"],o["aiClass"]),("inherited","Private Car"))
        p=rows(OLD/"predictions_5hz.jsonl")[320]
        self.assertTrue(self.a[318]["eventTime"].endswith("31.371"))
        box=[o["bbox"][k]/8192 for k in ("left","top","right","bottom")]
        for c,score,b in zip(p["classes"],p["confidence"],p["boxes"]):
            if c==10 and score>.88 and max(abs(x-y) for x,y in zip(b,box))<.02:
                return
        self.fail("Missing Van candidate")

    def statuses(self,start,end):
        return [f["objects"][0]["aiStatus"] for f in self.synthetic[start:end]]

    def test_A06_distinct_frames(self):
        self.assertEqual(self.statuses(0,3),["provisional","provisional","confirmed"])
        self.assertEqual(self.synthetic[0]["objects"][0]["carType"],9)

    def test_A07_loss_and_timeout(self):
        self.assertEqual(self.statuses(3,6),["inherited","inherited","unknown"])

    def test_A08_jump_duplicate_video(self):
        self.assertEqual(self.statuses(7,11),["confirmed","provisional","confirmed","unknown"])

    def test_A09_duplicate_radar(self):
        v,*rs=self.synthetic[12]["objects"]
        self.assertEqual(v["aiStatus"],"confirmed")
        self.assertTrue(all(r["aiClass"] is None and r["carType"]==9 for r in rs))

    def test_A10_reopen_and_reconfirm(self):
        self.assertEqual(self.statuses(13,18),["inherited","inherited","provisional","provisional","confirmed"])
        self.assertEqual(self.s["counts"]["reopened"],1)
        self.assertEqual(self.synthetic[-1]["objects"][0]["carType"],"Van")


if __name__=="__main__":
    unittest.main(verbosity=2)
