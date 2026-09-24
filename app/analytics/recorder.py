"""Asynchronous analytics writer.

The GLib main loop calls `collect()` every few seconds; it only takes in-memory data (credited
intervals drained from the episode managers + a cheap coverage snapshot) and queues it. A single
background thread owns its own SQLite connection and writes in short transactions, so the frame
probe, verifier and Telegram outbox never wait on analytics. If the queue is full, a batch is
dropped and counted (evidence already drained is lost for analytics only; incidents are unaffected).
"""
from __future__ import annotations

import json
import logging
import queue
import sqlite3
import threading
import time

from app.analytics.schema import migrate_main

log = logging.getLogger("phonewatch.analytics")

COVERAGE_JOIN_S = 45.0          # a sample within this gap extends the previous interval; else a new one
STALE_S = 60.0                  # a live checkpoint older than this is not "live" any more


class Recorder:
    def __init__(self, db_path: str, session: str, config_snapshot: dict, retention_days: int = 400):
        self.db_path, self.session = db_path, session
        self.snapshot = config_snapshot
        self.retention_s = retention_days * 86400
        self.q: queue.Queue = queue.Queue(maxsize=500)
        self.stats = {"batches": 0, "segments": 0, "dropped_batches": 0, "errors": 0, "last_write": None,
                      "recovered_interrupted": 0}
        self._last_cov: dict = {}                        # (camera, kind) -> (row id, state, end)
        self._thread: threading.Thread | None = None
        self._last_purge = 0.0

    # ---------------------------------------------------------------- producer side (main loop)
    def collect(self, managers, coverage: list[tuple[str, str, str]], cam_names: list[str], now: float | None = None):
        """managers: EpisodeManagers; coverage: [(camera, kind, state)]. Memory-only."""
        batch = {"now": now or time.time(), "evidence": [], "coverage": coverage}
        for m in managers:
            for d in m.drain_evidence():
                d["camera"] = cam_names[d["cam"]] if d["cam"] < len(cam_names) else str(d["cam"])
                batch["evidence"].append(d)
        try:
            self.q.put_nowait(batch)
        except queue.Full:
            self.stats["dropped_batches"] += 1

    def start(self):
        self._thread = threading.Thread(target=self._run, name="analytics", daemon=True)
        self._thread.start()

    # ---------------------------------------------------------------- writer thread
    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=10)
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def open(self) -> sqlite3.Connection:
        """Migrate, register this session, and mark what an earlier process left open as interrupted."""
        db = self._connect()
        migrate_main(db)
        now = time.time()
        with db:
            db.execute("INSERT OR REPLACE INTO sessions(session, started_at, last_seen, config) VALUES (?,?,?,?)",
                       (self.session, now, now, json.dumps(self.snapshot)))
            db.execute("UPDATE episode_progress SET state='interrupted' WHERE state='live' AND session!=?",
                       (self.session,))
            n = db.execute("UPDATE events SET use_status='interrupted' WHERE ended_at IS NULL "
                           "AND (session IS NULL OR session!=?) AND (use_status IS NULL OR use_status='live')",
                           (self.session,)).rowcount
        self.stats["recovered_interrupted"] = n
        if n:
            log.warning("analytics: %d incident(s) left open by an earlier process marked interrupted "
                        "(their supported time is only known up to the last checkpoint)", n)
        return db

    def _run(self):
        db = None
        while True:
            batch = self.q.get()
            try:
                if db is None:
                    db = self.open()
                self.write(db, batch)
                self.stats["batches"] += 1
                self.stats["last_write"] = time.time()
            except Exception:
                self.stats["errors"] += 1
                log.exception("analytics write failed")
                try:
                    db and db.close()
                except Exception:
                    pass
                db = None
                time.sleep(2)

    def write(self, db: sqlite3.Connection, batch: dict):
        now = batch["now"]
        with db:                                             # one short transaction per batch
            for d in batch["evidence"]:
                if d["segs"]:
                    db.executemany(
                        "INSERT OR IGNORE INTO evidence_segments(uid, episode, camera, start_wall, end_wall, credit_s,"
                        " gap_s, phase) VALUES (?,?,?,?,?,?,?,?)",
                        [(f"{d['episode']}:{s[0]}", d["episode"], d["camera"], s[1], s[2], s[3], s[4], s[5])
                         for s in d["segs"]])
                    self.stats["segments"] += len(d["segs"])
                state = "final" if d["final"] else "live"
                db.execute(
                    "INSERT INTO episode_progress(episode, camera, session, supported_s, span_s, last_pos_wall,"
                    " updated_at, state) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(episode) DO UPDATE SET"
                    " supported_s=excluded.supported_s, span_s=excluded.span_s, last_pos_wall=excluded.last_pos_wall,"
                    " updated_at=excluded.updated_at, state=excluded.state",
                    (d["episode"], d["camera"], self.session, d["supported_s"], d["span_s"], d["last_pos_wall"],
                     now, state))
            for camera, kind, state in batch["coverage"]:
                self._coverage(db, camera, kind, state, now)
            db.execute("UPDATE sessions SET last_seen=? WHERE session=?", (now, self.session))
        if now - self._last_purge > 86400:
            self._last_purge = now
            cut = now - self.retention_s
            with db:
                db.execute("DELETE FROM evidence_segments WHERE end_wall<?", (cut,))
                db.execute("DELETE FROM coverage WHERE end_wall<?", (cut,))
                db.execute("DELETE FROM episode_progress WHERE updated_at<? AND state!='live'", (cut,))

    def _coverage(self, db, camera, kind, state, now):
        k = (camera, kind)
        last = self._last_cov.get(k)
        if last and last[1] == state and now - last[2] <= COVERAGE_JOIN_S:
            db.execute("UPDATE coverage SET end_wall=? WHERE id=?", (now, last[0]))
            self._last_cov[k] = (last[0], state, now)
            return
        start = last[2] if last and now - last[2] <= COVERAGE_JOIN_S else now   # contiguous state change
        cur = db.execute("INSERT INTO coverage(session, camera, kind, state, start_wall, end_wall) VALUES (?,?,?,?,?,?)",
                         (self.session, camera, kind, state, start, now))
        self._last_cov[k] = (cur.lastrowid, state, now)
