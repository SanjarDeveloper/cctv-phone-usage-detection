"""Global identity (docs/REID.md) - release scenarios with SYNTHETIC embeddings. None of this measures real accuracy."""
import ast
import json
import pathlib
import subprocess
import sys
import time

import numpy as np
import pytest

from app.reid.engine import ReidConfig, ReidEngine, local_day
from app.reid.worker import CropJob, EmbedQueue, ModelEval, Worker

ROOT = pathlib.Path(__file__).resolve().parents[1]
T0 = 1_790_000_000.0


def base(seed, dim=512):
    return np.random.default_rng(seed).normal(size=dim)


def view(b, noise=0.3, seed=0):
    r = np.random.default_rng(10_000_000 + seed)
    v = b + noise * np.linalg.norm(b) / np.sqrt(len(b)) * r.normal(size=len(b))
    return v / np.linalg.norm(v)


def eng(**kw):
    return ReidEngine(ReidConfig(**kw))                       # no geometry, no time alignment: appearance only


def see(e, cam, tracker_id, t, box=(100, 100, 200, 400), epoch=0, gen=1, session="s1"):
    return e.observe(cam, session, epoch, tracker_id, gen, t, box, None, now_wall=t)


def run_pair(e, people, secs=12, emb_every=1.0, noise=0.3, t0=T0):
    """people: [(camera, tracker_id, person_seed, box)] all visible simultaneously; embeddings ~1/s each."""
    ids, n = {}, 0
    for i in range(int(secs * 10)):
        t = t0 + i / 10
        for cam, k, seed, box in people:
            ids[(cam, k)] = see(e, cam, k, t, box)
        if i % int(emb_every * 10) == 0:
            for cam, k, seed, box in people:
                n += 1
                e.add_embedding(ids[(cam, k)], view(base(seed), noise, seed=n), 0.8, "upper", t)
        if i % 5 == 0:
            e.step(t)
    e.step(t0 + secs)
    return ids


# ---------------------------------------------------------------- cross-camera, appearance only
def test_one_person_in_both_cameras_is_a_possible_match_until_auto_confirm_is_enabled():
    e = eng()
    ids = run_pair(e, [("office1", 7, 1, (100, 100, 200, 400)), ("office2", 3, 1, (900, 100, 1000, 400))])
    a, b = e.label_of(ids[("office1", 7)]), e.label_of(ids[("office2", 3)])
    assert a["pid"] != b["pid"]                                       # never merged by default
    assert a["state"] == b["state"] == "possible_match" and b["pid"] in a["possible"]
    e2 = eng(appearance_auto_confirm=True, app_confirm=0.7)
    ids2 = run_pair(e2, [("office1", 7, 1, (100, 100, 200, 400)), ("office2", 3, 1, (900, 100, 1000, 400))])
    a2, b2 = e2.label_of(ids2[("office1", 7)]), e2.label_of(ids2[("office2", 3)])
    assert a2["pid"] == b2["pid"] and a2["state"] == b2["state"] == "confirmed"
    edge = [x for x in e2.edges if x.kind == "appearance" and x.state == "system"][0]
    assert edge.components["updates"] >= 6 and edge.components["geometry"] == "unavailable"


def test_single_frame_evidence_is_never_enough():
    e = eng(appearance_auto_confirm=True, app_confirm=0.5)
    ids = run_pair(e, [("office1", 7, 1, (100, 100, 200, 400)), ("office2", 3, 1, (900, 100, 1000, 400))], secs=4)
    assert e.label_of(ids[("office1", 7)])["pid"] != e.label_of(ids[("office2", 3)])["pid"]   # < app_steps updates


