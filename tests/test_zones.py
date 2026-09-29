"""Danger zones v2 + spatial layer. SYNTHETIC geometry and people: software behaviour, not real accuracy."""
import math
import time

import numpy as np
import pytest

from app.reid.geometry import project
from app.spatial.calibration import CalibrationStore, CameraCalibration, signed_distance
from app.spatial.frames import FrameTransform, render_to_world, world_to_render
from app.spatial.observation import ground_estimate
from app.spatial.service import SpatialService
from app.zones.alerts import ZoneWorker, event_from_visit
from app.zones.engine import ZoneEngine
from app.zones.model import validate
from app.zones.store import ZoneStore

W, H = 2304, 1296
H_TRUE = np.array([[0.004, 0.0005, -1.0], [0.0002, 0.006, -2.0], [0.00001, 0.0002, 1.0]])
FIT_PX = [[200, 800], [2000, 820], [1900, 1250], [300, 1250], [1100, 700]]
VAL_PX = [[1100, 1000], [600, 1100]]
CAMS = ["office1", "office2"]


@pytest.fixture(autouse=True)
def no_real_telegram(monkeypatch):
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_EXTRA_CHAT_IDS", "TELEGRAM_API_BASE"):
        monkeypatch.delenv(k, raising=False)


def world(px):
    return project(H_TRUE, [px])[0].tolist()


def validated(cam="office1", tier="validated", val=True):
    return CameraCalibration(cam, tier, 1, FrameTransform(W, H, W, H).as_dict(), FIT_PX, [world(p) for p in FIT_PX],
                             VAL_PX if val else [], [world(p) for p in VAL_PX] if val else []).fit()


