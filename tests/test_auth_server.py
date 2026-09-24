"""Server-side authentication, authorization, CSRF, WebSocket auth and the incident API.
Runs the real FastAPI app against a fake core (no DeepStream, no Telegram, no network)."""
import time
import types

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import server
from app.auth import Auth, hash_password, verify_password
from app.store import Store

HOST = "testserver"


class FakeSettings:
    def __init__(self):
        self.changed = []

    def describe(self, cfg):
        return [{"key": "episode.usage_s", "value": 3.0}]


class FakeCore:
    def __init__(self, tmp):
        self.cfg = {"auth": {}, "episode": {"usage_s": 3.0}, "go2rtc": {"api": "http://127.0.0.1:1"},
                    "video": {"publish_annotated": False}, "judge": {}}
        self.cams = [types.SimpleNamespace(name="office2", stream="cam2_2k", out_stream="x", alerts=True, vlm=True),
                     types.SimpleNamespace(name="office1", stream="c302_2k", out_stream="y", alerts=False, vlm=False)]
        self.store = Store(str(tmp / "ev.db"))
        self.settings = FakeSettings()
        self.judge_mode = "vlm"
        self.tg = types.SimpleNamespace(token="SECRET")
        self.updates = []
        self.feedback = []

    def health(self):
        return {"status": "ok"}

    def update_settings(self, ch):
        if "bad" in ch:
            raise ValueError("bad value")
        self.updates.append(ch)
        return {"applied": ch, "restart_needed": False}

    def on_feedback(self, eid, kind, who):
        self.feedback.append((eid, kind, who))
        return 0


@pytest.fixture
def env(tmp_path):
    server._core = FakeCore(tmp_path)
    server._auth = Auth(str(tmp_path / "auth.db"))
    server._auth.create_user("admin", "correct horse battery", "superadmin")      # "admin" login = superadmin here
    server._auth.create_user("opsadmin", "ops admin password", "admin")
    server._auth.create_user("viewer", "viewer password 1", "viewer")
    return server._core


def client():
    return TestClient(server.app, base_url=f"http://{HOST}")