def test_two_similarly_dressed_people_are_not_matched():
    e = eng(appearance_auto_confirm=True, app_confirm=0.6)
    twin = base(5)
    near = twin + 0.05 * np.linalg.norm(twin) / np.sqrt(512) * base(6)                 # nearly identical clothes
    people = [("office1", 1, None, (100, 100, 200, 400)), ("office1", 2, None, (400, 100, 500, 400)),
              ("office2", 3, None, (900, 100, 1000, 400)), ("office2", 4, None, (1300, 100, 1400, 400))]
    vecs = {("office1", 1): twin, ("office1", 2): near, ("office2", 3): twin, ("office2", 4): near}
    ids, n = {}, 0
    for i in range(150):
        t = T0 + i / 10
        for cam, k, _, box in people:
            ids[(cam, k)] = see(e, cam, k, t, box)
        if i % 10 == 0:
            for cam, k, _, _ in people:
                n += 1
                e.add_embedding(ids[(cam, k)], view(vecs[(cam, k)], 0.3, seed=n), 0.8, "upper", t)
        if i % 5 == 0:
            e.step(t)
    labels = {k: e.label_of(v)["pid"] for k, v in ids.items()}
    assert len(set(labels.values())) == 4 and e.stats["appearance_links"] == 0      # no margin -> abstain


def test_different_people_at_the_same_position_at_different_times_do_not_link():
    e = eng(auto_reappear=True)
    a = run_pair(e, [("office2", 1, 11, (500, 100, 600, 400))], secs=8)
    e.step(T0 + 20)                                                   # closed
    b = run_pair(e, [("office2", 2, 12, (500, 100, 600, 400))], secs=8, t0=T0 + 30)
    assert e.label_of(b[("office2", 2)])["pid"] != e.label_of(a[("office2", 1)])["pid"] if e.label_of(a[("office2", 1)]) else True
    assert e.stats["reappear_links"] == 0


def test_same_camera_reentry_is_possible_and_long_absence_can_stay_unmatched():
    e = eng()
    a = run_pair(e, [("office1", 1, 21, (100, 100, 200, 400))], secs=8)
    e.step(T0 + 30)
    b = run_pair(e, [("office1", 9, 21, (100, 100, 200, 400))], secs=8, t0=T0 + 60)
    lb = e.label_of(b[("office1", 9)])
    assert lb["state"] == "possible_match" and lb["possible"]         # re-entry recognised, not auto-merged


# ---------------------------------------------------------------- hard constraints
def test_simultaneous_same_camera_people_can_never_share_an_id():
    e = eng(appearance_auto_confirm=True, app_confirm=0.6)
    # person 1 on office1 as TWO simultaneous tracks (tracker fragment) + office2: must not create a shared id with both
    ids = run_pair(e, [("office1", 1, 31, (100, 100, 200, 400)), ("office1", 2, 31, (600, 100, 700, 400)),
                       ("office2", 3, 31, (900, 100, 1000, 400))])
    pids = [e.label_of(ids[k])["pid"] for k in (("office1", 1), ("office1", 2))]
    assert pids[0] != pids[1]
    for ident in e.identities.values():
        cams = [e.tracklets[t].camera for t in ident.tracklets]
        assert cams.count("office1") <= 1


def test_weak_transitive_chain_does_not_merge_a_group():
    e = eng()
    ids = run_pair(e, [("office1", 1, 41, (100, 100, 200, 400)), ("office2", 2, 41, (900, 100, 1000, 400))])
    e.step(T0 + 30)
    ids2 = run_pair(e, [("office1", 5, 41, (100, 100, 200, 400))], secs=8, t0=T0 + 60)
    a, b, c = (e.label_of(x) for x in (ids[("office1", 1)], ids[("office2", 2)], ids2[("office1", 5)]))
    assert len({a["pid"], b["pid"], c["pid"]}) == 3                  # possible relations only, no transitive merge


def test_duplicate_detections_are_not_two_people():
    e = eng()
    for i in range(30):
        t = T0 + i / 10
        see(e, "office1", 1, t, (100, 100, 200, 400))
        if i >= 3:
            see(e, "office1", 2, t, (101, 101, 201, 401))
        e.step(t)
    assert len(e.identities) == 1 and e.stats["duplicates"] == 1


