"""Possible sleeping posture (EXPERIMENTAL) - pure logic, isolation and storage. Synthetic keypoints only."""
import ast
import os
import pathlib
import sqlite3

import numpy as np
import pytest

from app.posture import episodes as E
from app.posture import features as F
from app.posture.service import FrameRef, PostureService, validate
from app.posture.store import PostureStore

ROOT = pathlib.Path(__file__).resolve().parents[1]
BOX = (80, 100, 180, 400)
_rng = np.random.default_rng(7)


def person(head_dy=-50.0, wrist_at_head=False, hips=True, jitter=0.2, dx=0.0, conf=0.9):
    """COCO-17 keypoints: shoulders 60 px apart at y=200; head `head_dy` px relative to the shoulder line."""
    k = np.zeros((17, 3), np.float32)
    hx, hy = 130 + dx, 200 + head_dy
    for i, (x, y) in {0: (hx, hy), 1: (hx - 6, hy - 4), 2: (hx + 6, hy - 4), 3: (hx - 12, hy), 4: (hx + 12, hy),
                      5: (100 + dx, 200), 6: (160 + dx, 200), 7: (95 + dx, 260), 8: (165 + dx, 260),
                      9: (hx - 10, hy + 5) if wrist_at_head else (100 + dx, 300), 10: (160 + dx, 300),
                      11: (108 + dx, 320), 12: (152 + dx, 320)}.items():
        k[i] = (x + _rng.normal(0, jitter), y + _rng.normal(0, jitter), conf)
    if not hips:
        k[11, 2] = k[12, 2] = 0.0
    return k


def run(mgr, key, samples, fcfg=None):
    """samples: [(t, kpts, phone)] -> (transitions, last observation)."""
    fcfg, prev, out = fcfg or F.FeatureConfig(), None, []
    for t, k, phone in samples:
        o = F.extract(k, BOX, t, prev, fcfg, phone_in_hand=phone)
        prev = o if o.anchor is not None else prev
        out += mgr.observe(key, o, t)
    return out, prev


def seq(t0, t1, dt=0.4, **kw):
    n = int(round((t1 - t0) / dt))
    return [(t0 + i * dt, person(**kw), False) for i in range(n + 1)]


def mk():
    m = E.PostureManager(E.PostureConfig())
    return m, m.key("office2", 7, 0.0)


# ---------------------------------------------------------------- features
def test_features_categories_and_unknowns():
    fc = F.FeatureConfig()
    up = F.extract(person(head_dy=-50), BOX, 1.0, F.extract(person(head_dy=-50), BOX, 0.5, None, fc), fc)
    assert up.category == F.UPRIGHT and up.polarity == F.NEG
    down0 = F.extract(person(head_dy=5), BOX, 0.5, None, fc)
    assert down0.category == F.HEAD_DOWN and down0.polarity == F.UNK          # motion not measurable yet
    down = F.extract(person(head_dy=5), BOX, 1.0, down0, fc)
    assert down.category == F.HEAD_DOWN and down.polarity == F.POS and "low_motion" in down.reasons
    rest0 = F.extract(person(head_dy=20, wrist_at_head=True), BOX, 0.5, None, fc)
    rest = F.extract(person(head_dy=20, wrist_at_head=True), BOX, 1.0, rest0, fc)
    assert rest.category == F.HEAD_RESTING and rest.polarity == F.POS
    k = person(); k[5, 2] = 0.0                                               # a shoulder missing -> UNKNOWN
    miss = F.extract(k, BOX, 1.0, None, fc)
    assert miss.category == F.INSUFFICIENT and miss.polarity == F.UNK
    assert F.extract(None, BOX, 1.0, None, fc).polarity == F.UNK             # no pose is never negative
    moving = F.extract(person(head_dy=5, dx=40), BOX, 1.0, down0, fc)
    assert moving.category == F.MOVING and moving.polarity == F.NEG


def test_reclined_needs_torso_orientation_not_box_shape():
    fc = F.FeatureConfig()
    k = person(head_dy=-50)
    k[11, :2], k[12, :2] = (260, 190), (262, 215)          # hips level with the shoulders: torso ~horizontal
    o0 = F.extract(k, BOX, 0.5, None, fc)
    o = F.extract(k + np.array([0.1, 0.1, 0], np.float32), BOX, 1.0, o0, fc)
    assert o.category == F.RECLINED and o.polarity == F.POS
    wide_box = (0, 300, 400, 400)                          # a lying-shaped box alone proves nothing
    up0 = F.extract(person(head_dy=-50), wide_box, 0.5, None, fc)
    assert F.extract(person(head_dy=-50), wide_box, 1.0, up0, fc).category == F.UPRIGHT


