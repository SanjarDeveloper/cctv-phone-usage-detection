"""Staged identity-trial harness (docs/IDENTITY_TRIAL.md). Local, read-only on production data.

  export    python3 scripts/identity_trial.py export --db <reid.db copy> --from <epoch> --to <epoch> --session S1 --out trial/S1
            -> trial/S1/tracklets.json (camera, local key, times, identity, gallery size), edges.json (every decision
               with components/state/time), gallery.npz (same-day embeddings, float16) - no images
  evaluate  python3 scripts/identity_trial.py evaluate --trial trial --labels labels.json [--boot 1000]
            labels.json: {"sessions": {"S1": {"split": "tune"}, "S2": {"split": "eval"}},
                          "tracklets": {"<tid>": {"person": "V1" | "unknown", "conditions": ["occluded", ...]}}}
            Labels are MANUAL (a reviewer watching the recording), anonymous (V1, V2 ...), never from the tracker.

Reported per split (tune / eval) and per relation (cross-camera / same-camera):
  system level   automatic links: precision, false merges; coverage of true same-person pairs by an automatic link;
                 possible-match rate; abstention (true pairs with neither); identities per person (fragmentation);
                 identities containing > 1 person (switches / wrong merges); link delay (link time - both visible)
  encoder level  pairwise ROC AUC and TAR at the FAR-1% threshold CHOSEN ON TUNE and APPLIED TO EVAL
  uncertainty    95 % intervals from a CLUSTER bootstrap over persons (crops of one person are correlated)
A pairwise FAR is not an operational error rate: one new track is compared with many candidates.
"""
import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from itertools import combinations
from pathlib import Path

import numpy as np

ACCEPTED = ("founder", "system", "human_confirmed")


# ---------------------------------------------------------------- export
def export(a):
    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    trk = [dict(r) for r in db.execute("SELECT * FROM tracklets WHERE first_t>=? AND first_t<=?", (a.frm, a.to))]
    tids = {t["tid"] for t in trk}
    edges = [dict(r) for r in db.execute("SELECT * FROM edges ORDER BY day, id") if r["tracklet"] in tids]
    gal = defaultdict(list)
    for r in db.execute("SELECT tracklet, t, q, posture, emb FROM gallery"):
        if r["tracklet"] in tids:
            gal[r["tracklet"]].append(np.frombuffer(r["emb"], np.float16).astype(np.float32))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for t in trk:
        t["session"] = a.session
        t["gallery"] = len(gal.get(t["tid"], []))
    (out / "tracklets.json").write_text(json.dumps(trk, indent=1))
    (out / "edges.json").write_text(json.dumps(edges, indent=1))
    np.savez_compressed(out / "gallery.npz", **{k.replace("|", "~"): np.stack(v) for k, v in gal.items() if v})
    print(f"exported {len(trk)} tracklets, {len(edges)} edges, {sum(len(v) for v in gal.values())} embeddings -> {out}")


# ---------------------------------------------------------------- evaluation
def load(trial_dir: Path):
    trk, edges, gal = [], [], {}
    for d in sorted(p for p in trial_dir.iterdir() if p.is_dir()):
        trk += json.loads((d / "tracklets.json").read_text())
        edges += json.loads((d / "edges.json").read_text())
        if (d / "gallery.npz").exists():
            z = np.load(d / "gallery.npz")
            gal.update({k.replace("~", "|"): z[k] for k in z.files})
    return trk, edges, gal


def current_identity(edges):
    """tracklet -> identity from the latest non-superseded accepted edge; plus possible edges."""
    ident, possible, link_t = {}, defaultdict(set), {}
    for e in edges:
        if e["state"] in ACCEPTED and not e["superseded"]:
            ident[e["tracklet"]] = e["identity"]
            if e["state"] != "founder":
                link_t[e["tracklet"]] = e["t"]
        elif e["state"] == "possible" and not e["superseded"]:
            possible[e["tracklet"]].add(e["identity"])
    return ident, possible, link_t


def system_metrics(tracklets, ident, possible, link_t, persons):
    by_id = defaultdict(list)
    for t in tracklets:
        if t["tid"] in ident:
            by_id[ident[t["tid"]]].append(t)
    res = {}
    for rel in ("cross_camera", "same_camera"):
        tp = fp = true_pairs = linked_true = poss_true = 0
        delays = []
        for x, y in combinations(tracklets, 2):
            px, py = persons.get(x["tid"]), persons.get(y["tid"])
            if px is None or py is None:
                continue
            if (x["camera"] != y["camera"]) != (rel == "cross_camera"):
                continue
            same_person = px == py and px != "unknown"
            same_ident = ident.get(x["tid"]) is not None and ident.get(x["tid"]) == ident.get(y["tid"])
            poss = (ident.get(y["tid"]) in possible.get(x["tid"], ())) or (ident.get(x["tid"]) in possible.get(y["tid"], ()))
            if same_ident:
                tp += same_person
                fp += not same_person
                if same_person:
                    lt = [link_t[k] for k in (x["tid"], y["tid"]) if k in link_t]
                    if lt:
                        delays.append(max(0.0, min(lt) - max(x["first_t"], y["first_t"])))
            if same_person:
                true_pairs += 1
                linked_true += same_ident
                poss_true += (not same_ident) and poss
        res[rel] = {"auto_links": tp + fp, "auto_precision": round(tp / (tp + fp), 4) if tp + fp else None,
                    "false_merges": fp, "true_pairs": true_pairs,
                    "coverage": round(linked_true / true_pairs, 4) if true_pairs else None,
                    "possible_only": poss_true, "abstained": true_pairs - linked_true - poss_true,
                    "delay_s_p50": round(float(np.median(delays)), 1) if delays else None,
                    "delay_s_p95": round(float(np.quantile(delays, .95)), 1) if delays else None}
    people = defaultdict(set)
    impure = 0
    for uid, ts in by_id.items():
        ps = {persons.get(t["tid"]) for t in ts if persons.get(t["tid"]) not in (None, "unknown")}
        impure += len(ps) > 1
        for p in ps:
            people[p].add(uid)
    res["identities_per_person_mean"] = round(float(np.mean([len(v) for v in people.values()])), 2) if people else None
    res["identities_with_more_than_one_person"] = impure
    return res


