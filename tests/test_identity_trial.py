"""Trial harness end-to-end on SYNTHETIC sessions (engine + store -> export -> evaluate). Not an accuracy result."""
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from app.reid.engine import ReidConfig, ReidEngine  # noqa: E402
from app.reid.store import ReidStore  # noqa: E402
import identity_trial as IT  # noqa: E402


def vec(seed, n):
    b = np.random.default_rng(seed).normal(size=512)
    v = b + 0.3 * np.linalg.norm(b) / np.sqrt(512) * np.random.default_rng(10_000 + n).normal(size=512)
    return v / np.linalg.norm(v)


def session(st, t0, people, auto):
    """people: [(camera, tracker_id, person_seed, start_offset)] each visible 12 s."""
    e = ReidEngine(ReidConfig(appearance_auto_confirm=auto, app_confirm=0.6), store=st)
    keys, n = {}, 0
    for i in range(160):
        t = t0 + i / 10
        for cam, k, seed, off in people:
            if off <= i / 10 < off + 12:
                keys[(cam, k)] = e.observe(cam, f"s{int(t0)}", 0, k, 1, t, (100 * k, 100, 100 * k + 90, 400), None, now_wall=t)
                if i % 10 == 0:
                    n += 1
                    e.add_embedding(keys[(cam, k)], vec(seed, n), 0.8, "upper", t)
        if i % 5 == 0:
            e.step(t)
    e.step(t0 + 30)
    st.sync(e)
    return keys


def test_harness_exports_and_scores_with_person_bootstrap(tmp_path):
    st = ReidStore(str(tmp_path / "reid.db"))
    t0 = time.time() - 3600
    s1 = session(st, t0, [("office1", 1, 1, 0), ("office2", 2, 1, 0), ("office2", 3, 2, 0)], auto=True)
    s2 = session(st, t0 + 600, [("office1", 4, 3, 0), ("office2", 5, 3, 0), ("office1", 6, 4, 0)], auto=True)
    for name, (a, b) in (("S1", (t0 - 1, t0 + 100)), ("S2", (t0 + 599, t0 + 700))):
        IT.main(["export", "--db", str(tmp_path / "reid.db"), "--from", str(a), "--to", str(b), "--session", name,
                 "--out", str(tmp_path / "trial" / name)])
    labels = {"sessions": {"S1": {"split": "tune"}, "S2": {"split": "eval"}},
              "tracklets": {s1[("office1", 1)]: {"person": "V1"}, s1[("office2", 2)]: {"person": "V1"},
                            s1[("office2", 3)]: {"person": "V2"}, s2[("office1", 4)]: {"person": "V3"},
                            s2[("office2", 5)]: {"person": "V3"}, s2[("office1", 6)]: {"person": "unknown"}}}
    (tmp_path / "labels.json").write_text(json.dumps(labels))
    r = IT.main(["evaluate", "--trial", str(tmp_path / "trial"), "--labels", str(tmp_path / "labels.json"), "--boot", "50"])
    assert r["tune"]["people"] == 2 and r["eval"]["people"] == 1 and r["people_in_both_splits"] == 0
    cc = r["eval"]["system"]["cross_camera"]
    assert cc["true_pairs"] == 1 and cc["false_merges"] == 0 and cc["auto_links"] == 1 and cc["coverage"] == 1.0
    assert r["tune"]["encoder"]["threshold_from_tune"] is not None
    assert r["eval"]["encoder"]["threshold_from_tune"] == r["tune"]["encoder"]["threshold_from_tune"]   # no re-tuning
    assert (tmp_path / "trial" / "S1" / "gallery.npz").exists()
    assert not list((tmp_path / "trial").rglob("*.jpg"))                                          # no images exported