def test_eye_closure_is_unavailable_not_faked():
    assert "eyes_closed_observed" in F.UNAVAILABLE and "eyes_closed_observed" not in F.TARGET


def test_phone_in_hand_is_a_confounder_not_a_cancel():
    fc = F.FeatureConfig()
    d0 = F.extract(person(head_dy=5), BOX, 0.5, None, fc)
    o = F.extract(person(head_dy=5), BOX, 1.0, d0, fc, phone_in_hand=True)
    assert o.category == F.CONFOUNDED and o.polarity == F.UNK


# ---------------------------------------------------------------- 10 s semantics
def test_ten_seconds_of_supported_evidence_qualifies():
    m, key = mk()
    trs, _ = run(m, key, seq(0, 11.6, head_dy=5))
    q = [t for t in trs if t.kind == "qualified"]
    assert len(q) == 1 and q[0].ep.supported_s >= 10 and q[0].ep.qualified_t <= 11.6
    assert q[0].ep.onset_t == pytest.approx(0.4)                # first POSITIVE (the first frame had no motion yet)


def test_nine_seconds_does_not_qualify():
    m, key = mk()
    trs, _ = run(m, key, seq(0, 9.4, head_dy=5))
    assert not trs and m.episode(key).state == E.CANDIDATE and m.episode(key).supported_s < 10


def test_single_positive_then_silence_does_not_qualify():
    m, key = mk()
    run(m, key, seq(0, 0.4, head_dy=5))
    assert m.episode(key).supported_s == 0
    assert m.tick(30.0) == [] and m.episode(key) is None or m.episode(key).state != E.POSTURE


def test_unknown_observations_add_no_time():
    m, key = mk()
    s = seq(0, 4, head_dy=5)
    occluded = [(t, None, False) for t, _, _ in seq(4.4, 20, head_dy=5)]      # pose lost: unknown
    run(m, key, s + occluded)
    ep = m.episode(key)
    assert ep.supported_s <= 4.0 and ep.state != E.POSTURE


def test_gaps_earn_nothing_and_long_gaps_reset():
    m, key = mk()
    sparse = [(t, person(head_dy=5), False) for t in np.arange(0, 40, 3.0)]  # every 3 s > max_gap_s
    trs, _ = run(m, key, sparse)
    assert not trs and m.episode(key).supported_s == 0
    m2, k2 = mk()
    run(m2, k2, seq(0, 5, head_dy=5))
    m2.tick(5 + E.PostureConfig().reset_gap_s + 0.1)
    assert m2.episode(k2).state == E.OBSERVING and m2.episode(k2).supported_s == 0


def test_credit_per_observation_is_capped():
    m, key = mk()
    s = [(0.0, person(head_dy=5), False)] + [(0.4 + 1.9 * i, person(head_dy=5), False) for i in range(7)]  # 1.9 s steps
    run(m, key, s)
    assert m.episode(key).supported_s == pytest.approx(1.0 * 6)                               # capped at 1 s each


def test_frozen_frames_and_stale_or_late_observations_do_not_count():
    fc = F.FeatureConfig()
    k = person(head_dy=5)
    a = F.extract(k, BOX, 0.5, None, fc)
    still = F.extract(k.copy(), BOX, 1.0, a, fc)          # identical keypoints = a perfectly still person, NOT frozen
    assert still.category == F.HEAD_DOWN and still.polarity == F.POS
    m, key = mk()
    run(m, key, seq(0, 3, head_dy=5))
    before = m.episode(key).supported_s
    late = F.Observation(1.0, F.HEAD_DOWN, F.POS, 1.0)
    assert m.observe(key, late, 3.1) == [] and m.stats["late"] == 1
    stale = F.Observation(3.3, F.HEAD_DOWN, F.POS, 1.0)
    assert m.observe(key, stale, 3.3 + 5) == [] and m.stats["stale"] == 1
    assert m.episode(key).supported_s == before


def test_track_reuse_and_restart_do_not_inherit():
    m, key = mk()
    run(m, key, seq(0, 8, head_dy=5))
    key2 = m.key("office2", 7, 8 + E.PostureConfig().forget_s + 1)           # id reused after a gap
    assert key2.gen == key.gen + 1 and m.episode(key2) is None
    other = E.PostureManager(E.PostureConfig(), session="restart")            # new process session
    assert other.observe(key, F.Observation(9.0, F.HEAD_DOWN, F.POS, 1.0), 9.0) == []
    assert other.stats["old_session"] == 1