# ---------------------------------------------------------------- lifecycle
def test_reconnect_closes_tracklets_and_delayed_embeddings_cannot_reach_the_new_stream():
    e = eng()
    ids = run_pair(e, [("office1", 7, 51, (100, 100, 200, 400))], secs=4)
    old = ids[("office1", 7)]
    e.camera_reset("office1")
    assert e.tracklets[old].closed
    assert not e.add_embedding(old, view(base(51)), 0.8, "upper", T0 + 4.1)           # late result rejected
    new = see(e, "office1", 7, T0 + 4.2, epoch=1)                                     # same tracker id, new epoch
    assert new != old and new.split("|")[3] == "1"
    assert see(e, "office1", 7, T0 + 4.3, epoch=0) is None                            # old-epoch sighting refused


def test_reused_tracker_id_with_new_generation_is_a_new_tracklet():
    e = eng()
    a = see(e, "office1", 7, T0, gen=1)
    b = see(e, "office1", 7, T0 + 20, gen=2)
    assert a != b


def test_out_of_order_observation_is_ignored():
    e = eng()
    a = see(e, "office1", 7, T0 + 2)
    see(e, "office1", 7, T0 + 1)
    assert e.tracklets[a].last_t == T0 + 2


def test_day_boundary_uses_asia_tashkent_not_the_host_timezone():
    midnight_utc = 1_790_622_000.0                     # 2026-09-28 19:00:00 UTC = 2026-09-29 00:00 in Tashkent
    assert local_day(midnight_utc - 1) == "2026-09-28" and local_day(midnight_utc) == "2026-09-29"
    e = eng()
    a = see(e, "office1", 1, midnight_utc - 1)
    b = see(e, "office1", 2, midnight_utc + 1)
    assert a.startswith("2026-09-28|") and b.startswith("2026-09-29|")
    for i in range(20):
        see(e, "office1", 1, midnight_utc - 1 + i * 0.01)
        see(e, "office1", 2, midnight_utc + 1 + i * 0.1)
    e.step(midnight_utc + 3)
    labels = {t.day: e._ensure_label(e.identities[t.identity]) for t in sorted(e.tracklets.values(), key=lambda x: x.first_t) if t.identity}
    assert labels.get("2026-09-29") == "P-0001"                     # a new daily label space                     # a new daily label space


# ---------------------------------------------------------------- queue / worker / service failures
def job(tid, cam, t=0.0):
    return CropJob(tid, cam, t, np.zeros((64, 32, 3), np.uint8), 0.8, "upper")


def test_queue_replaces_stale_work_is_bounded_and_drops_old_jobs():
    clk = [100.0]
    q = EmbedQueue(max_pending=3, max_per_s=100, max_job_age_s=2.0, clock=lambda: clk[0])
    q.offer(job("a", "office1"))
    q.offer(job("a", "office1"))
    assert q.stats["replaced"] == 1 and len(q) == 1
    for k in "bcde":
        q.offer(job(k, "office2"))
    assert len(q) == 3 and q.stats["dropped_full"] == 2
    clk[0] += 2.5
    assert q.take(4) == [] and q.stats["dropped_stale"] == 3


def test_worker_crash_opens_breaker_and_nothing_raises():
    q = EmbedQueue(max_per_s=100)
    e = eng()
    from app.reid.embedder import HttpEmbedder
    dead = HttpEmbedder("http://127.0.0.1:9/embed", None, timeout=0.2)               # nothing listens there
    w = Worker(q, dead, e, breaker_after=2, breaker_open_s=60)
    for i in range(3):
        q.offer(job(f"x{i}", "office1"))
        w.run_once()
    assert not w.healthy and w.opened == 1


def test_embedder_returning_a_wrong_batch_is_a_failure_not_a_misassignment():
    q = EmbedQueue(max_per_s=100)
    e = eng()
    tid = see(e, "office1", 1, T0)
    w = Worker(q, lambda b: np.ones((1, 512), np.float32), e)
    q.offer(job(tid, "office1", T0))
    q.offer(job("other", "office2", T0))
    w.run_once()
    assert q.stats["failed"] == 2 and not e.tracklets[tid].gallery


