"""Additive, idempotent analytics schema. Nothing existing is altered except new nullable columns.

Main DB (phonewatch_ds.db): evidence that belongs to incidents
  evidence_segments   immutable credited intervals of an episode (uid = "<episode>:<seq>", INSERT OR IGNORE)
  episode_progress    periodic checkpoint of an open episode (supported/span so far, freshness)
  sessions            one row per process start (config snapshot, last heartbeat)
  coverage            monitoring intervals per camera: kind video|verification, state up|down
  employees           optional directory (created outside chat by authorised users)
  assignments         reviewed episode -> employee assignments; corrections supersede, history kept
  events.use_status   NULL (legacy) | live | final | interrupted   (new column)
  events.session      process session that produced the row (new column)

Assistant DB (assistant.db, separate file so chat traffic never contends with incident writes)
  conversations, messages, query_audit
"""
from __future__ import annotations

import sqlite3

MAIN = """
CREATE TABLE IF NOT EXISTS evidence_segments (
    uid TEXT PRIMARY KEY,               -- "<episode>:<seq>": idempotent, re-sent batches never double count
    episode TEXT NOT NULL,
    camera TEXT NOT NULL,
    start_wall REAL NOT NULL,           -- allocation policy: the credited seconds END at the positive answer
    end_wall REAL NOT NULL,             --   that closed the interval (see REPORTING.md, "timing uncertainty")
    credit_s REAL NOT NULL,
    gap_s REAL NOT NULL,                -- real gap between the two answers (>= credit_s): the uncertainty
    phase TEXT NOT NULL                 -- buildup (before the alert threshold) | active
);
CREATE INDEX IF NOT EXISTS ix_seg_episode ON evidence_segments(episode);
CREATE INDEX IF NOT EXISTS ix_seg_time ON evidence_segments(end_wall);
CREATE TABLE IF NOT EXISTS episode_progress (
    episode TEXT PRIMARY KEY,
    camera TEXT NOT NULL,
    session TEXT NOT NULL,
    supported_s REAL NOT NULL,
    span_s REAL NOT NULL,
    last_pos_wall REAL,
    updated_at REAL NOT NULL,           -- freshness: a stale checkpoint never keeps accumulating
    state TEXT NOT NULL                 -- live | final | interrupted
);
CREATE TABLE IF NOT EXISTS sessions (
    session TEXT PRIMARY KEY,
    started_at REAL NOT NULL,
    last_seen REAL NOT NULL,
    config TEXT                          -- json: counting rule + cameras at start
);
CREATE TABLE IF NOT EXISTS coverage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session TEXT NOT NULL,
    camera TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- video | verification
    state TEXT NOT NULL,                -- up | down
    start_wall REAL NOT NULL,
    end_wall REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_cov ON coverage(camera, kind, end_wall);
CREATE TABLE IF NOT EXISTS employees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    display_name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_by TEXT,
    updated_at REAL
);
CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,          -- scope: exactly one reviewed incident (episode); never a tracker id
    employee_id INTEGER,                -- NULL = explicitly unassigned (a correction)
    author TEXT NOT NULL,
    created_at REAL NOT NULL,
    note TEXT,
    superseded_by INTEGER               -- newer assignment for the same incident; history is never deleted
);
CREATE INDEX IF NOT EXISTS ix_asg_event ON assignments(event_id, superseded_by);
CREATE INDEX IF NOT EXISTS ix_events_episode ON events(episode);
CREATE INDEX IF NOT EXISTS ix_events_ended ON events(ended_at);
"""

EVENT_COLUMNS = (("use_status", "TEXT"), ("session", "TEXT"))

ASSISTANT = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,                -- random, unguessable
    owner TEXT NOT NULL,                -- username; every read/write re-checks it
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    title TEXT,
    context TEXT                         -- json: structured follow-up context (period, cameras, metric, report)
);
CREATE INDEX IF NOT EXISTS ix_conv_owner ON conversations(owner, updated_at);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation TEXT NOT NULL,
    role TEXT NOT NULL,                 -- user | assistant
    created_at REAL NOT NULL,
    text TEXT,                          -- user question (bounded length) or assistant headline
    answer TEXT                          -- json: structured answer (cards) for re-rendering history
);
CREATE INDEX IF NOT EXISTS ix_msg_conv ON messages(conversation, id);
CREATE TABLE IF NOT EXISTS query_audit (
    id TEXT PRIMARY KEY,
    at REAL NOT NULL,
    username TEXT NOT NULL,
    role TEXT NOT NULL,
    conversation TEXT,
    interpreter TEXT NOT NULL,          -- rules | provider name | suggested
    intent TEXT,
    report TEXT,
    spec TEXT,                           -- validated spec (json) - no raw question, no results
    outcome TEXT NOT NULL,              -- ok | clarify | out_of_scope | denied | invalid | provider_error | error
    latency_ms INTEGER,
    provider_ms INTEGER,
    tokens_in INTEGER,
    tokens_out INTEGER
);
CREATE INDEX IF NOT EXISTS ix_audit_at ON query_audit(at);
"""


def migrate_main(db: sqlite3.Connection):
    db.executescript(MAIN)
    cols = [r[1] for r in db.execute("PRAGMA table_info(events)")]
    for col, decl in EVENT_COLUMNS:
        if col not in cols:
            db.execute(f"ALTER TABLE events ADD COLUMN {col} {decl}")
    db.commit()


def migrate_assistant(db: sqlite3.Connection):
    db.executescript(ASSISTANT)
    cols = [r[1] for r in db.execute("PRAGMA table_info(messages)")]
    if "scope" not in cols:            # json: what an answer reveals (employee data, cameras); NULL = legacy
        db.execute("ALTER TABLE messages ADD COLUMN scope TEXT")
    db.commit()
