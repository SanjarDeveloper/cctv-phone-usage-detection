"""Stream freshness + identity fragmentation regressions (synthetic; no camera, no real people)."""
import numpy as np

from app.reid.engine import ReidConfig, ReidEngine
from app.streamhealth import epoch_change, fps_in_window, stream_state

T0 = 1_790_000_000.0


# ---------------------------------------------------------------- stream freshness
def frames(t0, t1, fps=10):
    return [t0 + i / fps for i in range(int((t1 - t0) * fps))]


def test_fps_drops_to_zero_when_frames_stop_no_stale_value():
    ts = frames(100, 160)
    assert 9.5 <= fps_in_window(ts, 160.0, 100.0) <= 10.1
    assert fps_in_window(ts, 163.0, 100.0) < 5            # 3 s after the last frame: partly empty window
    assert fps_in_window(ts, 166.0, 100.0) == 0.0          # stopped: 0, never the old 9.8


def test_states_starting_healthy_degraded_stalled_reconnecting():
    kw = dict(restarts=0, restart_at=0.0, stall_s=20, reconnecting=False)
    assert stream_state(now=5, first_frame=0.0, last_frame=0.0, fps=0, **kw) == "starting"
    assert stream_state(now=100, first_frame=10, last_frame=99.9, fps=10, **kw) == "healthy"
    assert stream_state(now=100, first_frame=10, last_frame=99.9, fps=3, **kw) == "degraded"
    assert stream_state(now=100, first_frame=10, last_frame=96, fps=10, **kw) == "degraded"
    assert stream_state(now=100, first_frame=10, last_frame=70, fps=0, **kw) == "stalled"
    kw2 = dict(kw, restarts=3, restart_at=95.0)
    assert stream_state(now=100, first_frame=10, last_frame=70, fps=0, **kw2) == "reconnecting"
    assert stream_state(now=200, first_frame=10, last_frame=70, fps=0, **kw2) == "stalled"   # reconnect not recovering
    assert stream_state(now=100, first_frame=10, last_frame=99.8, fps=10, **kw2) == "healthy"  # frames after restart


def test_epochs_change_only_on_real_discontinuities():
    base = dict(frame_num=500, last_frame_num=499, gap_s=0.1, gap_limit_s=20.0, reset_pending=False)
    assert epoch_change(**base) is None
    assert epoch_change(**{**base, "gap_s": 4.0}) is None                 # ordinary dropout / jitter
    assert epoch_change(**{**base, "reset_pending": True}) == "reconnect"
    assert epoch_change(**{**base, "frame_num": 3}) == "frame_num_reset"
    assert epoch_change(**{**base, "gap_s": 25.0}) == "long_gap"
    assert epoch_change(**{**base, "last_frame_num": -1}) is None         # first frame ever


def test_main_uses_the_rebuild_restart_not_the_in_place_restart():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[1] / "app/main.py").read_text(encoding="utf-8")
    body = src[src.index("def _restart_source"):src.index("def _watchdog")]
    assert "release_request_pad" in body and "self.pipeline.remove(src)" in body and "_add_source(" in body


# ---------------------------------------------------------------- identity fragmentation
def base(seed):
    return np.random.default_rng(seed).normal(size=512)


def view(b, seed, noise=0.3):
    v = b + noise * np.linalg.norm(b) / np.sqrt(512) * np.random.default_rng(10_000 + seed).normal(size=512)
    return v / np.linalg.norm(v)


def track(e, cam, tid, t0, secs, box, person, epoch=0, emb_every=1.0, n0=0):
    key = None
    for i in range(int(secs * 10)):
        t = t0 + i / 10
        key = e.observe(cam, "s1", epoch, tid, 1, t, box, None, now_wall=t)
        if key and person is not None and i % int(emb_every * 10) == 0:
            e.add_embedding(key, view(base(person), n0 + i), 0.8, "upper", t)
        if i % 5 == 0:
            e.step(t)
    return key


def settle(e, t):
    for k in range(20):
        e.step(t + k * 0.5)


def test_person_briefly_hidden_behind_a_monitor_is_recorded_not_merged_by_default():
    e = ReidEngine(ReidConfig())
    a = track(e, "office2", 11, T0, 5, (500, 200, 600, 500), 1)
    b = track(e, "office2", 12, T0 + 6.0, 5, (520, 205, 620, 505), 1, n0=100)     # 1.1 s hidden, same place
    settle(e, T0 + 11)
    assert e.tracklets[a].identity != e.tracklets[b].identity                       # no automatic merge
    assert e.stats["short_gap_would_link"] == 1
    assert any(x.kind == "short_gap" and x.state == "possible" for x in e.edges)
    e2 = ReidEngine(ReidConfig(short_gap_auto=True))
    a2 = track(e2, "office2", 11, T0, 5, (500, 200, 600, 500), 1)
    b2 = track(e2, "office2", 12, T0 + 6.0, 5, (520, 205, 620, 505), 1, n0=100)
    settle(e2, T0 + 11)
    assert e2.tracklets[a2].identity == e2.tracklets[b2].identity and e2.label_of(b2)["numbered"]


