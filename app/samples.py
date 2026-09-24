"""Training-data collection: the exact crops the VLM judged, with its verdict, for labelling.

Why crops: the VLM (and any future fine-tuned classifier) decides on the person crop, so that
is the unit to label and train on. Capture policy keeps the set useful and small:
  * every "yes" / "unknown" answer is kept, a random share of "no" (they are the majority),
  * at most one sample per person every `min_interval_s`, unless the verdict changed
    (consecutive crops of a seated person are near-duplicates and teach nothing new).
Labels come from the Configurator queue (manual) or from Telegram / dashboard ✅ ❌ feedback on
an incident, which is propagated to that episode's crops (see propagate()).
"""
from __future__ import annotations

import csv
import io
import random
import sqlite3
import tarfile
import threading
import time
from datetime import datetime
from pathlib import Path

LABELS = ("yes", "no", "skip")
# yolo_reason = the detector's opinion when the crop was taken ("phone_in_hand" before the association
# rewrite, "phone_near_wrist" after it)
NEAR_WRIST = ("phone_in_hand", "phone_near_wrist")          # skip = unclear even to a human: excluded from training


def should_keep(verdict: str, now: float, last: tuple | None, min_interval_s: float,
                keep_no_rate: float, rng=random.random) -> bool:
    """last = (t, verdict) of the last kept sample for this person, or None."""
    if last is not None and verdict == last[1] and now - last[0] < min_interval_s:
        return False
    if verdict == "no":
        return rng() < keep_no_rate
    return True                            # yes / unknown: always informative


def feedback_labels(kind: str):
    """Telegram / dashboard feedback on an incident -> (label, verdicts it applies to).

    ✅ correct: the person WAS using a phone during the episode, but moments where the VLM said
       "no" may be real pauses (phone lowered), so only yes/unknown crops become "yes".
    ❌ false alarm: the person was never using a phone -> every crop of the episode is "no".
    """
    if kind == "correct":
        return "yes", ("yes", "unknown")
    if kind == "false_alarm":
        return "no", ("yes", "no", "unknown")
    return None, ()


def compare_judges(rows: list) -> dict:
    """VLM vs the YOLO/FPI phone-near-wrist rule on the SAME labelled crops."""
    def m(pred):
        tp = sum(1 for r in rows if pred(r) and r["label"] == "yes")
        fp = sum(1 for r in rows if pred(r) and r["label"] == "no")
        fn = sum(1 for r in rows if not pred(r) and r["label"] == "yes")
        tn = len(rows) - tp - fp - fn
        return {"accuracy": round((tp + tn) / len(rows), 3) if rows else None,
                "precision": round(tp / (tp + fp), 3) if tp + fp else None,
                "recall": round(tp / (tp + fn), 3) if tp + fn else None, "fp": fp, "fn": fn}
    return {"n": len(rows),
            "vlm": m(lambda r: r["verdict"] == "yes"),
            "fpi_rule": m(lambda r: r["yolo_reason"] in NEAR_WRIST),
            "both": m(lambda r: r["verdict"] == "yes" and r["yolo_reason"] in NEAR_WRIST)}