def pair_scores(tracklets, gal, persons):
    pos, neg = [], []
    for x, y in combinations([t for t in tracklets if t["tid"] in gal and persons.get(t["tid"]) not in (None,)], 2):
        px, py = persons[x["tid"]], persons[y["tid"]]
        if "unknown" in (px, py) and px == py:
            continue
        a, b = gal[x["tid"]], gal[y["tid"]]
        a = a / np.linalg.norm(a, axis=1, keepdims=True)
        b = b / np.linalg.norm(b, axis=1, keepdims=True)
        s = float(np.sort((a @ b.T).ravel())[-3:].mean())          # top-3 multi-view, like the engine
        (pos if px == py else neg).append((s, px, py))
    return pos, neg


def auc(p, n):
    if not p or not n:
        return None
    allv = np.concatenate([p, n])
    r = allv.argsort().argsort() + 1.0
    return float((r[:len(p)].sum() - len(p) * (len(p) + 1) / 2) / (len(p) * len(n)))


def cluster_boot(items, stat, persons_of, boot=1000, seed=0):
    """Resample PERSONS with replacement (all of a person's pairs travel together)."""
    ps = sorted({p for it in items for p in persons_of(it)})
    if len(ps) < 2:
        return None
    rng = np.random.default_rng(seed)
    idx = defaultdict(list)
    for i, it in enumerate(items):
        for p in persons_of(it):
            idx[p].append(i)
    vals = []
    for _ in range(boot):
        pick = rng.choice(ps, len(ps))
        sel = [items[i] for p in pick for i in idx[p]]
        v = stat(sel)
        if v is not None:
            vals.append(v)
    return [round(float(np.quantile(vals, .025)), 4), round(float(np.quantile(vals, .975)), 4)] if vals else None


def evaluate(a):
    trk, edges, gal = load(Path(a.trial))
    lab = json.loads(Path(a.labels).read_text())
    persons = {k: v["person"] for k, v in lab["tracklets"].items()}
    split_of = {s: v["split"] for s, v in lab["sessions"].items()}
    ident, possible, link_t = current_identity(edges)
    report = {"note": "manual anonymous labels; pairwise FAR is not an operational error rate"}
    thr = None
    for split in ("tune", "eval"):
        ts = [t for t in trk if split_of.get(t.get("session")) == split and t["tid"] in persons]
        sess = sorted({t["session"] for t in ts})
        people = sorted({persons[t["tid"]] for t in ts} - {"unknown"})
        r = {"sessions": sess, "people": len(people), "tracklets": len(ts),
             "cameras": sorted({t["camera"] for t in ts}), "system": system_metrics(ts, ident, possible, link_t, persons)}
        pos, neg = pair_scores(ts, gal, persons)
        if pos and neg:
            p, n = [x[0] for x in pos], [x[0] for x in neg]
            if split == "tune":
                thr = float(np.quantile(n, 0.99))                   # chosen on TUNE only
            r["encoder"] = {"pairs_pos": len(pos), "pairs_neg": len(neg), "auc": round(auc(p, n), 4),
                            "auc_ci95_person_bootstrap": cluster_boot(pos + neg, lambda s: auc([x[0] for x in s if x[1] == x[2]],
                                                                                          [x[0] for x in s if x[1] != x[2]]),
                                                                      lambda it: {it[1], it[2]}, a.boot),
                            "threshold_from_tune": None if thr is None else round(thr, 3),
                            "tar_at_tune_threshold": None if thr is None else round(float(np.mean(np.array(p) > thr)), 4),
                            "far_at_tune_threshold": None if thr is None else round(float(np.mean(np.array(n) > thr)), 4)}
        report[split] = r
    tune_people = {persons[t["tid"]] for t in trk if split_of.get(t.get("session")) == "tune" and t["tid"] in persons}
    eval_people = {persons[t["tid"]] for t in trk if split_of.get(t.get("session")) == "eval" and t["tid"] in persons}
    report["people_in_both_splits"] = len((tune_people & eval_people) - {"unknown"})
    print(json.dumps(report, indent=1))
    return report


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--db", required=True)
    e.add_argument("--from", dest="frm", type=float, required=True)
    e.add_argument("--to", type=float, required=True)
    e.add_argument("--session", required=True)
    e.add_argument("--out", required=True)
    v = sub.add_parser("evaluate")
    v.add_argument("--trial", required=True)
    v.add_argument("--labels", required=True)
    v.add_argument("--boot", type=int, default=1000)
    a = ap.parse_args(argv)
    return export(a) if a.cmd == "export" else evaluate(a)


if __name__ == "__main__":
    sys.exit(0 if main() is not False else 1)
