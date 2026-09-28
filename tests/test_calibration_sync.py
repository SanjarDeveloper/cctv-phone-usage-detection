"""Calibration validation + time-offset estimation (synthetic geometry / synthetic flash series)."""
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from app.reid import geometry as G  # noqa: E402
import reid_calibrate as RC  # noqa: E402
import reid_time_offset as TO  # noqa: E402

H_TRUE = np.array([[0.004, 0.0005, -1.0], [0.0002, 0.006, -2.0], [0.00001, 0.0002, 1.0]])


def pts(img):
    img = np.asarray(img, float)
    return img, G.project(H_TRUE, img)


def test_degenerate_point_sets_are_rejected():
    img, fl = pts([[200, 800], [210, 810], [220, 805], [205, 815]])                  # clustered
    assert G.Calibration("c", 1, img.tolist(), fl.tolist(), frame_size=(2304, 1296)).fit().status.endswith("points_not_spread")
    img, fl = pts([[100, 100], [700, 400], [1300, 700], [1900, 1000], [400, 250]])  # on one line
    assert "collinear" in G.Calibration("c", 1, img.tolist(), fl.tolist()).fit().status or \
           "not_spread" in G.Calibration("c", 1, img.tolist(), fl.tolist()).fit().status
    img, fl = pts([[200, 800], [2000, 820], [1900, 1200]])
    assert G.Calibration("c", 1, img.tolist(), fl.tolist()).fit().status == "invalid_fit:need_4_points"


def test_snapshot_resolution_is_scaled_to_the_processed_frame_and_validated(tmp_path):
    proc = np.array([[200, 800], [2000, 820], [1900, 1200], [300, 1250], [1100, 900], [700, 1100]], float)
    floor = G.project(H_TRUE, proc)
    snap = proc * [2560 / 2304, 1440 / 1296]                                          # points read on a 2560x1440 still
    (tmp_path / "office1.json").write_text(json.dumps({"size": [2560, 1440]}))
    rows = np.c_[snap, floor]
    (tmp_path / "points.json").write_text(json.dumps({"office1": {"fit": rows[:4].tolist(), "holdout": rows[4:].tolist()}}))
    assert RC.main(["fit", "--points", str(tmp_path / "points.json"), "--out", str(tmp_path / "cal.json"),
                    "--snapshots", str(tmp_path)])
    cal = json.loads((tmp_path / "cal.json").read_text())["cameras"]["office1"]
    assert cal["status"] == "valid" and cal["source_size"] == [2560, 1440] and max(cal["holdout_error_m"]) < 1e-3
    assert json.loads((tmp_path / "cal.json").read_text())["not_for"].startswith("NVIDIA MV3DT")


def test_calibration_invalid_after_resolution_change():
    img, fl = pts([[200, 800], [2000, 820], [1900, 1200], [300, 1250], [1100, 900], [700, 1100]])
    cal = G.Calibration("c", 1, img[:4].tolist(), fl[:4].tolist(), img[4:].tolist(), fl[4:].tolist()).fit()
    assert cal.status == "valid" and cal.check_transform(1920, 1080).status == "transform_changed" and not cal.usable


def flash_series(t0, offset, jitter, n_events=6, fps=15):
    rng = np.random.default_rng(1)
    s = []
    events = [t0 + 3 + 4 * k for k in range(n_events)]
    for i in range(int(35 * fps)):
        t = t0 + i / fps + offset
        on = any(0 <= (t - offset) - e < 0.3 for e in events)
        s.append((t + rng.normal(0, jitter), 180.0 if on else 60.0 + rng.normal(0, 1)))
    return s


def test_offset_estimate_reports_spread_and_reliability():
    a, b = flash_series(1000, 0.0, 0.005), flash_series(1000, 0.35, 0.005)
    r = TO.estimate(TO.onsets(a), TO.onsets(b))
    assert r["verdict"] == "usable" and abs(r["offset_s"] - 0.35) < 0.1 and r["matched"] >= 5
    few = TO.estimate(TO.onsets(flash_series(1000, 0, 0.005, n_events=3)), TO.onsets(flash_series(1000, 0.3, 0.005, n_events=3)))
    assert few["verdict"].startswith("unusable")
    assert TO.estimate([], [1.0])["verdict"].startswith("unusable")


def test_reconnect_invalidates_the_measured_alignment():
    from app.reid.runtime import ReidRuntime
    rt = ReidRuntime({"engine": {"sync_measured": True}}, 2304, 1296)
    assert rt.engine.cfg.sync_measured
    rt.camera_reset("office1")
    assert not rt.engine.cfg.sync_measured and rt.health()["time_alignment"] == "not measured"
