"""Storage for possible-sleeping-posture events (EXPERIMENTAL) - SEPARATE tables in the same SQLite file.

posture_events is never read by phone analytics, rankings, exports, the assistant or the Telegram outbox (those use
`events` / `outbox` only; tests/test_posture.py checks that). One optional evidence image per qualified event: a
downscaled person crop (no face crop, no template), deleted with the row after `retention_days`.
Reviews are human annotations with an audit trail; they do not establish physiological sleep.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

REVIEWS = ("possible_resting", "not_resting", "unclear")


class PostureStore:
    def __init__(self, path: str, image_dir: str = "data/posture"):
        self.path, self.image_dir = path, image_dir
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS posture_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL DEFAULT 'possible_sleeping_posture',
            camera TEXT NOT NULL,
            session TEXT NOT NULL,
            track_id INTEGER NOT NULL,
            gen INTEGER NOT NULL,
            episode TEXT NOT NULL,
            onset_at REAL NOT NULL,          -- wall time of the first positive observation of the candidate
            qualified_at REAL NOT NULL,      -- wall time the threshold was crossed
            ended_at REAL,
            supported_s REAL NOT NULL,       -- accumulated supported evidence (not elapsed time)
            span_s REAL,                     -- onset -> end (elapsed)
            category TEXT NOT NULL,
            reasons TEXT NOT NULL,           -- json list of reason codes
            quality REAL,
            config TEXT NOT NULL,            -- json: thresholds + feature version in force
            image_path TEXT,
            review TEXT,                     -- latest human review (see posture_reviews for the history)
            reviewed_by TEXT,
            reviewed_at REAL
        );
        CREATE INDEX IF NOT EXISTS ix_posture_events_q ON posture_events(qualified_at);
        CREATE TABLE IF NOT EXISTS posture_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id INTEGER NOT NULL,
            review TEXT NOT NULL,
            reviewer TEXT NOT NULL,
            at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_posture_reviews_e ON posture_reviews(event_id);
        """)
        self.db.commit()

    def create(self, *, camera, session, track_id, gen, episode, onset_at, qualified_at, supported_s, category,
               reasons, quality, config) -> int:
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO posture_events(camera, session, track_id, gen, episode, onset_at, qualified_at, supported_s,"
                " category, reasons, quality, config) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (camera, session, track_id, gen, episode, onset_at, qualified_at, supported_s, category,
                 json.dumps(reasons), quality, json.dumps(config, sort_keys=True)))
            self.db.commit()
            return cur.lastrowid

    def end(self, event_id: int, ended_at: float, supported_s: float, span_s: float):
        with self._lock:
            self.db.execute("UPDATE posture_events SET ended_at=?, supported_s=?, span_s=? WHERE id=?",
                            (ended_at, supported_s, span_s, event_id))
            self.db.commit()

    def set_image(self, event_id: int, path: str):
        with self._lock:
            self.db.execute("UPDATE posture_events SET image_path=? WHERE id=?", (path, event_id))
            self.db.commit()

    def list(self, limit: int = 50, since: float | None = None) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT * FROM posture_events WHERE qualified_at>=? ORDER BY id DESC LIMIT ?",
                                   (since or 0, max(1, min(int(limit), 500)))).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["reasons"] = json.loads(d["reasons"] or "[]")
            d["config"] = json.loads(d["config"] or "{}")
            d["has_image"] = bool(d.pop("image_path"))
            out.append(d)
        return out

    def get(self, event_id: int) -> dict | None:
        with self._lock:
            r = self.db.execute("SELECT * FROM posture_events WHERE id=?", (event_id,)).fetchone()
            h = self.db.execute("SELECT review, reviewer, at FROM posture_reviews WHERE event_id=? ORDER BY id",
                                (event_id,)).fetchall()
        if not r:
            return None
        d = dict(r)
        d["reasons"], d["config"] = json.loads(d["reasons"] or "[]"), json.loads(d["config"] or "{}")
        d["reviews"] = [dict(x) for x in h]
        return d

    def image_path(self, event_id: int) -> str | None:
        with self._lock:
            r = self.db.execute("SELECT image_path FROM posture_events WHERE id=?", (event_id,)).fetchone()
        return r["image_path"] if r else None

    def review(self, event_id: int, review: str, reviewer: str) -> bool:
        if review not in REVIEWS:
            raise ValueError("review")
        now = time.time()
        with self._lock:
            if not self.db.execute("SELECT 1 FROM posture_events WHERE id=?", (event_id,)).fetchone():
                return False
            self.db.execute("INSERT INTO posture_reviews(event_id, review, reviewer, at) VALUES (?,?,?,?)",
                            (event_id, review, reviewer[:80], now))
            self.db.execute("UPDATE posture_events SET review=?, reviewed_by=?, reviewed_at=? WHERE id=?",
                            (review, reviewer[:80], now, event_id))
            self.db.commit()
        return True

    def purge(self, retention_days: float, now: float | None = None) -> int:
        cut = (now or time.time()) - retention_days * 86400
        with self._lock:
            rows = self.db.execute("SELECT id, image_path FROM posture_events WHERE qualified_at<?", (cut,)).fetchall()
            for r in rows:
                if r["image_path"]:
                    try:
                        os.remove(r["image_path"])
                    except OSError:
                        pass
            ids = [r["id"] for r in rows]
            if ids:
                q = ",".join("?" * len(ids))
                self.db.execute(f"DELETE FROM posture_reviews WHERE event_id IN ({q})", ids)
                self.db.execute(f"DELETE FROM posture_events WHERE id IN ({q})", ids)
                self.db.commit()
        return len(ids)
