"""Hermetic comprehensive tests for Factory Evolution Stage 1:
- Shifts & Breaks Engine
- Zone typology (workstation, break_area, restricted_area, hazard)
- Break & Break Area Alert Suppression / Excusal
- Review Queue API & Actions
"""
from datetime import datetime
import json
import sqlite3
import pytest
from zoneinfo import ZoneInfo
from fastapi.testclient import TestClient

from app.shifts.engine import ShiftEngine
from app.shifts.model import BreakInterval, Shift, ShiftSchedule
from app.zones.model import Zone, validate
from app.store import Store
from app import server


def test_shift_engine_break_suppression(tmp_path):
    tz = ZoneInfo("Asia/Tashkent")
    sched = ShiftSchedule.default()
    engine = ShiftEngine(sched, storage_path=str(tmp_path / "shifts.json"))

    # Working time: 10:30
    t_work = datetime(2026, 9, 30, 10, 30, tzinfo=tz).timestamp()
    in_break, bname = engine.is_in_break(t_work)
    assert in_break is False
    assert bname is None

    # Lunch break: 12:15
    t_lunch = datetime(2026, 9, 30, 12, 15, tzinfo=tz).timestamp()
    in_break, bname = engine.is_in_break(t_lunch)
    assert in_break is True
    assert bname == "Tushlik"

    # Status check
    st = engine.status(t_lunch)
    assert st["state"] == "break"
    assert st["break"] == "Tushlik"
    assert st["is_work_time"] is False


def test_zone_typology():
    # Valid zones with different zone_types
    for ztype in ("hazard", "workstation", "break_area", "restricted_area"):
        raw = {
            "zones": [{
                "id": f"z_{ztype}",
                "name": f"Zone {ztype}",
                "polygon": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5]],
                "space": "image",
                "cameras": ["office1"],
                "zone_type": ztype,
            }]
        }
        zs = validate(raw, ["office1"])
        assert len(zs.zones) == 1
        assert zs.zones[0].zone_type == ztype

    # Invalid zone_type fails validation
    bad_raw = {
        "zones": [{
            "id": "z_bad",
            "name": "Invalid zone",
            "polygon": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5]],
            "space": "image",
            "cameras": ["office1"],
            "zone_type": "disallowed_type",
        }]
    }
    with pytest.raises(ValueError, match="zone_type must be one of"):
        validate(bad_raw, ["office1"])


def test_store_review_queue_and_excuse(tmp_path):
    p = tmp_path / "test_store.db"
    store = Store(str(p))

    # Open normal unreviewed event
    eid1 = store.open_event("office1", 1, 100.0, None, "vlm", episode="ep1")
    ev1 = store.get(eid1)
    assert ev1["use_status"] == "live"
    assert ev1["review_status"] == "unreviewed"
    assert ev1["feedback"] is None

    # Open excused break event
    eid2 = store.open_event(
        "office1", 2, 200.0, None, "vlm", episode="ep2",
        use_status="excused_break", review_status="excused", review_reason="Break (Tushlik)"
    )
    ev2 = store.get(eid2)
    assert ev2["use_status"] == "excused_break"
    assert ev2["review_status"] == "excused"
    assert ev2["review_reason"] == "Break (Tushlik)"

    # Pending reviews should return eid1 but not eid2 (since eid2 was already excused)
    pending = store.pending_reviews()
    pending_ids = [r["id"] for r in pending]
    assert eid1 in pending_ids
    assert eid2 not in pending_ids

    # Review eid1: confirm
    store.set_review(eid1, "confirmed", by="supervisor")
    ev1_reviewed = store.get(eid1)
    assert ev1_reviewed["review_status"] == "confirmed"
    assert ev1_reviewed["feedback"] == "correct"
    assert ev1_reviewed["reviewed_by"] == "supervisor"

    # Search by review status
    res_confirmed = store.search(review="correct")
    assert any(x["id"] == eid1 for x in res_confirmed["items"])

    res_excused = store.search(review="excused")
    assert any(x["id"] == eid2 for x in res_excused["items"])