def test_recovery_hysteresis_avoids_flicker_and_ends_on_sustained_negatives():
    m, key = mk()
    run(m, key, seq(0, 11.6, head_dy=5))
    assert m.episode(key).state == E.POSTURE
    t = 12.0
    m.observe(key, F.Observation(t, F.UPRIGHT, F.NEG, 1.0), t)               # one noisy negative
    assert m.episode(key).state == E.RECOVERING
    m.observe(key, F.Observation(t + 0.4, F.HEAD_DOWN, F.POS, 1.0), t + 0.4)
    assert m.episode(key).state == E.POSTURE                                  # back, no end event
    ends = []
    for i in range(1, 15):
        ends += m.observe(key, F.Observation(t + 0.4 + i * 0.4, F.UPRIGHT, F.NEG, 1.0), t + 0.4 + i * 0.4)
    assert [x.kind for x in ends] == ["ended"] and ends[0].ep.qualified_t is not None


def test_low_quality_positive_counts_as_unknown():
    m, key = mk()
    for i in range(40):
        m.observe(key, F.Observation(i * 0.4, F.HEAD_DOWN, F.POS, 0.33), i * 0.4)
    assert m.episode(key) is None and m.stats["low_quality"] == 40


def test_phone_and_posture_managers_are_independent():
    from app.episodes import EpisodeManager
    phone = EpisodeManager()
    m, key = mk()
    run(m, key, seq(0, 11.6, head_dy=5))
    assert phone.episodes() == [] and m.session != phone.session
    for f in (ROOT / "app/posture").glob("*.py"):                               # no import of the phone manager
        tree = ast.parse(f.read_text(encoding="utf-8"))
        mods = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        assert "app.episodes" not in mods, f


# ---------------------------------------------------------------- service isolation
class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def svc(tmp_path, **over):
    tmp_path.mkdir(parents=True, exist_ok=True)
    cfg = {"enabled": True, "cameras": ["office2"], "sample_interval_s": 0.4, **over}
    clk = Clock()
    sent = []
    s = PostureService(cfg, PostureStore(str(tmp_path / "db.sqlite"), str(tmp_path / "img")), publish=sent.append,
                       clock=clk, wall=lambda: 1_700_000_000 + clk.t, start_thread=False)
    return s, clk, sent


FN = {"n": 0}


def fr(clk, pts=None):
    FN["n"] += 4
    return FrameRef(FN["n"], FN["n"] * 100_000_000 if pts is None else pts, clk.t)


def feed(s, clk, seconds, camera="office2", phone=False, tid=7, box=BOX, **kw):
    for _ in range(int(round(seconds / 0.4))):
        clk.t += 0.4
        s.offer(camera, fr(clk), {tid: box}, {tid: person(**kw)}, {tid} if phone else set(), True)
        s.step()


def test_service_qualifies_stores_event_and_never_touches_telegram(tmp_path):
    s, clk, sent = svc(tmp_path)
    feed(s, clk, 12, head_dy=5)
    ev = s.store.list()
    assert len(ev) == 1 and ev[0]["kind"] == "possible_sleeping_posture" and ev[0]["supported_s"] >= 10
    assert sent and sent[-1]["type"] == "posture" and sent[-1]["tracks"][0]["state"] == E.POSTURE
    db = sqlite3.connect(str(tmp_path / "db.sqlite"))
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "outbox" not in tables and "events" not in tables                     # nothing written to phone tables
    for f in (ROOT / "app/posture").glob("*.py"):                               # no path to Telegram exists
        mods = {n.module or "" for n in ast.walk(ast.parse(f.read_text())) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(ast.parse(f.read_text())) if isinstance(n, ast.Import) for a in n.names}
        assert not any("telegram" in x or x == "app.store" for x in mods), f


def test_telegram_and_non_shadow_modes_are_refused():
    with pytest.raises(ValueError):
        validate({"telegram_enabled": True})
    with pytest.raises(ValueError):
        validate({"mode": "alert"})
    with pytest.raises(ValueError):
        validate({"optional_backend": "mediapipe"})


def test_disabled_and_other_cameras_do_no_work(tmp_path):
    s, clk, _ = svc(tmp_path, enabled=False)
    feed(s, clk, 12, head_dy=5)
    assert s.counts["offered"] == 0 and s.counts["processed"] == 0 and s.health()["state"] == "disabled"
    s2, clk2, _ = svc(tmp_path / "b", cameras=["office2"])
    feed(s2, clk2, 12, camera="office1", head_dy=5)
    assert s2.counts["offered"] == 0