def test_two_similar_people_crossing_abstain():
    e = ReidEngine(ReidConfig(short_gap_auto=True))
    twin = base(5)
    near = twin + 0.05 * np.linalg.norm(twin) / np.sqrt(512) * base(6)
    for i in range(50):                                    # both visible, crossing paths
        t = T0 + i / 10
        ka = e.observe("office2", "s1", 0, 1, 1, t, (400 + 4 * i, 200, 500 + 4 * i, 500), None, now_wall=t)
        kb = e.observe("office2", "s1", 0, 2, 1, t, (800 - 4 * i, 200, 900 - 4 * i, 500), None, now_wall=t)
        if i % 10 == 0:
            e.add_embedding(ka, view(twin, i), 0.8, "upper", t)
            e.add_embedding(kb, view(near, i + 500), 0.8, "upper", t)
        e.step(t) if i % 5 == 0 else None
    # both lost at the crossing point; two new tracks appear right there
    c = track(e, "office2", 3, T0 + 6, 5, (590, 200, 690, 500), None)
    d = track(e, "office2", 4, T0 + 6, 5, (610, 200, 710, 500), None)
    for i, k in enumerate((c, d)):
        for j in range(3):
            e.add_embedding(k, view(twin if i == 0 else near, 900 + 10 * i + j), 0.8, "upper", T0 + 6.5 + j)
    settle(e, T0 + 11)
    assert e.stats["short_gap_links"] == 0 and e.stats["short_gap_abstain"] >= 1
    assert len({e.tracklets[k].identity for k in (c, d)}) == 2


def test_different_person_at_the_same_desk_later_is_not_linked():
    e = ReidEngine(ReidConfig(short_gap_auto=True, auto_reappear=True))
    a = track(e, "office2", 1, T0, 5, (500, 200, 600, 500), 1)
    b = track(e, "office2", 2, T0 + 7.5, 5, (500, 200, 600, 500), 2)              # 2.6 s later, other person
    settle(e, T0 + 13)
    assert e.tracklets[a].identity != e.tracklets[b].identity and e.stats["short_gap_links"] == 0
    c = track(e, "office2", 3, T0 + 300, 5, (500, 200, 600, 500), 3)              # much later: no short-gap
    settle(e, T0 + 306)
    assert e.tracklets[c].identity not in (e.tracklets[a].identity, e.tracklets[b].identity)


def test_tracker_fragmentation_without_reconnect_is_measured():
    e = ReidEngine(ReidConfig())
    for k in range(6):
        track(e, "office2", 100 + k, T0 + k * 2.0, 1.5, (500, 200, 600, 500), 1, n0=k * 50)
    settle(e, T0 + 20)
    lc = e.lifecycle()
    assert lc["cameras"]["office2"]["births"] == 6 and lc["closed"]["stream_reset"] == 0
    assert lc["identities"]["numbered"] == 0                        # fragments never inflate P-numbers
    assert e.stats["camera_resets"] == 0


def test_frequent_erroneous_epoch_increments_keep_the_person_recoverable():
    e = ReidEngine(ReidConfig(short_gap_auto=True))
    a = track(e, "office2", 7, T0, 5, (500, 200, 600, 500), 1)
    e.camera_reset("office2")                                      # a spurious epoch bump
    b = track(e, "office2", 7, T0 + 5.3, 5, (500, 200, 600, 500), 1, epoch=1, n0=200)
    settle(e, T0 + 11)
    assert a != b and e.tracklets[a].close_reason == "stream_reset"
    assert e.tracklets[a].identity == e.tracklets[b].identity      # recovered by evidence, not by the tracker id


def test_short_gap_never_links_simultaneous_tracks():
    e = ReidEngine(ReidConfig(short_gap_auto=True))
    a = track(e, "office2", 1, T0, 5, (500, 200, 600, 500), 1)
    b = track(e, "office2", 2, T0 + 4.0, 5, (510, 200, 610, 500), 1, n0=300)     # starts while a is still visible
    settle(e, T0 + 10)
    assert e.tracklets[a].identity != e.tracklets[b].identity


def test_uncertain_short_gap_never_feeds_the_gallery_of_the_older_identity():
    e = ReidEngine(ReidConfig())                                   # auto off: possible only
    a = track(e, "office2", 1, T0, 5, (500, 200, 600, 500), 1)
    b = track(e, "office2", 2, T0 + 6.0, 5, (510, 200, 610, 500), 1, n0=300)
    settle(e, T0 + 12)
    ident = e.identities[e.tracklets[a].identity]
    assert [t.tid for t in e.accepted_members(ident)] == [a]
    assert len(e.identity_gallery(ident)) == len(e.tracklets[a].gallery)
