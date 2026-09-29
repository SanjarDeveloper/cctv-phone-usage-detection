"""Incidents page: sleep + danger-zone lists, summary counts, Telegram hand-off for sleep events."""
import itertools
import sqlite3
import time

from app.posture.store import PostureStore
from app.sleep_alerts import SleepNotifier, STALE_S
from app.zones.store import ZoneStore


_ep = itertools.count(1)


def mk(store, **kw):
    a = dict(camera="office2", session="s1", track_id=1, gen=1, episode="e%d" % next(_ep), onset_at=1000.0,
             qualified_at=1010.0, supported_s=12.0, category="lying", reasons=["torso_horizontal"], quality=0.8, config={})
    a.update(kw)
    return store.create(**a)


class FakeTg:
    configured = True

    def __init__(self):
        self.sent = []

    def enqueue_sleep(self, eid, caption, path):
        self.sent.append((eid, caption, path))
        return "queued"


def test_existing_rows_become_historical_and_new_rows_are_pending(tmp_path):
    p = str(tmp_path / "db.sqlite")
    db = sqlite3.connect(p)
    db.executescript("""CREATE TABLE posture_events (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL DEFAULT 'possible_sleeping_posture',
      camera TEXT NOT NULL, session TEXT NOT NULL, track_id INTEGER NOT NULL, gen INTEGER NOT NULL, episode TEXT NOT NULL,
      onset_at REAL NOT NULL, qualified_at REAL NOT NULL, ended_at REAL, supported_s REAL NOT NULL, span_s REAL, category TEXT NOT NULL,
      reasons TEXT NOT NULL, quality REAL, config TEXT NOT NULL, image_path TEXT, review TEXT, reviewed_by TEXT, reviewed_at REAL);
      INSERT INTO posture_events(camera,session,track_id,gen,episode,onset_at,qualified_at,supported_s,category,reasons,config)
      VALUES ('office2','old',1,1,'x',1,2,12,'lying','[]','{}');""")
    db.commit(); db.close()
    st = PostureStore(p, str(tmp_path / "img"))                      # migration: the old row must never be sent
    assert st.pending_notify() == [] and st.search()["items"][0]["delivery"] == "historical"
    new = mk(st)
    assert [r["id"] for r in st.pending_notify()] == [new]


def test_notifier_sends_once_with_limits_and_stale_and_disabled(tmp_path):
    st = PostureStore(str(tmp_path / "db.sqlite"), str(tmp_path / "img"))
    tg, cfg = FakeTg(), {"telegram_enabled": True, "max_alerts_per_hour": 2, "min_gap_s": 300.0}
    n = SleepNotifier(st, lambda: cfg, tg)
    a = mk(st, qualified_at=10_000.0); st.set_image(a, "/x/a.jpg")
    assert n.tick(now=10_005.0) == 1 and tg.sent[0][0] == a and "Possible sleeping posture" in tg.sent[0][1]
    assert "asleep" in tg.sent[0][1] and "Heuristic" in tg.sent[0][1]               # never claims sleep
    assert n.tick(now=10_006.0) == 0                                                  # exactly once
    b = mk(st, qualified_at=10_100.0); st.set_image(b, "/x/b.jpg")                   # same camera inside the min gap
    n.tick(now=10_105.0)
    assert st.get(b)["delivery"] == "suppressed" and len(tg.sent) == 1
    c = mk(st, qualified_at=10_500.0, camera="office1"); st.set_image(c, "/x/c.jpg")  # other camera: not gated by the gap
    n.tick(now=10_505.0)
    assert st.get(c)["delivery"] == "queued"
    d = mk(st, qualified_at=10_900.0); st.set_image(d, "/x/d.jpg")                   # 3rd within the hour -> hourly cap
    n.tick(now=10_905.0)
    assert st.get(d)["delivery"] == "suppressed"
    e = mk(st, qualified_at=20_000.0)                                                  # no image yet: wait, then send without
    assert n.tick(now=20_002.0) == 0 and n.tick(now=20_020.0) == 1 and st.get(e)["delivery"] == "queued"
    f = mk(st, qualified_at=30_000.0); st.set_image(f, "/x/f.jpg")
    assert n.tick(now=30_000.0 + STALE_S + 5) == 1 and st.get(f)["delivery"] == "dashboard"   # too old to be worth a message
    cfg["telegram_enabled"] = False
    g = mk(st, qualified_at=40_000.0); st.set_image(g, "/x/g.jpg")
    n.tick(now=40_005.0)
    assert st.get(g)["delivery"] == "dashboard"


