"""Zone persistence (separate tables in the main SQLite file; never read by phone analytics).

  twin          one row: ZoneSet JSON (room + zones) + version (optimistic concurrency; old bodies are migrated)
  zone_events   one row per qualified visit, keyed by the visit id (idempotent inserts). Stores the zone polygon and
                camera mapping AS THEY WERE at event time, full local track key, optional validated identity, first
                inside / qualified / last supported / ended times, end reason, versions, position source and sigma
  zone_reviews  audited human reviews (correct_entry | false_alarm | unclear)
  scene_layout  the 3D office layout (objects, measured / approximate), revisioned
Schema changes are additive (rollback-safe).
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

from app.zones.model import ZoneSet, migrate, validate

EVENT_COLS = {"event_key": "TEXT", "session": "TEXT", "epoch": "INTEGER", "gen": "INTEGER", "global_uid": "TEXT",
              "first_inside_at": "REAL", "qualified_at": "REAL", "last_supported_at": "REAL", "ended_at": "REAL",
              "end_reason": "TEXT", "zone_version": "INTEGER", "calibration": "TEXT", "zone_polygon": "TEXT",
              "position_source": "TEXT", "sigma_m": "REAL", "evidence_ts": "REAL", "state": "TEXT",
              "image_error": "TEXT", "review": "TEXT", "reviewed_by": "TEXT", "reviewed_at": "REAL"}
REVIEWS = ("correct_entry", "false_alarm", "unclear")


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
        CREATE TABLE IF NOT EXISTS zone_reviews (event_id INTEGER, review TEXT, reviewer TEXT, at REAL);
        CREATE TABLE IF NOT EXISTS zone_audit (at REAL, actor TEXT, action TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS scene_layout (id INTEGER PRIMARY KEY CHECK (id = 1), body TEXT NOT NULL,
            revision INTEGER NOT NULL, updated REAL, updated_by TEXT);
        """)
        have = {r[1] for r in self.db.execute("PRAGMA table_info(zone_events)")}
        for c, t in EVENT_COLS.items():
            if c not in have:
                self.db.execute(f"ALTER TABLE zone_events ADD COLUMN {c} {t}")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_zone_events_key ON zone_events(event_key)")
        self.db.commit()

    # ---------------------------------------------------------------- zones
    def load_raw(self) -> tuple[dict, int]:
        with self._lock:
            r = self.db.execute("SELECT body, version FROM twin WHERE id=1").fetchone()
        if not r:
            return {}, 0
        return json.loads(r["body"]), r["version"]

    def load(self, cameras: list) -> ZoneSet:
        body, ver = self.load_raw()
        try:
            zs = validate(migrate(body), cameras)
        except ValueError:
            zs = validate({"room": migrate(body).get("room") or {}, "zones": []}, cameras)   # never crash on old data
        zs.version = ver
        return zs

    def legacy_alignments(self) -> dict:
        """Alignments stored by the previous release (preserved; imported as APPROXIMATE calibration only)."""
        body, _ = self.load_raw()
        return body.get("alignments") or {}

    def save(self, body: dict, expected_version: int, who: str, cameras: list) -> ZoneSet:
        with self._lock:
            r = self.db.execute("SELECT body, version FROM twin WHERE id=1").fetchone()
            cur = r["version"] if r else 0
            prev_body = json.loads(r["body"]) if r else {}
        if int(expected_version) != cur:
            raise RuntimeError(f"zones were changed by someone else (version {cur}); reload")
        try:
            prev = validate(migrate(prev_body), cameras)
        except ValueError:
            prev = None
        zs = validate(body, cameras, prev, who)
        zs.version = cur + 1
        keep = {k: v for k, v in prev_body.items() if k == "alignments"}          # preserve legacy data
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO twin(id, body, version, updated, updated_by) VALUES (1,?,?,?,?)",
                            (json.dumps({**zs.to_dict(), **keep}), zs.version, time.time(), who[:80]))
            self.db.execute("INSERT INTO zone_audit VALUES (?,?,?,?)", (time.time(), who[:80], "save_zones",
                            json.dumps({"version": zs.version, "zones": [(z.id, z.version) for z in zs.zones]})))
            self.db.commit()
        return zs

    # ---------------------------------------------------------------- events (idempotent)
    def upsert_qualified(self, e: dict) -> int:
        with self._lock:
            r = self.db.execute("SELECT id FROM zone_events WHERE event_key=?", (e["event_key"],)).fetchone()
            if r:
                return r[0]
            cur = self.db.execute(
                "INSERT INTO zone_events(event_key, zone_id, zone, camera, track_id, session, epoch, gen, global_uid, at,"
                " first_inside_at, qualified_at, last_supported_at, dwell_s, floor_x, floor_y, approx, duplicate,"
                " zone_version, calibration, zone_polygon, position_source, sigma_m, evidence_ts, state, delivery)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,?,?,?,?,?,?,'open','pending')",
                (e["event_key"], e["zone_id"], e["zone"], e["camera"], e["track_id"], e["session"], e["epoch"], e["gen"],
                 e.get("global_uid"), e["qualified_at"], e["first_inside_at"], e["qualified_at"], e["last_supported_at"],
                 e["dwell_s"], *(e["floor"] or (None, None))[:2], e["zone_version"], e["calibration"],
                 json.dumps(e["zone_polygon"]), e["position_source"], e["sigma_m"], e["evidence_ts"]))
            self.db.commit()
            return cur.lastrowid

    def close_event(self, event_key: str, ended_at, reason: str, last_supported_at=None) -> bool:
        with self._lock:
            cur = self.db.execute("UPDATE zone_events SET ended_at=?, end_reason=?, state='closed',"
                                  " last_supported_at=COALESCE(?, last_supported_at) WHERE event_key=? AND state='open'",
                                  (ended_at, reason, last_supported_at, event_key))
            self.db.commit()
            return cur.rowcount == 1

    def reconcile_open(self, now=None) -> int:
        """Startup: visits open in a previous process end as `restart`."""
        with self._lock:
            n = self.db.execute(
                "UPDATE zone_events SET state='closed', end_reason='restart', "
                "ended_at=COALESCE(last_supported_at, qualified_at, at) "
                "WHERE state='open'"
            ).rowcount
            self.db.commit()
            return n

    def set_event(self, eid: int, **kw):
        cols = ", ".join(f"{k}=?" for k in kw)
        with self._lock:
            self.db.execute(f"UPDATE zone_events SET {cols} WHERE id=?", (*kw.values(), eid))
            self.db.commit()

    def events(self, limit=50, cameras=None) -> list[dict]:
        with self._lock:
            if cameras is None:
                rows = self.db.execute("SELECT * FROM zone_events ORDER BY id DESC LIMIT ?", (max(1, min(int(limit), 500)),))
            else:
                cams = sorted(cameras)
                q = ",".join("?" * len(cams)) or "NULL"
                rows = self.db.execute(f"SELECT * FROM zone_events WHERE camera IN ({q}) ORDER BY id DESC LIMIT ?",
                                       (*cams, max(1, min(int(limit), 500))))
            rows = [dict(r) for r in rows]
        for r in rows:
            r["has_image"] = bool(r.pop("image_path"))
            r.pop("image_error", None)
            r["zone_polygon"] = json.loads(r["zone_polygon"]) if r.get("zone_polygon") else None
        return rows

    def search(self, *, since=None, until=None, camera=None, review=None, delivery=None, cameras=None,
               offset: int = 0, limit: int = 25) -> dict:
        """Incidents page: bounded, filtered, newest first -> {items, total, offset, limit}."""
        where, args = [], []
        if since is not None:
            where.append("COALESCE(qualified_at, at)>=?"); args.append(since)
        if until is not None:
            where.append("COALESCE(qualified_at, at)<?"); args.append(until)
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
            total = self.db.execute("SELECT COUNT(*) FROM zone_events" + w, args).fetchone()[0]
            rows = [dict(r) for r in self.db.execute(
                "SELECT * FROM zone_events" + w + " ORDER BY COALESCE(qualified_at, at) DESC, id DESC LIMIT ? OFFSET ?",
                (*args, limit, offset))]
        for r in rows:
            r["has_image"] = bool(r.pop("image_path"))
            r.pop("image_error", None)
            r["zone_polygon"] = None                       # list rows stay small; the detail call has it
        return {"items": rows, "total": total, "offset": offset, "limit": limit}

    def count(self, cameras=None) -> int:
        with self._lock:
            if cameras is None:
                return self.db.execute("SELECT COUNT(*) FROM zone_events").fetchone()[0]
            cams = sorted(cameras)
            return self.db.execute("SELECT COUNT(*) FROM zone_events WHERE camera IN (%s)" % (",".join("?" * len(cams)) or "NULL"),
                                   cams).fetchone()[0]

    def event(self, eid: int) -> dict | None:
        with self._lock:
            r = self.db.execute("SELECT * FROM zone_events WHERE id=?", (eid,)).fetchone()
        return dict(r) if r else None

    def alerts_since(self, t: float) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM zone_events WHERE at>=? AND duplicate=0", (t,)).fetchone()[0]

    def review(self, eid: int, review: str, who: str) -> bool:
        if review not in REVIEWS:
            raise ValueError("review must be correct_entry, false_alarm or unclear")
        now = time.time()
        with self._lock:
            if not self.db.execute("SELECT 1 FROM zone_events WHERE id=?", (eid,)).fetchone():
                return False
            self.db.execute("INSERT INTO zone_reviews VALUES (?,?,?,?)", (eid, review, who[:80], now))
            self.db.execute("UPDATE zone_events SET review=?, reviewed_by=?, reviewed_at=? WHERE id=?", (review, who[:80], now, eid))
            self.db.commit()
        return True

    def reviews(self, eid: int) -> list:
        with self._lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM zone_reviews WHERE event_id=? ORDER BY at", (eid,))]

    def purge(self, days: float, now=None) -> dict:
        cut = (now or time.time()) - days * 86400
        with self._lock:
            rows = self.db.execute("SELECT id, image_path FROM zone_events WHERE at<?", (cut,)).fetchall()
        done, failed = [], 0
        for r in rows:
            if r["image_path"]:
                try:
                    os.remove(r["image_path"])
                except FileNotFoundError:
                    pass
                except OSError as e:
                    failed += 1
                    self.set_event(r["id"], image_error=type(e).__name__)
                    continue
            done.append(r["id"])
        with self._lock:
            for i in done:
                self.db.execute("DELETE FROM zone_reviews WHERE event_id=?", (i,))
                self.db.execute("DELETE FROM zone_events WHERE id=?", (i,))
            self.db.commit()
        return {"deleted": len(done), "image_delete_failed": failed}

    # ---------------------------------------------------------------- scene layout
    def scene(self) -> tuple[dict, int]:
        with self._lock:
            r = self.db.execute("SELECT body, revision FROM scene_layout WHERE id=1").fetchone()
        return (json.loads(r["body"]), r["revision"]) if r else ({}, 0)

    def save_scene(self, body: dict, expected: int, who: str) -> int:
        with self._lock:
            r = self.db.execute("SELECT revision FROM scene_layout WHERE id=1").fetchone()
            cur = r[0] if r else 0
            if int(expected) != cur:
                raise RuntimeError(f"the layout was changed by someone else (revision {cur}); reload")
            self.db.execute("INSERT OR REPLACE INTO scene_layout VALUES (1,?,?,?,?)", (json.dumps(body), cur + 1, time.time(), who[:80]))
            self.db.execute("INSERT INTO zone_audit VALUES (?,?,?,?)", (time.time(), who[:80], "save_scene",
                                                                         json.dumps({"revision": cur + 1})))
            self.db.commit()
            return cur + 1