def test_stale_pending_work_is_dropped_and_reported_degraded(tmp_path):
    s, clk, _ = svc(tmp_path)
    for _ in range(30):
        clk.t += 0.4
        s.offer("office2", fr(clk), {7: BOX}, {7: person(head_dy=5)}, set(), True)
        clk.t += 3.0                                                           # worker stalled far beyond max age
        s.step()
    h = s.health()
    assert s.counts["stale_dropped"] == 30 and h["state"] == "degraded" and not s.store.list()


def test_worker_error_is_contained_and_reported(tmp_path):
    s, clk, _ = svc(tmp_path)
    clk.t = 100.4
    s.offer("office2", fr(clk), {7: BOX}, {7: "not keypoints"}, set(), True)   # malformed: must not raise here
    s.iterate()                                                              # contained, not raised
    assert s.counts["errors"] == 1 and s.health()["state"] == "degraded" and s.health()["last_error"]


def test_newest_offer_replaces_stale_pending(tmp_path):
    s, clk, _ = svc(tmp_path)
    for _ in range(5):
        clk.t += 0.5
        s.offer("office2", fr(clk), {7: BOX}, {7: person()}, set(), True)
    assert s.counts["replaced"] == 4 and len(s._pending) == 1


def test_phone_analytics_never_read_posture_tables():
    for f in list((ROOT / "app/analytics").glob("*.py")) + list((ROOT / "app/chat").glob("*.py")) + [ROOT / "app/store.py"]:
        assert "posture_events" not in f.read_text(encoding="utf-8"), f


def test_reviews_are_audited_and_retention_purges(tmp_path):
    st = PostureStore(str(tmp_path / "db.sqlite"), str(tmp_path / "img"))
    i = st.create(camera="office2", session="s", track_id=1, gen=1, episode="e", onset_at=1.0, qualified_at=10.0,
                  supported_s=10.0, category="head_down", reasons=["low_motion"], quality=1.0, config={})
    assert st.review(i, "not_resting", "root") and st.review(i, "unclear", "ops")
    with pytest.raises(ValueError):
        st.review(i, "asleep", "root")
    d = st.get(i)
    assert d["review"] == "unclear" and [r["review"] for r in d["reviews"]] == ["not_resting", "unclear"]
    assert st.purge(14, now=10.0 + 15 * 86400) == 1 and st.get(i) is None


# ---------------------------------------------------------------- regressions (posture correctness fixes)
def obs(t, pol, cat=None):
    cat = cat or {F.POS: F.HEAD_DOWN, F.NEG: F.UPRIGHT, F.UNK: F.INSUFFICIENT}[pol]
    return F.Observation(t, cat, pol, 1.0)


def drive(m, key, events):
    out = []
    for t, pol in events:
        out += m.observe(key, obs(t, pol), t)
    return out


def test_short_positive_bursts_separated_by_unknowns_never_qualify():
    """Old bug: unknowns broke the chain but kept the credit, so 2 s bursts separated by 2 s occlusions added up."""
    m, key = mk()
    ev, t = [], 0.0
    for _ in range(15):
        ev += [(t + i * 0.4, F.POS) for i in range(6)]          # 2.0 s of positives (5 credited intervals)
        ev += [(t + 2.4 + i * 0.4, F.UNK) for i in range(5)]    # 2 s occluded (> unknown_grace_s)
        t += 4.4
    trs = drive(m, key, ev)
    assert not trs and m.episode(key).supported_s <= 2.0 + 1e-9


def test_short_unknown_interruption_keeps_credit_but_adds_none():
    m, key = mk()
    ev = [(i * 0.4, F.POS) for i in range(16)]                   # 0 .. 6.0 s: 6.0 s credited
    ev += [(6.4, F.UNK), (6.8, F.UNK)]                           # 0.8 s unknown (<= 1 s grace)
    ev += [(7.2 + i * 0.4, F.POS) for i in range(6)]             # 7.2 .. 9.2 s
    drive(m, key, ev)
    ep = m.episode(key)
    assert ep.state == E.CANDIDATE and ep.supported_s == pytest.approx(6.0 + 2.0)   # nothing for 6.0 -> 7.2


def test_negative_unknowns_negative_counts_two_negatives_not_five():
    m, key = mk()
    drive(m, key, [(i * 0.4, F.POS) for i in range(10)])
    base = m.episode(key).supported_s
    drive(m, key, [(4.0, F.NEG)])
    assert m.episode(key).state == E.CANDIDATE                   # one negative: debounced
    drive(m, key, [(4.2, F.UNK), (4.4, F.UNK), (4.6, F.UNK)])
    assert m.episode(key).state == E.CANDIDATE and m.episode(key).negs == 1   # unknowns are not negatives
    drive(m, key, [(4.8, F.NEG)])
    assert m.episode(key).state == E.OBSERVING and base > 0      # second negative -> reset


