"""Persistence for same-day re-identification (docs/REID.md §8) - a SEPARATE SQLite file (data/reid.db).

Stored:
  edges        every association decision (immutable rows; `superseded` is the only field that changes)
  identities   uuid, day, label - references for incidents and review
  tracklets    local track facts (camera, session, tracker id, generation, first/last time) - never rewritten
  gallery      same-day embeddings (float16) so a same-day restart can still match; DELETED after the day ends
               + `gallery_grace_h` (no cross-day appearance search exists)
  audit        manual review actions (who, what, when)
  calibration  versioned camera calibrations
  incident_ref incident id -> tracklet / identity AT THAT TIME (+ association version)
  review_crop  small JPEGs only for POSSIBLE matches under review; `crop_retention_days`, admin only
Nothing is written for a person unless re-identification is enabled; no image is stored by default.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS identities (uid TEXT PRIMARY KEY, day TEXT, label TEXT, created_t REAL);
CREATE TABLE IF NOT EXISTS tracklets (tid TEXT PRIMARY KEY, day TEXT, camera TEXT, first_t REAL, last_t REAL);
CREATE TABLE IF NOT EXISTS edges (id INTEGER, day TEXT, tracklet TEXT, identity TEXT, kind TEXT, state TEXT,
    components TEXT, reasons TEXT, t REAL, actor TEXT, superseded INTEGER DEFAULT 0, model TEXT, calibration TEXT,
    PRIMARY KEY (day, id));
CREATE TABLE IF NOT EXISTS gallery (tracklet TEXT, day TEXT, t REAL, q REAL, posture TEXT, emb BLOB, expires REAL);
CREATE INDEX IF NOT EXISTS gallery_day ON gallery(day);
CREATE TABLE IF NOT EXISTS audit (at REAL, actor TEXT, action TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS calibration (camera TEXT, version INTEGER, created REAL, body TEXT, status TEXT,
    PRIMARY KEY (camera, version));
CREATE TABLE IF NOT EXISTS incident_ref (event_id INTEGER, tracklet TEXT, identity TEXT, label TEXT, day TEXT,
    edge_version INTEGER, at REAL);
CREATE TABLE IF NOT EXISTS review_crop (edge_day TEXT, edge_id INTEGER, side TEXT, jpeg BLOB, at REAL);
"""


