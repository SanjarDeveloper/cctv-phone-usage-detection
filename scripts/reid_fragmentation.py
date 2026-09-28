"""Identity fragmentation breakdown from a reid.db copy (read-only; no images, no embeddings read).

    python3 scripts/reid_fragmentation.py data/reid.db [--day YYYY-MM-DD] [--since-min 60]

Reports, per camera: local track births, lifetime distribution, sub-second fragments, tracks that never reached
the identity threshold, "successor" births (a new track starting within 3 s after another track of the same
camera ended - the signature of tracker fragmentation, not of new people), stream-epoch count, and the identity
counts by state (founder-only = provisional, shared = accepted multi-tracklet, possible edges).
"""
import argparse
import json
import sqlite3
import statistics
import time
from collections import defaultdict


def q(xs, p):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(p * len(xs)))], 1) if xs else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("--day")
    ap.add_argument("--since-min", type=float, default=None)
    a = ap.parse_args()
    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    day = a.day or db.execute("SELECT max(day) FROM tracklets").fetchone()[0]
    since = time.time() - a.since_min * 60 if a.since_min else 0
    trk = [dict(r) for r in db.execute("SELECT * FROM tracklets WHERE day=? AND first_t>=?", (day, since))]
    edges = [dict(r) for r in db.execute("SELECT tracklet, identity, kind, state, superseded FROM edges WHERE day=?", (day,))]
    ids = {e["tracklet"] for e in edges}
    out = {"day": day, "tracklets": len(trk)}
    by = defaultdict(list)
    for t in trk:
        by[t["camera"]].append(t)
    for cam, ts in sorted(by.items()):
        life = [t["last_t"] - t["first_t"] for t in ts]
        ts.sort(key=lambda t: t["first_t"])
        succ = 0
        ends = sorted(t["last_t"] for t in ts)
        for t in ts:
            if any(0 <= t["first_t"] - e <= 3.0 for e in ends if e < t["first_t"]):
                succ += 1
        span_min = (max(t["last_t"] for t in ts) - min(t["first_t"] for t in ts)) / 60 if ts else 0
        epochs = {tuple(t["tid"].split("|")[2:4]) for t in ts if len(t["tid"].split("|")) == 6}
        out[cam] = {"births": len(ts), "span_min": round(span_min, 1),
                    "births_per_min": round(len(ts) / span_min, 1) if span_min else None,
                    "lifetime_s": {"p10": q(life, .1), "p50": q(life, .5), "p90": q(life, .9)},
                    "under_1s": sum(1 for x in life if x < 1.0), "under_5s": sum(1 for x in life if x < 5.0),
                    "without_identity": sum(1 for t in ts if t["tid"] not in ids),
                    "successor_births_within_3s": succ, "session_epochs": len(epochs)}
    cur = [e for e in edges if not e["superseded"] and e["state"] in ("founder", "system", "human_confirmed")]
    per_ident = defaultdict(set)
    for e in cur:
        per_ident[e["identity"]].add(e["tracklet"])
    out["identities"] = {"total": len(per_ident), "single_tracklet(provisional)": sum(1 for v in per_ident.values() if len(v) == 1),
                         "multi_tracklet": sum(1 for v in per_ident.values() if len(v) > 1),
                         "possible_edges": sum(1 for e in edges if e["state"] == "possible" and not e["superseded"]),
                         "system_links": sum(1 for e in edges if e["state"] == "system"),
                         "human_links": sum(1 for e in edges if e["state"] == "human_confirmed")}
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
