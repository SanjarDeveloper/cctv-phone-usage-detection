"""Hermetic tests for Stage 1 Common Incident Contract and Adapter."""
import time
import pytest
from app.incidents.model import Incident, SCHEMA_VERSION
from app.incidents.adapter import IncidentAdapter, make_incident_id, parse_incident_id


class FakePhoneStore:
    def __init__(self, items=None, outbox=None):
        self.items = {it["id"]: it for it in (items or [])}
        self.outbox = outbox or {}

    def get(self, eid: int):
        return self.items.get(eid)

    def recipients(self, eid: int):
        return self.outbox.get(eid, [])

    def search(self, since=None, until=None, camera=None, review=None, cameras=None, offset=0, limit=50):
        matched = []
        for it in self.items.values():
            if camera and it.get("camera") != camera:
                continue
            if cameras is not None and it.get("camera") not in cameras:
                continue
            matched.append(it)
        return {"items": matched[offset:offset+limit], "total": len(matched)}


class FakePostureStore:
    def __init__(self, items=None):
        self.items = {it["id"]: it for it in (items or [])}

    def get(self, eid: int):
        return self.items.get(eid)

    def search(self, since=None, until=None, camera=None, review=None, cameras=None, offset=0, limit=50):
        matched = []
        for it in self.items.values():
            if camera and it.get("camera") != camera:
                continue
            if cameras is not None and it.get("camera") not in cameras:
                continue
            matched.append(it)
        return {"items": matched[offset:offset+limit], "total": len(matched)}


class FakeZoneStore:
    def __init__(self, items=None):
        self.items = {it["id"]: it for it in (items or [])}

    def get(self, eid: int):
        return self.items.get(eid)

    def search(self, since=None, until=None, camera=None, review=None, cameras=None, offset=0, limit=50):
        matched = []
        for it in self.items.values():
            if camera and it.get("camera") != camera:
                continue
            if cameras is not None and it.get("camera") not in cameras:
                continue
            matched.append(it)
        return {"items": matched[offset:offset+limit], "total": len(matched)}


def test_make_and_parse_incident_id():
    iid = make_incident_id("plant1", "phone", 42)
    assert iid == "inc:plant1:phone:42"
    site, mod, sid = parse_incident_id(iid)
    assert site == "plant1" and mod == "phone" and sid == "42"


def test_adapt_phone_event_separates_four_pillars():
    phone_ev = {
        "id": 101,
        "camera": "office2",
        "started_at": 1000.0,
        "ended_at": None,            # Ongoing episode: ending unknown
        "active_use_s": 4.5,
        "span_s": 6.0,
        "judge": "vlm",
        "feedback": "correct",
        "feedback_by": "console:admin",
        "feedback_at": 1010.0,
        "image_path": "/app/data/events/101.jpg",
        "track_id": 5,
        "session": "s123",
        "episode": "ep1"
    }
    recipients = [
        {"chat_id": "-10012345678", "state": "sent", "sent_at": 1005.0}
    ]

    ph_store = FakePhoneStore([phone_ev], {101: recipients})
    adapter = IncidentAdapter(ph_store, site_id="default")

    inc = adapter.get("inc:default:phone:101")
    assert inc is not None
    assert inc.schema_version == SCHEMA_VERSION
    assert inc.incident_id == "inc:default:phone:101"
    assert inc.lifecycle_state == "active"
    assert inc.ended_at is None          # Unknown end time stays strictly None

    # Pillar A: Observed Activity
    assert inc.observed_activity.activity_type == "phone_use"
    assert inc.observed_activity.supported_duration_s == 4.5
    assert inc.observed_activity.elapsed_span_s == 6.0
    assert inc.supported_duration_s != inc.elapsed_span_s  # Kept strictly separate

    # Pillar B: Policy Assessment
    assert inc.policy_assessment.status == "not_evaluated"

    # Pillar C: Human Review
    assert inc.human_review.status == "correct"
    assert inc.human_review.reviewed_by == "console:admin"

    # Pillar D: Notification Delivery
    assert inc.notification_delivery.state == "delivered"
    assert len(inc.notification_delivery.channels) == 1


def test_adapt_zone_event_interrupted_lifecycle():
    zone_ev = {
        "id": 202,
        "zone_id": "danger_lounge",
        "zone": "Lounge Danger Zone",
        "camera": "office1",
        "track_id": 12,
        "at": 2000.0,
        "first_inside_at": 2000.0,
        "qualified_at": 2002.0,
        "dwell_s": 2.5,
        "ended_at": 2005.0,
        "end_reason": "camera_reconnected",  # Camera disconnect must not be marked as exited
        "zone_version": 2,
        "floor_x": 1.25,
        "floor_y": 3.40,
        "sigma_m": 0.15,
        "approx": 0
    }

    z_store = FakeZoneStore([zone_ev])
    adapter = IncidentAdapter(FakePhoneStore(), None, z_store)

    inc = adapter.get("inc:default:zone:202")
    assert inc is not None
    assert inc.lifecycle_state == "interrupted"
    assert inc.end_reason == "camera_reconnected"
    assert inc.zone_ref["zone_id"] == "danger_lounge"
    assert inc.observed_activity.details["floor_x"] == 1.25


def test_permission_filtering_on_search_and_get():
    ph_ev1 = {"id": 1, "camera": "office1", "started_at": 100.0}
    ph_ev2 = {"id": 2, "camera": "office2", "started_at": 200.0}
    posture_ev = {"id": 10, "camera": "office2", "onset_at": 150.0}

    ph_store = FakePhoneStore([ph_ev1, ph_ev2])
    p_store = FakePostureStore([posture_ev])
    adapter = IncidentAdapter(ph_store, p_store, None)

    # Full access: sees all 3
    res_all = adapter.search(cameras={"office1", "office2"})
    assert res_all["total"] == 3

    # Restricted access: only office1
    res_restricted = adapter.search(cameras={"office1"})
    assert res_restricted["total"] == 1
    assert res_restricted["items"][0]["camera_ids"] == ["office1"]

    # Direct get of forbidden camera returns None (404)
    assert adapter.get("inc:default:phone:2", cameras={"office1"}) is None
    # Allowed camera returns incident
    assert adapter.get("inc:default:phone:1", cameras={"office1"}) is not None
