"""Possible sleeping posture (EXPERIMENTAL) - pure logic, isolation and storage. Synthetic keypoints only."""
import ast
import pathlib
import sqlite3

import numpy as np
import pytest

from app.posture import episodes as E
from app.posture import features as F
from app.posture.service import PostureService, validate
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
    assert F.extract(k.copy(), BOX, 1.0, a, fc).category == F.FROZEN      # identical keypoints on a new frame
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


def feed(s, clk, seconds, camera="office2", phone=False, **kw):
    for _ in range(int(seconds / 0.4)):
        clk.t += 0.4
        s.offer(camera, clk.t, {7: BOX}, {7: person(**kw)}, {7} if phone else set(), True)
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
        s.offer("office2", clk.t, {7: BOX}, {7: person(head_dy=5)}, set(), True)
        clk.t += 3.0                                                           # worker stalled far beyond max age
        s.step()
    h = s.health()
    assert s.counts["stale_dropped"] == 30 and h["state"] == "degraded" and not s.store.list()


def test_worker_error_is_contained_and_reported(tmp_path):
    s, clk, _ = svc(tmp_path)
    clk.t = 100.4
    s.offer("office2", 100.4, {7: BOX}, {7: "not keypoints"}, set(), True)   # malformed: must not raise here
    s.iterate()                                                              # contained, not raised
    assert s.counts["errors"] == 1 and s.health()["state"] == "degraded" and s.health()["last_error"]


def test_newest_offer_replaces_stale_pending(tmp_path):
    s, clk, _ = svc(tmp_path)
    for _ in range(5):
        clk.t += 0.5
        s.offer("office2", clk.t, {7: BOX}, {7: person()}, set(), True)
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