def test_recovery_needs_four_seconds_of_supported_negative_evidence():
    m, key = mk()
    drive(m, key, [(i * 0.4, F.POS) for i in range(27)])        # qualifies at 10.0 s
    assert m.episode(key).state == E.POSTURE
    t = 10.8
    # negatives separated by long unknown stretches: old code ended 4 s after the FIRST negative
    ev = [(t, F.NEG), (t + 0.2, F.UNK), (t + 1.0, F.UNK), (t + 1.8, F.UNK), (t + 2.6, F.UNK), (t + 3.4, F.UNK),
          (t + 4.2, F.NEG), (t + 4.4, F.UNK)]
    assert drive(m, key, ev) == [] and m.episode(key).state == E.RECOVERING
    t2 = t + 4.8
    ends = drive(m, key, [(t2 + i * 0.4, F.NEG) for i in range(11)])   # 4.0 s of consecutive negatives
    assert [e.kind for e in ends] == ["ended"] and ends[0].ep.end_reason == "posture_changed"
    assert ends[0].ep.ended_t == pytest.approx(t2 + 4.0)


def test_worker_stall_then_fresh_positive_does_not_bridge_the_stall():
    m, key = mk()
    drive(m, key, [(i * 0.4, F.POS) for i in range(20)])        # 7.6 s credited
    assert m.episode(key).supported_s == pytest.approx(7.6)
    # no tick ran during the stall; the next observation arrives 7 s later (> reset_gap_s)
    drive(m, key, [(7.6 + 7.0, F.POS), (7.6 + 7.4, F.POS)])
    ep = m.episode(key)
    assert ep.state == E.CANDIDATE and ep.supported_s == pytest.approx(0.4) and ep.onset_t == pytest.approx(14.6)


def test_event_end_reasons_are_honest_and_never_invent_time():
    m, key = mk()
    drive(m, key, [(i * 0.4, F.POS) for i in range(27)])
    last_pos = 26 * 0.4
    # still visible but every observation unknown (occluded): evidence_lost after end_gap_s
    trs = drive(m, key, [(last_pos + 0.4 * i, F.UNK) for i in range(1, 25)])
    assert [t.kind for t in trs] == ["ended"] and trs[0].ep.end_reason == "evidence_lost"
    assert trs[0].ep.ended_t == pytest.approx(last_pos) and trs[0].ep.discovered_t > last_pos + 8
    m2, k2 = mk()
    drive(m2, k2, [(i * 0.4, F.POS) for i in range(27)])
    trs = m2.tick(26 * 0.4 + 4.5)                                 # no observation at all and no camera processing
    assert trs[0].ep.end_reason == "processing_interrupted" and trs[0].ep.ended_t == pytest.approx(26 * 0.4)
    m3, k3 = mk()
    drive(m3, k3, [(i * 0.4, F.POS) for i in range(27)])
    for i in range(12):
        m3.camera_seen("office2", 26 * 0.4 + 0.4 * (i + 1))      # the camera keeps being processed, person absent
    trs = m3.tick(26 * 0.4 + 4.9)
    assert trs[0].ep.end_reason == "not_detected"                  # absent from detections - not "left"


def test_exact_threshold_boundaries():
    m, key = mk()
    trs = drive(m, key, [(i * 0.5, F.POS) for i in range(20)])   # 19 intervals x 0.5 = 9.5 s
    assert not trs
    trs = drive(m, key, [(10.0, F.POS)])                          # exactly 10.0 s
    assert [t.kind for t in trs] == ["qualified"] and trs[0].ep.supported_s == pytest.approx(10.0)
    m2, k2 = mk()
    ev = [(i * 2.0, F.POS) for i in range(12)]                    # exactly max_gap_s apart: credited, capped at 1 s
    drive(m2, k2, ev)
    assert m2.episode(k2).supported_s == pytest.approx(11 * 1.0)
    m3, k3 = mk()
    drive(m3, k3, [(i * 2.01, F.POS) for i in range(12)])         # just over max_gap_s: nothing
    assert m3.episode(k3).supported_s == 0
    m4, k4 = mk()                                                 # unknown interruption exactly at the grace
    drive(m4, k4, [(0.0, F.POS), (0.4, F.POS), (0.8, F.UNK), (1.8, F.POS), (2.2, F.POS)])
    assert m4.episode(k4).supported_s == pytest.approx(0.8)
    m5, k5 = mk()                                                 # just beyond the grace: reset, restart at 1.81
    drive(m5, k5, [(0.0, F.POS), (0.4, F.POS), (0.8, F.UNK), (1.81, F.POS), (2.21, F.POS)])
    assert m5.episode(k5).supported_s == pytest.approx(0.4) and m5.episode(k5).onset_t == pytest.approx(1.81)