def test_server_shifts_and_reviews_api(tmp_path, monkeypatch):
    p = tmp_path / "server_test.db"
    store = Store(str(p))
    sched = ShiftSchedule.default()
    shifts_engine = ShiftEngine(sched, storage_path=str(tmp_path / "shifts.json"))

    class FakeCore:
        def __init__(self):
            self.store = store
            self.shifts = shifts_engine
            self.cams = []
            self.posture = None
            self.zone_store = None
            self.cfg = {"auth": {}}

        def on_feedback(self, eid, kind, who):
            return 1

    fake_core = FakeCore()
    monkeypatch.setattr(server, "_core", fake_core)

    client = TestClient(server.app)

    # Bypass auth for unit test by mocking viewer and writer
    from app.server import Principal
    from app.auth import Session

    dummy_session = Session(user_id=1, username="admin", role="superadmin", csrf="test_csrf", expires=9999999999, sid_hash="test_hash")
    dummy_principal = Principal(dummy_session)
    server.app.dependency_overrides[server.viewer] = lambda: dummy_principal
    server.app.dependency_overrides[server.writer] = lambda: dummy_principal
    server.app.dependency_overrides[server.admin] = lambda: dummy_principal
    server.app.dependency_overrides[server.reader] = lambda: dummy_principal

    # 1. Test GET /api/shifts
    r = client.get("/api/shifts")
    assert r.status_code == 200
    data = r.json()
    assert "schedule" in data
    assert "status" in data
    assert data["schedule"]["timezone"] == "Asia/Tashkent"

    # 2. Test GET /api/shifts/status
    r_stat = client.get("/api/shifts/status")
    assert r_stat.status_code == 200
    assert "state" in r_stat.json()

    # 3. Test POST /api/shifts
    new_sched = sched.to_dict()
    new_sched["timezone"] = "Asia/Tashkent"
    r_post = client.post("/api/shifts", json=new_sched)
    assert r_post.status_code == 200
    assert r_post.json()["ok"] is True

    # 4. Create an event in store and test Review Queue
    eid = store.open_event("office1", 10, 500.0, None, "vlm")

    # GET /api/reviews/pending
    r_pend = client.get("/api/reviews/pending")
    assert r_pend.status_code == 200
    p_data = r_pend.json()
    assert p_data["total"] >= 1
    assert any(x["id"] == eid for x in p_data["items"])

    # POST /api/reviews/{eid}/action -> confirm
    r_act = client.post(f"/api/reviews/{eid}/action", json={"action": "confirm"})
    assert r_act.status_code == 200
    assert r_act.json()["action"] == "confirm"
    assert r_act.json()["status"] == "confirmed"

    ev = store.get(eid)
    assert ev["review_status"] == "confirmed"
    assert ev["feedback"] == "correct"

    # Test Excuse action on another event
    eid2 = store.open_event("office1", 11, 600.0, None, "vlm")
    r_excuse = client.post(f"/api/reviews/{eid2}/action", json={"action": "excuse", "reason": "Ish qo'ng'irog'i"})
    assert r_excuse.status_code == 200
    assert r_excuse.json()["action"] == "excuse"
    assert r_excuse.json()["status"] == "excused"

    ev2 = store.get(eid2)
    assert ev2["review_status"] == "excused"
    assert ev2["review_reason"] == "Ish qo'ng'irog'i"

    # 5. Test review stats
    stats = store.review_stats()
    assert stats["confirmed"] == 1
    assert stats["excused"] == 1
    assert stats["total_reviewed"] == 2
    assert stats["accuracy_pct"] == 100.0

    r_stats = client.get("/api/reviews/stats")
    assert r_stats.status_code == 200
    st_data = r_stats.json()
    assert st_data["confirmed"] == 1
    assert st_data["excused"] == 1
    assert st_data["accuracy_pct"] == 100.0

    # 6. Test GET /api/incidents/summary contains pending_review
    r_sum = client.get("/api/incidents/summary")
    assert r_sum.status_code == 200
    assert "pending_review" in r_sum.json()
    assert "review_stats" in r_sum.json()

    server.app.dependency_overrides.clear()
