"""Analytics query timing on a SYNTHETIC database of production-like shape (no real data).

    python scripts/bench_analytics.py [--days 30] [--per-day 500]

Production today: ~500 incidents/day across 2 cameras, ~35 s supported use each (~30 segments).
"""
import argparse
import random
import sqlite3
import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.analytics.periods import resolve  # noqa: E402
from app.analytics.queries import Access, Reports, Snapshot  # noqa: E402
from app.store import Store  # noqa: E402

CAMS = [{"name": "office2", "alerts": True, "vlm": True}, {"name": "office1", "alerts": False, "vlm": True}]


def build(path, days, per_day, now):
    Store(path)
    db = sqlite3.connect(path)
    rnd = random.Random(7)
    ev, seg = [], []
    eid = 0
    for d in range(days):
        for k in range(per_day):
            eid += 1
            start = now - d * 86400 - rnd.uniform(0, 86400)
            n = rnd.randint(3, 60)
            ep = f"b{d}-{k}"
            t = start
            use = 0.0
            for i in range(n):
                t += rnd.uniform(0.4, 1.6)
                c = min(1.2, rnd.uniform(0.4, 1.6))
                seg.append((f"{ep}:{i + 1}", ep, "office2", t - c, t, c, c, "active"))
                use += c
            ev.append((eid, rnd.choice(["office2", "office1"]), 1, start, start + 3, t, t - start, use, "vlm", ep,
                       "final", "s0", rnd.choice([None, None, None, "correct", "false_alarm"])))
    db.executemany("INSERT INTO events(id, camera, track_id, started_at, alert_at, ended_at, duration, active_use_s, judge,"
                   " episode, use_status, session, feedback) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", ev)
    db.executemany("INSERT INTO evidence_segments VALUES (?,?,?,?,?,?,?,?)", seg)
    db.commit()
    db.close()
    return len(ev), len(seg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--per-day", type=int, default=500)
    a = ap.parse_args()
    now = time.time()
    path = str(Path(tempfile.mkdtemp()) / "bench.db")
    n_ev, n_seg = build(path, a.days, a.per_day, now)
    print(f"synthetic DB: {n_ev} incidents, {n_seg} evidence segments, {Path(path).stat().st_size / 1e6:.0f} MB")
    acc = Access("bench", "superadmin", ("office2", "office1"), True)
    cases = [("summary today", lambda R: R.get_usage_summary(resolve({"kind": "today"}, now))),
             ("summary last 7 days", lambda R: R.get_usage_summary(resolve({"kind": "last_n_days", "n": 7}, now))),
             ("summary last 30 days", lambda R: R.get_usage_summary(resolve({"kind": "last_n_days", "n": 30}, now))),
             ("camera ranking 7 days", lambda R: R.get_usage_ranking(resolve({"kind": "last_n_days", "n": 7}, now), "camera")),
             ("longest incidents today", lambda R: R.find_incidents(resolve({"kind": "today"}, now))),
             ("hourly trend today", lambda R: R.get_usage_trend(resolve({"kind": "today"}, now), "hour")),
             ("compare today/yesterday", lambda R: R.compare_usage(resolve({"kind": "today"}, now), resolve({"kind": "yesterday"}, now))),
             ("latest incidents 30 days", lambda R: R.find_incidents(resolve({"kind": "last_n_days", "n": 30}, now), order="latest")),
             ("daily trend 30 days", lambda R: R.get_usage_trend(resolve({"kind": "last_n_days", "n": 30}, now), "day")),
             ("notifications 30 days", lambda R: R.get_notification_summary(resolve({"kind": "last_n_days", "n": 30}, now)))]
    for name, fn in cases:
        ms = []
        for k in range(3):
            if k == 0:
                tracemalloc.start()
            t = time.perf_counter()
            with Snapshot(path, now) as s:
                fn(Reports(s, acc, CAMS, "Asia/Tashkent"))
            ms.append((time.perf_counter() - t) * 1000)
            if k == 0:
                peak = tracemalloc.get_traced_memory()[1] / 1e6
                tracemalloc.stop()
        print(f"{name:26s} median {statistics.median(ms[1:] or ms):8.1f} ms   peak Python memory {peak:7.1f} MB")


if __name__ == "__main__":
    main()
