"""Reproducible synthetic analytics dataset with hand-computed expected answers.

Timezone Asia/Tashkent (UTC+5). TODAY = 2026-09-24, YESTERDAY = 2026-09-23, AS_OF = today 11:40:00.
Cameras: office2 (phone monitoring), office3 (phone monitoring, overlaps office2), office1 (view only).
No real data: every row below is invented.

 id  camera  judge       episode  start (local)        evidence                       notes
 1   office2 vlm         s1-1     today 09:00:00       10 x 1.0 s (09:00:00-09:00:10) unreviewed, delivered
 2   office2 vlm         s1-2     today 10:00:00        5 x 1.2 s                      confirmed, 1 of 2 recipients failed
 3   office2 vlm         s1-3     today 10:30:00        4 x 1.0 s                      FALSE ALARM (excluded), delivered
 4   office2 fpi_shadow  s1f-1    today 10:40:00        6 x 1.0 s                      shadow (never counted)
 5   office2 yolo        -        today 08:00:00       duration only                  detector-only legacy, suppressed
 6   office3 vlm         s1-4     today 09:00:05        5 x 1.0 s (09:00:05-09:00:10) overlaps #1 in time
 7   office2 vlm         -        today 07:00:00       nothing                        legacy, duration MISSING
 8   office2 vlm         -        today 07:30:00       total 8.0 s (07:30:00-07:30:12) legacy total-only
 9   office2 vlm         s1-5     today 11:39:56       3 x 1.0 s, still open          LIVE (current session s1)
 10  office2 vlm         s0-9     today 06:00:00       2 x 1.0 s, never closed        INTERRUPTED (old session)
 11  office2 vlm         s0-1     yday 09:30:00         7 x 1.0 s
 12  office2 vlm         s0-2     yday 14:00:00         6 x 1.0 s
 13  office2 vlm         s0-3     yday 23:59:58         4 x 1.0 s -> 2 s yday, 2 s today  crosses midnight
 14  office2 vlm         -        yday 23:59:50        total 15 s, ends today 00:00:10 AMBIGUOUS (legacy)
 15  office2 vlm         s1-6     today 11:00:00        5 x 1.0 s                      ties #6 on 5.0 s
 16  office1 vlm         s1-7     today 10:00:00        3 x 1.0 s                      view-only camera (not queried)

Assignments: #1 -> Alice, #6 -> Alice (other camera, overlaps #1 by 5 s -> counted once),
             #2 -> Bob, corrected -> Carol.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=5))
CAMS = [{"name": "office2", "alerts": True, "vlm": True}, {"name": "office3", "alerts": True, "vlm": True},
        {"name": "office1", "alerts": False, "vlm": False}]
SESSION = "s1"


def L(day: str, hms: str) -> float:
    d = {"today": "2026-09-24", "yday": "2026-09-23", "d2": "2026-09-22"}.get(day, day)
    return datetime.fromisoformat(f"{d}T{hms}").replace(tzinfo=TZ).timestamp()


AS_OF = L("today", "11:40:00")

EXPECTED = {
    "today": {"supported_s": 41.0, "incidents": 8, "anyone_using_s": 28.0,
              "per_camera": {"office2": {"supported_s": 36.0, "incidents": 7},
                             "office3": {"supported_s": 5.0, "incidents": 1}},
              "completeness": {"missing": 1, "ambiguous": 1, "live": 1, "interrupted": 1, "total_only": 1}},
    "yesterday": {"supported_s": 15.0, "incidents": 4},
    "yesterday_same_elapsed": {"supported_s": 7.0, "incidents": 1},
    "longest_today": [1, 8, 2, 6, 15, 9, 10],           # then #7 (duration unavailable) last
    "employees_today": {"Alice": 10.0, "Carol": 6.0},    # Bob superseded
    "unassigned_today": 20.0,
    "notifications_today": {"delivered": 2, "partial": 1, "failed": 0, "pending": 0, "suppressed": 1},
    "office2_monitored_today_s": 41400.0,                # 11:40 minus a 10-minute video outage
    "office3_unknown_today_s": 32400.0,                  # no coverage data before 09:00
}


def segs(ep, cam, ends, credit, phase="active"):
    return [(f"{ep}:{i + 1}", ep, cam, e - credit, e, credit, credit, phase) for i, e in enumerate(ends)]


def build(path: str) -> None:
    from app.store import Store
    Store(path)                                           # base schema + additive analytics migration
    db = sqlite3.connect(path)
    ev = []

    def add(i, cam, judge, episode, start, end, dur, use, feedback=None, status=None, session=None):
        ev.append((i, cam, 1, start, start + 3, end, dur, 1, None, feedback, None, judge, episode,
                   0 if judge == "fpi_shadow" else 1, use, "1", None, "{}", status, session))

    t = L
    add(1, "office2", "vlm", "s1-1", t("today", "09:00:00"), t("today", "09:00:10"), 10, 10.0, None, "final", "s1")
    add(2, "office2", "vlm", "s1-2", t("today", "10:00:00"), t("today", "10:00:10"), 10, 6.0, "correct", "final", "s1")
    add(3, "office2", "vlm", "s1-3", t("today", "10:30:00"), t("today", "10:30:04"), 4, 4.0, "false_alarm", "final", "s1")
    add(4, "office2", "fpi_shadow", "s1f-1", t("today", "10:40:00"), t("today", "10:40:06"), 6, 6.0, None, "final", "s1")
    add(5, "office2", "yolo", None, t("today", "08:00:00"), t("today", "08:00:20"), 20, None)
    add(6, "office3", "vlm", "s1-4", t("today", "09:00:05"), t("today", "09:00:10"), 5, 5.0, None, "final", "s1")
    add(7, "office2", "vlm", None, t("today", "07:00:00"), t("today", "07:00:30"), 30, None)
    add(8, "office2", "vlm", None, t("today", "07:30:00"), t("today", "07:30:12"), 12, 8.0)
    add(9, "office2", "vlm", "s1-5", t("today", "11:39:56"), None, None, None, None, "live", "s1")
    add(10, "office2", "vlm", "s0-9", t("today", "06:00:00"), None, None, None, None, "interrupted", "s0")
    add(11, "office2", "vlm", "s0-1", t("yday", "09:30:00"), t("yday", "09:30:07"), 7, 7.0, None, "final", "s0")
    add(12, "office2", "vlm", "s0-2", t("yday", "14:00:00"), t("yday", "14:00:06"), 6, 6.0, None, "final", "s0")
    add(13, "office2", "vlm", "s0-3", t("yday", "23:59:58"), t("today", "00:00:02"), 4, 4.0, None, "final", "s0")
    add(14, "office2", "vlm", None, t("yday", "23:59:50"), t("today", "00:00:10"), 20, 15.0)
    add(15, "office2", "vlm", "s1-6", t("today", "11:00:00"), t("today", "11:00:05"), 5, 5.0, None, "final", "s1")
    add(16, "office1", "vlm", "s1-7", t("today", "10:00:00"), t("today", "10:00:03"), 3, 3.0, None, "final", "s1")
    db.executemany("INSERT INTO events(id, camera, track_id, started_at, alert_at, ended_at, duration, alerted,"
                   " image_path, feedback, feedback_by, judge, episode, verified, active_use_s, track_ids, delivered,"
                   " timing, use_status, session) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ev)
    S = []
    S += segs("s1-1", "office2", [t("today", "09:00:00") + k for k in range(1, 11)], 1.0)
    S += segs("s1-2", "office2", [t("today", "10:00:00") + 2 * k for k in range(1, 6)], 1.2)
    S += segs("s1-3", "office2", [t("today", "10:30:00") + k for k in range(1, 5)], 1.0)
    S += segs("s1f-1", "office2", [t("today", "10:40:00") + k for k in range(1, 7)], 1.0)
    S += segs("s1-4", "office3", [t("today", "09:00:05") + k for k in range(1, 6)], 1.0)
    S += segs("s1-5", "office2", [t("today", "11:39:56") + k for k in range(1, 4)], 1.0)
    S += segs("s0-9", "office2", [t("today", "06:00:00") + k for k in range(1, 3)], 1.0)
    S += segs("s0-1", "office2", [t("yday", "09:30:00") + k for k in range(1, 8)], 1.0)
    S += segs("s0-2", "office2", [t("yday", "14:00:00") + k for k in range(1, 7)], 1.0)
    S += segs("s0-3", "office2", [t("yday", "23:59:58") + k for k in range(1, 5)], 1.0)
    S += segs("s1-6", "office2", [t("today", "11:00:00") + k for k in range(1, 6)], 1.0)
    S += segs("s1-7", "office1", [t("today", "10:00:00") + k for k in range(1, 4)], 1.0)
    db.executemany("INSERT INTO evidence_segments VALUES (?,?,?,?,?,?,?,?)", S)
    db.executemany("INSERT INTO episode_progress VALUES (?,?,?,?,?,?,?,?)", [
        ("s1-5", "office2", "s1", 3.0, 3.0, t("today", "11:39:59"), AS_OF - 5, "live"),
        ("s0-9", "office2", "s0", 2.0, 2.0, t("today", "06:00:02"), t("today", "06:00:05"), "interrupted")])
    db.executemany("INSERT INTO sessions VALUES (?,?,?,?)", [
        ("s0", t("d2", "08:00:00"), t("today", "06:00:05"), json.dumps({})),
        ("s1", t("today", "06:30:00"), AS_OF, json.dumps({}))])
    cov = [("s1", "office2", "video", "up", t("today", "00:00:00"), t("today", "11:00:00")),
           ("s1", "office2", "video", "down", t("today", "11:00:00"), t("today", "11:10:00")),
           ("s1", "office2", "video", "up", t("today", "11:10:00"), AS_OF),
           ("s1", "office2", "verification", "up", t("today", "00:00:00"), AS_OF),
           ("s1", "office3", "video", "up", t("today", "09:00:00"), AS_OF),
           ("s1", "office3", "verification", "up", t("today", "09:00:00"), AS_OF)]
    db.executemany("INSERT INTO coverage(session, camera, kind, state, start_wall, end_wall) VALUES (?,?,?,?,?,?)", cov)
    ob = [(1, "c1", "sent"), (1, "c2", "sent"), (2, "c1", "failed"), (2, "c2", "sent"), (3, "c1", "sent"),
          (5, "c1", "suppressed")]
    db.executemany("INSERT INTO outbox(event_id, chat_id, kind, priority, payload, state, next_at, created) "
                   "VALUES (?,?,'alert',0,'{}',?,0,0)", ob)
    db.commit()
    db.close()
    from app.analytics.identity import Identity
    idn = Identity(path)
    alice = idn.create("Alice", "root")["id"]
    bob = idn.create("Bob", "root")["id"]
    carol = idn.create("Carol", "root")["id"]
    idn.assign(1, alice, "root")
    idn.assign(6, alice, "root")
    idn.assign(2, bob, "root")
    idn.assign(2, carol, "root", note="corrected after review")