def login(c, user="admin", pw="correct horse battery"):
    r = c.post("/api/auth/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return c.get("/api/auth/me").json()["csrf"]


# ------------------------------------------------------------------ passwords / sessions
def test_password_hashing_is_salted_and_verifies():
    a, b = hash_password("same password!"), hash_password("same password!")
    assert a != b and a.startswith("scrypt$")
    assert verify_password("same password!", a) and not verify_password("wrong password", a)


def test_short_password_rejected(env):
    with pytest.raises(ValueError):
        server._auth.create_user("x", "short", "viewer")


def test_login_sets_httponly_samesite_cookie_and_logout_revokes(env):
    c = client()
    r = c.post("/api/auth/login", json={"username": "admin", "password": "correct horse battery"})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie   # plain http here
    token = c.cookies.get(server.COOKIE)
    csrf = c.get("/api/auth/me").json()["csrf"]
    assert c.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert server._auth.session(token) is None                        # revoked server-side
    c2 = client(); c2.cookies.set(server.COOKIE, token)               # replaying the old cookie fails
    assert c2.get("/api/auth/me").status_code == 401


def test_secure_cookie_under_https(env):
    c = TestClient(server.app, base_url="https://testserver")
    r = c.post("/api/auth/login", json={"username": "admin", "password": "correct horse battery"})
    assert "secure" in r.headers["set-cookie"].lower()


def test_wrong_password_and_unknown_user_same_answer(env):
    c = client()
    a = c.post("/api/auth/login", json={"username": "admin", "password": "nope nope nope"})
    b = c.post("/api/auth/login", json={"username": "ghost", "password": "nope nope nope"})
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_login_rate_limited(env):
    c = client()
    for _ in range(5):
        c.post("/api/auth/login", json={"username": "admin", "password": "wrong password!"})
    r = c.post("/api/auth/login", json={"username": "admin", "password": "correct horse battery"})
    assert r.status_code == 429 and "Retry-After" in r.headers


def test_expired_session_rejected(env):
    c = client(); login(c)
    server._auth.idle_s = 0.0
    time.sleep(0.01)
    assert c.get("/api/auth/me").status_code == 401


def test_password_reset_and_disable_revoke_sessions(env):
    c = client(); login(c, "viewer", "viewer password 1")
    server._auth.set_password("viewer", "a brand new password")
    assert c.get("/api/auth/me").status_code == 401
    c = client(); login(c, "viewer", "a brand new password")
    server._auth.set_disabled("viewer", True)
    assert c.get("/api/auth/me").status_code == 401


# ------------------------------------------------------------------ authorization
@pytest.mark.parametrize("path", ["/api/config", "/api/incidents", "/api/events", "/api/stats", "/health",
                                  "/api/events/1/image", "/api/settings", "/api/samples", "/api/bench/items",
                                  "/api/samples/export/x.tar.gz"])
def test_unauthenticated_requests_rejected(env, path):
    assert client().get(path).status_code == 401


def test_pages_redirect_to_login_and_healthz_is_minimal(env):
    c = client()
    assert c.get("/", follow_redirects=False).headers["location"] == "/login"
    assert c.get("/tools", follow_redirects=False).headers["location"] == "/login"
    assert c.get("/healthz").json() == {"status": "ok"}


def test_viewer_cannot_do_admin_actions(env):
    c = client(); csrf = login(c, "viewer", "viewer password 1")
    h = {"X-CSRF-Token": csrf}
    assert c.put("/api/settings", json={"episode.usage_s": 5}, headers=h).status_code == 403
    assert c.post("/api/restart", json={"confirm": "RESTART"}, headers=h).status_code == 403
    assert c.get("/api/samples").status_code == 403
    assert c.post("/api/samples/export", headers=h).status_code == 403
    assert c.get("/tools").status_code == 403
    assert env.updates == []


def test_state_change_requires_csrf_and_same_origin(env):
    c = client(); csrf = login(c)
    assert c.put("/api/settings", json={"episode.usage_s": 4}).status_code == 403              # no token
    assert c.put("/api/settings", json={"episode.usage_s": 4}, headers={"X-CSRF-Token": "x"}).status_code == 403
    assert c.put("/api/settings", json={"episode.usage_s": 4},
                 headers={"X-CSRF-Token": csrf, "Origin": "http://evil.example"}).status_code == 403
    r = c.put("/api/settings", json={"episode.usage_s": 4}, headers={"X-CSRF-Token": csrf, "Origin": f"http://{HOST}"})
    assert r.status_code == 200 and env.updates == [{"episode.usage_s": 4}]


def test_failed_settings_save_reports_the_error(env):
    c = client(); csrf = login(c)
    r = c.put("/api/settings", json={"bad": 1}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400 and "bad value" in r.json()["detail"]


def test_restart_needs_typed_confirmation(env):
    c = client(); csrf = login(c)
    assert c.post("/api/restart", json={}, headers={"X-CSRF-Token": csrf}).status_code == 400


def test_machine_key_is_read_only(env):
    key = server._auth.create_key("monitoring")
    h = {"Authorization": f"Bearer {key}"}
    c = client()
    assert c.get("/health", headers=h).status_code == 200
    assert c.get("/api/incidents", headers=h).status_code == 200
    assert c.get("/api/config", headers=h).status_code == 401          # UI-only endpoints need a session
    assert c.put("/api/settings", json={}, headers=h).status_code == 401
    assert c.post("/api/incidents/1/feedback", json={"kind": "correct"}, headers=h).status_code == 401
    server._auth.revoke_key("monitoring")
    assert c.get("/health", headers=h).status_code == 401


# ------------------------------------------------------------------ websocket
def test_websocket_requires_session(env):
    with pytest.raises(WebSocketDisconnect) as e:
        with client().websocket_connect("/ws") as ws:
            ws.receive_text()
    assert e.value.code == 4401


def test_websocket_rejects_cross_site_origin(env):
    c = client(); login(c)
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws", headers={"Origin": "http://evil.example"}) as ws:
            ws.receive_text()


def test_websocket_accepts_signed_in_user(env):
    c = client(); login(c)
    with c.websocket_connect("/ws") as ws:
        assert '"hello"' in ws.receive_text()


# ------------------------------------------------------------------ incidents
def _seed(store, n=130):
    t0 = time.time() - 3600
    for i in range(n):
        eid = store.open_event("office2" if i % 3 else "office1", i, t0 + i, None, "vlm", episode=f"s-{i}")
        if i % 2:
            store.close_event(eid, t0 + i + 10, 10, 4.0)
        if i % 5 == 0:
            store.set_feedback(eid, "false_alarm", "t")
        if i % 7 == 0:
            store.outbox_add(eid, ["111", "222"], "alert", 0, {"caption": "c", "photo": "", "keyboard": "{}"})
            store.outbox_done(store.db.execute("select id from outbox where event_id=? and chat_id='111'", (eid,)).fetchone()[0])
        if i == 3:
            store.outbox_add(eid, ["111"], "alert", 0, {"caption": "c"}, state="suppressed")


def test_incident_filters_and_pagination(env):
    _seed(env.store)
    c = client(); login(c, "viewer", "viewer password 1")
    r = c.get("/api/incidents", params={"limit": 50}).json()
    assert r["total"] == 130 and len(r["items"]) == 50
    assert len(c.get("/api/incidents", params={"limit": 50, "offset": 100}).json()["items"]) == 30
    assert c.get("/api/incidents", params={"limit": 1000}).json()["limit"] == 100              # bounded
    assert all(i["camera"] == "office1" for i in c.get("/api/incidents", params={"camera": "office1"}).json()["items"])
    fa = c.get("/api/incidents", params={"review": "false_alarm", "limit": 100}).json()
    assert fa["total"] == 26
    active = c.get("/api/incidents", params={"status": "active", "limit": 100}).json()
    assert active["total"] == 65 and all(i["ended_at"] is None for i in active["items"])
    part = c.get("/api/incidents", params={"delivery": "pending", "limit": 100}).json()
    assert part["total"] == 19                                                               # 222 still pending
    assert c.get("/api/incidents", params={"delivery": "suppressed"}).json()["total"] == 1
    assert "image_path" not in r["items"][0]


def test_incident_detail_masks_recipients_and_feedback_works(env):
    _seed(env.store, 8)
    c = client(); csrf = login(c, "viewer", "viewer password 1")
    d = c.get("/api/incidents/1").json()
    assert {n["recipient"] for n in d["notifications"]} == {"Recipient ••0111"[:-4] + "0111"[-4:], "Recipient ••0222"[:-4] + "0222"[-4:]} or \
        all(n["recipient"].startswith("Recipient ••") and "111" not in n["recipient"][:-3] for n in d["notifications"])
    assert all("chat_id" not in n for n in d["notifications"])
    assert c.post("/api/incidents/1/feedback", json={"kind": "correct"}).status_code == 403    # no CSRF
    r = c.post("/api/incidents/1/feedback", json={"kind": "correct"}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200 and env.store.get(1)["feedback"] == "correct"
    assert env.feedback == [(1, "correct", "console:viewer")]


def test_webrtc_signaling_requires_session_and_known_camera(env):
    c = client()
    assert c.post("/api/stream/office2/webrtc", content="v=0\r\n").status_code == 401
    csrf = login(c)
    assert c.post("/api/stream/nope/webrtc", content="v=0\r\n", headers={"X-CSRF-Token": csrf}).status_code == 404
    assert c.post("/api/stream/office2/webrtc", content="hello", headers={"X-CSRF-Token": csrf}).status_code == 400
    # go2rtc unreachable in the test -> 502, never a hang or a leak of the upstream URL
    r = c.post("/api/stream/office2/webrtc", content="v=0\r\n", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 502 and "127.0.0.1" not in r.text


def test_admin_role_sees_everything_except_settings(env):
    c = client(); csrf = login(c, "opsadmin", "ops admin password")
    assert c.get("/api/auth/me").json()["role"] == "admin"
    for path in ("/api/config", "/api/incidents", "/health", "/api/stats"):
        assert c.get(path).status_code == 200, path
    assert c.get("/api/settings").status_code == 403                 # settings hidden AND refused
    assert c.put("/api/settings", json={"episode.usage_s": 4}, headers={"X-CSRF-Token": csrf}).status_code == 403
    assert c.post("/api/restart", json={"confirm": "RESTART"}, headers={"X-CSRF-Token": csrf}).status_code == 403
    assert c.get("/tools").status_code == 403
    _seed(env.store, 3)
    assert c.post("/api/incidents/1/feedback", json={"kind": "correct"}, headers={"X-CSRF-Token": csrf}).status_code == 200


def test_weak_password_only_with_explicit_opt_out(tmp_path):
    a = Auth(str(tmp_path / "a.db"))
    with pytest.raises(ValueError):
        a.create_user("admin", "admin", "admin")
    a.create_user("admin", "admin", "admin", allow_weak=True)
    tok, why = a.login("admin", "admin")
    assert why == "ok" and a.session(tok).role == "admin"


# ------------------------------------------------------------------ public HTTPS (Tailscale Funnel) + Telegram Mini App
def test_public_host_gets_secure_samesite_none_cookie_and_telegram_framing(env):
    env.cfg["public_url"] = "https://egox.example.ts.net"
    c = TestClient(server.app, base_url="http://egox.example.ts.net", client=("127.0.0.1", 5000))
    r = c.post("/api/auth/login", json={"username": "admin", "password": "correct horse battery"})
    ck = r.headers["set-cookie"].lower()
    assert "secure" in ck and "samesite=none" in ck
    page = c.get("/login")
    assert "frame-ancestors 'self' https://web.telegram.org" in page.headers["content-security-policy"]
    assert "x-frame-options" not in page.headers
    # same host name but NOT via the local Funnel proxy -> not trusted as HTTPS
    c2 = TestClient(server.app, base_url="http://egox.example.ts.net", client=("10.0.0.9", 5000))
    r2 = c2.post("/api/auth/login", json={"username": "admin", "password": "correct horse battery"})
    assert "samesite=lax" in r2.headers["set-cookie"].lower()


def test_funnel_rate_limit_uses_forwarded_client_ip(env):
    env.cfg["public_url"] = "https://egox.example.ts.net"
    c = TestClient(server.app, base_url="http://egox.example.ts.net", client=("127.0.0.1", 5000))
    for _ in range(10):
        c.post("/api/auth/login", json={"username": f"guess{_}", "password": "x"}, headers={"X-Forwarded-For": "203.0.113.7"})
    blocked = c.post("/api/auth/login", json={"username": "admin", "password": "correct horse battery"},
                     headers={"X-Forwarded-For": "203.0.113.7"})
    other = c.post("/api/auth/login", json={"username": "admin", "password": "correct horse battery"},
                   headers={"X-Forwarded-For": "198.51.100.2"})
    assert blocked.status_code == 429 and other.status_code == 200      # one attacker does not lock everyone out
