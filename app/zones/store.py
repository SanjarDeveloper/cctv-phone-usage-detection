"""Zone storage (SEPARATE tables in the main SQLite file; never read by phone analytics).

  twin         one row: the digital-twin JSON (room, zones, alignments) + version (optimistic concurrency)
  zone_events  one row per fired visit: zone, camera, local track, time, dwell, floor position, snapshot, delivery
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

from app.zones.model import Twin, validate_twin


class ZoneStore:
    def __init__(self, path: str, image_dir: str = "data/zones"):
        self.path, self.image_dir = path, image_dir
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=2.0)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS twin (id INTEGER PRIMARY KEY CHECK (id = 1), body TEXT NOT NULL, version INTEGER NOT NULL,
            updated REAL, updated_by TEXT);
        CREATE TABLE IF NOT EXISTS zone_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, zone_id TEXT NOT NULL, zone TEXT NOT NULL, camera TEXT NOT NULL,
            track_id INTEGER, at REAL NOT NULL, dwell_s REAL, floor_x REAL, floor_y REAL, approx INTEGER,
            duplicate INTEGER DEFAULT 0, image_path TEXT, delivery TEXT);
        CREATE INDEX IF NOT EXISTS ix_zone_events_at ON zone_events(at);
        """)
        self.db.commit()

    def load(self) -> Twin:
        with self._lock:
            r = self.db.execute("SELECT body, version FROM twin WHERE id=1").fetchone()
        if not r:
            return Twin()
        t = Twin.from_dict(json.loads(r["body"]))
        t.version = r["version"]
        return t

    def save(self, body: dict, expected_version: int, who: str) -> Twin:
        """Validated save; refuses a stale editor (someone else saved in between)."""
        t = validate_twin(body)
        with self._lock:
            r = self.db.execute("SELECT version FROM twin WHERE id=1").fetchone()
            cur = r["version"] if r else 0
            if int(expected_version) != cur:
                raise RuntimeError(f"the twin was changed by someone else (version {cur}); reload")
            t.version = cur + 1
            self.db.execute("INSERT OR REPLACE INTO twin(id, body, version, updated, updated_by) VALUES (1,?,?,?,?)",
                            (json.dumps(t.to_dict()), t.version, time.time(), who[:80]))
            self.db.commit()
        return t

    def add_event(self, ev: dict) -> int:
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO zone_events(zone_id, zone, camera, track_id, at, dwell_s, floor_x, floor_y, approx, duplicate)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (ev["zone_id"], ev["zone"], ev["camera"], ev["track_id"], ev["wall"], ev["dwell_s"], ev["floor"][0],
                 ev["floor"][1], int(ev["approx"]), int(ev["duplicate"])))
            self.db.commit()
            return cur.lastrowid

    def set_event(self, eid: int, **kw):
        cols = ", ".join(f"{k}=?" for k in kw)
        with self._lock:
            self.db.execute(f"UPDATE zone_events SET {cols} WHERE id=?", (*kw.values(), eid))
            self.db.commit()

    def events(self, limit=50, cameras=None) -> list[dict]:
        with self._lock:
            rows = [dict(r) for r in self.db.execute("SELECT * FROM zone_events ORDER BY id DESC LIMIT ?",
                                                     (max(1, min(int(limit), 500)),))]
        out = []
        for r in rows:
            if cameras is not None and r["camera"] not in cameras:
                continue
            r["has_image"] = bool(r.pop("image_path"))
            out.append(r)
        return out

    def event(self, eid: int) -> dict | None:
        with self._lock:
            r = self.db.execute("SELECT * FROM zone_events WHERE id=?", (eid,)).fetchone()
        return dict(r) if r else None

    def alerts_since(self, t: float) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM zone_events WHERE at>=? AND duplicate=0", (t,)).fetchone()[0]
