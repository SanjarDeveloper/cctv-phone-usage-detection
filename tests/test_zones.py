"""Danger zones: alignment, dwell, one alert per visit, cross-camera de-duplication, storage, Telegram routing."""
import numpy as np
import pytest

from app.reid.geometry import project
from app.zones.model import Alignment, Twin, Zone, validate_twin
from app.zones.monitor import ZoneMonitor, foot_point
from app.zones.store import ZoneStore

H_TRUE = np.array([[0.004, 0.0005, -1.0], [0.0002, 0.006, -2.0], [0.00001, 0.0002, 1.0]])
IMG = [[200, 800], [2000, 820], [1900, 1200], [300, 1250]]


def twin(cams=("office1", "office2")):
    fl = project(H_TRUE, np.array(IMG, float)).tolist()
    t = Twin(zones=[Zone("z1", "Machine area", [[2, 2], [4, 2], [4, 4], [2, 4]])])
    for c in cams:
        t.alignments[c] = Alignment(c, IMG, fl).fit()
    return t


def box_at(floor_xy):
    """A person box whose bottom-centre projects to floor_xy."""
    px, py = project(np.linalg.inv(H_TRUE), [floor_xy])[0]
    return (px - 40, py - 300, px + 40, py)


def run(m, cam, tid, xy, t0, secs, fps=10, epoch=0):
    fired = []
    for i in range(int(secs * fps)):
        _, f = m.frame(cam, epoch, t0 + i / fps, [(tid, 1, box_at(xy), None)])
        fired += f
    return fired


def test_alignment_fit_and_error():
    a = twin().alignments["office1"]
    assert a.error_m is not None and a.error_m < 1e-3
    x, y = a.to_floor(IMG[0])
    assert abs(x - project(H_TRUE, [IMG[0]])[0][0]) < 1e-6
    with pytest.raises(ValueError):
        Alignment("c", IMG[:3], [[0, 0]] * 3).fit()


def test_alert_after_dwell_once_per_visit():
    m = ZoneMonitor({"dwell_s": 2.0}, twin())
    assert run(m, "office1", 7, (3, 3), 0.0, 1.5) == []                  # 1.5 s: not yet
    f = run(m, "office1", 7, (3, 3), 1.5, 3.0)
    assert len(f) == 1 and f[0]["zone"] == "Machine area" and f[0]["dwell_s"] >= 2.0
    assert run(m, "office1", 7, (3, 3), 4.5, 5.0) == []                  # still the same visit
    assert run(m, "office1", 7, (8, 8), 9.5, 5.0) == []                  # left
    assert len(run(m, "office1", 7, (3, 3), 14.5, 3.0)) == 1             # a new visit alerts again


def test_passing_the_edge_and_flicker():
    m = ZoneMonitor({"dwell_s": 2.0, "gap_s": 1.0}, twin())
    assert run(m, "office1", 1, (3, 3), 0, 1.0) + run(m, "office1", 1, (6, 6), 1.0, 2.0) == []   # walked through
    fired = []
    for i in range(40):                                                  # 0.3 s detection gaps inside
        t = 10 + i * 0.1
        if i % 7 in (3, 4, 5):
            continue
        fired += m.frame("office1", 0, t, [(2, 1, box_at((3, 3)), None)])[1]
    assert len(fired) == 1


def test_same_entry_seen_by_both_cameras_is_one_alert():
    m = ZoneMonitor({"dwell_s": 2.0}, twin())
    a = run(m, "office1", 7, (3, 3), 0, 3)
    b = run(m, "office2", 3, (3.2, 3.1), 0.2, 3)
    assert len(a) == 1 and not a[0]["duplicate"] and len(b) == 1 and b[0]["duplicate"]
    c = run(m, "office2", 9, (3.0, 3.0), 40, 3)                          # much later: a new alert
    assert len(c) == 1 and not c[0]["duplicate"]


def test_unaligned_camera_and_disabled_do_nothing():
    m = ZoneMonitor({"dwell_s": 0.5}, twin(cams=("office1",)))
    assert run(m, "office2", 1, (3, 3), 0, 3) == [] and m.stats["unaligned_frames"] > 0
    m.configure({"enabled": False})
    assert run(m, "office1", 1, (3, 3), 0, 3) == []


