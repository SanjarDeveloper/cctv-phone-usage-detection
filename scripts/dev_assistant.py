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
    """SYNTHETIC re-identification state (no camera, no person): one overlap link and one possible match, with
    generated placeholder thumbnails - only for checking the review page."""
    import time as _t
    import numpy as np
    from app.reid.engine import ReidConfig
    from app.reid.runtime import ReidRuntime
    from app.reid.worker import CropJob
    rt = ReidRuntime({"engine": {}}, 2304, 1296)
    rt.engine.geometry_ok = lambda cam: True
    t0 = _t.time() - 600
    walk = lambda t: (2 + 0.5 * (t - t0), 3.0)                                      # noqa: E731
    for i in range(40):
        t = t0 + i / 10
        rt.engine.observe("office1", "demo", 7, 1, t, (100, 100, 300, 700), walk(t), now_wall=t)
        rt.engine.observe("office2", "demo", 3, 1, t, (900, 300, 1000, 600), walk(t), now_wall=t)
        if i % 5 == 0:
            rt.engine.step(t)
    base = np.random.default_rng(1).normal(size=512)
    for tid in list(rt.engine.tracklets):                  # embeddings arrive while the tracks are live
        for k in range(3):
            rt.engine.add_embedding(tid, base + 0.2 * np.random.default_rng(k).normal(size=512), 0.8, "full", t0 + 1)
    rt.engine.step(t0 + 20)
    t1 = t0 + 120
    for i in range(40):
        t = t1 + i / 10
        rt.engine.observe("office2", "demo", 11, 1, t, (1500, 300, 1600, 620), None, now_wall=t)
        if i % 5 == 0:
            rt.engine.step(t)
    new = next(k for k in rt.engine.tracklets if "|11|" in k)
    for k in range(3):
        rt.engine.add_embedding(new, base + 0.25 * np.random.default_rng(10 + k).normal(size=512), 0.8, "upper", t1 + 1)
    rt.engine.step(t1 + 4.2)                      # decide while the new tracklet is still open
    for n, tid in enumerate(rt.engine.tracklets):
        img = np.zeros((256, 128, 4), np.uint8)
        img[..., n % 3] = 120 + 40 * n                                              # a flat coloured placeholder
        rt._keep_thumb(CropJob(tid, "demo", t0, img, 0.9, "full"))
    return rt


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
