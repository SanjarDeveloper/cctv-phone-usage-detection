"""SQLite event log. One row per usage episode: inserted at alert time, closed at end."""
from __future__ import annotations

import sqlite3
import threading
import time


class Store:
    def __init__(self, path: str):
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            camera TEXT NOT NULL,
            track_id INTEGER NOT NULL,
            started_at REAL NOT NULL,
            alert_at REAL NOT NULL,
            ended_at REAL,
            duration REAL,
            alerted INTEGER DEFAULT 0,
            image_path TEXT,
            feedback TEXT,
            feedback_by TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_events_started ON events(started_at);
        """)
        self.db.commit()

    def open_event(self, camera, track_id, started_at, image_path) -> int:
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO events(camera, track_id, started_at, alert_at, image_path) VALUES (?,?,?,?,?)",
                (camera, track_id, started_at, time.time(), image_path))
            self.db.commit()
            return cur.lastrowid

    def mark_alerted(self, event_id: int):
        with self._lock:
            self.db.execute("UPDATE events SET alerted=1 WHERE id=?", (event_id,))
            self.db.commit()

    def close_event(self, event_id: int, ended_at: float, duration: float):
        with self._lock:
            self.db.execute("UPDATE events SET ended_at=?, duration=? WHERE id=?",
                            (ended_at, duration, event_id))
            self.db.commit()

    def set_feedback(self, event_id: int, kind: str, by: str):
        with self._lock:
            self.db.execute("UPDATE events SET feedback=?, feedback_by=? WHERE id=?", (kind, by, event_id))
            self.db.commit()

    def get(self, event_id: int):
        with self._lock:
            r = self.db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        return dict(r) if r else None

    def recent(self, limit: int = 50, since: float = 0):
        with self._lock:
            rows = self.db.execute(
                "SELECT * FROM events WHERE started_at>=? ORDER BY id DESC LIMIT ?", (since, limit)).fetchall()
        return [dict(r) for r in rows]

    def stats(self, since: float):
        with self._lock:
            r = self.db.execute("""SELECT COUNT(*) n, COALESCE(SUM(alerted),0) alerts,
                AVG(duration) avg_dur,
                SUM(feedback='correct') ok, SUM(feedback='false_alarm') bad
                FROM events WHERE started_at>=?""", (since,)).fetchone()
            per = self.db.execute("SELECT camera, COUNT(*) n FROM events WHERE started_at>=? GROUP BY camera",
                                  (since,)).fetchall()
        return {"events": r["n"], "alerts": r["alerts"], "avg_duration": round(r["avg_dur"] or 0, 1),
                "feedback": {"correct": r["ok"] or 0, "false_alarm": r["bad"] or 0},
                "per_camera": {p["camera"]: p["n"] for p in per}}