def test_foot_point_prefers_visible_ankles():
    k = np.zeros((17, 3)); k[15] = (100, 500, 0.9); k[16] = (120, 505, 0.9)
    assert foot_point((0, 0, 300, 900), k) == ((110.0, 505.0), False)
    assert foot_point((0, 0, 300, 900), None) == ((150.0, 900.0), True)


def test_reconnect_ends_visits_of_that_camera_only():
    m = ZoneMonitor({"dwell_s": 2.0}, twin())
    run(m, "office1", 7, (3, 3), 0, 1.5)
    run(m, "office2", 3, (3, 3), 0, 1.5)
    m.camera_reset("office1")
    assert {k[0] for k in m.visits} == {"office2"}


def test_store_versioning_validation_and_events(tmp_path):
    st = ZoneStore(str(tmp_path / "db.sqlite"), str(tmp_path / "img"))
    t = st.save(twin().to_dict(), 0, "root")
    assert t.version == 1 and st.load().zones[0].name == "Machine area"
    with pytest.raises(RuntimeError):
        st.save(twin().to_dict(), 0, "other")                            # stale editor
    with pytest.raises(ValueError):
        validate_twin({"zones": [{"id": "x", "name": "bad", "polygon": [[0, 0], [1, 1]]}]})
    eid = st.add_event({"zone_id": "z1", "zone": "Machine area", "camera": "office1", "track_id": 7, "wall": 1.0,
                        "dwell_s": 2.0, "floor": (3, 3), "approx": True, "duplicate": False})
    assert st.events(cameras={"office2"}) == [] and st.events()[0]["id"] == eid
    import sqlite3
    tables = {r[0] for r in sqlite3.connect(str(tmp_path / "db.sqlite")).execute("select name from sqlite_master")}
    assert "events" not in tables                                        # never written into phone incidents


def test_zone_alerts_use_their_own_outbox_kind(tmp_path, monkeypatch):
    from app.store import Store
    from app.telegram import Telegram
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111")
    st = Store(str(tmp_path / "ev.db"))
    tg = Telegram(st)
    assert tg.enqueue_zone(5, "⚠️ Danger zone", None) == "queued"
    rows = st.db.execute("SELECT kind, event_id FROM outbox").fetchall()
    assert [tuple(r) for r in rows] == [("zone", 5)]
    assert st.alerts_enqueued_since(0) == 0                              # phone alert limit untouched


def test_alert_path_records_snapshots_and_queues_one_telegram_message(tmp_path, monkeypatch):
    from app.store import Store
    from app.telegram import Telegram
    from app.zones import alerts
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111")
    ev_store = Store(str(tmp_path / "ev.db"))
    tg = Telegram(ev_store)
    zs = ZoneStore(str(tmp_path / "ev.db"), str(tmp_path / "img"))
    tw = twin()
    m = ZoneMonitor({"dwell_s": 2.0}, tw)
    fire = run(m, "office1", 7, (3, 3), 0, 3) + run(m, "office2", 3, (3.1, 3.0), 0.1, 3)
    for f in fire:
        f["wall"] = 1_790_000_000.0 + f["t"]
    frame = np.zeros((648, 1152, 4), np.uint8)
    res = alerts.handle(fire, "office1", frame, store=zs, twin=tw, tg=tg, cfg={}, telegram_on=True)
    assert [s for _, s in res] == ["queued", "duplicate"]
    rows = ev_store.db.execute("SELECT kind, payload FROM outbox").fetchall()
    assert len(rows) == 1 and rows[0][0] == "zone" and "Machine area" in rows[0][1]
    e = zs.event(res[0][0])
    assert e["image_path"] and (tmp_path / "img").exists() and e["delivery"] == "queued"
    f2 = run(ZoneMonitor({"dwell_s": 1}, tw), "office1", 9, (3, 3), 100, 2)
    for f in f2:
        f["wall"] = 1_790_000_100.0
    off = alerts.handle(f2, "office1", None, store=zs, twin=tw, tg=tg, cfg={"telegram_enabled": False}, telegram_on=True)
    assert [s for _, s in off] == ["off"]                                # switched off in Settings: recorded only