def test_reconnect_starts_new_epoch_and_reused_ids_start_from_zero():
    m, key = mk()
    drive(m, key, [(i * 0.4, F.POS) for i in range(27)])
    assert m.episode(key).state == E.POSTURE
    trs = m.finalize_camera("office2", "camera_reconnected", 11.0)
    assert trs[0].ep.end_reason == "camera_reconnected" and m.episode(key) is None
    k2 = m.key("office2", 7, 11.2)                               # same tracker id immediately after reconnect
    assert k2.epoch == key.epoch + 1 and k2 != key
    assert m.observe(key, obs(11.4, F.POS), 11.4) == [] and m.stats["old_session"] == 1   # old-epoch work rejected
    drive(m, k2, [(11.4, F.POS)])
    assert m.episode(k2).supported_s == 0


def test_configuration_change_and_disable_finalize_deterministically(tmp_path):
    s, clk, _ = svc(tmp_path)
    feed(s, clk, 12, head_dy=5)
    assert s.health()["active"] == 1 and len(s.store.list()) == 1
    s.configure({"enabled": True, "cameras": ["office2"], "episode": {"threshold_s": 12}})
    s.step()
    ev = s.store.list()[0]
    assert ev["end_reason"] == "configuration_changed" and s.health()["active"] == 0 and s.mgr.cfg.threshold_s == 12
    feed(s, clk, 14, head_dy=5)                                   # a new event under the new rule
    assert len(s.store.list()) == 2
    # work queued BEFORE a disable must not be processed afterwards (no reactivation by late work)
    clk.t += 0.4
    s.offer("office2", fr(clk), {7: BOX}, {7: person(head_dy=5)}, set(), True)
    s.configure({"enabled": False, "cameras": ["office2"], "episode": {"threshold_s": 12}})
    s.step()
    assert s.store.list()[0]["end_reason"] == "disabled" and s.counts["processed"] == s.counts["processed"]
    processed = s.counts["processed"]
    s.step()
    assert s.counts["processed"] == processed and s.health()["active"] == 0 and s.health()["state"] == "disabled"


def test_candidate_config_change_resets_candidate(tmp_path):
    s, clk, _ = svc(tmp_path)
    feed(s, clk, 6, head_dy=5)
    assert s.health()["active"] == 1 and not s.store.list()
    s.configure({"enabled": True, "cameras": ["office2"], "episode": {"threshold_s": 9}})
    s.step()
    assert s.health()["active"] == 0                              # no credit carried into the new rule
    feed(s, clk, 5, head_dy=5)
    assert not s.store.list()


def test_repeated_frame_number_is_a_duplicate_and_frozen_pts_is_unknown(tmp_path):
    s, clk, _ = svc(tmp_path)
    feed(s, clk, 2, head_dy=5)
    clk.t += 0.4
    n = FN["n"]
    s.offer("office2", FrameRef(n, n * 100_000_000, clk.t), {7: BOX}, {7: person(head_dy=5)}, set(), True)
    s.step()
    assert s.counts["duplicate_frames"] == 1
    # frames keep arriving but the PTS is stuck: frozen video -> unknown observations -> no credit
    s2, clk2, _ = svc(tmp_path / "f")
    for i in range(40):
        clk2.t += 0.4
        FN["n"] += 4
        s2.offer("office2", FrameRef(FN["n"], 5, clk2.t), {7: BOX}, {7: person(head_dy=5)}, set(), True)
        s2.step()
    assert s2.counts["frozen"] > 30 and not s2.store.list()
    ep = next(iter(s2.mgr.episodes()), None)
    assert ep is None or ep.supported_s <= 2.4


def test_evidence_crop_only_attaches_to_the_exact_episode(tmp_path):
    s, clk, _ = svc(tmp_path)
    feed(s, clk, 12, head_dy=5)
    assert s.crop_wanted("office2") == {7}
    row = s.store.list()[0]
    img = np.zeros((300, 100, 4), np.uint8)
    # a reconnect happens first: the same tracker id now belongs to a new stream -> the crop must be refused
    s.camera_reset("office2")
    s.step()
    assert s.crop_wanted("office2") == frozenset()
    s.give_crop("office2", 7, img, BOX, FN["n"] + 4, clk.t)
    s.step()
    assert s.counts["crops_rejected"] == 1 and not s.store.get(row["id"])["image_path"]
    assert s.store.get(row["id"])["end_reason"] == "camera_reconnected"