class ReidStore:
    def __init__(self, path: str, model: str = "", gallery_grace_h: float = 2.0, keep_days: int = 30,
                 crop_retention_days: int = 7, tz_h: float = 5.0):
        self.path, self.model = path, model
        self.grace_h, self.keep_days, self.crop_days, self.tz_h = gallery_grace_h, keep_days, crop_retention_days, tz_h
        self._lock = threading.Lock()
        self.calibration_digest = ""
        with self._db() as db:
            db.executescript(SCHEMA)
            have = {r[1] for r in db.execute("PRAGMA table_info(edges)")}
            for col, typ in (("alternatives", "TEXT"), ("revision", "INTEGER"), ("encoder_sha", "TEXT")):
                if col not in have:                        # additive only (rollback-safe)
                    db.execute(f"ALTER TABLE edges ADD COLUMN {col} {typ}")
        self.encoder_sha = ""

    def _db(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def _day_end(self, day: str) -> float:
        from datetime import datetime, timedelta
        from app.reid.engine import _TZ
        d = datetime.fromisoformat(day).replace(tzinfo=_TZ)
        return (d + timedelta(days=1)).timestamp()

    # ---------------------------------------------------------------- writes (called by the engine under its lock)
    def edge(self, e) -> None:
        with self._lock, self._db() as db:
            db.execute("INSERT OR REPLACE INTO edges(id, day, tracklet, identity, kind, state, components, reasons, t,"
                       " actor, superseded, model, calibration, alternatives, revision, encoder_sha)"
                       " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (e.id, e.day, e.tracklet, e.identity, e.kind, e.state, json.dumps(e.components),
                        json.dumps(e.reasons), e.t, e.actor, int(e.superseded), self.model, self.calibration_digest,
                        json.dumps(getattr(e, "alternatives", [])), getattr(e, "revision", 1), self.encoder_sha))

    def audit(self, rec: dict) -> None:
        with self._lock, self._db() as db:
            db.execute("INSERT INTO audit VALUES (?,?,?,?)", (time.time(), rec.get("actor"), rec.get("action"),
                                                             json.dumps(rec, default=str)))

    def sync(self, engine) -> None:
        """Persist identities, tracklets, superseded flags and NEW gallery items (periodic, background thread)."""
        with engine.lock:
            idents = [(i.uid, i.day, i.label, i.created_t) for i in engine.identities.values()]
            trks = [(t.tid, t.day, t.camera, t.first_t, t.last_t) for t in engine.tracklets.values()]
            sup = [(e.day, e.id) for e in engine.edges if e.superseded]
            gal = [(t.tid, t.day, g.t, g.q, g.posture, g.emb.astype(np.float16).tobytes(),
                    self._day_end(t.day) + self.grace_h * 3600)
                   for t in engine.tracklets.values() for g in t.gallery if not getattr(g, "_saved", False)]
            for t in engine.tracklets.values():
                for g in t.gallery:
                    g._saved = True
        with self._lock, self._db() as db:
            db.executemany("INSERT OR REPLACE INTO identities VALUES (?,?,?,?)", idents)   # the P-number may arrive later
            db.executemany("INSERT OR REPLACE INTO tracklets VALUES (?,?,?,?,?)", trks)
            db.executemany("UPDATE edges SET superseded=1 WHERE day=? AND id=?", sup)
            db.executemany("INSERT INTO gallery VALUES (?,?,?,?,?,?,?)", gal)

    def calibration_save(self, cal) -> None:
        with self._lock, self._db() as db:
            db.execute("INSERT OR REPLACE INTO calibration VALUES (?,?,?,?,?)",
                       (cal.camera, cal.version, time.time(), cal.to_json(), cal.status))

    def incident_ref(self, event_id: int, engine, tracklet_id: str) -> dict | None:
        lab = engine.label_of(tracklet_id)
        if not lab:
            return None
        edge = engine._current_edge(tracklet_id)
        with self._lock, self._db() as db:
            db.execute("INSERT INTO incident_ref VALUES (?,?,?,?,?,?,?)",
                       (event_id, tracklet_id, lab["uid"], lab["pid"], lab["day"], edge.id if edge else None, time.time()))
        return lab

    # ---------------------------------------------------------------- restore (same-day restart)
    def restore(self, engine, day: str) -> dict:
        """Rebuild TODAY's identities, their accepted tracklets (closed) and galleries. A new pipeline session has
        new tracklet ids, so nothing collides; reappearance can link new tracklets to restored identities."""
        from app.reid.engine import Edge, GalleryItem, Identity, Tracklet
        with self._lock, self._db() as db:
            idents = db.execute("SELECT * FROM identities WHERE day=?", (day,)).fetchall()
            trks = db.execute("SELECT * FROM tracklets WHERE day=?", (day,)).fetchall()
            edges = db.execute("SELECT * FROM edges WHERE day=? ORDER BY id", (day,)).fetchall()
            gal = db.execute("SELECT * FROM gallery WHERE day=? AND expires>?", (day, time.time())).fetchall()
        with engine.lock:
            for r in idents:
                engine.identities[r["uid"]] = Identity(r["uid"], r["day"], r["label"], r["created_t"])
                n = int("".join(ch for ch in r["label"] if ch.isdigit()) or 0)
                engine._label_n[day] = max(engine._label_n.get(day, 0), n)
            for r in trks:
                engine.tracklets[r["tid"]] = Tracklet(r["tid"], r["day"], r["camera"], r["first_t"], r["last_t"], closed=True)
            for r in edges:
                e = Edge(r["id"], r["day"], r["tracklet"], r["identity"], r["kind"], r["state"],
                         json.loads(r["components"]), json.loads(r["reasons"]), r["t"], r["actor"], bool(r["superseded"]),
                         json.loads(r["alternatives"] or "[]"), r["revision"] or 1)
                engine.edges.append(e)
            for e in engine.edges:
                tr = engine.tracklets.get(e.tracklet)
                if tr and e.state in ("founder", "system", "human_confirmed") and not e.superseded \
                        and e.identity in engine.identities:
                    tr.identity = e.identity
                    engine.identities[e.identity].tracklets.add(tr.tid)
            for r in gal:
                tr = engine.tracklets.get(r["tracklet"])
                if tr is not None:
                    g = GalleryItem(np.frombuffer(r["emb"], np.float16).astype(np.float32), r["q"], r["posture"], r["t"])
                    g._saved = True
                    tr.gallery.append(g)
        return {"identities": len(idents), "tracklets": len(trks), "edges": len(edges), "gallery": len(gal)}

    # ---------------------------------------------------------------- retention
    def purge(self, now: float | None = None) -> dict:
        now = now or time.time()
        with self._lock, self._db() as db:
            g = db.execute("DELETE FROM gallery WHERE expires<=?", (now,)).rowcount
            cutoff = now - self.keep_days * 86400
            c = db.execute("DELETE FROM review_crop WHERE at<?", (now - self.crop_days * 86400,)).rowcount
            old_days = [r[0] for r in db.execute("SELECT DISTINCT day FROM identities").fetchall()
                        if self._day_end(r[0]) < cutoff]
            for d in old_days:
                for tbl in ("edges", "tracklets", "identities"):
                    db.execute(f"DELETE FROM {tbl} WHERE day=?", (d,))
            return {"gallery": g, "crops": c, "days": len(old_days)}
