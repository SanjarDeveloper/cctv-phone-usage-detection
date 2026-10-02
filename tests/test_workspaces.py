"""Desk occupancy: debounce, back-dating, activity, camera loss, desk edits, shift clipping."""
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np

from app.shifts.engine import ShiftEngine
from app.shifts.model import BreakInterval, Shift, ShiftSchedule
from app.workspaces.store import counted, summarise, work_windows
from app.workspaces.tracker import WorkspaceTracker, assign, at_desk, torso_points

DESK = [[0.1, 0.1], [0.4, 0.1], [0.4, 0.4], [0.1, 0.4]]
IN, OUT = [(0.2, 0.2)], [(0.8, 0.8)]


def desk(id="d1", poly=DESK, cam="office2", enabled=True):
    return SimpleNamespace(id=id, zone_type="desk", enabled=enabled, space="image", cameras=[cam], polygon=poly)


def run(tr, t0, t1, pt, cam="office2", phone=False, sleep=False, dt=0.5):
    t = t0
    while t <= t1 + 1e-9:
        tr.update(cam, [(1, pt, phone, sleep)] if pt else [], t)
        t += dt


def mk():
    segs = []
    tr = WorkspaceTracker({"present_s": 5, "away_s": 60, "gap_s": 3, "lost_s": 15},
                          lambda *a: segs.append(a))
    tr.set_desks([desk()], 0.0)
    return tr, segs


def test_short_visit_does_not_count_as_present():
    tr, segs = mk()
    run(tr, 0, 3, IN)
    assert tr.desks["d1"].label == "unknown"


def test_present_is_backdated_to_sitting_down():
    tr, segs = mk()
    run(tr, 0, 10, OUT)
    run(tr, 10.5, 20, IN)
    d = tr.desks["d1"]
    assert d.label == "working" and d.since == 10.5


def test_short_absence_stays_present_long_absence_backdated_away():
    tr, segs = mk()
    run(tr, 0, 30, IN)
    run(tr, 30.5, 70, OUT)                     # 40 s gone: still present
    assert tr.desks["d1"].label == "working"
    run(tr, 70.5, 100, OUT)                    # 70 s gone -> away from the last frame inside (30)
    d = tr.desks["d1"]
    assert d.label == "away" and d.since == 30
    assert segs == [("d1", "office2", "working", 0, 30)]


def test_unknown_becomes_away_only_after_away_s_of_evidence():
    tr, segs = mk()
    run(tr, 0, 50, OUT)
    assert tr.desks["d1"].label == "unknown"
    run(tr, 50.5, 61, OUT)
    assert tr.desks["d1"].label == "away" and tr.desks["d1"].since == 0


def test_phone_and_sleep_activity():
    tr, segs = mk()
    run(tr, 0, 10, IN)
    run(tr, 10.5, 20, IN, phone=True)
    assert tr.desks["d1"].label == "phone"
    run(tr, 20.5, 30, IN, sleep=True)
    assert tr.desks["d1"].label == "sleeping"
    assert [s[2] for s in segs] == ["working", "phone"]


def test_flicker_inside_gap_keeps_run():
    tr, segs = mk()
    for k in range(20):                          # inside 1 s, missing 1 s (detector flicker)
        tr.update("office2", [(1, IN, False, False)] if k % 2 == 0 else [], float(k))
    assert tr.desks["d1"].label == "working" and tr.desks["d1"].since == 0


def test_camera_loss_is_unknown_not_away():
    tr, segs = mk()
    run(tr, 0, 30, IN)
    tr.tick(50)                                  # 20 s without frames
    assert tr.desks["d1"].label == "unknown"
    assert segs[-1] == ("d1", "office2", "working", 0, 30)
    run(tr, 200, 300, OUT)                       # back, nobody there: away needs away_s again
    assert tr.desks["d1"].label == "away" and tr.desks["d1"].since == 200


def test_other_camera_and_other_desk_unaffected():
    tr, segs = mk()
    run(tr, 0, 30, IN, cam="office1")
    assert tr.desks["d1"].label == "unknown"


def test_only_workspace_cameras_are_tracked():
    tr = WorkspaceTracker({"cameras": ["office2"]})
    tr.set_desks([desk("a", cam="office1"), desk("b", cam="office2")], 0.0)
    assert list(tr.desks) == ["b"]
    tr.update("office1", [(1, IN, False, False)], 1.0)
    assert "office1" not in tr.last_frame


def test_redrawn_desk_closes_segment_rename_does_not():
    tr, segs = mk()
    run(tr, 0, 30, IN)
    d2 = desk(); d2.name = "renamed"
    tr.set_desks([d2], 31)
    assert tr.desks["d1"].label == "working" and not segs
    tr.set_desks([desk(poly=[[0.5, 0.5], [0.9, 0.5], [0.9, 0.9]])], 32)
    assert segs == [("d1", "office2", "working", 0, 32)] and tr.desks["d1"].label == "unknown"
    tr.set_desks([], 33)
    assert "d1" not in tr.desks


