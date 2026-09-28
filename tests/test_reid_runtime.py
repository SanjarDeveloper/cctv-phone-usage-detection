"""Re-identification plumbing: worker queue, persistence/restore/retention, runtime (no DeepStream, fake embedder)."""
import json
import time

import numpy as np

from app.reid.engine import ReidConfig, ReidEngine, local_day
from app.reid.runtime import ReidRuntime
from app.reid.store import ReidStore
from app.reid.worker import CropJob, EmbedQueue, Sampler, Worker


def job(tid, cam, q=0.5):
    return CropJob(tid, cam, time.time(), np.zeros((64, 32, 4), np.uint8), q, "full")


def test_queue_replaces_stale_work_and_is_bounded():
    q = EmbedQueue(max_pending=2, max_per_s=100)
    q.offer(job("a", "office1", 0.3))
    q.offer(job("a", "office1", 0.9))            # replaces the pending crop of the same tracklet
    q.offer(job("b", "office2"))
    q.offer(job("c", "office2"))                 # full -> dropped, never blocks the caller
    assert len(q) == 2 and q.stats["replaced"] == 1 and q.stats["dropped_full"] == 1
    got = q.take(4)
    assert {j.tracklet for j in got} == {"a", "b"} and [j.quality for j in got if j.tracklet == "a"] == [0.9]


def test_queue_is_fair_across_cameras_and_respects_the_budget():
    q = EmbedQueue(max_pending=20, max_per_s=2)
    for i in range(6):
        q.offer(job(f"o2-{i}", "office2"))
    q.offer(job("o1-0", "office1"))
    first = q.take(4)
    assert len(first) == 2 and {j.camera for j in first} == {"office1", "office2"}   # budget 2/s, one per camera
    assert q.take(4) == []                                                           # tokens used up


def test_sampler_is_sparse():
    s = Sampler(first_after_s=1.0, new_rate_s=1.0, established_s=4.0, new_window_s=10.0)
    assert not s.wants("t", 0.5, 0.0, 0.5, "full")                  # too young
    assert s.wants("t", 1.2, 0.0, 0.5, "full")                      # first stable crop
    assert not s.wants("t", 1.3, 0.0, 0.52, "full")                 # same quality, soon after
    assert s.wants("t", 1.8, 0.0, 0.8, "full")                      # clearly better (>= 0.5 s later)
    assert s.wants("t", 2.4, 0.0, 0.4, "upper")                     # new posture / view
    # new tracklet: ~1 per second; nothing in between
    n = sum(s.wants("t", 2.5 + i * 0.1, 0.0, 0.5, "full") for i in range(70))    # 2.5 .. 9.4 s
    assert 6 <= n <= 8
    # established + settled: every 4 s
    m = sum(s.wants("t", 20 + i * 0.1, 0.0, 0.5, "full", settled=True) for i in range(200))   # 20 s
    assert 4 <= m <= 6


def test_worker_failure_opens_the_breaker_and_never_raises():
    q = EmbedQueue(max_per_s=100)
    e = ReidEngine(ReidConfig())

    def broken(batch):
        raise ConnectionError("service down")
    w = Worker(q, broken, e, breaker_after=2, breaker_open_s=60)
    for i in range(3):
        q.offer(job(f"x{i}", "office1"))
        w.run_once()
    assert not w.healthy and q.stats["failed"] >= 2


def test_store_restore_same_day_without_collisions(tmp_path):
    st = ReidStore(str(tmp_path / "reid.db"), model="osnet_x0_25")
    e = ReidEngine(ReidConfig(), store=st)
    t0 = time.time() - 100
    for i in range(30):
        tid = e.observe("office1", "s1", 0, 4, 1, t0 + i / 10, (0, 0, 1, 1), None, now_wall=t0 + i / 10)
        if i % 10 == 0:
            e.step(t0 + i / 10)
    e.add_embedding(tid, np.ones(512), 0.9, "full", t0 + 1)
    e.step(t0 + 3.5)
    assert e.label_of(tid)["pid"] == "office1#4" and not e.label_of(tid)["numbered"]   # one track = local fallback
    e._ensure_label(e.identities[e.tracklets[tid].identity])                           # e.g. after a review
    st.sync(e)
    e2 = ReidEngine(ReidConfig(), store=st)
    info = st.restore(e2, local_day(t0, 5))
    assert info["identities"] == 1 and info["gallery"] == 1 and e2.tracklets[tid].closed
    # the new process (session s2) starts P002, never re-uses P001 or the old tracklet id
    for i in range(30):
        t = time.time() + i / 10
        new = e2.observe("office1", "s2", 0, 4, 1, t, (0, 0, 1, 1), None, now_wall=t)
        e2.step(t)
    assert new != tid and e2.label_of(new)["pid"] == "office1#4"
    assert e2._ensure_label(e2.identities[e2.tracklets[new].identity]) == "P-0002"       # counter restored, no reuse


def test_gallery_expires_after_the_day_plus_grace(tmp_path):
    st = ReidStore(str(tmp_path / "reid.db"), gallery_grace_h=2)
    e = ReidEngine(ReidConfig(), store=st)
    t0 = time.time()
    for i in range(20):
        tid = e.observe("office1", "s1", 0, 1, 1, t0 + i / 10, (0, 0, 1, 1), None, now_wall=t0 + i / 10)
    e.add_embedding(tid, np.ones(512), 0.9, "full", t0)
    st.sync(e)
    assert st.purge(t0)["gallery"] == 0
    assert st.purge(t0 + 2 * 86400)["gallery"] == 1                  # gone after day end + grace


