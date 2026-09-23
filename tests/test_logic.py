import numpy as np

from app.logic import (IDLE, IN_HAND, USAGE, UsageTracker, decode_pose, letterbox_params,
                       match_pose, phone_in_hand)


def kp(lw=None, rw=None, ls=(100, 100), rs=(160, 100)):
    k = np.zeros((17, 3), np.float32)
    k[5] = (*ls, 0.9); k[6] = (*rs, 0.9)
    if lw: k[9] = (*lw, 0.9)
    if rw: k[10] = (*rw, 0.9)
    return k


PERSON = (80, 60, 180, 400)


def test_phone_in_wrist_is_in_hand():
    r = phone_in_hand(PERSON, kp(lw=(120, 200)), [(110, 190, 130, 215)])
    assert r.in_hand and r.dist_sw == 0


def test_phone_on_desk_far_from_wrists_is_rejected():
    r = phone_in_hand(PERSON, kp(lw=(120, 200)), [(400, 390, 420, 410)])
    assert not r.in_hand and r.reason == "phone_far"


def test_no_wrist_never_guesses():
    assert phone_in_hand(PERSON, kp(), [(110, 190, 130, 215)]).reason == "no_wrist"
    assert phone_in_hand(PERSON, None, [(110, 190, 130, 215)]).reason == "no_pose"


def test_picks_matching_phone_index():
    r = phone_in_hand(PERSON, kp(rw=(150, 150)), [(900, 900, 910, 910), (145, 140, 160, 160)])
    assert r.in_hand and r.phone_idx == 1


def run(tr, seq, fps=10, t0=0.0, tid=1):
    out = []
    for i, h in enumerate(seq):
        out += tr.update(tid, h, t0 + i / fps)
    return out


def test_alert_only_after_three_seconds():
    tr = UsageTracker(usage_seconds=3.0)
    ev = run(tr, [True] * 29)            # 2.8 s
    assert ev == [] and tr.tracks[1].state == IN_HAND
    ev = run(tr, [True] * 3, t0=2.9)
    assert [e.kind for e in ev] == ["usage_start"]


def test_single_alert_per_episode():
    tr = UsageTracker(usage_seconds=3.0)
    ev = run(tr, [True] * 100)           # 10 s continuous
    assert [e.kind for e in ev] == ["usage_start"]


def test_short_occlusion_does_not_reset_clock():
    tr = UsageTracker(usage_seconds=3.0, gap_s=1.0)
    seq = [True] * 15 + [False] * 5 + [True] * 20   # 0.5 s gap in the middle
    ev = run(tr, seq)
    assert [e.kind for e in ev] == ["usage_start"]


def test_new_episode_alerts_again():
    tr = UsageTracker(usage_seconds=3.0, end_s=2.0)
    seq = [True] * 40 + [False] * 30 + [True] * 40
    ev = run(tr, seq)
    assert [e.kind for e in ev] == ["usage_start", "usage_end", "usage_start"]


def test_flicker_never_alerts():
    tr = UsageTracker(usage_seconds=3.0)
    ev = run(tr, [True, False, False, False] * 40)
    assert ev == []


def test_sweep_closes_episode_when_person_leaves():
    tr = UsageTracker(usage_seconds=3.0, end_s=2.0)
    run(tr, [True] * 40)
    assert tr.tracks[1].state == USAGE
    ev = tr.sweep(10.0)
    assert [e.kind for e in ev] == ["usage_end"] and tr.tracks[1].state == IDLE


def test_decode_pose_maps_letterbox_back_to_frame():
    W, H, net = 2304, 1296, 640
    s, px, py = letterbox_params(W, H, net)
    raw = np.zeros((56, 10), np.float32)
    # one person centred at frame (1152, 648), 230x648 px
    raw[0, 0], raw[1, 0] = 1152 * s + px, 648 * s + py
    raw[2, 0], raw[3, 0] = 230 * s, 648 * s
    raw[4, 0] = 0.9
    raw[5 + 9 * 3, 0], raw[6 + 9 * 3, 0], raw[7 + 9 * 3, 0] = 1000 * s + px, 500 * s + py, 0.8
    boxes, k = decode_pose(raw, W, H, net)
    assert len(boxes) == 1
    np.testing.assert_allclose(boxes[0], [1037, 324, 1267, 972], atol=1)
    np.testing.assert_allclose(k[0, 9, :2], [1000, 500], atol=1)
    assert match_pose((1030, 320, 1270, 975), boxes) == 0


def test_decode_pose_nms_removes_duplicates():
    raw = np.zeros((56, 3), np.float32)
    for i, c in enumerate([0.9, 0.8, 0.7]):
        raw[:5, i] = (320 + i, 320, 100, 200, c)
    boxes, _ = decode_pose(raw, 640, 640, 640)
    assert len(boxes) == 1


def test_usage_survives_gaps_shorter_than_end_s():
    # regression: a 4 s gap during USAGE restarted the episode -> 3 alerts for one use
    tr = UsageTracker(usage_seconds=3.0, gap_s=1.5, end_s=6.0)
    seq = [True] * 50 + [False] * 40 + [True] * 50 + [False] * 30 + [True] * 50
    ev = run(tr, seq)
    assert [e.kind for e in ev] == ["usage_start"]


def test_build_up_still_resets_after_gap_s():
    tr = UsageTracker(usage_seconds=3.0, gap_s=1.5, end_s=6.0)
    ev = run(tr, [True] * 20 + [False] * 20 + [True] * 20)   # 2+2+2 s, never 3 s continuous
    assert ev == []
