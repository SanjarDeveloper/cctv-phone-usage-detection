import numpy as np

from app.association import AMBIG, FAR, NEAR, NONE, UNSURE, PhoneDet, associate
from app.episodes import ACTIVE, CANDIDATE, NEG, POS, UNK, EpisodeConfig, EpisodeManager


def kp(lw=None, rw=None, ls=(100, 100), rs=(160, 100)):
    k = np.zeros((17, 3), np.float32)
    k[5] = (*ls, 0.9); k[6] = (*rs, 0.9)
    if lw: k[9] = (*lw, 0.9)
    if rw: k[10] = (*rw, 0.9)
    return k


# ------------------------------------------------------------------ association
def test_phone_goes_to_its_parent_not_to_a_neighbour_with_a_far_phone():
    persons = {1: (80, 60, 180, 400), 2: (600, 60, 700, 400)}
    ev = associate(persons, {1: kp(lw=(120, 200)), 2: kp(lw=(650, 200), ls=(620, 100), rs=(680, 100))},
                   [PhoneDet((110, 190, 130, 215), 0.8, parent=1)])
    assert ev[1].level == NEAR
    assert ev[2].level == NONE        # old code: "phone_far" -> passed the fpi_phone gate


def test_duplicate_detections_from_overlapping_crops_credit_one_person():
    persons = {1: (80, 60, 260, 400), 2: (150, 60, 330, 400)}
    ph = (200, 190, 220, 215)
    ev = associate(persons, {1: kp(rw=(210, 200)), 2: kp(lw=(300, 380), ls=(170, 100), rs=(310, 100))},
                   [PhoneDet(ph, 0.8, parent=1), PhoneDet((201, 191, 221, 216), 0.7, parent=2)])
    assert ev[1].level == NEAR and ev[2].level == NONE


def test_missing_pose_is_uncertain_not_negative():
    ev = associate({1: (80, 60, 180, 400)}, {1: None}, [PhoneDet((110, 190, 130, 215), 0.6, parent=1)])
    assert ev[1].level == UNSURE and ev[1].wrist == "unknown" and ev[1].candidate


def test_visible_wrists_far_from_phone_is_weaker_far_evidence():
    ev = associate({1: (80, 60, 180, 400)}, {1: kp(lw=(120, 200))}, [PhoneDet((150, 380, 170, 398), 0.6, parent=1)])
    assert ev[1].level == FAR and ev[1].candidate


def test_overlapping_people_without_wrists_make_phone_ambiguous():
    persons = {1: (80, 60, 260, 400), 2: (100, 60, 280, 400)}      # almost the same box
    ev = associate(persons, {1: None, 2: None},
                   [PhoneDet((170, 190, 190, 215), 0.8, parent=1), PhoneDet((170, 190, 190, 215), 0.7, parent=2)])
    assert ev[1].level == AMBIG and ev[2].level == AMBIG
    assert not ev[1].has_phone and not ev[2].has_phone


def test_missing_parent_metadata_falls_back_to_geometry():
    ev = associate({1: (80, 60, 180, 400), 2: (600, 60, 700, 400)}, {1: None, 2: None},
                   [PhoneDet((120, 190, 140, 215), 0.8, parent=None)])
    assert ev[1].level == UNSURE and ev[2].level == NONE


def test_one_phone_per_person_one_person_per_phone():
    persons = {1: (80, 60, 180, 400)}
    ev = associate(persons, {1: kp(lw=(120, 200), rw=(160, 300))},
                   [PhoneDet((110, 190, 130, 215), 0.5, 1), PhoneDet((150, 290, 170, 310), 0.9, 1)])
    assert ev[1].level == NEAR


# ------------------------------------------------------------------ episodes
CFG = EpisodeConfig(usage_s=3.0, pos_ttl_s=1.2, pause_max_s=2.5, neg_reset_n=2, end_s=6.0,
                    track_lost_s=1.0, handover_s=2.0)


def feed(m, key, seq, t0=0.0):
    """seq: [(dt, kind)] relative capture times -> all transitions."""
    out = []
    for dt, kind in seq:
        out += m.observe(key, kind, t0 + dt)
    return out


def test_steady_positives_alert_exactly_after_three_seconds():
    m = EpisodeManager(CFG, session="s")
    k = m.sighting(0, 1, (0, 0, 10, 10), 0.0)
    tr = feed(m, k, [(i * 0.5, POS) for i in range(6)])
    assert tr == []                                   # 2.5 s of credit
    tr = m.observe(k, POS, 3.0)
    assert [t.kind for t in tr] == ["alert"]
    assert tr[0].episode.credit >= 3.0 and tr[0].episode.threshold_mono == 3.0


def test_single_yes_cannot_authorise_long_use():
    m = EpisodeManager(CFG, session="s")
    k = m.sighting(0, 1, (0, 0, 10, 10), 0.0)
    m.observe(k, POS, 0.0)
    m.sighting(0, 1, (0, 0, 10, 10), 10.0)
    assert m.observe(k, POS, 10.0) == []              # gap 10 s: only 1.2 s credited, then restart
    assert m.episode_of(k).credit < 3.0


def test_unknown_pauses_but_does_not_reset():
    m = EpisodeManager(CFG, session="s")
    k = m.sighting(0, 1, (0, 0, 10, 10), 0.0)
    feed(m, k, [(0.0, POS), (0.5, POS), (1.0, POS), (1.5, UNK), (2.0, UNK), (2.5, POS), (3.0, POS), (3.5, POS)])
    ep = m.episode_of(k)
    assert ep.state == CANDIDATE and abs(ep.credit - 2.5) < 1e-6     # unknown time not credited
    assert m.observe(k, POS, 4.0)[0].kind == "alert"


