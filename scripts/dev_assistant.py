"""Assistant development / browser-test server: the REAL app.server on the SYNTHETIC analytics fixture
(tests/analytics_fixture.py - invented rows only, no production data, no network, no Telegram).

    DEV_ROOT_PW=... DEV_OPS_PW=... python scripts/dev_assistant.py [--port 8031] [--as-of fixture|now]

  root = superadmin (named employee reports), ops = admin (no named reports), viewer = no Assistant.
  --as-of fixture pins the Assistant clock to the fixture's 2026-09-24 11:40 (answers match the tests).
Binds 127.0.0.1 only.
"""
import argparse
import os
import secrets
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import uvicorn  # noqa: E402
import yaml  # noqa: E402
from fastapi import HTTPException, Request  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402

from app import server  # noqa: E402
from app.auth import Auth  # noqa: E402
from app.store import Store  # noqa: E402
from analytics_fixture import AS_OF, build  # noqa: E402


class Core:
    def __init__(self, data: Path):
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        cfg["go2rtc"]["api"] = "http://127.0.0.1:1"
        self.cfg = cfg
        db = data / "fixture.db"
        for f in data.glob("fixture.db*"):
            f.unlink()
        for f in data.glob("assistant.db*"):
            f.unlink()
        build(str(db))
        self.store = Store(str(db))
        self.cams = [types.SimpleNamespace(name=n, stream="x", out_stream="y", alerts=a, vlm=v)
                     for n, a, v in (("office2", True, True), ("office3", True, True), ("office1", False, False))]
        self.mgr = types.SimpleNamespace(session="s1")
        self.tg = types.SimpleNamespace(token="")
        self.judge_mode = "vlm"
        from app.settings import Settings           # real Settings (temp file): the Settings page works in dev
        self.settings = Settings(cfg, str(data / "settings.json"))
        self.cfg = self.settings.merged()

    def update_settings(self, changes):
        clean, restart = self.settings.update(changes)
        self.cfg = self.settings.merged()
        return {"applied": clean, "restart_needed": restart}

    def apply_live(self):
        pass

    def health(self):
        cams = [{"name": c.name, "ok": True, "alerts": c.alerts, "vlm": c.vlm, "fps": 10.0, "people": 0} for c in self.cams]
        return {"status": "ok", "video": {"ok": True, "cameras": cams}, "verification": {"state": "ok"},
                "telegram": {"configured": False, "ok": True, "outbox": {}}, "episodes": {"active": 0, "worker_errors": 0},
                "cameras": cams}


def posture_demo(core, data: Path):
    """Synthetic office2 person: 4 s upright, 16 s head down and still, 6 s upright, repeating. Publishes the same
    `tracks` + `posture` messages the pipeline does, through the REAL PostureService (own thread, own tables)."""
    import threading
    import time
    import numpy as np
    from app.posture.service import FrameRef, PostureService
    from app.posture.store import PostureStore
    ps = PostureService({"enabled": True, "cameras": ["office2"], "store_image": False},
                        PostureStore(str(data / "fixture.db"), str(data / "posture")), publish=server.hub.publish)
    core.posture = ps
    W, H, box = 2304, 1296, (900.0, 300.0, 1200.0, 1000.0)
    rng = np.random.default_rng(1)

    def kpts(head_dy):
        k = np.zeros((17, 3), np.float32)
        hx, hy = 1050, 450 + head_dy
        pts = {0: (hx, hy), 1: (hx - 10, hy - 6), 2: (hx + 10, hy - 6), 3: (hx - 20, hy), 4: (hx + 20, hy),
               5: (990, 450), 6: (1110, 450), 9: (990, 650), 10: (1110, 650), 11: (1005, 700), 12: (1095, 700)}
        for i, (x, y) in pts.items():
            k[i] = (x + rng.normal(0, 0.3), y + rng.normal(0, 0.3), 0.9)
        return k

    def run():
        t0 = time.monotonic()
        n = [0]
        while True:
            now = time.monotonic()
            ph = (now - t0) % 26
            down = 4 <= ph < 20
            server.hub.publish({"type": "tracks", "camera": "office2", "fps": 10.0, "people": 1, "phones": 0,
                                "t": time.time(), "frame_ts": None, "frame": 0, "phone_boxes": [],
                                "tracks": [{"id": 3, "state": "idle", "ep": None, "credit": 0.0, "use": 0.0,
                                            "box": [box[0] / W, box[1] / H, box[2] / W, box[3] / H],
                                            "evidence": "none", "vlm": None, "vlm_age": None}]})
            n[0] += 1
            ps.offer("office2", FrameRef(n[0], n[0] * 100_000_000, now), {3: box}, {3: kpts(10 if down else -90)}, set(), True)
            time.sleep(0.1)
    threading.Thread(target=run, daemon=True, name="posture-demo").start()


