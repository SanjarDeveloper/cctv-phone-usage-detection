"""Live people in the twin on an APPROXIMATE calibration: motion states from estimated positions, room clipping,
automatic pick-up of a calibration saved by another process."""
from test_zones import at, spatial, standing_kps, validated  # noqa: F401
from app.spatial.calibration import CalibrationStore
from app.spatial.service import SpatialService


def run(sp, tid, xy_fn, t0, secs, fps=10, cam="office1"):
    out = []
    for i in range(int(secs * fps)):
        t = t0 + i / fps
        foot, box = at(xy_fn(t))
        obs = sp.frame(cam, "s1", 0, i + 1, t, 1_790_000_000 + t, [(tid, 1, box, standing_kps(foot), True)], True)
        out.append((obs[0], sp.motion_state(obs[0]) if obs else None))
    return out


def test_estimated_positions_walk_and_stand(tmp_path):
    sp = spatial(tmp_path, tier="approximate")
    walk = run(sp, 1, lambda t: (2.0 + 1.0 * (t - 100.0), 3.0), 100.0, 4.0)
    assert not walk[-1][0].authoritative and walk[-1][0].world is not None
    assert walk[-1][1][0] == "walking" and walk[-1][1][1] < 0.9                 # estimated: lower confidence
    stand = run(sp, 2, lambda t: (5.0, 3.0), 200.0, 4.0)
    assert stand[-1][1][0] == "standing"
    view = sp.view([stand[-1][0]])[0]
    assert view["auth"] is False and view["state"] == "standing" and view["calib"].startswith("approximate")


def test_small_jitter_is_not_walking(tmp_path):
    sp = spatial(tmp_path, tier="approximate")
    r = run(sp, 3, lambda t: (4.0 + 0.05 * ((int(t * 10) % 2) * 2 - 1), 3.0), 300.0, 4.0)     # +-5 cm at 5 Hz
    assert r[-1][1][0] != "walking"


def test_positions_outside_the_room_are_dropped_for_approximate_only(tmp_path):
    sp = spatial(tmp_path, tier="approximate")
    sp.room = (12.0, 8.0)
    inside = run(sp, 4, lambda t: (6.0, 4.0), 400.0, 0.5)[-1][0]
    outside = run(sp, 5, lambda t: (30.0, 4.0), 400.0, 0.5)[-1][0]
    assert inside.world is not None and outside.world is None and "outside_room" in outside.reasons
    spv = spatial(tmp_path / "v", tier="validated")                    # validated tier keeps its own region rule
    spv.room = (12.0, 8.0)
    assert run(spv, 6, lambda t: (6.0, 4.0), 400.0, 0.5)[-1][0].world is not None


def test_service_reloads_a_calibration_saved_elsewhere(tmp_path):
    st = CalibrationStore(str(tmp_path / "db.sqlite"), str(tmp_path / "calib"))
    sp = SpatialService(st, 2304, 1296)
    assert sp.cals == {}
    st.save(validated("office1", "approximate", val=False), "test")
    sp.maybe_reload(1000.0)
    assert "office1" in sp.cals and sp.cals["office1"]["approximate"] is not None
    st.save(validated("office2", "approximate", val=False), "test")
    sp.maybe_reload(1001.0)                                              # inside the 5 s window: not checked yet
    assert "office2" not in sp.cals
    sp.maybe_reload(1010.0)
    assert "office2" in sp.cals


# ---------------------------------------------------------------- one figure per person, cameras shown in the twin
from types import SimpleNamespace  # noqa: E402

from app.spatial.service import drop_contained, parse_people_cameras  # noqa: E402


def test_parse_people_cameras():
    assert parse_people_cameras("all") is None and parse_people_cameras("") is None and parse_people_cameras(None) is None
    assert parse_people_cameras("office2") == {"office2"}
    assert parse_people_cameras(" Office1 , office2 ") == {"office1", "office2"}


def test_a_person_box_inside_a_larger_one_is_shown_once():
    person = SimpleNamespace(tracker_id=32, box=(1400, 305, 1576, 472))              # the person
    with_chair = SimpleNamespace(tracker_id=43, box=(1330, 308, 1574, 597))          # the same person plus the chair below him
    other = SimpleNamespace(tracker_id=1, box=(128, 613, 376, 904))
    kept = drop_contained([person, with_chair, other])
    assert {o.tracker_id for o in kept} == {32, 1}
    apart = SimpleNamespace(tracker_id=5, box=(1600, 300, 1800, 500))                # neighbours that merely touch stay separate
    assert len(drop_contained([person, apart])) == 2
