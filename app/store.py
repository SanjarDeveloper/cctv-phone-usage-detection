"""SQLite: one row per usage episode (events) + the Telegram outbox (per-recipient delivery)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time

OUTBOX_ALERT, OUTBOX_END, OUTBOX_NOTICE = 0, 1, 2      # priority: lower is sent first


class Store:
    def __init__(self, path: str):
        self.path = path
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
        CREATE TABLE IF NOT EXISTS outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id INTEGER,
            chat_id TEXT NOT NULL,
            kind TEXT NOT NULL,              -- alert | end | notice
            priority INTEGER NOT NULL,
            payload TEXT NOT NULL,           -- json: caption/text, photo path, keyboard
            state TEXT NOT NULL DEFAULT 'pending',   -- pending | sending | sent | failed | suppressed | expired
            attempts INTEGER NOT NULL DEFAULT 0,
            next_at REAL NOT NULL,
            created REAL NOT NULL,
            sent_at REAL,
            message_id INTEGER,
            last_error TEXT,
            maybe_duplicate INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS ix_outbox_due ON outbox(state, priority, next_at);
        """)
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(events)")]
        for col, decl in (("judge", "TEXT DEFAULT 'yolo'"),      # pre-VLM rows were all YOLO
                          ("episode", "TEXT"), ("verified", "INTEGER DEFAULT 1"),
                          ("active_use_s", "REAL"), ("track_ids", "TEXT"), ("delivered", "TEXT"),
                          ("timing", "TEXT"), ("use_status", "TEXT DEFAULT 'live'"),
                          ("session", "TEXT"),
                          ("review_status", "TEXT DEFAULT 'unreviewed'"),
                          ("review_reason", "TEXT"), ("reviewed_by", "TEXT"),
                          ("reviewed_at", "REAL")):
            if col not in cols:
                self.db.execute(f"ALTER TABLE events ADD COLUMN {col} {decl}")
        from app.analytics.schema import migrate_main      # additive analytics tables + columns
        migrate_main(self.db)
        self.db.commit()

    # ------------------------------------------------------------------ events
    def open_event(self, camera, track_id, started_at, image_path, judge="vlm", episode=None,
                   verified=True, timing: dict | None = None, session: str | None = None,
                   use_status: str = "live", review_status: str = "unreviewed",
                   review_reason: str | None = None) -> int:
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO events(camera, track_id, started_at, alert_at, image_path, judge, episode, verified,"
                " track_ids, timing, session, use_status, review_status, review_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (camera, track_id, started_at, time.time(), image_path, judge, episode, int(bool(verified)),
                 str(track_id), json.dumps(timing or {}), session, use_status, review_status, review_reason))
            self.db.commit()
            return cur.lastrowid

    def update_event(self, event_id: int, **cols):
        if not cols:
            return
        with self._lock:
            self.db.execute(f"UPDATE events SET {', '.join(f'{k}=?' for k in cols)} WHERE id=?",
                            (*cols.values(), event_id))
            self.db.commit()

    def add_timing(self, event_id: int, **kv):
        with self._lock:
            r = self.db.execute("SELECT timing FROM events WHERE id=?", (event_id,)).fetchone()
            t = json.loads(r["timing"] or "{}") if r else {}
            t.update(kv)
            self.db.execute("UPDATE events SET timing=? WHERE id=?", (json.dumps(t), event_id))
            self.db.commit()

    def mark_alerted(self, event_id: int):
        self.update_event(event_id, alerted=1)

    def close_event(self, event_id: int, ended_at: float, duration: float, active_use_s: float | None = None):
        self.update_event(event_id, ended_at=ended_at, duration=duration, active_use_s=active_use_s, use_status="final")

    def set_feedback(self, event_id: int, kind: str, by: str):
        rev_status = "confirmed" if kind == "correct" else ("rejected" if kind == "false_alarm" else "excused" if kind == "excused" else "unreviewed")
        self.update_event(event_id, feedback=kind, feedback_by=by, review_status=rev_status,
                          reviewed_by=by, reviewed_at=time.time())

    def set_review(self, event_id: int, status: str, reason: str = "", by: str = ""):
        cols = {
            "review_status": status,
            "review_reason": reason or None,
            "reviewed_by": by or None,
            "reviewed_at": time.time(),
        }
        if status == "confirmed":
            cols["feedback"] = "correct"
            cols["feedback_by"] = by or None
        elif status == "rejected":
            cols["feedback"] = "false_alarm"
            cols["feedback_by"] = by or None
        elif status == "excused":
            cols["feedback"] = "excused"
            cols["feedback_by"] = by or None
        self.update_event(event_id, **cols)

    def pending_reviews(self, limit: int = 50, cameras=None):
        cs, ca = self._cams(cameras)
        with self._lock:
            rows = self.db.execute(
                "SELECT * FROM events WHERE (review_status='unreviewed' OR review_status IS NULL) "
                "AND (feedback IS NULL OR feedback='')" + cs + " ORDER BY id DESC LIMIT ?",
                (*ca, limit)).fetchall()
        return [dict(r) for r in rows]

    def review_stats(self, cameras=None):
        cs, ca = self._cams(cameras)
        with self._lock:
            pending = self.db.execute(
                "SELECT COUNT(*) FROM events WHERE (review_status='unreviewed' OR review_status IS NULL) "
                "AND (feedback IS NULL OR feedback='')" + cs, ca
            ).fetchone()[0]
            confirmed = self.db.execute(
                "SELECT COUNT(*) FROM events WHERE review_status='confirmed' OR feedback='correct'" + cs, ca
            ).fetchone()[0]
            rejected = self.db.execute(
                "SELECT COUNT(*) FROM events WHERE review_status='rejected' OR feedback='false_alarm'" + cs, ca
            ).fetchone()[0]
            excused = self.db.execute(
                "SELECT COUNT(*) FROM events WHERE review_status='excused' OR feedback='excused'" + cs, ca
            ).fetchone()[0]
            total_reviewed = confirmed + rejected + excused
            decided = confirmed + rejected
            accuracy_pct = round((confirmed / decided * 100), 1) if decided > 0 else None
            false_alarm_pct = round((rejected / decided * 100), 1) if decided > 0 else None
        return {
            "pending": pending,
            "confirmed": confirmed,
            "rejected": rejected,
            "excused": excused,
            "total_reviewed": total_reviewed,
            "accuracy_pct": accuracy_pct,
            "false_alarm_pct": false_alarm_pct,
        }

    def get(self, event_id: int):
        with self._lock:
            r = self.db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        return dict(r) if r else None

    @staticmethod
    def _cams(cameras, col="camera"):
        """SQL fragment restricting to the viewer's cameras (None = no restriction; an empty set matches nothing)."""
        if cameras is None:
            return "", []
        cams = sorted(cameras)
        return (f" AND {col} IN ({','.join('?' * len(cams))})", cams) if cams else (" AND 0", [])

    def recent(self, limit: int = 50, since: float = 0, judge: str | None = None, cameras=None):
        cs, ca = self._cams(cameras)
        with self._lock:
            rows = self.db.execute(
                "SELECT * FROM events WHERE started_at>=? AND (? IS NULL OR judge=?)" + cs + " ORDER BY id DESC LIMIT ?",
                (since, judge, judge, *ca, limit)).fetchall()
        return [dict(r) for r in rows]

    def stats(self, since: float, judge: str | None = None, cameras=None):
        """judge=None counts everything; pass the alerting judge to leave shadow episodes out. `cameras` restricts
        BEFORE aggregation (a restricted viewer never gets totals that include other cameras)."""
        cs, ca = self._cams(cameras)
        with self._lock:
            r = self.db.execute("""SELECT COUNT(*) n, COALESCE(SUM(alerted),0) alerts,
                AVG(duration) avg_dur,
                SUM(feedback='correct') ok, SUM(feedback='false_alarm') bad
                FROM events WHERE started_at>=? AND (? IS NULL OR judge=?)""" + cs, (since, judge, judge, *ca)).fetchone()
            per = self.db.execute("SELECT camera, COUNT(*) n FROM events WHERE started_at>=? "
                                  "AND (? IS NULL OR judge=?)" + cs + " GROUP BY camera", (since, judge, judge, *ca)).fetchall()
            sh = self.db.execute("SELECT judge, COUNT(*) n FROM events WHERE started_at>=?" + cs + " GROUP BY judge",
                                 (since, *ca)).fetchall()
        return {"events": r["n"], "alerts": r["alerts"], "avg_duration": round(r["avg_dur"] or 0, 1),
                "feedback": {"correct": r["ok"] or 0, "false_alarm": r["bad"] or 0},
                "per_camera": {p["camera"]: p["n"] for p in per},
                "per_judge": {x["judge"]: x["n"] for x in sh}}

    # ------------------------------------------------------------------ incident review (console)
    _DELIVERY = """CASE
        WHEN d.n IS NULL THEN 'not_sent'
        WHEN d.suppressed > 0 THEN 'suppressed'
        WHEN d.pending > 0 THEN 'pending'
        WHEN d.sent = d.n THEN 'delivered'
        WHEN d.sent > 0 THEN 'partial'
        ELSE 'failed' END"""

    def search(self, *, since=None, until=None, camera=None, review=None, delivery=None, status=None,
               judges=("vlm", "yolo"), offset=0, limit=50, ids=None, cameras=None) -> dict:
        """Filtered, paginated incidents. review: correct | false_alarm | unreviewed;
        delivery: delivered | pending | failed | partial | suppressed | not_sent; status: active | resolved."""
        where, args = [f"e.judge IN ({','.join('?' * len(judges))})"], list(judges)
        if since is not None:
            where.append("e.started_at >= ?"); args.append(since)
        if until is not None:
            where.append("e.started_at < ?"); args.append(until)
        if camera:
            where.append("e.camera = ?"); args.append(camera)
        if cameras is not None:                      # viewer's allowed cameras: filtered BEFORE count/ranking
            cams = sorted(cameras)
            where.append(f"e.camera IN ({','.join('?' * len(cams))})" if cams else "0"); args.extend(cams)
        if ids:
            where.append(f"e.id IN ({','.join('?' * len(ids))})"); args.extend(int(i) for i in ids)
        if review == "unreviewed":
            where.append("(e.feedback IS NULL OR e.review_status = 'unreviewed')")
        elif review in ("correct", "false_alarm", "excused"):
            where.append("(e.feedback = ? OR e.review_status = ?)"); args.extend([review, review])
        if status == "active":
            where.append("e.ended_at IS NULL")
        elif status == "resolved":
            where.append("e.ended_at IS NOT NULL")
        base = f"""FROM events e LEFT JOIN (SELECT event_id, COUNT(*) n, SUM(state='sent') sent,
                    SUM(state IN ('pending','sending')) pending, SUM(state='suppressed') suppressed
                    FROM outbox WHERE kind='alert' GROUP BY event_id) d ON d.event_id = e.id
                 WHERE {' AND '.join(where)}"""
        dsel = self._DELIVERY
        if delivery:
            base += f" AND {dsel} = ?"
            args.append(delivery)
        with self._lock:
            total = self.db.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
            rows = self.db.execute(f"SELECT e.*, {dsel} AS delivery_state {base} ORDER BY e.id DESC LIMIT ? OFFSET ?",
                                   (*args, int(limit), int(offset))).fetchall()
        return {"total": total, "offset": offset, "limit": limit, "items": [dict(r) for r in rows]}

    def recipients(self, event_id: int) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT kind, chat_id, state, attempts, created, sent_at, last_error, maybe_duplicate "
                                   "FROM outbox WHERE event_id=? ORDER BY kind, chat_id", (event_id,)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ outbox
    def outbox_add(self, event_id, chat_ids, kind: str, priority: int, payload: dict, state="pending") -> list[int]:
        now = time.time()
        ids = []
        with self._lock:
            for cid in chat_ids:
                cur = self.db.execute(
                    "INSERT INTO outbox(event_id, chat_id, kind, priority, payload, state, next_at, created)"
                    " VALUES (?,?,?,?,?,?,?,?)", (event_id, str(cid), kind, priority, json.dumps(payload), state, now, now))
                ids.append(cur.lastrowid)
            self.db.commit()
        return ids

    def outbox_recover(self) -> int:
        """After a restart: rows that were being sent may or may not have been delivered."""
        with self._lock:
            n = self.db.execute("UPDATE outbox SET state='pending', maybe_duplicate=1 WHERE state='sending'").rowcount
            self.db.commit()
        return n

    def outbox_next(self, now: float):
        with self._lock:
            # a resolved message waits for ITS alert to that chat; it is skipped if that alert failed
            self.db.execute(
                "UPDATE outbox SET state='skipped', last_error='initial alert not delivered to this chat' "
                "WHERE kind='end' AND state='pending' AND EXISTS (SELECT 1 FROM outbox a WHERE a.kind='alert' "
                "AND a.event_id=outbox.event_id AND a.chat_id=outbox.chat_id AND a.state IN ('failed','expired'))")
            r = self.db.execute(
                "SELECT * FROM outbox o WHERE state='pending' AND next_at<=? AND NOT (kind='end' AND EXISTS ("
                "SELECT 1 FROM outbox a WHERE a.kind='alert' AND a.event_id=o.event_id AND a.chat_id=o.chat_id "
                "AND a.state IN ('pending','sending'))) ORDER BY priority, created LIMIT 1", (now,)).fetchone()
            if r is None:
                self.db.commit()
                return None
            self.db.execute("UPDATE outbox SET state='sending', attempts=attempts+1 WHERE id=?", (r["id"],))
            self.db.commit()
        d = dict(r)
        d["attempts"] += 1
        d["payload"] = json.loads(d["payload"])
        return d

    def outbox_done(self, oid: int, message_id=None):
        with self._lock:
            self.db.execute("UPDATE outbox SET state='sent', sent_at=?, message_id=?, last_error=NULL WHERE id=?",
                            (time.time(), message_id, oid))
            self.db.commit()

    def outbox_retry(self, oid: int, next_at: float, error: str, maybe_duplicate: bool = False):
        with self._lock:
            self.db.execute("UPDATE outbox SET state='pending', next_at=?, last_error=?, "
                            "maybe_duplicate=MAX(maybe_duplicate, ?) WHERE id=?",
                            (next_at, error[:300], int(maybe_duplicate), oid))
            self.db.commit()

    def outbox_defer(self, oid: int, next_at: float):
        """Not an attempt (per-chat pacing): back to pending without counting it."""
        with self._lock:
            self.db.execute("UPDATE outbox SET state='pending', next_at=?, attempts=MAX(0, attempts-1) WHERE id=?",
                            (next_at, oid))
            self.db.commit()

    def outbox_set(self, oid: int, state: str, error: str = ""):
        with self._lock:
            self.db.execute("UPDATE outbox SET state=?, last_error=? WHERE id=?", (state, error[:300], oid))
            self.db.commit()

    def outbox_expire(self, kind: str, older_than: float) -> int:
        with self._lock:
            n = self.db.execute("UPDATE outbox SET state='expired', last_error='too old to be useful' "
                                "WHERE state='pending' AND kind=? AND created<?", (kind, older_than)).rowcount
            self.db.commit()
        return n

    def outbox_delivery(self, event_id: int, kind: str = "alert") -> dict:
        with self._lock:
            rows = self.db.execute("SELECT chat_id, state FROM outbox WHERE event_id=? AND kind=?",
                                   (event_id, kind)).fetchall()
        return {r["chat_id"]: r["state"] for r in rows}

    def outbox_stats(self) -> dict:
        with self._lock:
            rows = self.db.execute("SELECT kind, state, COUNT(*) n FROM outbox GROUP BY kind, state").fetchall()
            old = self.db.execute("SELECT MIN(created) FROM outbox WHERE state IN ('pending','sending')").fetchone()[0]
            dup = self.db.execute("SELECT COUNT(*) FROM outbox WHERE maybe_duplicate=1 AND state='sent'").fetchone()[0]
        out: dict = {}
        for r in rows:
            out.setdefault(r["kind"], {})[r["state"]] = r["n"]
        return {"by_kind": out, "oldest_pending_age_s": round(time.time() - old, 1) if old else None,
                "possible_duplicates": dup}

    def alerts_enqueued_since(self, since: float) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(DISTINCT event_id) FROM outbox WHERE kind='alert' AND created>=? "
                                   "AND state!='suppressed'", (since,)).fetchone()[0]