def test_service_refuses_a_corrupted_or_missing_model(tmp_path):
    m = tmp_path / "model.onnx"
    m.write_bytes(b"not a model")
    k = tmp_path / "key"
    k.write_text("secret")
    r = subprocess.run([sys.executable, str(ROOT / "reid/reid_service.py"), "--model", str(m), "--key-file", str(k),
                        "--expect-sha256", "0" * 64, "--port", "0"], capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and "checksum mismatch" in (r.stderr + r.stdout)
    r2 = subprocess.run([sys.executable, str(ROOT / "reid/reid_service.py"), "--model", str(tmp_path / "missing.onnx"),
                         "--key-file", str(k), "--port", "0"], capture_output=True, text=True, timeout=60)
    assert r2.returncode != 0


def test_encoder_comparison_separates_models_on_identical_crops():
    e = eng()
    ev = ModelEval(e, pos_gap_s=1.0)
    good, bad = {}, {}
    rng = np.random.default_rng(3)
    for p in range(6):
        good[p], bad[p] = base(100 + p), base(200 + p)
    for i in range(80):
        t = T0 + i / 10
        for p in range(6):
            tid = see(e, "office1", p, t, (100 * p, 100, 100 * p + 80, 400))
            if i % 10 == 0:
                ev.add(tid, "office1", t, view(good[p], 0.3, seed=i * 10 + p),
                       view(bad[p] * 0.2 + rng.normal(size=512), 1.5, seed=i * 10 + p + 5000))
    r = ev.report()
    assert r["primary"]["enough_data"] and r["primary"]["auc"] > r["secondary"]["auc"]
    assert "not identity accuracy" in r["what"]


# ---------------------------------------------------------------- permissions + API
class P:
    def __init__(self, name, role="viewer"):
        self.name, self.role = name, role


def api_client(rt, policy):
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.testclient import TestClient
    from app.reid.routes import build_router

    def who(req: Request):
        return P(req.headers.get("x-user", "v"), req.headers.get("x-role", "viewer"))

    def admin(req: Request):
        p = who(req)
        if p.role != "superadmin":
            raise HTTPException(403)
        return p
    app = FastAPI()
    app.include_router(build_router(viewer=who, admin=admin, get_runtime=lambda: rt, cameras_for=lambda p: policy[0]))
    return TestClient(app)


def make_runtime(dashboard=True):
    from app.reid.runtime import ReidRuntime
    rt = ReidRuntime({"dashboard": dashboard}, 2304, 1296)
    t0 = time.time()
    for i in range(30):
        rt.frame("office1", "s1", 0, t0 + i / 10, t0 + i / 10, [(1, 1, (0, 0, 100, 300), None)])
        rt.frame("office2", "s1", 0, t0 + i / 10, t0 + i / 10, [(2, 1, (500, 0, 600, 300), None)])
    rt.engine.step(t0 + 3)
    rt.thumbs[next(t for t in rt.engine.tracklets if "|office2|" in t)] = b"\xff\xd8jpeg"
    return rt


def test_camera_permissions_apply_to_lists_images_reviews_and_change_immediately():
    rt = make_runtime()
    policy = [{"office1"}]
    c = api_client(rt, policy)
    ids = c.get("/api/reid/identities").json()["identities"]
    assert [x["local"][0]["camera"] for x in ids] == ["office1"] and "office2" not in json.dumps(ids)
    adm = {"x-role": "superadmin"}
    rev = c.get("/api/reid/review", headers=adm).json()
    assert {t["camera"] for t in rev["tracklets"]} == {"office1"}
    hidden = next(t for t in rt.engine.tracklets if "|office2|" in t)
    assert c.get(f"/api/reid/thumb/{hidden}", headers=adm).status_code == 404        # guessed id: 404
    assert c.post(f"/api/reid/tracklets/{hidden}/split", headers=adm).status_code == 404
    policy[0] = None                                                                 # permission changed
    assert c.get(f"/api/reid/thumb/{hidden}", headers=adm).status_code == 200
    assert len(c.get("/api/reid/identities").json()["identities"]) == 2
    assert "emb" not in json.dumps(c.get("/api/reid/review", headers=adm).json())


def test_shadow_mode_hides_identities_from_viewers_and_labels_from_the_overlay():
    rt = make_runtime(dashboard=False)
    c = api_client(rt, [None])
    assert c.get("/api/reid/identities").status_code == 404
    assert c.get("/api/reid/identities", headers={"x-role": "superadmin"}).status_code == 200
    import asyncio
    from app.server import Hub
    h = Hub()
    admin, viewer = asyncio.Queue(), asyncio.Queue()
    h.clients |= {admin, viewer}
    h.identity_viewers.add(admin)
    msg = {"type": "tracks", "camera": "office1", "tracks": [{"id": 1, "person": {"pid": "P-0001"}}]}
    full = json.dumps(msg)
    plain = json.dumps({**msg, "tracks": [{"id": 1}]})
    h._fanout(full, "office1", plain)
    assert "P-0001" in admin.get_nowait() and "person" not in viewer.get_nowait()   # labels: superadmins only


def test_overlay_labels_carry_generation_and_epoch_and_vanish_after_reconnect():
    rt = make_runtime()
    t = time.time() + 3.1
    labels, _ = rt.frame("office1", "s1", 0, t, t, [(1, 1, (0, 0, 100, 300), None)])
    assert labels[1]["gen"] == 1 and labels[1]["epoch"] == 0
    rt.camera_reset("office1")
    labels, _ = rt.frame("office1", "s1", 1, t + 0.1, t + 0.1, [(1, 1, (0, 0, 100, 300), None)])
    assert 1 not in labels                                            # a reused id never inherits the old label


def test_ws_hub_filters_messages_by_camera():
    import asyncio
    from app.server import Hub
    h = Hub()
    q1, q2 = asyncio.Queue(), asyncio.Queue()
    h.clients |= {q1, q2}
    h.allowed[q2] = {"office1"}
    h._fanout('{"camera":"office2"}', "office2")
    h._fanout('{"camera":"office1"}', "office1")
    h._fanout('{"type":"x"}', None)
    assert q1.qsize() == 3 and q2.qsize() == 2


def test_camera_policy_reads_config_per_request():
    import app.server as S

    class Core:
        cfg = {"auth": {"camera_access": {"alice": ["office1"], "role:viewer": ["office2"]}}}

    class Sess:
        def __init__(self, u, r):
            self.username, self.role = u, r
    old = S._core
    S._core = Core()
    try:
        assert S.cameras_for(S.Principal(Sess("alice", "admin"))) == {"office1"}
        assert S.cameras_for(S.Principal(Sess("bob", "viewer"))) == {"office2"}
        assert S.cameras_for(S.Principal(Sess("root", "superadmin"))) is None
        Core.cfg = {"auth": {}}
        assert S.cameras_for(S.Principal(Sess("alice", "admin"))) is None
    finally:
        S._core = old


# ---------------------------------------------------------------- phone pipeline untouched
def test_identity_package_never_touches_phone_episodes_alerts_or_analytics():
    for f in (ROOT / "app/reid").glob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        mods = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        assert not any(m in ("app.episodes", "app.telegram", "app.store", "app.analytics") or "telegram" in m
                       for m in mods), (f, mods)
    for f in list((ROOT / "app/analytics").glob("*.py")) + [ROOT / "app/telegram.py", ROOT / "app/episodes.py"]:
        assert "reid" not in f.read_text(encoding="utf-8"), f


def test_probe_side_offer_never_blocks():
    q = EmbedQueue()
    q._lock.acquire()
    try:
        t = time.perf_counter()
        q.offer(job("a", "office1"))
        assert time.perf_counter() - t < 0.05 and q.stats["busy_skips"] == 1
    finally:
        q._lock.release()