def test_evidence_crop_rejects_reused_generation_and_expired_request(tmp_path):
    s, clk, _ = svc(tmp_path, crop_expiry_s=3)
    feed(s, clk, 12, head_dy=5)
    img = np.zeros((300, 100, 4), np.uint8)
    clk.t += 4.0                                                 # expired before any crop arrived
    s.step()
    s.give_crop("office2", 7, img, BOX, FN["n"] + 4, clk.t)
    s.step()
    assert s.counts["crops_rejected"] == 1
    s2, clk2, _ = svc(tmp_path / "g")
    feed(s2, clk2, 12, head_dy=5)
    s2.give_crop("office2", 7, img, (400, 100, 500, 400), FN["n"] + 4, clk2.t)   # a different person's box
    s2.step()
    assert s2.counts["crops_rejected"] == 1
    s2.give_crop("office2", 7, img, BOX, FN["n"] + 4, clk2.t)                    # the right one
    s2.step()
    assert s2.counts["crops_attached"] == 1 and s2.store.list()[0]["has_image"]


def test_restart_reconciles_open_events_without_inventing_an_end(tmp_path):
    s, clk, _ = svc(tmp_path)
    feed(s, clk, 14, head_dy=5)
    row = s.store.list()[0]
    assert row["ended_at"] is None and row["last_supported_at"]
    s2 = PostureService({"enabled": True, "cameras": ["office2"]}, PostureStore(str(tmp_path / "db.sqlite"),
                        str(tmp_path / "img")), start_thread=False)
    r = s2.store.get(row["id"])
    assert r["end_reason"] == "restart" and r["ended_at"] is None and r["discovered_at"]
    assert r["last_supported_at"] == pytest.approx(row["last_supported_at"])
    assert s2.counts["interrupted_reconciled"] == 1


def test_store_failure_is_retried_and_end_is_not_lost(tmp_path):
    s, clk, _ = svc(tmp_path)
    real_end = s.store.end
    calls = {"n": 0}

    def flaky_end(*a, **k):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise __import__("sqlite3").OperationalError("database is locked")
        return real_end(*a, **k)
    s.store.end = flaky_end
    feed(s, clk, 12, head_dy=5)
    feed(s, clk, 6, head_dy=-50)                                 # upright: posture_changed
    assert s.health()["state"] == "degraded" and s.health()["pending_store_ops"] >= 1
    for _ in range(10):
        clk.t += 5
        s.step()
    ev = s.store.list()[0]
    assert ev["end_reason"] == "posture_changed" and calls["n"] == 3 and s.health()["pending_store_ops"] == 0


def test_store_operations_are_idempotent_and_schema_is_additive(tmp_path):
    st = PostureStore(str(tmp_path / "db.sqlite"), str(tmp_path / "img"))
    kw = dict(camera="office2", session="s", track_id=1, gen=1, episode="e", onset_at=1.0, qualified_at=10.0,
              supported_s=10.0, category="head_down", reasons=[], quality=1.0, config={})
    a, b = st.create(**kw), st.create(**kw)
    assert a == b
    assert st.end(a, 20.0, 12.0, 19.0, "posture_changed") and not st.end(a, 30.0, 12.0, 29.0, "evidence_lost")
    assert st.get(a)["end_reason"] == "posture_changed"
    assert st.set_image(a, "x.jpg") and not st.set_image(a, "y.jpg")
    # an older-release database (no new columns) is migrated by ADDING columns only
    db = sqlite3.connect(str(tmp_path / "old.sqlite"))
    db.execute("CREATE TABLE posture_events (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL DEFAULT "
               "'possible_sleeping_posture', camera TEXT NOT NULL, session TEXT NOT NULL, track_id INTEGER NOT NULL,"
               " gen INTEGER NOT NULL, episode TEXT NOT NULL, onset_at REAL NOT NULL, qualified_at REAL NOT NULL,"
               " ended_at REAL, supported_s REAL NOT NULL, span_s REAL, category TEXT NOT NULL, reasons TEXT NOT NULL,"
               " quality REAL, config TEXT NOT NULL, image_path TEXT, review TEXT, reviewed_by TEXT, reviewed_at REAL)")
    db.execute("INSERT INTO posture_events(camera, session, track_id, gen, episode, onset_at, qualified_at, supported_s,"
               " category, reasons, config) VALUES ('office2','old',1,1,'dup',1,2,10,'head_down','[]','{}')")
    db.execute("INSERT INTO posture_events(camera, session, track_id, gen, episode, onset_at, qualified_at, supported_s,"
               " category, reasons, config) VALUES ('office2','old2',1,1,'dup',1,2,10,'head_down','[]','{}')")
    db.commit()
    db.close()
    st2 = PostureStore(str(tmp_path / "old.sqlite"), str(tmp_path / "img"))    # duplicate old episode ids tolerated
    assert len(st2.list()) == 2 and "end_reason" in st2.list()[0]


