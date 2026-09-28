"""Score re-identification against manual ground truth (docs/REID.md §9).

    python scripts/reid_eval.py --review review.json --truth truth.json [--out report.json]

review.json = GET /api/reid/review?day=... (saved by an administrator after an evaluation session)
truth.json  = {"people": N, "duration_min": M,
               "tracklets": {"<tracklet id>": {"person": "V1", "posture": "walking|seated|mixed"}, ...}}
               (every tracklet of the session labelled by a reviewer watching BOTH clips; "?" = unknown, excluded)

Pairwise over tracklets that are labelled and simultaneously accepted in the system:
  false merge   two tracklets of DIFFERENT people in one accepted identity      (primary failure metric)
  precision     correct accepted same-identity pairs / all accepted same-identity pairs
  missed        same-person pairs NOT in one identity, split into: "possible" recorded | nothing recorded
Also: fragmentation (identities per real person), reappearance success by absence bucket, time to stable
association (overlap edges), results separately for walking-only vs any-seated pairs.
"""
import argparse
import itertools
import json
from collections import defaultdict
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--review", required=True)
    ap.add_argument("--truth", required=True)
    ap.add_argument("--out")
    a = ap.parse_args()
    rv = json.loads(Path(a.review).read_text())
    gt = json.loads(Path(a.truth).read_text())
    lab = {k: v for k, v in gt["tracklets"].items() if v.get("person") not in (None, "?")}
    trk = {t["tid"]: t for t in rv["tracklets"]}
    ident = {t["tid"]: t["identity"] for t in rv["tracklets"]}
    possible = {(e["tracklet"], e["label"]) for e in rv["edges"] if e["state"] == "possible" and not e["superseded"]}
    ids = [t for t in lab if t in trk]
    res = defaultdict(lambda: defaultdict(int))
    for x, y in itertools.combinations(ids, 2):
        same_true = lab[x]["person"] == lab[y]["person"]
        same_sys = ident.get(x) is not None and ident.get(x) == ident.get(y)
        group = "walking" if lab[x].get("posture") == lab[y].get("posture") == "walking" else "any_seated"
        for g in (group, "all"):
            r = res[g]
            if same_sys and same_true:
                r["correct_links"] += 1
            elif same_sys and not same_true:
                r["false_merges"] += 1
            elif same_true:
                poss = (x, ident.get(y)) in possible or (y, ident.get(x)) in possible
                r["missed_possible" if poss else "missed_silent"] += 1
    for g, r in res.items():
        acc = r["correct_links"] + r["false_merges"]
        r["precision"] = round(r["correct_links"] / acc, 4) if acc else None
    people = defaultdict(set)
    for t in ids:
        people[lab[t]["person"]].add(ident.get(t))
    frag = {p: len(s) for p, s in people.items()}
    # reappearance: consecutive tracklets of one person with a gap, by absence bucket
    buckets = defaultdict(lambda: [0, 0])
    by_person = defaultdict(list)
    for t in ids:
        by_person[lab[t]["person"]].append(trk[t])
    for p, ts in by_person.items():
        ts.sort(key=lambda t: t["first_t"])
        for prev, cur in zip(ts, ts[1:]):
            gap = cur["first_t"] - prev["last_t"]
            if gap <= 1:
                continue
            b = "<1 min" if gap < 60 else "1-10 min" if gap < 600 else "10-60 min" if gap < 3600 else ">1 h"
            buckets[b][1] += 1
            buckets[b][0] += ident.get(cur["tid"]) == ident.get(prev["tid"])
    ttl = []
    for e in rv["edges"]:
        if e["kind"] == "overlap" and e["state"] == "system" and e["tracklet"] in trk:
            ttl.append(round(e["t"] - trk[e["tracklet"]]["first_t"], 2))
    report = {"people": gt.get("people"), "duration_min": gt.get("duration_min"), "tracklets_labelled": len(ids),
              "pairs": {g: dict(r) for g, r in res.items()},
              "fragmentation": {"identities_per_person": frag,
                                "mean": round(sum(frag.values()) / len(frag), 2) if frag else None},
              "reappearance_by_absence": {b: {"linked": v[0], "total": v[1]} for b, v in sorted(buckets.items())},
              "time_to_overlap_link_s": sorted(ttl)}
    print(json.dumps(report, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(report, indent=1))
    fm = res["all"]["false_merges"]
    print(f"\nFALSE MERGES: {fm}  (any false merge keeps the feature in possible-match / shadow mode)")


if __name__ == "__main__":
    main()