def spatial(tmp_path, cams=("office1", "office2"), tier="validated"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    st = CalibrationStore(str(tmp_path / "db.sqlite"), str(tmp_path / "calib"))
    for c in cams:
        st.save(validated(c, tier, val=tier == "validated"), "test")
    return SpatialService(st, W, H)


def standing_kps(foot_px):
    """COCO keypoints of a standing person whose ankles are at foot_px."""
    x, y = foot_px
    k = np.zeros((17, 3))
    for i, (dx, dy) in {5: (-20, -330), 6: (20, -330), 11: (-15, -180), 12: (15, -180), 13: (-12, -90), 14: (12, -90),
                        15: (-10, 0), 16: (10, 0), 0: (0, -400)}.items():
        k[i] = (x + dx, y + dy, 0.9)
    return k


def at(xy):
    """Pixel foot point + box for a person standing at world xy."""
    px = project(np.linalg.inv(H_TRUE), [xy])[0]
    return (float(px[0]), float(px[1])), (px[0] - 40, px[1] - 420, px[0] + 40, px[1] + 3)


def zoneset(**zkw):
    z = {"id": "lounge", "name": "Lounge test", "polygon": [[2, 2], [4, 2], [4, 4], [2, 4]], **zkw}
    return validate({"room": {"width_m": 12, "depth_m": 8}, "zones": [z]}, CAMS)


class Rig:
    def __init__(self, tmp_path, **zkw):
        self.sp = spatial(tmp_path)
        self.eng = ZoneEngine(zoneset(**zkw))
        self.frame = 0
        self.qual = []

    def step(self, t, people, cam="office1", det=True, kps=True, pose_ran=True, epoch=0):
        self.frame += 1
        ppl = []
        for tid, xy in people:
            if xy is None:
                continue
            foot, box = at(xy)
            ppl.append((tid, 1, box, standing_kps(foot) if kps else None, det))
        obs = self.sp.frame(cam, "s1", epoch, self.frame, t, 1_790_000_000 + t, ppl, pose_ran)
        for o in obs:
            self.qual += self.eng.observe(o, t)
        return obs


def walk(rig, tid, xy_fn, t0, secs, fps=10, **kw):
    for i in range(int(round(secs * fps))):
        t = t0 + i / fps
        rig.step(t, [(tid, xy_fn(t))], **kw)


# ---------------------------------------------------------------- frames / conversions
def test_world_render_and_image_transforms_round_trip():
    for p in [(0, 0, 0), (3.5, 2.0, 1.7), (-1, 9, 0.2)]:
        assert np.allclose(render_to_world(world_to_render(p)), p)
    assert world_to_render((1, 2, 3)) == (1.0, 3.0, -2.0)                  # Y-up, handedness preserved
    ft = FrameTransform(2560, 1440, 2304, 1296)
    assert np.allclose(ft.to_processed((2560, 1440)), (2304, 1296))
    assert np.allclose(ft.to_source(ft.to_processed((123.4, 567.8))), (123.4, 567.8))
    ftc = FrameTransform(2560, 1440, 2304, 1296, crop=(100, 50, 2000, 1200), pad=(10, 0))
    assert np.allclose(ftc.to_source(ftc.to_processed((500, 600))), (500, 600))


def test_validated_calibration_needs_independent_validation_and_reports_its_error():
    c = validated()
    assert c.status == "valid" and c.val_error_m < 1e-3 and c.monitoring_ok and len(c.region) >= 3
    assert validated(val=False).status == "invalid:need_2_validation_points"
    a = validated(tier="approximate", val=False)
    assert a.status == "approximate" and not a.monitoring_ok
    bad = CameraCalibration("c", "validated", 1, FrameTransform(W, H, W, H).as_dict(), FIT_PX, [world(p) for p in FIT_PX],
                            VAL_PX, [[w[0] + 1.0, w[1]] for w in (world(p) for p in VAL_PX)]).fit()
    assert bad.status == "invalid:validation_error"
    nan = CameraCalibration("c", "validated", 1, FrameTransform(W, H, W, H).as_dict(), [[float("nan"), 1]] * 4,
                            [[0, 0]] * 4).fit()
    assert nan.status.startswith("invalid")


# ---------------------------------------------------------------- ground evidence
def test_ground_evidence_sources():
    foot, box = at((3, 3))
    assert ground_estimate(box, standing_kps(foot), True, H).source == "ground_contact"
    k = standing_kps(foot); k[15, 2] = k[16, 2] = 0.1
    assert ground_estimate(box, k, True, H).source == "box_bottom"                  # feet hidden
    k = standing_kps(foot); k[15, 2] = 0.1
    assert ground_estimate(box, k, True, H).source == "ground_contact"              # one ankle visible
    k = standing_kps(foot); k[15, 1] -= 120; k[16, 1] -= 120; k[13, 1] -= 50; k[14, 1] -= 50   # raised feet
    assert ground_estimate(box, k, True, H).source == "ankle_uncertain"
    trunc = (box[0], box[1], box[2], H)
    assert ground_estimate(trunc, standing_kps(foot), True, H).source == "unknown"
    assert "pose_skipped" in ground_estimate(box, None, False, H).reasons
    assert "pose_missing" in ground_estimate(box, None, True, H).reasons


# ---------------------------------------------------------------- audit findings
def test_outside_time_never_counts_as_dwell(tmp_path):
    r = Rig(tmp_path, confirm_s=2.0)
    t = 0.0
    for _ in range(8):                          # 0.4 s inside, 0.7 s clearly outside, repeated
        walk(r, 7, lambda _: (3, 3), t, 0.4); t += 0.4
        walk(r, 7, lambda _: (5.5, 3.3), t, 0.7); t += 0.7
    assert r.qual == []
    walk(r, 7, lambda _: (3, 3), t, 2.3)
    assert len(r.qual) == 1                     # only continuous supported inside evidence qualifies


def test_boundary_jitter_does_not_accumulate(tmp_path):
    r = Rig(tmp_path, confirm_s=2.0, margin_m=0.2)
    walk(r, 7, lambda t: (4.02 + (0.05 if int(t * 10) % 2 else -0.05), 3.0), 0, 10)   # on the edge
    assert r.qual == []


def test_estimated_positions_never_confirm(tmp_path):
    r = Rig(tmp_path)
    walk(r, 7, lambda _: (3, 3), 0, 5, kps=False)                      # box bottom only
    assert r.qual == [] and r.eng.stats["possible_estimated"] > 0


def test_tracker_predictions_never_confirm(tmp_path):
    r = Rig(tmp_path)
    walk(r, 7, lambda _: (3, 3), 0, 5, det=False)
    assert r.qual == []


def test_one_old_observation_then_silence_never_confirms(tmp_path):
    r = Rig(tmp_path, confirm_s=1.0, min_obs=1)
    r.step(0.0, [(7, (3, 3))])
    r.eng.tick(5.0, 0)
    r.step(5.0, [(7, (3, 3))])
    assert r.qual == []


def test_stale_and_out_of_order_rejected(tmp_path):
    r = Rig(tmp_path)
    obs = r.step(1.0, [(7, (3, 3))])
    assert r.eng.observe(obs[0], 1.0 + 5) == [] and r.eng.stats["stale"] == 1
    walk(r, 7, lambda _: (3, 3), 2.0, 0.5)
    before = r.sp.stats["out_of_order"]
    r.step(1.5, [(7, (3, 3))])
    assert r.sp.stats["out_of_order"] == before + 1


def test_uncalibrated_and_approximate_cameras_do_not_monitor(tmp_path):
    sp = spatial(tmp_path, cams=("office1",), tier="approximate")
    eng = ZoneEngine(zoneset())
    for i in range(40):
        foot, box = at((3, 3))
        for o in sp.frame("office1", "s", 0, i, i / 10, i / 10, [(1, 1, box, standing_kps(foot), True)], True):
            assert not o.authoritative and o.world is not None                     # preview position only
            eng.observe(o, i / 10)
    assert eng.pending() == []
    assert sp.calibration_status("office2")["label"] == "uncalibrated"
    assert sp.calibration_status("office1")["label"] == "approximate preview only"


def test_different_people_on_two_cameras_are_never_hidden_as_duplicates(tmp_path):
    r = Rig(tmp_path)
    for i in range(30):
        t = i / 10
        r.step(t, [(7, (3, 3))], cam="office1")
        r.step(t + 0.01, [(3, (3.3, 3.2))], cam="office2")
    assert len(r.qual) == 2 and {v.key[0][0] for v in r.qual} == {"office1", "office2"}
    st = r.eng.status({"office1": True, "office2": True})[0]
    assert st["inside_observations"] == 2 and st["confirmed_people"] == 0          # observations, not people


def test_zone_edit_invalidates_candidate_credit(tmp_path):
    r = Rig(tmp_path, confirm_s=2.0)
    walk(r, 7, lambda _: (3, 3), 0, 1.5)
    r.eng.set_zoneset(zoneset(confirm_s=2.0, polygon=[[2, 2], [4.5, 2], [4.5, 4.5], [2, 4.5]], version=2))
    walk(r, 7, lambda _: (3, 3), 1.5, 0.7)
    assert r.qual == []                                                             # started again from zero


def test_exit_needs_outside_evidence_and_camera_loss_is_not_leaving(tmp_path):
    r = Rig(tmp_path, confirm_s=1.0, exit_s=1.0)
    walk(r, 7, lambda _: (3, 3), 0, 1.5)
    v = r.qual[0]
    r.eng.ack(v)
    walk(r, 7, lambda _: (5.5, 3.3), 1.5, 1.5)
    assert [x[1] for x in r.eng.take_ended()] == ["exited"]
    r2 = Rig(tmp_path / "b", confirm_s=1.0)
    walk(r2, 7, lambda _: (3, 3), 0, 1.5)
    r2.eng.ack(r2.qual[0])
    r2.eng.camera_reset("office1")
    assert [x[1] for x in r2.eng.take_ended()] == ["camera_reconnected"]
    r3 = Rig(tmp_path / "c", confirm_s=1.0)
    walk(r3, 7, lambda _: (3, 3), 0, 1.5)
    r3.eng.ack(r3.qual[0])
    r3.eng.tick(10.0, 0)
    assert [x[1] for x in r3.eng.take_ended()] == ["not_observed"]


def test_admission_before_emitted_and_retry_when_full(tmp_path):
    r = Rig(tmp_path, confirm_s=1.0)
    walk(r, 7, lambda _: (3, 3), 0, 1.5)
    w = ZoneWorker(ZoneStore(str(tmp_path / "db.sqlite"), str(tmp_path / "img")), lambda: {}, maxsize=1)
    w.q.put_nowait(("filler", {}))                                                # queue full
    v = r.eng.pending()[0]
    z = r.eng.zs.zones[0]
    assert not w.offer(("qualified", event_from_visit(v, z, None, {}), None)) and not v.emitted
    assert r.eng.pending() == [v] and w.stats["overflow"] == 1                    # still pending, retried later
    w.q.get_nowait()
    assert w.offer(("qualified", event_from_visit(v, z, None, {}), None))
    r.eng.ack(v)
    assert r.eng.pending() == []


def test_worker_persists_idempotently_keeps_metadata_on_image_failure_and_stays_dashboard_only(tmp_path):
    r = Rig(tmp_path, confirm_s=1.0)
    walk(r, 7, lambda _: (3, 3), 0, 1.5)
    st = ZoneStore(str(tmp_path / "db.sqlite"), str(tmp_path / "img"))
    w = ZoneWorker(st, lambda: {"telegram_enabled": True})                        # not approved -> dashboard
    e = event_from_visit(r.qual[0], r.eng.zs.zones[0], None, {})
    w.handle(("qualified", e, "not an image"))                                    # snapshot fails
    w.handle(("qualified", e, None))                                              # retried delivery: same row
    ev = st.events()
    assert len(ev) == 1 and ev[0]["delivery"] == "dashboard" and ev[0]["position_source"] == "ground_contact"
    assert ev[0]["zone_polygon"] == [[2, 2], [4, 2], [4, 4], [2, 4]] and w.stats["image_failed"] == 1
    w.handle(("ended", {"event_key": e["event_key"], "camera": "office1", "reason": "exited", "ended_at": 5.0}))
    assert st.events()[0]["end_reason"] == "exited"
    assert st.review(ev[0]["id"], "false_alarm", "root") and st.reviews(ev[0]["id"])[0]["review"] == "false_alarm"


def test_worker_retries_db_busy(tmp_path, monkeypatch):
    r = Rig(tmp_path, confirm_s=1.0)
    walk(r, 7, lambda _: (3, 3), 0, 1.5)
    st = ZoneStore(str(tmp_path / "db.sqlite"), str(tmp_path / "img"))
    real = st.upsert_qualified
    calls = {"n": 0}

    def busy(e):
        calls["n"] += 1
        if calls["n"] < 3:
            raise __import__("sqlite3").OperationalError("database is locked")
        return real(e)
    monkeypatch.setattr(st, "upsert_qualified", busy)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    ZoneWorker(st, lambda: {}).handle(("qualified", event_from_visit(r.qual[0], r.eng.zs.zones[0], None, {}), None))
    assert len(st.events()) == 1 and calls["n"] == 3


def test_restart_closes_open_visits_honestly(tmp_path):
    st = ZoneStore(str(tmp_path / "z.sqlite"))
    r = Rig(tmp_path, confirm_s=1.0)
    walk(r, 7, lambda _: (3, 3), 0, 1.5)
    ZoneWorker(st, lambda: {}).handle(("qualified", event_from_visit(r.qual[0], r.eng.zs.zones[0], None, {}), None))
    assert ZoneStore(str(tmp_path / "z.sqlite")).reconcile_open() == 1
    e = st.events()[0]
    assert e["end_reason"] == "restart" and e["ended_at"] is None


def test_telegram_only_with_policy_switch_and_approval(tmp_path, monkeypatch):
    from app.store import Store
    from app.telegram import Telegram
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111")
    ev = Store(str(tmp_path / "ev.db"))
    tg = Telegram(ev)
    assert tg.chat_ids == ["111"]                                                 # no inherited extra recipients
    r = Rig(tmp_path, confirm_s=1.0, notify="telegram")
    walk(r, 7, lambda _: (3, 3), 0, 1.5)
    st = ZoneStore(str(tmp_path / "ev.db"), str(tmp_path / "img"))
    e = event_from_visit(r.qual[0], r.eng.zs.zones[0], None, {})
    ZoneWorker(st, lambda: {"telegram_enabled": True}, tg).handle(("qualified", e, None))
    assert st.events()[0]["delivery"] == "dashboard"                              # not approved
    e2 = dict(e, event_key="k2")
    ZoneWorker(st, lambda: {"telegram_enabled": True, "notifications_approved": True}, tg).handle(("qualified", e2, None))
    assert [tuple(x) for x in ev.db.execute("SELECT kind FROM outbox")] == [("zone",)]


def test_polygon_validation():
    ok = {"room": {"width_m": 12, "depth_m": 8}}
    for bad in ([[20, 20], [30, 20], [30, 30], [20, 30]],             # out of room
                [[0, 0], [4, 4], [4, 0], [0, 4]],                     # self-intersecting
                [[1, 1], [2, 2], [3, 3]],                             # zero area
                [[1, 1], [float("nan"), 2], [3, 1]]):                 # nonfinite
        with pytest.raises(ValueError):
            validate({**ok, "zones": [{"id": "a", "name": "a", "polygon": bad}]}, CAMS)
    with pytest.raises(ValueError):
        validate({**ok, "zones": [{"id": "a", "name": "a", "polygon": [[1, 1], [2, 1], [2, 2]]}] * 2}, CAMS)
    with pytest.raises(ValueError):
        validate({**ok, "zones": [{"id": "a", "name": "a", "polygon": [[1, 1], [2, 1], [2, 2]], "cameras": ["x"]}]}, CAMS)
    with pytest.raises(ValueError):
        validate({**ok, "zones": [{"id": "a", "name": "a", "polygon": [[1, 1], [2, 1], [2, 2]], "confirm_s": 1e9}]}, CAMS)


def test_versions_advance_and_store_is_optimistic(tmp_path):
    st = ZoneStore(str(tmp_path / "db.sqlite"))
    body = {"room": {"width_m": 12, "depth_m": 8}, "zones": [{"id": "a", "name": "A", "polygon": [[1, 1], [3, 1], [3, 3]]}]}
    zs = st.save(body, 0, "root", CAMS)
    assert zs.zones[0].version == 1
    body["zones"][0]["polygon"] = [[1, 1], [4, 1], [4, 4]]
    zs2 = st.save(body, 1, "root", CAMS)
    assert zs2.zones[0].version == 2
    with pytest.raises(RuntimeError):
        st.save(body, 1, "other", CAMS)


def test_legacy_twin_body_migrates_without_losing_zones(tmp_path):
    import json
    import sqlite3
    db = sqlite3.connect(str(tmp_path / "db.sqlite"))
    db.execute("CREATE TABLE twin (id INTEGER PRIMARY KEY CHECK (id = 1), body TEXT NOT NULL, version INTEGER NOT NULL,"
               " updated REAL, updated_by TEXT)")
    db.execute("INSERT INTO twin VALUES (1, ?, 1, 0, 'old')", (json.dumps({"width_m": 12, "depth_m": 8, "zones": [
        {"id": "z1", "name": "Danger zone 1", "polygon": [[1.78, 2.07], [7.5, 2.07], [7.5, 5.34], [1.78, 5.34]],
         "enabled": True, "cameras": []}], "alignments": {"office1": {"img_pts": [[1, 2]], "floor_pts": [[3, 4]]}}}),))
    db.commit()
    st = ZoneStore(str(tmp_path / "db.sqlite"))
    zs = st.load(CAMS)
    assert zs.zones[0].name == "Danger zone 1" and zs.room.width_m == 12 and not zs.room.measured
    assert st.legacy_alignments()["office1"]["img_pts"] == [[1, 2]]


def test_signed_distance():
    sq = [[0, 0], [2, 0], [2, 2], [0, 2]]
    assert math.isclose(signed_distance((1, 1), sq), -1.0) and math.isclose(signed_distance((3, 1), sq), 1.0)


def test_disable_interrupts_and_blocks(tmp_path):
    r = Rig(tmp_path, confirm_s=1.0)
    walk(r, 7, lambda _: (3, 3), 0, 1.5)
    r.eng.ack(r.qual[0])
    r.eng.configure({"enabled": False})
    assert [x[1] for x in r.eng.take_ended()] == ["disabled"]
    walk(r, 8, lambda _: (3, 3), 2, 2)
    assert len(r.qual) == 1


def test_reconnect_with_reused_track_id_starts_fresh(tmp_path):
    r = Rig(tmp_path, confirm_s=2.0)
    walk(r, 7, lambda _: (3, 3), 0, 1.5)
    r.eng.camera_reset("office1")
    r.sp.camera_reset("office1")
    walk(r, 7, lambda _: (3, 3), 1.6, 1.0, epoch=1)
    assert r.qual == []                                                            # no credit carried across epochs


def test_spatial_positions_flow_even_when_zones_are_disabled(tmp_path):
    sp = spatial(tmp_path)
    foot, box = at((5, 3.5))
    obs = sp.frame("office1", "s", 0, 1, 1.0, 1.0, [(1, 1, box, standing_kps(foot), True)], True)
    v = sp.view(obs)
    assert v[0]["world"] and abs(v[0]["world"][0] - 5) < 0.05 and v[0]["auth"]


def test_repeated_short_bursts_separated_by_unobservable_gaps_restart_the_candidate(tmp_path):
    r = Rig(tmp_path, confirm_s=2.0)
    t = 0.0
    for _ in range(6):                           # 0.5 s inside, then 1.5 s with NO usable observation
        walk(r, 7, lambda _: (3, 3), t, 0.5); t += 2.0
    assert r.qual == []


# ---------------------------------------------------------------- camera-image zones (no calibration needed)
IMG_POLY = [[0.0625, 0.1111], [0.375, 0.1111], [0.375, 0.4444], [0.3125, 0.4444], [0.3125, 0.5556], [0.25, 0.5556],
            [0.25, 0.6667], [0.0, 0.6667], [0.0, 0.2222], [0.0625, 0.2222]]


def img_rig(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    st = CalibrationStore(str(tmp_path / "db.sqlite"), str(tmp_path / "calib"))      # NO calibration at all
    sp = SpatialService(st, W, H)
    zs = validate({"room": {"width_m": 12, "depth_m": 8},
                   "zones": [{"id": "img", "name": "Image zone", "polygon": IMG_POLY, "space": "image", "cameras": ["office1"]}]}, CAMS)
    return sp, ZoneEngine(zs)


def img_step(sp, eng, t, foot, cam="office1", sitting=False):
    k = standing_kps(foot)
    if sitting:
        k[13:15, 1] = k[11:13, 1]                    # thighs horizontal -> not standing geometry
    box = (foot[0] - 40, foot[1] - 420, foot[0] + 40, foot[1] + 3)
    q = []
    for o in sp.frame(cam, "s1", 0, int(t * 10), t, 1_790_000_000 + t, [(1, 1, box, k, True)], True):
        q += eng.observe(o, t)
    return q


def test_image_zone_qualifies_without_calibration_and_exits(tmp_path):
    sp, eng = img_rig(tmp_path)
    inside = (0.15 * W, 0.5 * H)
    q = []
    for i in range(25):
        q += img_step(sp, eng, i / 10, inside)
    assert len(q) == 1 and q[0].state == "inside"
    e = event_from_visit(q[0], eng.zs.zones[0], None, {})
    assert e["floor"] is None and e["image_point"] and e["space"] == "image" and e["Hinv"] is None
    for i in range(25, 50):
        img_step(sp, eng, i / 10, (0.6 * W, 0.8 * H))
    assert not eng.visits                                       # left (never emitted -> no ended event needed)
    assert eng.status({"office1": False}, {"office1": True})[0]["coverage"] == "monitoring"
    assert eng.status({"office1": False}, {"office1": False})[0]["coverage"] == "uncalibrated"


def test_image_zone_other_camera_and_non_standing_are_not_evidence(tmp_path):
    sp, eng = img_rig(tmp_path)
    inside = (0.15 * W, 0.5 * H)
    q = []
    for i in range(30):
        q += img_step(sp, eng, i / 10, inside, cam="office2")
    assert q == []
    sp2, eng2 = img_rig(tmp_path / "b")
    for i in range(30):
        q += img_step(sp2, eng2, i / 10, inside, sitting=True)
    assert q == [] and eng2.possible                            # display-only "possible entry"


def test_image_zone_validation():
    base = {"id": "i", "name": "I", "polygon": IMG_POLY, "space": "image"}
    with pytest.raises(ValueError, match="exactly one camera"):
        validate({"zones": [base]}, CAMS)
    with pytest.raises(ValueError, match="normalised"):
        validate({"zones": [{**base, "cameras": ["office1"], "polygon": [[0, 0], [2, 0], [2, 2]]}]}, CAMS)


def test_image_zone_rule_anyone_also_counts_seated_people_and_the_rule_is_validated(tmp_path):
    sp, eng = img_rig(tmp_path)
    inside = (0.15 * W, 0.5 * H)
    q = []
    for i in range(30):
        q += img_step(sp, eng, i / 10, inside, sitting=True)
    assert q == []                                                       # default rule "standing": a seated person never confirms
    zs = validate({"room": {"width_m": 12, "depth_m": 8}, "zones": [
        {"id": "img", "name": "Any", "polygon": IMG_POLY, "space": "image", "cameras": ["office1"], "rule": "anyone"}]}, CAMS)
    assert zs.zones[0].rule == "anyone"
    eng2 = ZoneEngine(zs)
    sp2, _ = img_rig(tmp_path / "c")
    q = []
    for i in range(30):
        q += img_step(sp2, eng2, i / 10, inside, sitting=True)
    assert len(q) == 1 and q[0].state == "inside"                        # "anyone": the foot point of a seated person counts
    with pytest.raises(ValueError, match="rule must be"):
        validate({"zones": [{"id": "i", "name": "I", "polygon": IMG_POLY, "space": "image", "cameras": ["office1"], "rule": "bogus"}]}, CAMS)
    old = validate({"room": {"width_m": 12, "depth_m": 8}, "zones": [
        {"id": "img", "name": "Any", "polygon": IMG_POLY, "space": "image", "cameras": ["office1"]}]}, CAMS)
    new = validate({"room": {"width_m": 12, "depth_m": 8}, "zones": [
        {"id": "img", "name": "Any", "polygon": IMG_POLY, "space": "image", "cameras": ["office1"], "rule": "anyone"}]}, CAMS, old)
    assert new.zones[0].version == old.zones[0].version + 1              # changing the rule is a new zone version
