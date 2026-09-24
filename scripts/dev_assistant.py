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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8031)
    ap.add_argument("--as-of", choices=("fixture", "now"), default="fixture")
    a = ap.parse_args()
    data = Path(tempfile.gettempdir()) / "numenor_assistant_dev"
    data.mkdir(parents=True, exist_ok=True)
    server._core = Core(data)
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
    print(f"Assistant DEV server (synthetic fixture) on http://127.0.0.1:{a.port}")
    uvicorn.run(server.app, host="127.0.0.1", port=a.port, log_level="warning", ws="websockets")


if __name__ == "__main__":
    main()
