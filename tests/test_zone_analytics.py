"""Unit tests for Zone Presence & Workstation Time Analytics."""
import time
from app.zones.analytics import aggregate_zone_analytics, export_zone_analytics_csv, get_day_boundaries
from app.zones.model import Zone, ZoneSet


class DummyZoneStore:
    def __init__(self, rows):
        import sqlite3
        import threading
        self._lock = threading.Lock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""
            CREATE TABLE zone_events (
                id INTEGER PRIMARY KEY,
                zone_id TEXT,
                zone TEXT,
                camera TEXT,
                track_id INTEGER,
                at REAL,
                first_inside_at REAL,
                ended_at REAL,
                dwell_s REAL,
                duplicate INTEGER DEFAULT 0,
                state TEXT DEFAULT 'closed'
            )
        """)
        for r in rows:
            self.db.execute("""
                INSERT INTO zone_events(id, zone_id, zone, camera, track_id, at, first_inside_at, ended_at, dwell_s, duplicate, state)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                r.get("id"),
                r.get("zone_id"),
                r.get("zone"),
                r.get("camera"),
                r.get("track_id"),
                r.get("at"),
                r.get("first_inside_at"),
                r.get("ended_at"),
                r.get("dwell_s"),
                r.get("duplicate", 0),
                r.get("state", "closed"),
            ))
        self.db.commit()


def test_zone_analytics_aggregation():
    t0 = 1790760000.0  # reference timestamp
    rows = [
        # Workstation 1 session: 120s
        {"id": 1, "zone_id": "ws_1", "zone": "Workstation 1", "camera": "office1", "track_id": 5, "at": t0, "first_inside_at": t0, "ended_at": t0 + 120, "dwell_s": 120.0},
        # Workstation 1 session: 300s
        {"id": 2, "zone_id": "ws_1", "zone": "Workstation 1", "camera": "office1", "track_id": 5, "at": t0 + 500, "first_inside_at": t0 + 500, "ended_at": t0 + 800, "dwell_s": 300.0},
        # Break area session: 600s
        {"id": 3, "zone_id": "break_1", "zone": "Break Area 1", "camera": "office1", "track_id": 6, "at": t0 + 1000, "first_inside_at": t0 + 1000, "ended_at": t0 + 1600, "dwell_s": 600.0},
        # Micro-touch: 1.0s (under 2s threshold)
        {"id": 4, "zone_id": "ws_1", "zone": "Workstation 1", "camera": "office1", "track_id": 7, "at": t0 + 1700, "first_inside_at": t0 + 1700, "ended_at": t0 + 1701, "dwell_s": 1.0},
    ]
    store = DummyZoneStore(rows)

    z1 = Zone(id="ws_1", name="Workstation 1", polygon=[[0, 0], [1, 1]], zone_type="workstation", cameras=["office1"])
    z2 = Zone(id="break_1", name="Break Area 1", polygon=[[2, 2], [3, 3]], zone_type="break_area", cameras=["office1"])
    zs = ZoneSet(zones=[z1, z2])

    res = aggregate_zone_analytics(store, zs, from_ts=t0 - 100, to_ts=t0 + 2000, min_dwell_s=2.0)

    # Micro-touch should be filtered out -> exactly 3 visits
    assert res["total_visits"] == 3
    assert res["total_dwell_s"] == 120.0 + 300.0 + 600.0

    # Summary by type
    ws_summary = res["summary"]["workstation"]
    assert ws_summary["visits"] == 2
    assert ws_summary["dwell_s"] == 420.0
    assert ws_summary["avg_dwell_s"] == 210.0

    break_summary = res["summary"]["break_area"]
    assert break_summary["visits"] == 1
    assert break_summary["dwell_s"] == 600.0

    # Zones breakdown
    assert len(res["zones"]) == 2
    ws_zone = next(z for z in res["zones"] if z["zone_id"] == "ws_1")
    assert ws_zone["dwell_s"] == 420.0
    assert ws_zone["max_dwell_s"] == 300.0
    assert ws_zone["visits"] == 2

    # Hourly buckets
    assert len(res["hourly"]) == 24
    total_hourly_visits = sum(h["visits"] for h in res["hourly"])
    assert total_hourly_visits == 3

    # CSV Export
    csv_str = export_zone_analytics_csv(res)
    assert "NUMENOR ZONE ANALYTICS REPORT" in csv_str
    assert "Workstation 1" in csv_str
    assert "Break Area 1" in csv_str


def test_server_zone_analytics_endpoints(monkeypatch):
    from fastapi.testclient import TestClient
    from app import server
    from app.server import Principal
    from app.auth import Session

    t0 = 1790760000.0
    rows = [
        {"id": 1, "zone_id": "ws_1", "zone": "Workstation 1", "camera": "office1", "track_id": 5, "at": t0, "first_inside_at": t0, "ended_at": t0 + 120, "dwell_s": 120.0},
    ]
    store = DummyZoneStore(rows)
    z1 = Zone(id="ws_1", name="Workstation 1", polygon=[[0, 0], [1, 1]], zone_type="workstation", cameras=["office1"])
    zs = ZoneSet(zones=[z1])

    class FakeZonesManager:
        def __init__(self):
            self.zs = zs

    class FakeZonesCore:
        def __init__(self):
            self.zone_store = store
            self.zones = FakeZonesManager()
            self.cams = []

    monkeypatch.setattr(server, "_zones", lambda: FakeZonesCore())

    dummy_session = Session(user_id=1, username="admin", role="admin", csrf="test_csrf", expires=time.time() + 3600, sid_hash="hash")
    dummy_principal = Principal(dummy_session)

    server.app.dependency_overrides[server.viewer] = lambda: dummy_principal
    server.app.dependency_overrides[server.admin] = lambda: dummy_principal
    server.app.dependency_overrides[server.writer] = lambda: dummy_principal

    client = TestClient(server.app)

    # 1. Test GET /api/zones/analytics
    r = client.get(f"/api/zones/analytics?from_ts={t0-10}&to_ts={t0+200}")
    assert r.status_code == 200
    data = r.json()
    assert "summary" in data
    assert "workstation" in data["summary"]
    assert data["summary"]["workstation"]["visits"] == 1
    assert data["summary"]["workstation"]["dwell_s"] == 120.0

    # 2. Test GET /api/zones/analytics/export.csv
    r_csv = client.get(f"/api/zones/analytics/export.csv?from_ts={t0-10}&to_ts={t0+200}")
    assert r_csv.status_code == 200
    assert "text/csv" in r_csv.headers["content-type"]
    assert "attachment" in r_csv.headers["content-disposition"]
    assert "Workstation 1" in r_csv.text