class SampleStore:
    def __init__(self, db_path: str, root: str):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            t REAL NOT NULL, day TEXT NOT NULL, camera TEXT NOT NULL, track_id INTEGER NOT NULL,
            verdict TEXT NOT NULL, answer TEXT, ms REAL,
            prompt TEXT, margin REAL, size INTEGER,
            path TEXT NOT NULL, bytes INTEGER,
            label TEXT, label_source TEXT, label_t REAL, event_id INTEGER
        );
        CREATE INDEX IF NOT EXISTS ix_samples_track ON samples(camera, track_id, t);
        CREATE INDEX IF NOT EXISTS ix_samples_label ON samples(label, verdict);
        """)
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(samples)")]
        if "yolo_reason" not in cols:       # the YOLO/FPI rule's opinion on the same moment (shadow comparison)
            self.db.execute("ALTER TABLE samples ADD COLUMN yolo_reason TEXT")
        self.db.commit()

    # ------------------------------------------------------------------ write
    def add(self, t, camera, track_id, verdict, answer, ms, prompt, margin, size, jpeg: bytes,
            yolo_reason: str | None = None) -> int:
        day = datetime.fromtimestamp(t).strftime("%Y-%m-%d")
        d = self.root / day
        d.mkdir(exist_ok=True)
        path = d / f"{camera}_{int(t * 1000)}_{track_id}_{verdict}.jpg"
        path.write_bytes(jpeg)
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO samples(t, day, camera, track_id, verdict, answer, ms, prompt, margin, size, path, bytes,"
                " yolo_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (t, day, camera, track_id, verdict, answer, ms, prompt, margin, size, str(path), len(jpeg), yolo_reason))
            self.db.commit()
            return cur.lastrowid

    def label(self, sample_id: int, label, source: str = "manual"):
        if label is not None and label not in LABELS:
            raise ValueError(f"label must be one of {LABELS} or null")
        with self._lock:
            self.db.execute("UPDATE samples SET label=?, label_source=?, label_t=? WHERE id=?",
                            (label, source if label else None, time.time() if label else None, sample_id))
            self.db.commit()

    def propagate(self, camera: str, track_id: int, t0: float, t1: float, kind: str, event_id: int) -> int:
        """Label an incident's crops from ✅/❌ feedback. Never overwrites a MANUAL label."""
        label, verdicts = feedback_labels(kind)
        if not label:
            return 0
        q = ",".join("?" * len(verdicts))
        with self._lock:
            cur = self.db.execute(
                f"UPDATE samples SET label=?, label_source='telegram', label_t=?, event_id=? "
                f"WHERE camera=? AND track_id=? AND t BETWEEN ? AND ? AND verdict IN ({q}) "
                f"AND (label IS NULL OR label_source='telegram')",
                (label, time.time(), event_id, camera, track_id, t0, t1, *verdicts))
            self.db.commit()
            return cur.rowcount

    # ------------------------------------------------------------------ read
    def get(self, sample_id: int):
        with self._lock:
            r = self.db.execute("SELECT * FROM samples WHERE id=?", (sample_id,)).fetchone()
        return dict(r) if r else None

    def queue(self, status: str = "unlabelled", verdict: str | None = None, limit: int = 60, offset: int = 0):
        """Labelling queue. Unlabelled items come most-informative first: unknown, yes, then no."""
        where, args = [], []
        if status == "unlabelled":
            where.append("label IS NULL")
        elif status in LABELS:
            where.append("label=?"); args.append(status)
        elif status == "labelled":
            where.append("label IS NOT NULL")
        if verdict:
            where.append("verdict=?"); args.append(verdict)
        sql = "SELECT * FROM samples" + (" WHERE " + " AND ".join(where) if where else "")
        sql += (" ORDER BY CASE verdict WHEN 'unknown' THEN 0 WHEN 'yes' THEN 1 ELSE 2 END, t DESC"
                if status == "unlabelled" else " ORDER BY COALESCE(label_t, t) DESC")
        sql += " LIMIT ? OFFSET ?"
        with self._lock:
            rows = self.db.execute(sql, (*args, limit, offset)).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        with self._lock:
            tot = self.db.execute("SELECT COUNT(*) n, COALESCE(SUM(bytes),0) b FROM samples").fetchone()
            by_v = self.db.execute("SELECT verdict, COUNT(*) n FROM samples GROUP BY verdict").fetchall()
            by_l = self.db.execute("SELECT COALESCE(label,'unlabelled') l, COALESCE(label_source,'') s, COUNT(*) n "
                                   "FROM samples GROUP BY l, s").fetchall()
            days = self.db.execute("SELECT day, COUNT(*) n, SUM(label IS NOT NULL) lab FROM samples "
                                   "GROUP BY day ORDER BY day DESC LIMIT 14").fetchall()
            agree = self.db.execute("SELECT SUM((verdict='yes')=(label='yes')) ok, COUNT(*) n FROM samples "
                                    "WHERE label IN ('yes','no')").fetchone()
            # same labelled crops, both judges (only crops recorded after the FPI switch carry yolo_reason)
            cmp_rows = self.db.execute("SELECT verdict, yolo_reason, label FROM samples "
                                       "WHERE label IN ('yes','no') AND yolo_reason IS NOT NULL").fetchall()
        return {"total": tot["n"], "mb": round(tot["b"] / 1e6, 1),
                "by_verdict": {r["verdict"]: r["n"] for r in by_v},
                "by_label": [{"label": r["l"], "source": r["s"], "n": r["n"]} for r in by_l],
                "days": [{"day": r["day"], "n": r["n"], "labelled": r["lab"]} for r in days],
                "vlm_agreement": round(agree["ok"] / agree["n"], 3) if agree["n"] else None,
                "vlm_agreement_n": agree["n"],
                "judges": compare_judges([dict(r) for r in cmp_rows])}

    # ------------------------------------------------------------------ housekeeping / export
    def purge(self, max_gb: float, keep_days: int) -> int:
        """Delete UNLABELLED samples older than keep_days, then oldest unlabelled until under max_gb.
        Labelled samples are the training set and are never purged automatically."""
        removed = 0
        with self._lock:
            old = self.db.execute("SELECT id, path FROM samples WHERE label IS NULL AND t < ?",
                                  (time.time() - keep_days * 86400,)).fetchall()
            total = self.db.execute("SELECT COALESCE(SUM(bytes),0) FROM samples").fetchone()[0]
            extra = []
            if total > max_gb * 1e9:
                extra = self.db.execute("SELECT id, path, bytes FROM samples WHERE label IS NULL ORDER BY t").fetchall()
            doomed = [(r["id"], r["path"]) for r in old]
            for r in extra:
                if total <= max_gb * 1e9:
                    break
                doomed.append((r["id"], r["path"])); total -= r["bytes"] or 0
            for sid, p in dict(doomed).items():
                Path(p).unlink(missing_ok=True)
                self.db.execute("DELETE FROM samples WHERE id=?", (sid,))
                removed += 1
            self.db.commit()
        return removed

    def export(self, out_dir: str) -> Path:
        """tar.gz: yes/ and no/ folders + manifest.csv (with `day` so train/test can be split BY DAY;
        neighbouring crops of one episode are near-duplicates and must not straddle the split)."""
        with self._lock:
            rows = [dict(r) for r in self.db.execute(
                "SELECT * FROM samples WHERE label IN ('yes','no') ORDER BY t").fetchall()]
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"phonewatch_crops_{datetime.now():%Y%m%d_%H%M}.tar.gz"
        man = io.StringIO()
        w = csv.writer(man)
        w.writerow(["file", "label", "label_source", "vlm_verdict", "day", "camera", "track_id", "t", "margin", "size"])
        with tarfile.open(path, "w:gz") as tar:
            for r in rows:
                p = Path(r["path"])
                if not p.exists():
                    continue
                name = f"{r['label']}/{p.name}"
                tar.add(p, arcname=name)
                w.writerow([name, r["label"], r["label_source"], r["verdict"], r["day"], r["camera"],
                            r["track_id"], r["t"], r["margin"], r["size"]])
            data = man.getvalue().encode()
            info = tarfile.TarInfo("manifest.csv"); info.size = len(data); info.mtime = time.time()
            tar.addfile(info, io.BytesIO(data))
        return path
