"""Desk occupancy persistence + day timeline (table desk_segments in the main SQLite file; additive schema).

Segments are written by a small background thread so the video thread never waits on SQLite. Totals for a day are
clipped to that day's shift window(s) from app/shifts, with scheduled breaks removed: time outside working hours is
neither "away" nor "present".
"""
from __future__ import annotations

import logging
import queue
import sqlite3
import threading
from datetime import datetime, timedelta

log = logging.getLogger("phonewatch.workspaces")


class WorkspaceStore:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=5.0)
        self.db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS desk_segments (
                id INTEGER PRIMARY KEY AUTOINCREMENT, desk_id TEXT NOT NULL, camera TEXT NOT NULL,
                label TEXT NOT NULL, start REAL NOT NULL, end REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS ix_desk_segments_end ON desk_segments(end);
            """)
            self.db.commit()
        self.q: queue.Queue = queue.Queue(maxsize=10000)
        self.dropped = 0
        self.written = 0
        threading.Thread(target=self._writer, name="workspace-store", daemon=True).start()

    def add(self, desk_id, camera, label, start, end):
        try:
            self.q.put_nowait((desk_id, camera, label, float(start), float(end)))
        except queue.Full:
            self.dropped += 1

    def _writer(self):
        while True:
            rows = [self.q.get()]
            while len(rows) < 200:
                try:
                    rows.append(self.q.get_nowait())
                except queue.Empty:
                    break
            for attempt in range(5):
                try:
                    with self._lock:
                        self.db.executemany("INSERT INTO desk_segments (desk_id, camera, label, start, end) "
                                            "VALUES (?, ?, ?, ?, ?)", rows)
                        self.db.commit()
                    self.written += len(rows)
                    break
                except sqlite3.OperationalError:
                    threading.Event().wait(0.5 * (attempt + 1))
            else:
                self.dropped += len(rows)
                log.error("desk segments dropped: database busy (%d rows)", len(rows))

    def flush(self):
        """Shutdown: write whatever is queued, synchronously, in the calling thread."""
        rows = []
        while True:
            try:
                rows.append(self.q.get_nowait())
            except queue.Empty:
                break
        if rows:
            with self._lock:
                self.db.executemany("INSERT INTO desk_segments (desk_id, camera, label, start, end) "
                                    "VALUES (?, ?, ?, ?, ?)", rows)
                self.db.commit()

    def segments(self, t0: float, t1: float, desk_ids=None) -> list:
        with self._lock:
            rows = self.db.execute("SELECT desk_id, camera, label, start, end FROM desk_segments "
                                   "WHERE end > ? AND start < ? ORDER BY start", (t0, t1)).fetchall()
        out = [dict(r) for r in rows]
        return [r for r in out if desk_ids is None or r["desk_id"] in desk_ids]

    def purge(self, before: float) -> int:
        with self._lock:
            n = self.db.execute("DELETE FROM desk_segments WHERE end < ?", (before,)).rowcount
            self.db.commit()
        return n


# ---------------------------------------------------------------------------- day window from the shift schedule
def work_windows(shifts, day: datetime) -> tuple[list, list]:
    """(work windows, break windows) as [(t0, t1)] wall seconds for the shifts that START on `day` (local date).
    No shift engine or no shift that day -> the whole calendar day counts, no breaks."""
    tz = shifts.get_tz() if shifts is not None else None
    d0 = datetime(day.year, day.month, day.day, tzinfo=tz or day.tzinfo)
    if shifts is None:
        return [(d0.timestamp(), (d0 + timedelta(days=1)).timestamp())], []
    work, brk = [], []
    for s in shifts.schedule.shifts:
        if not s.active or d0.weekday() not in s.days_of_week:
            continue
        st, et = s.start_time(), s.end_time()
        a = d0.replace(hour=st.hour, minute=st.minute)
        b = d0.replace(hour=et.hour, minute=et.minute) + (timedelta(days=1) if s.is_overnight() else timedelta())
        work.append((a.timestamp(), b.timestamp()))
        for br in s.breaks:
            bs, be = br.start_time(), br.end_time()
            x = d0.replace(hour=bs.hour, minute=bs.minute)
            y = d0.replace(hour=be.hour, minute=be.minute)
            if x < a:
                x += timedelta(days=1)
            if y <= x:
                y += timedelta(days=1)
            brk.append((x.timestamp(), y.timestamp()))
    return sorted(work), sorted(brk)


def _subtract(iv: tuple, holes: list) -> list:
    out = [iv]
    for h0, h1 in holes:
        nxt = []
        for a, b in out:
            if h1 <= a or h0 >= b:
                nxt.append((a, b))
                continue
            if a < h0:
                nxt.append((a, h0))
            if h1 < b:
                nxt.append((h1, b))
        out = nxt
    return out


def counted(t0: float, t1: float, work: list, brk: list) -> float:
    """Seconds of [t0, t1] inside working hours and outside breaks."""
    s = 0.0
    for w0, w1 in work:
        a, b = max(t0, w0), min(t1, w1)
        if b > a:
            s += sum(y - x for x, y in _subtract((a, b), brk))
    return s


def summarise(segs: list, desk_ids: list, work: list, brk: list, now: float) -> dict:
    """Per desk totals (seconds, counted time only) + utilisation = present / (present + away)."""
    tot = {d: {"working": 0.0, "phone": 0.0, "sleeping": 0.0, "away": 0.0} for d in desk_ids}
    for s in segs:
        t = tot.get(s["desk_id"])
        if t is None or s["label"] not in t:
            continue
        t[s["label"]] += counted(s["start"], min(s["end"], now), work, brk)
    out = {}
    for d, t in tot.items():
        present = t["working"] + t["phone"] + t["sleeping"]
        seen = present + t["away"]
        out[d] = {**{k: round(v) for k, v in t.items()}, "present": round(present),
                  "utilisation": round(present / seen, 3) if seen > 0 else None}
    return out