def reid_demo():
    """SYNTHETIC global-identity state (no camera, no person) for checking the dashboard + review page:
    person A on BOTH cameras (confirmed: the demo turns appearance auto-confirm on), person B on office2 only
    (provisional), person C re-entering office1 (possible match with an earlier track). Publishes the same `tracks`
    messages the pipeline does, with the identity label inside each frame's own track list."""
    import threading
    import time as _t
    import numpy as np
    from app.reid.runtime import ReidRuntime
    from app.reid.worker import CropJob
    rt = ReidRuntime({"dashboard": True, "engine": {"appearance_auto_confirm": True, "app_confirm": 0.6}}, 2304, 1296)
    W, H = 2304, 1296
    rng = np.random.default_rng(1)
    base = {k: rng.normal(size=512) for k in "ABC"}
    emb = lambda k, n: base[k] + 0.3 * np.random.default_rng(n).normal(size=512)   # noqa: E731
    t0 = _t.time() - 300
    for i in range(80):                                     # C's earlier visit (closed long ago)
        t = t0 + i / 10
        k = rt.engine.observe("office1", "demo", 0, 40, 1, t, (300, 300, 420, 800), None, now_wall=t)
        if i % 10 == 0:
            rt.engine.add_embedding(k, emb("C", i), 0.8, "full", t)
            rt.engine.step(t)
    rt.engine.step(t0 + 30)
    people = {"office1": [(7, "A", (500, 200, 700, 900)), (41, "C", (1500, 250, 1650, 850))],
              "office2": [(3, "A", (900, 300, 1060, 900)), (5, "B", (1400, 350, 1560, 950))]}

    def run():
        n, i = 0, 0
        while True:
            now = _t.time()
            for cam, lst in people.items():
                labels, _ = rt.frame(cam, "demo", 0, now, now, [(tid, 1, box, None) for tid, _, box in lst])
                zview = {}
                if i % 10 == 0:
                    for tid, who, _ in lst:
                        key = next(k for k, tr in rt.engine.tracklets.items() if tr.camera == cam and k.endswith(f"|{tid}|1") and not tr.closed)
                        n += 1
                        if rt.engine.add_embedding(key, emb(who, 1000 + n), 0.8, "upper", now) and key not in rt.thumbs:
                            img = np.zeros((256, 128, 4), np.uint8)
                            img[..., "ABC".index(who)] = 170
                            rt._keep_thumb(CropJob(key, cam, now, img, 0.9, "upper"))
                server.hub.publish({"type": "tracks", "camera": cam, "fps": 10.0, "people": len(lst), "phones": 0,
                                    "t": now, "frame_ts": None, "frame": i, "epoch": 0, "phone_boxes": [],
                                    "tracks": [{"id": tid, "state": "idle", "ep": None, "credit": 0.0, "use": 0.0,
                                                "box": [box[0] / W, box[1] / H, box[2] / W, box[3] / H],
                                                "evidence": "none", "vlm": None, "vlm_age": None,
                                                "person": labels.get(tid), "zone": zview.get(tid)} for tid, _, box in lst]})
            if i % 5 == 0:
                rt.engine.step(now)
            i += 1
            _t.sleep(0.1)
    threading.Thread(target=run, daemon=True, name="reid-demo").start()
    return rt