def test_sustained_negative_resets_candidate():
    m = EpisodeManager(CFG, session="s")
    k = m.sighting(0, 1, (0, 0, 10, 10), 0.0)
    tr = feed(m, k, [(0.0, POS), (0.5, POS), (1.0, POS), (1.5, NEG), (2.0, NEG)])
    assert [t.kind for t in tr] == ["reset"] and m.episode_of(k) is None


def test_intermittent_evidence_does_not_count_as_continuous():
    m = EpisodeManager(CFG, session="s")
    k = m.sighting(0, 1, (0, 0, 10, 10), 0.0)
    # yes / no alternating: every yes credits only until the next (negative) answer
    tr = feed(m, k, [(i * 0.5, POS if i % 2 == 0 else NEG) for i in range(20)])
    assert all(t.kind != "alert" for t in tr)


def test_active_episode_survives_short_pause_and_ends_after_end_s():
    m = EpisodeManager(CFG, session="s")
    k = m.sighting(0, 1, (0, 0, 10, 10), 0.0)
    feed(m, k, [(i * 0.5, POS) for i in range(7)])
    ep = m.episode_of(k)
    assert ep.state == ACTIVE
    m.sighting(0, 1, (0, 0, 10, 10), 5.0)
    assert m.tick(5.0) == []                          # 2 s pause < end_s
    feed(m, k, [(6.0, NEG), (6.5, NEG), (7.0, POS)])  # negatives do not end an ACTIVE episode early
    m.sighting(0, 1, (0, 0, 10, 10), 13.5)
    tr = m.tick(13.5)
    assert [t.kind for t in tr] == ["end"]
    # 3.0 s build-up + the last yes before the pause (credited up to pos_ttl_s = 1.2 s); the
    # 3 s gap and the negatives are not counted; the final yes has no later observation
    assert abs(ep.active_use_s - 4.2) < 1e-6


def test_stale_generation_result_is_rejected():
    m = EpisodeManager(CFG, session="s")
    k1 = m.sighting(0, 7, (0, 0, 10, 10), 0.0)
    k2 = m.sighting(0, 7, (0, 0, 10, 10), 30.0)       # id reused after forget_s -> new generation
    assert k1 != k2 and not m.is_live(k1)
    assert m.observe(k1, POS, 30.1) == [] and m.stats["stale_results"] == 1


def test_out_of_order_result_is_rejected():
    m = EpisodeManager(CFG, session="s")
    k = m.sighting(0, 1, (0, 0, 10, 10), 0.0)
    m.observe(k, POS, 1.0)
    assert m.observe(k, POS, 0.5) == [] and m.stats["out_of_order"] == 1


def test_handover_to_replacement_track_keeps_the_timer():
    m = EpisodeManager(CFG, session="s")
    k1 = m.sighting(0, 1, (100, 100, 200, 400), 0.0)
    feed(m, k1, [(i * 0.5, POS) for i in range(4)])   # 1.5 s credit
    k2 = m.sighting(0, 2, (105, 100, 205, 400), 1.8)  # id switch: old one not seen since 0.0... 1.5
    tr = m.tick(1.8)
    assert [t.kind for t in tr] == ["handover"] and m.episode_of(k2) is not None
    ep = m.episode_of(k2)
    assert ep.keys == [k1, k2] and abs(ep.credit - 1.5) < 1e-6


def test_no_handover_between_two_co_visible_people():
    m = EpisodeManager(CFG, session="s")
    k1 = m.sighting(0, 1, (100, 100, 200, 400), 0.0)
    feed(m, k1, [(0.0, POS), (0.5, POS)])
    m.sighting(0, 2, (105, 100, 205, 400), 0.4)        # appeared while #1 was still visible
    m.sighting(0, 1, (100, 100, 200, 400), 0.5)
    tr = m.tick(1.8)                                    # #1 lost now
    assert all(t.kind != "handover" for t in tr)


def test_ambiguous_replacement_is_not_transferred():
    m = EpisodeManager(CFG, session="s")
    k1 = m.sighting(0, 1, (100, 100, 200, 400), 0.0)
    feed(m, k1, [(0.0, POS), (0.5, POS)])
    m.sighting(0, 2, (105, 100, 205, 400), 1.6)
    m.sighting(0, 3, (95, 100, 195, 400), 1.6)
    assert all(t.kind != "handover" for t in m.tick(1.7))


def test_episode_ids_are_stable_and_independent_of_tracker_ids():
    m = EpisodeManager(CFG, session="abc")
    k = m.sighting(0, 42, (0, 0, 10, 10), 0.0)
    m.observe(k, POS, 0.0)
    assert m.episode_of(k).id.startswith("abc-") and "42" not in m.episode_of(k).id.split("-")[1:]


def test_verifier_outage_never_produces_confirmed_alerts_from_the_detector():
    from app.episodes import alert_policy
    assert alert_policy("vlm", "vlm", True) == (True, True)
    assert alert_policy("fpi", "vlm", True) == (False, False)              # shadow
    assert alert_policy("fpi", "vlm", False, "hold") == (False, False)     # outage + hold: nobody alerts
    assert alert_policy("fpi", "vlm", False, "unverified") == (True, False)  # labelled UNVERIFIED
    assert alert_policy("fpi", "yolo", True) == (True, False)
    assert alert_policy("vlm", "yolo", True)[0] is False                   # vlm answers never alert in yolo mode