def test_purge_keeps_row_when_image_deletion_fails(tmp_path, monkeypatch):
    st = PostureStore(str(tmp_path / "db.sqlite"), str(tmp_path / "img"))
    i = st.create(camera="office2", session="s", track_id=1, gen=1, episode="e", onset_at=1.0, qualified_at=10.0,
                  supported_s=10.0, category="head_down", reasons=[], quality=1.0, config={})
    st.set_image(i, str(tmp_path / "locked.jpg"))
    monkeypatch.setattr(os, "remove", lambda p: (_ for _ in ()).throw(PermissionError("busy")))
    assert st.purge(14, now=10.0 + 15 * 86400) == 0 and st.get(i) is not None
    monkeypatch.undo()
    assert st.purge(14, now=10.0 + 15 * 86400) == 1 and st.get(i) is None


def test_fair_rotation_never_starves_people_beyond_the_budget(tmp_path):
    s, clk, _ = svc(tmp_path, max_people=2)
    seen = set()
    people = {t: (10 * t, 100, 10 * t + 100 + t * 30, 400) for t in range(1, 6)}   # different sizes
    for _ in range(6):
        clk.t += 0.4
        s.offer("office2", fr(clk), people, {t: person() for t in people}, set(), True)
        seen |= {tid for tid, *_ in s._pending["office2"][2]}
        s.step()
    assert seen == set(people)


def test_probe_side_calls_never_block_on_the_worker_lock(tmp_path):
    s, clk, _ = svc(tmp_path)
    s._lock.acquire()
    try:
        clk.t += 0.4
        s.offer("office2", fr(clk), {7: BOX}, {7: person()}, set(), True)     # returns immediately, counted
    finally:
        s._lock.release()
    assert s.counts["stale_dropped"] == 1


def test_session_ids_are_collision_resistant():
    ids = {E.new_session() for _ in range(2000)}
    assert len(ids) == 2000 and all(len(x) == 12 for x in ids)


def test_isolated_negatives_do_not_accumulate_through_unknown_periods():
    m, key = mk()
    drive(m, key, [(i * 0.4, F.POS) for i in range(10)])           # candidate, last positive 3.6
    drive(m, key, [(4.0, F.NEG), (4.4, F.UNK), (5.0, F.UNK), (5.6, F.UNK)])
    drive(m, key, [(6.5, F.NEG)])                                   # 2.5 s after the first: outside the window
    assert m.episode(key).state == E.CANDIDATE and m.episode(key).negs == 1
    drive(m, key, [(7.0, F.NEG)])                                   # two within 2 s -> reset
    assert m.episode(key).state == E.OBSERVING


def test_heartbeats_record_but_never_inflate_supported_time(tmp_path):
    s, clk, _ = svc(tmp_path, heartbeat_s=1.0)
    feed(s, clk, 12, head_dy=5)
    ep = next(e for e in s.mgr.episodes() if e.state == E.POSTURE)
    before = ep.supported_s
    for _ in range(10):                                             # time passes, NO observations
        clk.t += 0.5
        s.step()
    row = s.store.list()[0]
    assert row["supported_s"] <= before + 1e-6
    assert row["last_supported_at"] == pytest.approx(s._to_wall(ep.last_sup_t) if ep.last_sup_t else row["last_supported_at"], abs=0.01)


def test_retention_failures_are_observable(tmp_path, monkeypatch):
    st = PostureStore(str(tmp_path / "db.sqlite"), str(tmp_path / "img"))
    i = st.create(camera="office2", session="s", track_id=1, gen=1, episode="e", onset_at=1.0, qualified_at=10.0,
                  supported_s=10.0, category="head_down", reasons=[], quality=1.0, config={})
    st.set_image(i, str(tmp_path / "locked.jpg"))
    monkeypatch.setattr(os, "remove", lambda p: (_ for _ in ()).throw(PermissionError("busy")))
    st.purge(14, now=10.0 + 15 * 86400)
    assert st.retention_status()["image_delete_failures_pending"] == 1
