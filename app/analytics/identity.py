"""Optional employee directory + reviewed incident assignments (managed outside chat).

Rules (see REPORTING.md, "Employee identity"):
  * No face recognition, no automatic inference. A person is assigned to ONE incident by an
    authorised user who reviewed it; tracker ids are never used to extend an assignment to other
    incidents, restarts, sessions or track generations.
  * A correction is a new row that supersedes the previous one (history is kept; nothing is deleted).
    Assigning `None` records an explicit "unassigned" correction.
  * Every write records author + timestamp. Names are stored as plain text and always rendered as
    text (never HTML, never instructions).
"""
from __future__ import annotations

import sqlite3
import time
import unicodedata

from app.analytics.schema import migrate_main

MAX_NAME = 80


class IdentityError(ValueError):
    pass


def clean_name(name: str) -> str:
    n = unicodedata.normalize("NFC", str(name or "")).strip()
    n = "".join(ch for ch in n if unicodedata.category(ch)[0] != "C")       # no control characters
    n = " ".join(n.split())
    if not n:
        raise IdentityError("A name is required.")
    if len(n) > MAX_NAME:
        raise IdentityError(f"Names are limited to {MAX_NAME} characters.")
    return n


class Identity:
    def __init__(self, db_path: str):
        self.path = db_path
        db = self._db()
        migrate_main(db)
        db.close()

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        return db

    # ------------------------------------------------------------ directory
    def list(self, include_inactive: bool = False) -> list[dict]:
        db = self._db()
        try:
            rows = db.execute("SELECT id, display_name, active, created_by, created_at, updated_by, updated_at "
                              "FROM employees " + ("" if include_inactive else "WHERE active=1 ") +
                              "ORDER BY display_name COLLATE NOCASE, id").fetchall()
            return [dict(r) for r in rows]
        finally:
            db.close()

    def create(self, name: str, by: str) -> dict:
        name = clean_name(name)
        db = self._db()
        try:
            with db:
                dup = db.execute("SELECT id FROM employees WHERE display_name=? COLLATE NOCASE AND active=1",
                                 (name,)).fetchone()
                if dup:
                    raise IdentityError("An active person with this name already exists.")
                cur = db.execute("INSERT INTO employees(display_name, active, created_by, created_at) VALUES (?,1,?,?)",
                                 (name, by, time.time()))
            return {"id": cur.lastrowid, "display_name": name}
        finally:
            db.close()

    def update(self, emp_id: int, by: str, name: str | None = None, active: bool | None = None) -> dict:
        db = self._db()
        try:
            with db:
                r = db.execute("SELECT * FROM employees WHERE id=?", (int(emp_id),)).fetchone()
                if not r:
                    raise IdentityError("Unknown person.")
                new_name = clean_name(name) if name is not None else r["display_name"]
                new_active = int(bool(active)) if active is not None else r["active"]
                db.execute("UPDATE employees SET display_name=?, active=?, updated_by=?, updated_at=? WHERE id=?",
                           (new_name, new_active, by, time.time(), int(emp_id)))
            return {"id": int(emp_id), "display_name": new_name, "active": bool(new_active)}
        finally:
            db.close()

    # ------------------------------------------------------------ assignments
    def assign(self, event_id: int, employee_id: int | None, by: str, note: str = "") -> dict:
        """Assign (or explicitly unassign with None) exactly one incident. Supersedes the current one."""
        db = self._db()
        try:
            with db:
                ev = db.execute("SELECT id, judge FROM events WHERE id=?", (int(event_id),)).fetchone()
                if not ev:
                    raise IdentityError("Unknown incident.")
                if ev["judge"] == "fpi_shadow":
                    raise IdentityError("Shadow detections are not incidents and cannot be assigned.")
                if employee_id is not None:
                    emp = db.execute("SELECT active FROM employees WHERE id=?", (int(employee_id),)).fetchone()
                    if not emp or not emp["active"]:
                        raise IdentityError("Unknown or inactive person.")
                cur_row = db.execute("SELECT id, employee_id FROM assignments WHERE event_id=? AND superseded_by IS NULL",
                                     (int(event_id),)).fetchone()
                if cur_row is None and employee_id is None:
                    return {"event_id": int(event_id), "employee_id": None, "changed": False}
                if cur_row is not None and cur_row["employee_id"] == employee_id:
                    return {"event_id": int(event_id), "employee_id": employee_id, "changed": False}
                new = db.execute("INSERT INTO assignments(event_id, employee_id, author, created_at, note) "
                                 "VALUES (?,?,?,?,?)", (int(event_id), employee_id, by, time.time(),
                                                        str(note or "")[:200])).lastrowid
                if cur_row is not None:
                    db.execute("UPDATE assignments SET superseded_by=? WHERE id=?", (new, cur_row["id"]))
            return {"event_id": int(event_id), "employee_id": employee_id, "changed": True, "assignment_id": new}
        finally:
            db.close()

    def history(self, event_id: int) -> list[dict]:
        db = self._db()
        try:
            rows = db.execute("SELECT a.id, a.employee_id, e.display_name, a.author, a.created_at, a.note, "
                              "a.superseded_by FROM assignments a LEFT JOIN employees e ON e.id=a.employee_id "
                              "WHERE a.event_id=? ORDER BY a.id", (int(event_id),)).fetchall()
            return [dict(r) for r in rows]
        finally:
            db.close()

    def current(self, event_id: int) -> dict | None:
        h = [x for x in self.history(event_id) if x["superseded_by"] is None]
        return h[0] if h and h[0]["employee_id"] is not None else None