def zones_demo(core, data: Path):
    """SYNTHETIC spatial layer for the twin UI: a validated calibration made from a known synthetic homography, a
    lounge test zone, and two synthetic people (one walking a loop through the zone, one standing) fed through the
    REAL SpatialService + ZoneEngine + ZoneWorker. Nothing here is a real camera or a real person."""
    import threading
    import time as _t
    import numpy as np
    from app.reid.geometry import project
    from app.spatial.calibration import CalibrationStore, CameraCalibration
    from app.spatial.frames import FrameTransform
    from app.spatial.service import SpatialService
    from app.zones.alerts import ZoneWorker, event_from_visit
    from app.zones.engine import ZoneEngine
    from app.zones.store import ZoneStore
    core.W, core.H = 2304, 1296
    for f in list(data.glob("zones_demo.db*")):
        f.unlink()
    db = str(data / "zones_demo.db")
    Hs = {"office1": np.array([[-0.0052, 0.0, 12.0], [0.0, -0.0062, 8.0], [0.0, 0.00005, 1.0]]),
          "office2": np.array([[0.0052, 0.0, 0.0], [0.0, 0.0062, 0.0], [0.0, 0.00005, 1.0]])}
    core.calib_store = CalibrationStore(db, str(data / "calib"))
    fit = [[200, 300], [2100, 320], [2000, 1250], [300, 1200], [1150, 700]]
    val = [[700, 900], [1600, 500]]
    for cam, H in Hs.items():
        c = CameraCalibration(cam, "validated", 0, FrameTransform(2304, 1296, 2304, 1296).as_dict(), fit,
                              project(H, fit).tolist(), val, project(H, val).tolist()).fit()
        core.calib_store.save(c, "demo")
    core.spatial = SpatialService(core.calib_store, 2304, 1296)
    core.zone_store = ZoneStore(db, str(data / "zones"))
    core.zone_store.save({"room": {"width_m": 12, "depth_m": 8, "height_m": 3},
                          "zones": [{"id": "lounge", "name": "Lounge (test)", "polygon": [[9.2, 5.4], [11.6, 5.4], [11.6, 7.6], [9.2, 7.6]]}]},
                         0, "demo", ["office1", "office2"])
    core.zones = ZoneEngine(core.zone_store.load(["office1", "office2"]), {})
    core.zone_worker = ZoneWorker(core.zone_store, lambda: {}, None, server.hub.publish).start()

    def zone_health(cameras=None):
        cams = {c: core.spatial.calibration_status(c)["monitoring"] for c in ("office1", "office2") if cameras is None or c in cameras}
        return {"enabled": True, "zones": core.zones.status(cams), "engine": dict(core.zones.stats),
                "cameras": {c: core.spatial.calibration_status(c) | {"fresh_and_calibrated": ok} for c, ok in cams.items()},
                "worker": core.zone_worker.health(), "spatial": dict(core.spatial.stats),
                "notifications": {"telegram_enabled": False, "approved": False}}
    core.zone_health = zone_health

    def kps(fx, fy):
        k = np.zeros((17, 3))
        for i, (dx, dy) in {5: (-20, -330), 6: (20, -330), 11: (-15, -180), 12: (15, -180), 13: (-12, -90),
                            14: (12, -90), 15: (-10, 0), 16: (10, 0)}.items():
            k[i] = (fx + dx, fy + dy, 0.9)
        return k

    def run():
        i = 0
        Hinv = np.linalg.inv(Hs["office2"])
        while True:
            t = _t.monotonic()
            a = t * 0.25
            walker = (8.5 + 2.2 * np.cos(a), 5.0 + 2.0 * np.sin(a))           # loop through the lounge
            stander = (3.0, 3.0)
            ppl = []
            for tid, xy in ((21, walker), (22, stander)):
                fx, fy = project(Hinv, [xy])[0]
                ppl.append((tid, 1, (fx - 40, fy - 420, fx + 40, fy + 3), kps(fx, fy), True))
            obs = core.spatial.frame("office2", "demo", 0, i, t, _t.time(), ppl, True)
            for o in obs:
                core.zones.observe(o, t)
            for v in core.zones.pending():
                z = next(z for z in core.zones.zs.zones if z.id == v.zone_id)
                if core.zone_worker.offer(("qualified", event_from_visit(v, z, None, {}), None)):
                    core.zones.ack(v)
            for v, reason, ew in core.zones.take_ended():
                core.zone_worker.offer(("ended", {"event_key": v.id, "camera": "office2", "reason": reason, "ended_at": ew}))
            core.zones.tick(t, _t.time())
            if i % 2 == 0:
                server.hub.publish({"type": "spatial", "camera": "office2", "t": _t.time(), "epoch": 0, "frame": i,
                                    "people": core.spatial.view(obs)})
            i += 1
            _t.sleep(0.1)
    threading.Thread(target=run, daemon=True, name="zones-demo").start()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8031)
    ap.add_argument("--as-of", choices=("fixture", "now"), default="fixture")
    ap.add_argument("--posture-demo", action="store_true",
                    help="EXPERIMENTAL sleep-posture UI demo: one SYNTHETIC person on office2 (keypoints, no video)")
    ap.add_argument("--reid-demo", action="store_true", help="synthetic re-identification state for the review UI")
    a = ap.parse_args()
    data = Path(tempfile.gettempdir()) / "numenor_assistant_dev"
    data.mkdir(parents=True, exist_ok=True)
    server._core = Core(data)
    zones_demo(server._core, data)
    if a.reid_demo:
        server._core.reid = reid_demo()
    server._auth = Auth(str(data / "auth.db"))
    pw = {}
    for user, role, env in (("root", "superadmin", "DEV_ROOT_PW"), ("ops", "admin", "DEV_OPS_PW"),
                            ("viewer", "viewer", "DEV_VIEWER_PW")):
        pw[user] = os.environ.get(env) or secrets.token_urlsafe(18)      # random, in memory, never printed
        if any(u["username"] == user for u in server._auth.users()):
            server._auth.set_password(user, pw[user])
        else:
            server._auth.create_user(user, pw[user], role)

    @server.app.get("/dev/login/{user}")
    def dev_login(user: str, request: Request):
        """DEV SCRIPT ONLY (127.0.0.1): sign a synthetic test user in without handling a password."""
        if request.client.host not in ("127.0.0.1", "::1") or user not in pw:
            raise HTTPException(404)
        token, _ = server._auth.login(user, pw[user], ip="127.0.0.1")
        resp = RedirectResponse("/#/assistant", 303)
        resp.set_cookie(server.COOKIE, token, httponly=True, samesite="lax", path="/")
        return resp
    if a.as_of == "fixture":
        server._assistant_obj().clock = lambda: AS_OF
    if a.posture_demo:
        posture_demo(server._core, data)
    print(f"Assistant DEV server (synthetic fixture) on http://127.0.0.1:{a.port}")
    uvicorn.run(server.app, host="127.0.0.1", port=a.port, log_level="warning", ws="websockets")


if __name__ == "__main__":
    main()
