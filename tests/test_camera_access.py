"""Camera-scoped authorization across the whole API (real FastAPI app, fake core, temp databases, no Telegram)."""
import time

import pytest

from app import server
from test_auth_server import FakeCore, client, login  # noqa: F401  (fixtures/helpers)
from app.auth import Auth

USERS = {"admin": ("correct horse battery", "superadmin"), "full": ("full user password", "viewer"),
         "o2": ("office two password", "viewer"), "none": ("no camera password", "viewer")}


@pytest.fixture
def env(tmp_path):
    core = FakeCore(tmp_path)
    core.cfg["auth"] = {"camera_access": {"o2": ["office2"], "none": []}}
    t0 = time.time() - 600
    ids = {}
    for i, cam in enumerate(["office2", "office1", "office2", "office1"]):
        ids[i] = core.store.open_event(cam, i, t0 + i, None, "vlm", episode=f"s-{i}")
    core.ids = ids
    server._core = core
    server._auth = Auth(str(tmp_path / "auth.db"))
    for u, (pw, role) in USERS.items():
        server._auth.create_user(u, pw, role)
    return core


def as_user(u):
    c = client()
    csrf = login(c, u, USERS[u][0])
    c.headers.update({"X-CSRF-Token": csrf})
    return c


def cams_of(items):
    return {x["camera"] for x in items}


def test_full_access_user_and_superadmin_see_everything(env):
    for u in ("full", "admin"):
        c = as_user(u)
        assert cams_of(c.get("/api/incidents").json()["items"]) == {"office1", "office2"}
        assert c.get("/api/stats").json()["events"] == 4


def test_office2_only_user_is_filtered_before_counting_and_aggregation(env):
    c = as_user("o2")
    r = c.get("/api/incidents").json()
    assert cams_of(r["items"]) == {"office2"} and r["total"] == 2
    st = c.get("/api/stats").json()
    assert st["events"] == 2 and set(st["per_camera"]) == {"office2"}
    assert cams_of(c.get("/api/events").json()) == {"office2"}
    assert [x["name"] for x in c.get("/api/config").json()["cameras"]] == ["office2"]
    assert c.get("/api/incidents?camera=office1").json()["total"] == 0


def test_direct_guessed_ids_on_hidden_cameras_are_404(env):
    c = as_user("o2")
    hidden = env.ids[1]                                          # office1
    assert c.get(f"/api/incidents/{hidden}").status_code == 404
    assert c.get(f"/api/events/{hidden}/image").status_code == 404
    assert c.post(f"/api/incidents/{hidden}/feedback", json={"kind": "correct"}).status_code == 404
    assert c.get(f"/api/incidents/{env.ids[0]}").status_code == 200


def test_no_camera_user_sees_nothing(env):
    c = as_user("none")
    assert c.get("/api/incidents").json()["total"] == 0 and c.get("/api/stats").json()["events"] == 0
    assert c.get("/api/config").json()["cameras"] == []
    assert c.post("/api/stream/office2/webrtc", content="v=0").status_code == 404


def test_revoked_mid_session_applies_on_the_next_request(env):
    c = as_user("full")
    assert c.get(f"/api/incidents/{env.ids[1]}").status_code == 200
    env.cfg["auth"]["camera_access"]["full"] = ["office2"]        # permission changed while signed in
    assert c.get(f"/api/incidents/{env.ids[1]}").status_code == 404
    assert cams_of(c.get("/api/incidents").json()["items"]) == {"office2"}


def test_assistant_and_people_fail_closed_for_restricted_accounts(env):
    c = as_user("o2")
    MSG = "limited to some cameras"
    assert MSG in c.post("/api/assistant/ask", json={"text": "how many incidents today"}).text
    assert MSG in c.get("/api/assistant/conversations").text
    assert MSG in c.get(f"/api/incidents/{env.ids[0]}/assignment").text
    assert MSG in c.get("/api/people").text
    assert MSG not in as_user("full").get("/api/assistant/meta").text         # unrestricted: unchanged


def test_superadmin_policy_is_explicit_even_if_listed(env):
    env.cfg["auth"]["camera_access"]["admin"] = ["office2"]
    c = as_user("admin")
    assert cams_of(c.get("/api/incidents").json()["items"]) == {"office1", "office2"}


def test_default_without_rules_is_the_old_behaviour(env):
    env.cfg["auth"] = {}
    c = as_user("o2")
    assert c.get("/api/stats").json()["events"] == 4
    assert "limited to some cameras" not in c.get("/api/assistant/conversations").text


def test_camera_images_are_not_cacheable_across_users(env, tmp_path):
    p = tmp_path / "x.jpg"
    p.write_bytes(b"\xff\xd8jpeg")
    env.store.db.execute("UPDATE events SET image_path=? WHERE id=?", (str(p), env.ids[0]))
    env.store.db.commit()
    r = as_user("full").get(f"/api/events/{env.ids[0]}/image")
    assert r.status_code == 200 and "no-store" in r.headers["cache-control"]


def test_mixed_camera_identity_never_reveals_the_hidden_camera():
    from test_identity import api_client, make_runtime
    rt = make_runtime()
    c = api_client(rt, [{"office2"}])
    body = c.get("/api/reid/identities").text
    assert "office1" not in body and "office2" in body