def test_torso_points_use_pose_and_box_only_without_any_torso_point():
    box = (100, 100, 300, 500)
    k = np.zeros((17, 3))
    k[5] = (150, 200, 0.9); k[6] = (250, 200, 0.9); k[11] = (180, 380, 0.9); k[12] = (220, 380, 0.2)
    pts, src, _ = torso_points(box, k, 1000, 1000)
    assert src == "pose" and pts == [(0.15, 0.2), (0.25, 0.2), (0.18, 0.38)]       # low-confidence hip dropped
    k[[5, 6, 11, 12], 2] = 0.1
    pts, src, _ = torso_points(box, k, 1000, 1000)
    assert src == "box" and pts == [(0.2, 0.42)]
    k[5] = (900, 900, 0.9)                          # a keypoint of SOMEONE ELSE (outside this box) is ignored
    assert torso_points(box, k, 1000, 1000)[1] == "box"
    assert torso_points(box, None, 1000, 1000)[1] == "box"


def test_one_torso_point_makes_a_candidate_most_points_wins():
    assert at_desk([(0.2, 0.2), (0.8, 0.8), (0.9, 0.8)], DESK)                    # 1 point: candidate
    assert not at_desk([(0.8, 0.8), (0.9, 0.8)], DESK)
    a = desk("a"); b = desk("b", poly=[[0.5, 0.5], [0.9, 0.5], [0.9, 0.9], [0.5, 0.9]])
    pts = [(0.2, 0.2), (0.6, 0.6), (0.7, 0.6), (0.8, 0.8)]                          # 1 in a, 3 in b
    assert assign(pts, [False] * 4, [a, b]) == "b"
    assert assign([(0.95, 0.05)], [True], [a, b]) is None


def test_shift_clipping_and_breaks():
    sch = ShiftSchedule(timezone="Asia/Tashkent", shifts=[
        Shift(id="d", name="Day", start="08:00", end="17:00", days_of_week=[0, 1, 2, 3, 4, 5],
              breaks=[BreakInterval(name="Lunch", start="12:00", end="13:00", grace_minutes=0)])])
    eng = ShiftEngine(schedule=sch, storage_path="/nonexistent/x.json")
    tz = ZoneInfo("Asia/Tashkent")
    day = datetime(2026, 10, 2, tzinfo=tz)                       # Friday
    work, brk = work_windows(eng, day)
    t = lambda h, m=0: datetime(2026, 10, 2, h, m, tzinfo=tz).timestamp()  # noqa: E731
    assert work == [(t(8), t(17))] and brk == [(t(12), t(13))]
    assert counted(t(7), t(9), work, brk) == 3600                 # before the shift is not counted
    assert counted(t(11), t(14), work, brk) == 2 * 3600           # lunch is not counted
    segs = [{"desk_id": "a", "label": "working", "start": t(8), "end": t(12)},
            {"desk_id": "a", "label": "away", "start": t(13), "end": t(14)},
            {"desk_id": "a", "label": "phone", "start": t(14), "end": t(15)}]
    s = summarise(segs, ["a", "b"], work, brk, t(20))
    assert s["a"]["present"] == 5 * 3600 and s["a"]["away"] == 3600 and s["a"]["phone"] == 3600
    assert s["a"]["utilisation"] == round(5 / 6, 3) and s["b"]["utilisation"] is None
    sunday = datetime(2026, 10, 4, tzinfo=tz)
    assert work_windows(eng, sunday) == ([], [])


def test_one_person_one_desk_hips_break_the_tie():
    """Camera looks down at an angle: the FAR desk covers the shoulders of the person at the NEAR desk."""
    near = desk("near", poly=[[0.1, 0.5], [0.5, 0.5], [0.5, 0.9], [0.1, 0.9]])
    far = desk("far", poly=[[0.1, 0.1], [0.5, 0.1], [0.5, 0.49], [0.1, 0.49]])
    shoulders_far_hips_near = [(0.2, 0.4), (0.3, 0.4), (0.2, 0.6), (0.3, 0.6)]
    hips = [False, False, True, True]
    assert assign(shoulders_far_hips_near, hips, [far, near]) == "near"
    tr = WorkspaceTracker({"present_s": 5, "away_s": 60})
    tr.set_desks([far, near], 0.0)
    for t in range(0, 20):
        tr.update("office2", [(1, shoulders_far_hips_near, False, False, hips)], float(t))
    assert tr.desks["near"].label == "working" and tr.desks["far"].label == "unknown"
    assert tr.desks["far"].occupants == []


def test_box_fallback_counts_as_hip():
    k = np.zeros((17, 3))
    assert torso_points((100, 100, 300, 500), k, 1000, 1000)[2] == [True]
