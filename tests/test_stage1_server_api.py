"""Hermetic API tests for Stage 1 v1 Incidents and Coverage endpoints."""
import time
import types
import pytest
from fastapi.testclient import TestClient

from app import server
from app.auth import Auth, hash_password
from app.store import Store
from app.coverage import CoverageStore, CameraCoverageTracker
from app.posture.store import PostureStore
from app.zones.store import ZoneStore

HOST = "testserver"


class FakeCore:
    def __init__(self, tmp):
        self.cfg = {
            "auth": {},
            "episode": {"usage_s": 3.0},
            "go2rtc": {"api": "http://127.0.0.1:1"},
            "video": {"publish_annotated": False},
            "judge": {}
        }
        self.cams = [
            types.SimpleNamespace(
                name="office2",
                stream="cam2_2k",
                out_stream="x",
                alerts=True,
                vlm=True,
                epoch=0,
                state=lambda now, stall: "healthy",
                fps_now=lambda now=None: 10.0,
                coverage_tracker=CameraCoverageTracker("office2")
            ),
            types.SimpleNamespace(
                name="office1",
                stream="c302_2k",
                out_stream="y",
                alerts=False,
                vlm=False,
                epoch=1,
                state=lambda now, stall: "healthy",
                fps_now=lambda now=None: 8.5,
                coverage_tracker=CameraCoverageTracker("office1")
            )
        ]
        self.store = Store(str(tmp / "ev.db"))
        self.posture = types.SimpleNamespace(store=PostureStore(str(tmp / "posture.db"), str(tmp / "pimg")))
        self.zone_store = ZoneStore(str(tmp / "zone.db"), str(tmp / "zimg"))
        self.coverage_store = CoverageStore(str(tmp / "coverage.db"))
        self.judge_mode = "vlm"
        self.tg = types.SimpleNamespace(token="SECRET")
        self.updates = []
        self.feedback = []

    def health(self):
        return {"status": "ok"}


@pytest.fixture
def api_env(tmp_path, monkeypatch):
    auth_path = str(tmp_path / "auth.db")
    monkeypatch.setenv("PW_AUTH_DB", auth_path)
    core = FakeCore(tmp_path)
    server._core = core
    server._incident_adapter = None
    server._coverage_store = None
    server._auth = Auth(auth_path)
    server._auth.create_user("super", "SuperSecret123", "superadmin")
    server._auth.create_user("view", "ViewerSecret123", "viewer")
    server._auth.create_user("restricted", "Restricted123", "viewer")
    key = server._auth.create_key("ci-machine")
    return {"core": core, "key": key, "tmp": tmp_path}


def login(client: TestClient, username="super", password="SuperSecret123") -> tuple[str, str]:
    r = client.post("/api/auth/login", json={"username": username, "password": password},
                    headers={"Host": HOST, "Origin": f"http://{HOST}"})
    assert r.status_code == 200
    token = r.cookies.get("nm_session")
    me = client.get("/api/auth/me").json()
    csrf = me.get("csrf", "")
    return token, csrf


def test_unauthenticated_v1_endpoints_rejected(api_env):
    c = TestClient(server.app, base_url=f"http://{HOST}")
    assert c.get("/api/v1/incidents").status_code == 401
    assert c.get("/api/v1/incidents/inc:default:phone:1").status_code == 401
    assert c.get("/api/v1/coverage").status_code == 401
    assert c.get("/api/v1/coverage/office2/breakdown").status_code == 401


def test_machine_key_can_read_v1_incidents_and_coverage(api_env):
    c = TestClient(server.app, base_url=f"http://{HOST}")
    headers = {"Authorization": f"Bearer {api_env['key']}"}

    # Seed one phone event
    st = api_env["core"].store
    eid = st.open_event(camera="office2", track_id=1, started_at=1000.0, image_path=None, judge="vlm", episode="ep1")
    st.update_event(eid, duration=3.5, active_use_s=3.5, alerted=1, feedback="correct", feedback_by="console:super")

    # Seed coverage interval
    cov = api_env["core"].coverage_store
    cov.record_transition("default", "office2", "video", "healthy", "healthy", stream_epoch=0, now_utc=1000.0)

    # 1. Search v1 incidents
    r_inc = c.get("/api/v1/incidents", headers=headers)
    assert r_inc.status_code == 200
    data = r_inc.json()
    assert data["total"] == 1
    item = data["items"][0]
    assert item["schema_version"] == 1
    assert item["incident_id"] == f"inc:default:phone:{eid}"
    assert item["observed_activity"]["supported_duration_s"] == 3.5
    assert item["policy_assessment"]["status"] == "not_evaluated"

    # 2. Get single v1 incident
    r_single = c.get(f"/api/v1/incidents/inc:default:phone:{eid}", headers=headers)
    assert r_single.status_code == 200
    assert r_single.json()["incident_id"] == f"inc:default:phone:{eid}"

    # 3. Read coverage
    r_cov = c.get("/api/v1/coverage", headers=headers)
    assert r_cov.status_code == 200
    cov_data = r_cov.json()
    assert len(cov_data["cameras"]) == 2
    assert cov_data["cameras"][0]["camera_id"] == "office2"

    # 4. Coverage breakdown
    r_bk = c.get("/api/v1/coverage/office2/breakdown?hours=1", headers=headers)
    assert r_bk.status_code == 200
    assert "monitored_s" in r_bk.json()


def test_camera_permission_filtering_on_v1_routes(api_env):
    core = api_env["core"]
    core.cfg["auth"] = {"camera_access": {"restricted": ["office1"]}}

    # office1 and office2 events
    st = core.store
    eid1 = st.open_event(camera="office1", track_id=1, started_at=1000.0, image_path=None)
    st.update_event(eid1, duration=2.0)
    eid2 = st.open_event(camera="office2", track_id=2, started_at=1005.0, image_path=None)
    st.update_event(eid2, duration=2.0)

    c = TestClient(server.app, base_url=f"http://{HOST}")
    token, _ = login(c, "restricted", "Restricted123")
    c.cookies.set("nm_session", token)

    # Restricted user sees only office1
    r = c.get("/api/v1/incidents")
    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 1
    assert data["items"][0]["camera_ids"] == ["office1"]

    # Direct access to office2 incident is 404
    assert c.get(f"/api/v1/incidents/inc:default:phone:{eid2}").status_code == 404
    # Direct access to office1 incident is 200
    assert c.get(f"/api/v1/incidents/inc:default:phone:{eid1}").status_code == 200

    # Coverage endpoint shows only office1
    cov_r = c.get("/api/v1/coverage")
    assert cov_r.status_code == 200
    cam_names = [x["camera_id"] for x in cov_r.json()["cameras"]]
    assert cam_names == ["office1"]
