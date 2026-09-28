"""Same-day re-identification: pure logic with SYNTHETIC embeddings and trajectories (docs/REID.md §9)."""
import numpy as np
import pytest

from app.reid import geometry as G
from app.reid.engine import ReidConfig, ReidEngine, local_day
from app.reid.quality import assess

T0 = 1_790_000_000.0            # a fixed wall time (2026, daytime in Tashkent)
RNG = np.random.default_rng(7)


def person_vec(seed, dim=512):
    return np.random.default_rng(seed).normal(size=dim)


def view(base, noise=0.35, seed=None):
    r = np.random.default_rng(None if seed is None else 1_000_000 + seed)     # never a person seed
    v = base + noise * np.linalg.norm(base) / np.sqrt(len(base)) * r.normal(size=len(base))
    return v / np.linalg.norm(v)


def eng(**kw):
    return ReidEngine(ReidConfig(**{"sync_measured": True, **kw}), geometry_ok=lambda cam: True)


def walk(e, cam, tracker_id, xy_fn, t0, secs, fps=10, session="s1", gen=1, offset=0.0, box=(100, 100, 200, 400)):
    tid = None
    for i in range(int(secs * fps)):
        t = t0 + i / fps
        tid = e.observe(cam, session, 0, tracker_id, gen, t + offset, box, floor_xy=xy_fn(t), now_wall=t + offset)
        if i % fps == 0:
            e.step(t)
    return tid


def line(x0, y0, vx, vy, t0):
    return lambda t: (x0 + vx * (t - t0), y0 + vy * (t - t0))


def feed(e, tid, base, n=4, q=0.8, posture="full", t=T0, seed0=0):
    for i in range(n):
        e.add_embedding(tid, view(base, seed=seed0 + i), q, posture, t + i * 0.3)


# ------------------------------------------------------------ geometry
def test_homography_fit_and_held_out_error():
    H_true = np.array([[0.004, 0.0005, -1.0], [0.0002, 0.006, -2.0], [0.00001, 0.0002, 1.0]])
    img = np.array([[200, 800], [2000, 820], [1900, 1200], [300, 1250], [1100, 900], [700, 1100]], float)
    floor = G.project(H_true, img)
    cal = G.Calibration("office1", 1, img[:4].tolist(), floor[:4].tolist(), img[4:].tolist(), floor[4:].tolist()).fit()
    assert cal.status == "valid" and max(cal.holdout_error_m) < 1e-6
    bad = floor.copy()
    bad[4] += [0.9, 0]                                             # a held-out point 0.9 m off -> invalid fit
    cal2 = G.Calibration("office1", 2, img[:4].tolist(), floor[:4].tolist(), img[4:].tolist(), bad[4:].tolist()).fit()
    assert cal2.status == "invalid_fit" and not cal2.usable
    assert G.Calibration("office1", 3, img[:4].tolist(), floor[:4].tolist()).fit().status == "unvalidated"


