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


# ---------------------------------------------------------------- one phone, one owner
from app.logic import assign_phones, dedupe_phones  # noqa: E402


def test_phone_goes_to_nearest_wrist_only():
    a = ((80, 60, 180, 400), kp(lw=(120, 200)))                         # holding it
    b = ((150, 60, 250, 400), kp(lw=(175, 200), ls=(170, 100), rs=(230, 100)))  # neighbour, 1 sw away
    phone = [(115, 195, 128, 210)]
    ra, rb = assign_phones([a, b], phone)
    assert ra.in_hand and not rb.in_hand and rb.reason == "phone_taken"


def test_two_people_two_phones_both_counted():
    a = ((80, 60, 180, 400), kp(lw=(120, 200)))
    b = ((400, 60, 500, 400), kp(lw=(440, 200), ls=(420, 100), rs=(480, 100)))
    r = assign_phones([a, b], [(115, 195, 128, 210), (435, 195, 448, 210)])
    assert r[0].in_hand and r[1].in_hand and r[0].phone_idx != r[1].phone_idx


def test_dedupe_merges_same_phone_seen_in_two_crops():
    kept = dedupe_phones([((100, 100, 120, 130), 0.6), ((101, 101, 121, 131), 0.8), ((300, 300, 320, 330), 0.5)])
    assert len(kept) == 2 and kept[0] == (101, 101, 121, 131)


# ---------------------------------------------------------------- tracker id switch
def test_id_switch_inherits_timer_no_second_alert():
    tr = UsageTracker(usage_seconds=3.0, handover_s=2.0)
    box = (100, 100, 200, 400)
    ev = []
    for i in range(40):                                  # 4 s as id 1 -> alert
        ev += tr.update(1, True, i / 10, box)
    for i in range(45, 100):                             # 0.5 s later reappears as id 2
        ev += tr.update(2, True, i / 10, (105, 102, 205, 402))
    kinds = [e.kind for e in ev]
    assert kinds == ["usage_start", "handover"] and ev[1].old_id == 1 and ev[1].track_id == 2
    assert tr.tracks[2].state == USAGE and 1 not in tr.tracks


def test_no_handover_to_someone_elsewhere():
    tr = UsageTracker(usage_seconds=3.0)
    for i in range(40):
        tr.update(1, True, i / 10, (100, 100, 200, 400))
    ev = tr.update(2, False, 4.2, (900, 100, 1000, 400))
    assert ev == [] and 1 in tr.tracks