def test_search_filters_pages_and_camera_access(tmp_path):
    st = PostureStore(str(tmp_path / "db.sqlite"), str(tmp_path / "img"))
    ids = [mk(st, qualified_at=1000.0 + i, camera="office2" if i % 2 else "office1") for i in range(6)]
    st.review(ids[0], "not_resting", "u")
    r = st.search(limit=4)
    assert r["total"] == 6 and len(r["items"]) == 4 and r["items"][0]["id"] == ids[-1]
    assert st.search(camera="office1")["total"] == 3 and st.search(review="unreviewed")["total"] == 5
    assert st.search(review="not_resting")["total"] == 1 and st.search(cameras={"office2"})["total"] == 3
    assert st.search(cameras=set())["total"] == 0 and st.count({"office1"}) == 3 and st.count() == 6
    assert st.search(since=1003.0, until=1005.0)["total"] == 2


def test_zone_store_search(tmp_path):
    zs = ZoneStore(str(tmp_path / "db.sqlite"), str(tmp_path / "z"))
    assert zs.search()["total"] == 0 and zs.count() == 0 and zs.count({"office1"}) == 0


# ---------------------------------------------------------------- HTTP layer
import types  # noqa: E402

from test_assistant import env, login  # noqa: E402,F401  (fixture)


def with_categories(core, tmp_path):
    core.posture = types.SimpleNamespace(store=PostureStore(str(tmp_path / "p.sqlite"), str(tmp_path / "img")))
    core.zone_store = ZoneStore(str(tmp_path / "z.sqlite"), str(tmp_path / "zimg"))
    core.zones = core.spatial = types.SimpleNamespace()               # _zones() only checks they exist
    for i, cam in enumerate(("office1", "office2", "office2")):
        mk(core.posture.store, camera=cam, qualified_at=1_790_000_000.0 + i)
    return core


def test_summary_and_lists_over_http_with_camera_access(env, tmp_path):  # noqa: F811
    core = with_categories(env, tmp_path)
    c = login()
    s = c.get("/api/incidents/summary")
    assert s.status_code == 200 and s.json()["sleep"] == 3 and s.json()["zone"] == 0 and s.json()["phone"] > 0
    r = c.get("/api/incidents/sleep?limit=2").json()
    assert r["total"] == 3 and len(r["items"]) == 2 and r["items"][0]["delivery_state"] == "not_sent"
    assert c.get("/api/incidents/sleep?camera=office1").json()["total"] == 1
    assert c.get("/api/incidents/zone").json() == {"items": [], "total": 0, "offset": 0, "limit": 25}
    assert c.get("/api/incidents/216").status_code in (200, 404)         # the phone detail route still resolves
    d = c.get(f"/api/posture/events/{r['items'][0]['id']}").json()
    assert d["delivery_state"] == "not_sent"
    core.cfg["auth"] = {"camera_access": {"viewer": ["office1"]}}          # a restricted user sees only office1 everywhere
    v = login("viewer")
    assert v.get("/api/incidents/summary").json()["sleep"] == 1
    assert {i["camera"] for i in v.get("/api/incidents/sleep").json()["items"]} == {"office1"}
    assert login().get("/api/incidents/summary").json()["sleep"] == 3      # administrators are never restricted


def test_delivery_state_reflects_the_real_outbox(env, tmp_path):  # noqa: F811
    core = with_categories(env, tmp_path)
    st = core.posture.store
    eid = st.search()["items"][0]["id"]
    st.set_delivery(eid, "queued", 1.0)
    c = login()
    assert c.get("/api/incidents/sleep").json()["items"][0]["delivery_state"] == "pending"      # queued, not yet sent
    core.store.outbox_add(eid, ["1"], "sleep", 1, {"caption": "x", "photo": ""})
    row = core.store.outbox_next(time.time() + 5)
    core.store.outbox_done(row["id"], 7)
    assert c.get("/api/incidents/sleep").json()["items"][0]["delivery_state"] == "delivered"
