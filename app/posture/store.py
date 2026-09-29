"""Storage for possible-sleeping-posture events (EXPERIMENTAL) - SEPARATE tables in the same SQLite file.

posture_events is never read by phone analytics, rankings, exports, the assistant or the Telegram outbox (those use
`events` / `outbox` only; tests/test_posture.py checks that). One optional evidence image per qualified event: a
downscaled person crop (no face crop, no template), deleted with the row after `retention_days`.
Reviews are human annotations with an audit trail; they do not establish physiological sleep.

Writes are idempotent (safe to retry):
  create    one row per (episode id, session): a retried create returns the existing row
  heartbeat last supported observation time of an OPEN event (so a crash never loses it)
  end       only an open event is ended; a retried end is a no-op
  image     only set once
Schema changes are ADDITIVE only (new nullable columns + an index): older code reading `SELECT *` keeps working,
so rolling the code back never needs a database rollback.
Two writers share this SQLite file (phone events and posture): each posture transaction is one short statement.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

REVIEWS = ("possible_resting", "not_resting", "unclear")
ADDED = {"end_reason": "TEXT", "last_supported_at": "REAL", "discovered_at": "REAL", "epoch": "INTEGER",
         "image_error": "TEXT", "delivery": "TEXT", "notified_at": "REAL"}
# delivery: NULL = not handled yet | queued | suppressed | dashboard | historical (older than delivery tracking)


class PostureStore:
    def __init__(self, path: str, image_dir: str = "data/posture"):
        self.path, self.image_dir = path, image_dir
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=2.0)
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
            ended_at REAL,                   -- wall time of the LAST SUPPORTED observation (NULL: unknown)
            supported_s REAL NOT NULL,       -- accumulated supported evidence (not elapsed time)
            span_s REAL,                     -- onset -> last supported observation (elapsed)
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
        have = {r[1] for r in self.db.execute("PRAGMA table_info(posture_events)")}
        for col, typ in ADDED.items():                     # additive migration (rollback-safe)
            if col not in have:
                self.db.execute(f"ALTER TABLE posture_events ADD COLUMN {col} {typ}")
        if "delivery" not in have:                         # events recorded before alerts existed are never sent
            self.db.execute("UPDATE posture_events SET delivery='historical' WHERE delivery IS NULL")
        # not UNIQUE: rows of older releases may repeat an episode id (their session id was 24 bits of the clock)
        self.db.execute("CREATE INDEX IF NOT EXISTS ix_posture_events_episode ON posture_events(episode, session)")
        self.db.commit()

    def create(self, *, camera, session, track_id, gen, episode, onset_at, qualified_at, supported_s, category,
               reasons, quality, config, epoch=0) -> int:
        with self._lock:
            r = self.db.execute("SELECT id FROM posture_events WHERE episode=? AND session=?", (episode, session)).fetchone()
            if r:
                return r[0]                                # a retried create
            cur = self.db.execute(
                "INSERT INTO posture_events(camera, session, track_id, gen, episode, onset_at, qualified_at,"
                " supported_s, category, reasons, quality, config, epoch, last_supported_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (camera, session, track_id, gen, episode, onset_at, qualified_at, supported_s, category,
                 json.dumps(reasons), quality, json.dumps(config, sort_keys=True), epoch, qualified_at))
            self.db.commit()
            return cur.lastrowid

    def heartbeat(self, event_id: int, last_supported_at: float, supported_s: float):
        with self._lock:
            self.db.execute("UPDATE posture_events SET last_supported_at=?, supported_s=? WHERE id=? AND ended_at IS NULL"
                            " AND end_reason IS NULL", (last_supported_at, supported_s, event_id))
            self.db.commit()

    def end(self, event_id: int, ended_at: float | None, supported_s: float, span_s: float | None,
            reason: str = "posture_changed", discovered_at: float | None = None) -> bool:
        with self._lock:
            cur = self.db.execute(
                "UPDATE posture_events SET ended_at=?, supported_s=?, span_s=?, end_reason=?, discovered_at=?,"
                " last_supported_at=COALESCE(?, last_supported_at) WHERE id=? AND end_reason IS NULL AND ended_at IS NULL",
                (ended_at, supported_s, span_s, reason, discovered_at or time.time(), ended_at, event_id))
            self.db.commit()
            return cur.rowcount == 1

    def reconcile_interrupted(self, session: str, now: float | None = None) -> int:
        """Startup: events left open by an earlier process end as `restart`. The end time is NOT invented: ended_at
        stays NULL, last_supported_at is the last heartbeat, discovered_at is now."""
        with self._lock:
            cur = self.db.execute(
                "UPDATE posture_events SET end_reason='restart', discovered_at=? "
                "WHERE ended_at IS NULL AND end_reason IS NULL AND session<>?", (now or time.time(), session))
            self.db.commit()
            return cur.rowcount

    def set_image(self, event_id: int, path: str) -> bool:
        with self._lock:
            cur = self.db.execute("UPDATE posture_events SET image_path=? WHERE id=? AND image_path IS NULL",
                                  (path, event_id))
            self.db.commit()
            return cur.rowcount == 1

    def list(self, limit: int = 50, since: float | None = None, cameras=None) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT * FROM posture_events WHERE qualified_at>=? ORDER BY id DESC LIMIT ?",
                                   (since or 0, max(1, min(int(limit), 500)))).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if cameras is not None and d["camera"] not in cameras:
                continue
            d["reasons"] = json.loads(d["reasons"] or "[]")
            d["config"] = json.loads(d["config"] or "{}")
            d["has_image"] = bool(d.pop("image_path"))
            d.pop("image_error", None)
            out.append(d)
        return out

    def search(self, *, since=None, until=None, camera=None, review=None, delivery=None, cameras=None,
               offset: int = 0, limit: int = 25) -> dict:
        """Incidents page: bounded, filtered, newest first -> {items, total, offset, limit}."""
        where, args = [], []
        if since is not None:
            where.append("qualified_at>=?"); args.append(since)
        if until is not None:
            where.append("qualified_at<?"); args.append(until)
        if camera:
            where.append("camera=?"); args.append(camera)
        if review == "unreviewed":
            where.append("review IS NULL")
        elif review:
            where.append("review=?"); args.append(review)
        if delivery == "not_sent":
            where.append("COALESCE(delivery,'') NOT IN ('queued')")
        elif delivery:
            where.append("delivery=?"); args.append(delivery)
        if cameras is not None:
            cams = sorted(cameras)
            where.append("camera IN (%s)" % (",".join("?" * len(cams)) or "NULL")); args += cams
        w = (" WHERE " + " AND ".join(where)) if where else ""
        limit, offset = max(1, min(int(limit), 100)), max(0, int(offset))
        with self._lock:
            total = self.db.execute("SELECT COUNT(*) FROM posture_events" + w, args).fetchone()[0]
            rows = self.db.execute("SELECT * FROM posture_events" + w + " ORDER BY qualified_at DESC, id DESC LIMIT ? OFFSET ?",
                                   (*args, limit, offset)).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["reasons"] = json.loads(d["reasons"] or "[]")
            d.pop("config", None)
            d["has_image"] = bool(d.pop("image_path"))
            d.pop("image_error", None)
            items.append(d)
        return {"items": items, "total": total, "offset": offset, "limit": limit}

    def count(self, cameras=None) -> int:
        with self._lock:
            if cameras is None:
                return self.db.execute("SELECT COUNT(*) FROM posture_events").fetchone()[0]
            cams = sorted(cameras)
            return self.db.execute("SELECT COUNT(*) FROM posture_events WHERE camera IN (%s)" % (",".join("?" * len(cams)) or "NULL"),
                                   cams).fetchone()[0]

    # ---- Telegram hand-off (read by app/sleep_alerts.py, which lives outside this package)
    def pending_notify(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT id, camera, track_id, qualified_at, supported_s, image_path FROM posture_events"
                                   " WHERE delivery IS NULL ORDER BY id LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def set_delivery(self, event_id: int, state: str, notified_at: float | None = None):
        with self._lock:
            self.db.execute("UPDATE posture_events SET delivery=?, notified_at=? WHERE id=? AND delivery IS NULL",
                            (state, notified_at, event_id))
            self.db.commit()

    def alerts_since(self, t: float) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM posture_events WHERE delivery='queued' AND notified_at>=?", (t,)).fetchone()[0]

    def last_alert_at(self, camera: str, since: float) -> bool:
        """True when an alert for this camera was queued at or after `since` (the per-camera minimum gap)."""
        with self._lock:
            return self.db.execute("SELECT 1 FROM posture_events WHERE camera=? AND delivery='queued' AND notified_at>=? LIMIT 1",
                                   (camera, since)).fetchone() is not None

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
        d.pop("image_error", None)
        return d

    def camera_of(self, event_id: int) -> str | None:
        with self._lock:
            r = self.db.execute("SELECT camera FROM posture_events WHERE id=?", (event_id,)).fetchone()
        return r["camera"] if r else None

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

    def retention_status(self) -> dict:
        """Observable retention backlog: rows kept only because their image could not be deleted yet."""
        with self._lock:
            n = self.db.execute("SELECT COUNT(*) FROM posture_events WHERE image_error IS NOT NULL").fetchone()[0]
        return {"image_delete_failures_pending": n}

    def purge(self, retention_days: float, now: float | None = None) -> int:
        """Rows older than the retention are deleted only after their image is gone: a failed image deletion keeps
        the row (with image_error) so the next purge retries - no orphaned files, no lost cleanup tracking."""
        cut = (now or time.time()) - retention_days * 86400
        with self._lock:
            rows = self.db.execute("SELECT id, image_path FROM posture_events WHERE qualified_at<?", (cut,)).fetchall()
        done, failed = [], []
        for r in rows:
            p = r["image_path"]
            if p:
                try:
                    os.remove(p)
                except FileNotFoundError:
                    pass
                except OSError as e:
                    failed.append((type(e).__name__, r["id"]))
                    continue
            done.append(r["id"])
        with self._lock:
            for err, i in failed:
                self.db.execute("UPDATE posture_events SET image_error=? WHERE id=?", (err, i))
            for i in range(0, len(done), 200):
                chunk = done[i:i + 200]
                q = ",".join("?" * len(chunk))
                self.db.execute(f"DELETE FROM posture_reviews WHERE event_id IN ({q})", chunk)
                self.db.execute(f"DELETE FROM posture_events WHERE id IN ({q})", chunk)
            self.db.commit()
        return len(done)