def test_camera_movement_invalidates_geometry():
    yy, xx = np.mgrid[0:540, 0:960]
    scene = ((xx // 60 + yy // 45) % 2) * 120.0 + (xx > 500) * 60
    cal = G.Calibration("office2", 1, [[0, 0], [1, 0], [1, 1], [0, 1]], [[0, 0], [1, 0], [1, 1], [0, 1]],
                        [[0.5, 0.5], [0.2, 0.8]], [[0.5, 0.5], [0.2, 0.8]], frame_size=(1, 1)).fit()
    h = G.CalibrationHealth(cal, G.structure_signature(scene))
    assert h.check(scene * 0.7 + 20) == "valid" and h.geometry_ok       # lighting change only
    moved = np.roll(scene, (40, 90), axis=(0, 1))
    assert h.check(moved) == "moved" and not h.geometry_ok
    assert h.check(scene) == "moved"                                    # sticky until recalibrated


def test_seated_box_bottom_is_never_a_ground_point():
    kps = np.zeros((17, 3))
    kps[5:7] = [[150, 150, 0.9], [170, 150, 0.9]]                      # shoulders only (seated behind a desk)
    assert G.ground_point((100, 100, 220, 400), kps, 0.4, 1296) is None
    kps[15:17] = [[150, 390, 0.8], [175, 392, 0.8]]
    assert G.ground_point((100, 100, 220, 400), kps, 0.4, 1296) == (162.5, 392.0)
    assert G.ground_point((100, 100, 220, 1296), kps, 0.4, 1296) is None   # truncated at the frame edge


def test_quality_separates_seated_partial_from_walking():
    full = np.zeros((17, 3)); full[:, 2] = 0.9
    seated = np.zeros((17, 3)); seated[5:13, 2] = 0.9; seated[5:13, 2][2:] = 0.0
    qw = assess((500, 200, 620, 560), 2304, 1296, full, track_age_s=2)
    qs = assess((500, 300, 620, 420), 2304, 1296, seated, track_age_s=2, others=[(540, 300, 650, 430)])
    assert qw.posture == "full" and qs.posture == "upper" and qw.score > 2 * qs.score


# ------------------------------------------------------------ A. simultaneous overlap
def test_same_person_across_two_cameras_gets_one_identity():
    e = eng()
    path = line(2.0, 3.0, 0.8, 0.1, T0)
    a = walk(e, "office1", 7, path, T0, 4)
    b = walk(e, "office2", 3, lambda t: (path(t)[0] + 0.1, path(t)[1] - 0.1), T0, 4)
    e.step(T0 + 4)
    la, lb = e.label_of(a), e.label_of(b)
    assert la["pid"] == lb["pid"] and lb["state"] == "confirmed" and la["state"] == "confirmed" and la["shared"]
    assert e.stats["overlap_links"] == 1


def test_interleaved_observations_link_after_confirmation():
    e = eng()
    path = line(1.0, 1.0, 0.5, 0.0, T0)
    ta = tb = None
    for i in range(40):
        t = T0 + i / 10
        ta = e.observe("office1", "s1", 0, 1, 1, t, (0, 0, 1, 1), path(t), now_wall=t)
        tb = e.observe("office2", "s1", 0, 9, 1, t + 0.03, (0, 0, 1, 1), path(t), now_wall=t + 0.03)
        if i % 5 == 0:
            e.step(t)
    e.step(T0 + 4)
    assert e.label_of(ta)["pid"] == e.label_of(tb)["pid"]


def _interleave(e, specs, secs=4.0, fps=10):
    """specs: [(camera, tracker_id, path_fn)] observed at the same times."""
    ids = {}
    for i in range(int(secs * fps)):
        t = T0 + i / fps
        for cam, k, fn in specs:
            ids[(cam, k)] = e.observe(cam, "s1", 0, k, 1, t, (0, 0, 1, 1), fn(t), now_wall=t)
        if i % 5 == 0:
            e.step(t)
    e.step(T0 + secs)
    return ids


def test_two_people_in_the_overlap_stay_one_to_one():
    e = eng()
    p1, p2 = line(1, 1, 0.5, 0, T0), line(1, 4, 0.5, 0, T0)          # 3 m apart
    ids = _interleave(e, [("office1", 1, p1), ("office1", 2, p2), ("office2", 5, p1), ("office2", 6, p2)])
    L = {k: e.label_of(v)["pid"] for k, v in ids.items()}
    assert L[("office1", 1)] == L[("office2", 5)] != L[("office1", 2)] == L[("office2", 6)]


def test_close_crossing_people_abstain_as_possible():
    e = eng()
    p1, p2 = line(1, 1.0, 0.5, 0, T0), line(1, 1.4, 0.5, 0, T0)      # 0.4 m apart: both within accept distance
    ids = _interleave(e, [("office1", 1, p1), ("office1", 2, p2), ("office2", 5, p1)])
    assert e.label_of(ids[("office2", 5)])["pid"] not in (e.label_of(ids[("office1", 1)])["pid"],
                                                         e.label_of(ids[("office1", 2)])["pid"])
    assert e.label_of(ids[("office2", 5)])["possible"]                  # recorded, not merged


def test_appearance_contradiction_blocks_geometric_link():
    e = eng()
    p = line(1, 1, 0.5, 0, T0)
    ids = {}
    for i in range(50):
        t = T0 + i / 10
        ids["a"] = e.observe("office1", "s1", 0, 1, 1, t, (0, 0, 1, 1), p(t), now_wall=t)
        ids["b"] = e.observe("office2", "s1", 0, 5, 1, t, (0, 0, 1, 1), p(t), now_wall=t)
        if i == 12:                                   # both appearances known BEFORE geometry can confirm
            feed(e, ids["a"], person_vec(1), t=t)
            feed(e, ids["b"], person_vec(2), t=t, seed0=40)
        if i % 5 == 0:
            e.step(t)
    e.step(T0 + 5)
    assert e.label_of(ids["a"])["pid"] != e.label_of(ids["b"])["pid"]
    assert e.stats["contradictions"] >= 1 and e.label_of(ids["b"])["possible"]

def test_no_geometry_means_no_automatic_overlap_link():
    e = ReidEngine(ReidConfig(sync_measured=True), geometry_ok=lambda cam: cam != "office2")   # office2 moved / uncalibrated
    p = line(1, 1, 0.5, 0, T0)
    ids = _interleave(e, [("office1", 1, p), ("office2", 5, p)])
    assert e.label_of(ids[("office1", 1)])["pid"] != e.label_of(ids[("office2", 5)])["pid"]


def test_clock_offset_is_applied_before_pairing():
    e = eng(camera_offset_s={"office2": 0.8})       # office2 frames arrive 0.8 s later than they were captured
    p = line(1, 1, 1.0, 0, T0)
    ids = {}
    for i in range(40):
        t = T0 + i / 10
        ids["a"] = e.observe("office1", "s1", 0, 1, 1, t, (0, 0, 1, 1), p(t), now_wall=t)
        ids["b"] = e.observe("office2", "s1", 0, 5, 1, t + 0.8, (0, 0, 1, 1), p(t), now_wall=t + 0.8)
        if i % 5 == 0:
            e.step(t)
    e.step(T0 + 5)
    assert e.label_of(ids["a"])["pid"] == e.label_of(ids["b"])["pid"]
    # without the offset the same walk (1 m/s) disagrees by 0.8 m -> no link
    e2 = eng()
    for i in range(40):
        t = T0 + i / 10
        a = e2.observe("office1", "s1", 0, 1, 1, t, (0, 0, 1, 1), p(t), now_wall=t)
        b = e2.observe("office2", "s1", 0, 5, 1, t + 0.8, (0, 0, 1, 1), p(t), now_wall=t + 0.8)
        if i % 5 == 0:
            e2.step(t)
    e2.step(T0 + 5)
    assert e2.label_of(a)["pid"] != e2.label_of(b)["pid"]


def test_stale_observations_and_clock_jumps():
    e = eng()
    assert e.observe("office1", "s1", 0, 1, 1, T0, (0, 0, 1, 1), (1, 1), now_wall=T0 + 5) is None
    e.observe("office1", "s1", 0, 1, 1, T0, (0, 0, 1, 1), (1, 1), now_wall=T0)
    e.observe("office1", "s1", 0, 1, 1, T0 - 10, (0, 0, 1, 1), (1, 1), now_wall=T0 - 10)
    assert e.stats["stale_obs"] == 1 and e.stats["clock_jumps"] == 1


# ------------------------------------------------------------ identity model / conflicts
def test_simultaneous_same_camera_tracks_are_never_one_person():
    e = eng()
    a = walk(e, "office1", 1, line(1, 1, 0, 0, T0), T0, 3)
    b = walk(e, "office1", 2, line(5, 5, 0, 0, T0), T0, 3)
    ia = e.identities[e.tracklets[a].identity]
    assert e.contradiction(e.tracklets[b], ia) == "simultaneous_same_camera"


def test_tracker_id_reuse_and_pipeline_restart_are_new_tracklets():
    e = eng()
    a = walk(e, "office1", 4, line(1, 1, 0, 0, T0), T0, 2, gen=1)
    b = walk(e, "office1", 4, line(1, 1, 0, 0, T0 + 30), T0 + 30, 2, gen=2)          # id reused
    c = walk(e, "office1", 4, line(1, 1, 0, 0, T0 + 60), T0 + 60, 2, session="s2")  # new process
    assert len({a, b, c}) == 3 and len({e.tracklets[x].identity for x in (a, b, c)}) == 3


def test_stale_embedding_for_closed_tracklet_is_rejected():
    e = eng()
    a = walk(e, "office1", 1, line(1, 1, 0, 0, T0), T0, 2)
    e.step(T0 + 60)                                                    # expired
    assert not e.add_embedding(a, person_vec(1), 0.9, "full", T0 + 1)
    assert e.stats["stale_embeddings"] == 1


def test_duplicate_detection_is_not_a_new_identity():
    e = eng()
    for i in range(20):
        t = T0 + i / 10
        e.observe("office1", "s1", 0, 1, 1, t, (100, 100, 200, 400), None, now_wall=t)
        if i >= 5:
            e.observe("office1", "s1", 0, 2, 1, t, (102, 101, 201, 402), None, now_wall=t)
        e.step(t)
    e.step(T0 + 2.5)
    assert e.stats["duplicates"] >= 1 and len(e.identities) == 1


# ------------------------------------------------------------ B. same-day reappearance
def _leave_and_return(e, base_a, base_b, gap_s, cam_b="office2"):
    a = walk(e, "office1", 1, line(1, 1, 0.2, 0, T0), T0, 3)
    feed(e, a, base_a, t=T0)
    e.step(T0 + 3 + 10)                                                # a closed
    t1 = T0 + 3 + gap_s
    b = walk(e, cam_b, 9, line(8, 1, -0.2, 0, t1), t1, 3)
    feed(e, b, base_b, t=t1, seed0=100)
    e.step(t1 + 3.5)
    return a, b


def test_short_reappearance_is_possible_only_until_calibrated():
    e = eng()
    a, b = _leave_and_return(e, person_vec(1), person_vec(1), 60)
    assert e.label_of(b)["pid"] != e.label_of(a)["pid"] and e.label_of(a)["pid"] in e.label_of(b)["possible"]


def test_reappearance_links_when_enabled_and_is_stricter_after_long_absence():
    e = eng(auto_reappear=True)
    a, b = _leave_and_return(e, person_vec(1), person_vec(1), 60)
    assert e.label_of(b)["pid"] == e.label_of(a)["pid"] and e.stats["reappear_links"] == 1
    base = person_vec(1)
    e2 = eng(auto_reappear=True, reappear_per_hour=0.5)                # 3 h absence -> threshold capped high
    a2, b2 = _leave_and_return(e2, base, base + 0.9 * person_vec(5), 3 * 3600)
    assert e2.label_of(b2)["pid"] != e2.label_of(a2)["pid"]


def test_similar_clothes_different_people_are_not_merged():
    e = eng(auto_reappear=True)
    base = person_vec(1)
    a = walk(e, "office1", 1, line(1, 1, 0, 0, T0), T0, 3)
    feed(e, a, base)
    b = walk(e, "office1", 2, line(9, 9, 0, 0, T0 + 20), T0 + 20, 3)
    feed(e, b, base + 0.15 * person_vec(2), t=T0 + 20, seed0=50)       # a near-twin outfit
    e.step(T0 + 40)
    c = walk(e, "office2", 3, line(5, 5, 0, 0, T0 + 60), T0 + 60, 3)
    feed(e, c, base, t=T0 + 60, seed0=90)
    e.step(T0 + 64)
    # two similar candidates -> not separated -> never an automatic link
    assert e.label_of(c)["pid"] not in (e.label_of(a)["pid"], e.label_of(b)["pid"])


def test_implausible_travel_is_rejected():
    e = eng(auto_reappear=True)
    a = walk(e, "office1", 1, line(0, 0, 0, 0, T0), T0, 3)
    feed(e, a, person_vec(1))
    e.step(T0 + 9)
    b = walk(e, "office2", 2, line(40, 0, 0, 0, T0 + 9), T0 + 9, 3)    # 40 m in ~6 s
    feed(e, b, person_vec(1), t=T0 + 9, seed0=30)
    e.step(T0 + 13)
    assert e.label_of(b)["pid"] != e.label_of(a)["pid"]


def test_possible_match_does_not_contaminate_the_gallery():
    e = eng()
    a, b = _leave_and_return(e, person_vec(1), person_vec(1), 60)
    ident_a = e.identities[e.tracklets[a].identity]
    assert [t.tid for t in e.accepted_members(ident_a)] == [a]
    assert len(e.identity_gallery(ident_a)) == len(e.tracklets[a].gallery)


# ------------------------------------------------------------ review: confirm / reject / merge / split
def test_confirm_then_split_is_reversible_and_audited():
    e = eng()
    a, b = _leave_and_return(e, person_vec(1), person_vec(1), 60)
    pe = next(x for x in e.edges if x.tracklet == b and x.state == "possible")
    e.confirm(pe.id, actor="root")
    assert e.label_of(b)["pid"] == e.label_of(a)["pid"] and e.label_of(b)["state"] == "manually_corrected"
    assert pe.superseded and not e.label_of(b)["possible"]            # the review item is resolved
    e.split(b, actor="root")
    assert e.label_of(b)["pid"] != e.label_of(a)["pid"]
    assert [x["action"] for x in e.audit] == ["confirm", "split"]
    assert any(x.state == "split" for x in e.edges) and all(x.id for x in e.edges)   # history kept


def test_reject_prevents_future_automatic_relink():
    e = eng(auto_reappear=True)
    a, b = _leave_and_return(e, person_vec(1), person_vec(1), 60)
    link = next(x for x in e.edges if x.tracklet == b and x.state == "system")
    e.reject(link.id, actor="root")
    assert e.label_of(b)["pid"] != e.label_of(a)["pid"]
    e.step(T0 + 500)
    assert e.label_of(b)["pid"] != e.label_of(a)["pid"]


def test_manual_merge_refuses_contradictions():
    e = eng()
    a = walk(e, "office1", 1, line(1, 1, 0, 0, T0), T0, 3)
    b = walk(e, "office1", 2, line(6, 6, 0, 0, T0), T0, 3)             # same camera, same time
    with pytest.raises(ValueError):
        e.merge(e.tracklets[a].identity, e.tracklets[b].identity, actor="root")


# ------------------------------------------------------------ midnight
def test_midnight_starts_a_new_namespace_without_linking():
    from datetime import datetime, timedelta, timezone
    tz = timezone(timedelta(hours=5))
    t_mid = datetime(2026, 9, 26, 0, 0, tzinfo=tz).timestamp()
    e = eng(auto_reappear=True)
    a = walk(e, "office1", 1, line(1, 1, 0, 0, t_mid - 3), t_mid - 3, 6)       # crosses midnight
    days = sorted({t.day for t in e.tracklets.values()})
    assert days == ["2026-09-25", "2026-09-26"]
    labels = {t.day: e._ensure_label(e.identities[t.identity]) for t in sorted(e.tracklets.values(), key=lambda x: x.first_t) if t.identity}
    assert labels.get("2026-09-26") == "P-0001"                          # new daily label space
    today = [t for t in e.tracklets.values() if t.day == "2026-09-26"][0]
    ident_old = next(i for i in e.identities.values() if i.day == "2026-09-25")
    assert e.contradiction(today, ident_old) == "different_day"
    assert local_day(t_mid - 1, 5) == "2026-09-25" and a is not None


def test_overload_and_failure_never_raise_into_the_caller():
    e = eng()
    assert e.add_embedding("missing", person_vec(1), 0.9, "full", T0) is False
    assert e.label_of("missing") is None and e.label_of(None) is None