def test_runtime_frame_is_cheap_and_needs_no_embedder(tmp_path):
    cal = {"cameras": {"office1": {"camera": "office1", "version": 1,
                                   "img_pts": [[0, 0], [2304, 0], [2304, 1296], [0, 1296]],
                                   "floor_pts": [[0, 0], [10, 0], [10, 6], [0, 6]],
                                   "holdout_img": [[1152, 648], [576, 324]], "holdout_floor": [[5, 3], [2.5, 1.5]]}}}
    f = tmp_path / "reid_calibration.json"
    f.write_text(json.dumps(cal))
    rt = ReidRuntime({"calibration_file": str(f), "engine": {"sync_measured": True}}, 2304, 1296, embed=None, store=None)
    assert rt.geometry_ok("office1") and not rt.geometry_ok("office2")
    kps = np.zeros((17, 3)); kps[:, 2] = 0.9; kps[15:17, :2] = [[500, 900], [520, 902]]
    t0 = time.time()
    t_start = time.perf_counter()
    for i in range(50):
        labels, want = rt.frame("office1", "s1", 0, t0 + i / 10, t0 + i / 10, [(3, 1, (450, 300, 560, 910), kps)])
        if i % 10 == 0:
            rt.engine.step(t0 + i / 10)
    per_frame_ms = (time.perf_counter() - t_start) * 1000 / 50
    rt.engine.step(t0 + 5)
    labels, want = rt.frame("office1", "s1", 0, t0 + 5, t0 + 5, [(3, 1, (450, 300, 560, 910), kps)])
    assert labels[3]["pid"] == "office1#3" and want == []                  # no embedder -> never asks for crops
    tr = next(iter(rt.engine.tracklets.values()))
    assert tr.floor and abs(tr.floor[-1][1][0] - 2.21) < 0.05          # ankle point projected
    assert per_frame_ms < 5


def test_review_api_is_admin_only_and_never_returns_embeddings():
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.testclient import TestClient
    from app.reid.routes import build_router

    class P:
        def __init__(self, name):
            self.name = name

    def viewer(req: Request):
        return P("v")

    def admin(req: Request):
        if req.headers.get("x-role") != "superadmin":
            raise HTTPException(403, "administrator role required")
        return P("root")

    rt = ReidRuntime({}, 2304, 1296)
    t0 = time.time()
    for i in range(30):
        rt.frame("office1", "s1", 0, t0 + i / 10, t0 + i / 10, [(1, 1, (0, 0, 100, 300), None)])
        rt.frame("office2", "s1", 0, t0 + i / 10, t0 + i / 10, [(2, 1, (0, 0, 100, 300), None)])
    rt.engine.step(t0 + 3)
    app = FastAPI()
    app.include_router(build_router(viewer=viewer, admin=admin, get_runtime=lambda: rt))
    c = TestClient(app)
    assert c.get("/api/reid/health").json()["mode"] == "shadow"
    assert c.get("/api/reid/review").status_code == 403
    r = c.get("/api/reid/review", headers={"x-role": "superadmin"}).json()
    assert r["day"] and "local day only" in r["scope"] and "emb" not in json.dumps(r)
    assert len(r["identities"]) == 2
    tid = r["tracklets"][0]["tid"]
    assert c.post(f"/api/reid/tracklets/{tid}/split", headers={"x-role": "superadmin"}).json()["ok"]
    assert c.get("/api/reid/audit", headers={"x-role": "superadmin"}).json()["audit"][0]["actor"] == "root"


def test_eval_scorer_counts_false_merges_and_missed(tmp_path):
    import subprocess
    import sys
    review = {"tracklets": [{"tid": "a", "identity": "P-0001", "first_t": 0, "last_t": 10},
                            {"tid": "b", "identity": "P-0001", "first_t": 2, "last_t": 9},      # V1 across cameras: correct
                            {"tid": "c", "identity": "P-0001", "first_t": 50, "last_t": 60},    # V2 merged in: FALSE MERGE
                            {"tid": "d", "identity": "P-0004", "first_t": 200, "last_t": 210}], # V1 again: missed
              "edges": [{"tracklet": "d", "label": "P-0001", "state": "possible", "superseded": False, "kind": "reappear", "t": 205},
                        {"tracklet": "b", "label": "P-0001", "state": "system", "superseded": False, "kind": "overlap", "t": 4}]}
    truth = {"people": 2, "duration_min": 4, "tracklets": {"a": {"person": "V1", "posture": "walking"},
             "b": {"person": "V1", "posture": "walking"}, "c": {"person": "V2", "posture": "seated"},
             "d": {"person": "V1", "posture": "walking"}}}
    (tmp_path / "r.json").write_text(json.dumps(review))
    (tmp_path / "t.json").write_text(json.dumps(truth))
    out = subprocess.run([sys.executable, "scripts/reid_eval.py", "--review", str(tmp_path / "r.json"), "--truth",
                          str(tmp_path / "t.json"), "--out", str(tmp_path / "o.json")], capture_output=True, text=True)
    rep = json.loads((tmp_path / "o.json").read_text())
    a = rep["pairs"]["all"]
    assert a["correct_links"] == 1 and a["false_merges"] == 2 and a["missed_possible"] >= 1
    assert rep["fragmentation"]["identities_per_person"]["V1"] == 2 and rep["time_to_overlap_link_s"] == [2]
    assert "FALSE MERGES: 2" in out.stdout
