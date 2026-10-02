"""Zone Presence & Workstation Time Analytics Engine.

Calculates workstation dwell time, session breakdowns, break area presence,
and hourly occupancy distributions across configured zones.
"""
from __future__ import annotations

import csv
import io
import threading
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

TZ_TASHKENT = ZoneInfo("Asia/Tashkent")


def _get_tz() -> ZoneInfo:
    return TZ_TASHKENT


def get_day_boundaries(day_ts: float | None = None, tz: ZoneInfo | None = None) -> tuple[float, float]:
    """Returns (start_of_day_ts, end_of_day_ts) in the given timezone."""
    tz = tz or _get_tz()
    dt = datetime.fromtimestamp(day_ts if day_ts is not None else time.time(), tz=tz)
    start_dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    end_dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
    return start_dt.timestamp(), end_dt.timestamp()


def aggregate_zone_analytics(
    zone_store,
    zone_set,
    from_ts: float | None = None,
    to_ts: float | None = None,
    cameras: list[str] | None = None,
    zone_id: str | None = None,
    zone_type: str | None = None,
    min_dwell_s: float = 2.0,
    zone_engine: Any = None,
) -> dict[str, Any]:
    """Aggregates zone presence, dwell durations, and hourly occupancy."""
    now = time.time()
    tz = _get_tz()

    if from_ts is None or to_ts is None:
        def_start, def_end = get_day_boundaries(now, tz)
        from_ts = from_ts if from_ts is not None else def_start
        to_ts = to_ts if to_ts is not None else def_end

    # Build lookup of configured zones: {zid: {id, name, type, cameras, ...}}
    zone_lookup: dict[str, dict[str, Any]] = {}
    if zone_set and hasattr(zone_set, "zones"):
        for z in (z for z in zone_set.zones if getattr(z, "zone_type", "") != "desk"):   # desks: app/workspaces
            zone_lookup[z.id] = {
                "id": z.id,
                "name": z.name,
                "type": getattr(z, "zone_type", "workstation") or "workstation",
                "cameras": list(z.cameras or []),
                "enabled": getattr(z, "enabled", True),
            }

    # Query zone_events from database
    where = ["at >= ?", "at <= ?", "duplicate = 0"]
    params: list[Any] = [from_ts, to_ts]

    if cameras is not None:
        if not cameras:
            return _empty_analytics_result(from_ts, to_ts, zone_lookup)
        q = ",".join("?" * len(cameras))
        where.append(f"camera IN ({q})")
        params.extend(cameras)

    if zone_id:
        where.append("zone_id = ?")
        params.append(zone_id)

    query = f"SELECT * FROM zone_events WHERE {' AND '.join(where)} ORDER BY at DESC"

    with zone_store._lock:
        rows = [dict(r) for r in zone_store.db.execute(query, params).fetchall()]

    # Filter and aggregate
    summary_by_type: dict[str, dict[str, float]] = {
        "workstation": {"dwell_s": 0.0, "visits": 0},
        "break_area": {"dwell_s": 0.0, "visits": 0},
        "restricted_area": {"dwell_s": 0.0, "visits": 0},
        "hazard": {"dwell_s": 0.0, "visits": 0},
    }

    by_zone_data: dict[str, dict[str, Any]] = {}
    for zid, zinfo in zone_lookup.items():
        by_zone_data[zid] = {
            "zone_id": zid,
            "zone_name": zinfo["name"],
            "zone_type": zinfo["type"],
            "cameras": zinfo["cameras"],
            "dwell_s": 0.0,
            "visits": 0,
            "max_dwell_s": 0.0,
        }

    # Hourly buckets: 0 to 23
    hourly: list[dict[str, Any]] = [
        {
            "hour": h,
            "label": f"{h:02d}:00",
            "workstation_dwell_s": 0.0,
            "break_dwell_s": 0.0,
            "other_dwell_s": 0.0,
            "total_dwell_s": 0.0,
            "visits": 0,
        }
        for h in range(24)
    ]

    recent_sessions: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []

    # Map currently active visits from memory if zone_engine is available
    active_by_key: dict[str, Any] = {}
    if zone_engine is not None and hasattr(zone_engine, "visits"):
        with getattr(zone_engine, "lock", threading.RLock()):
            for v in zone_engine.visits.values():
                if getattr(v, "state", None) in ("inside", "candidate_exit"):
                    active_by_key[getattr(v, "id", "")] = v

    for r in rows:
        # Determine actual dwell duration
        start_at = float(r.get("first_inside_at") or r["at"])
        ended_at = r.get("ended_at")
        last_supported = float(r.get("last_supported_at") or r.get("qualified_at") or start_at)
        state = r.get("state", "closed")
        ev_key = r.get("event_key") or ""

        is_active = False
        if ended_at is not None:
            dwell_s = max(float(r.get("dwell_s") or 0.0), float(ended_at) - start_at)
        elif ev_key in active_by_key:
            # Active in memory right now!
            v = active_by_key[ev_key]
            dwell_s = max(float(getattr(v, "credit", 0.0)), now - start_at)
            ended_at = None
            is_active = True
        elif state == "open":
            # State is open in database (and ended_at is NULL).
            # If within active query window and current day:
            if (to_ts is None or to_ts >= now - 60) and (now - start_at < 86400):
                dwell_s = max(float(r.get("dwell_s") or 0.0), now - start_at)
                ended_at = None
                is_active = True
            else:
                dwell_s = max(float(r.get("dwell_s") or 0.0), max(0.0, last_supported - start_at))
                ended_at = last_supported
        else:
            # Stale or closed session without an explicit ended_at timestamp
            dwell_s = max(float(r.get("dwell_s") or 0.0), max(0.0, last_supported - start_at))
            ended_at = last_supported

        # Ignore accidental micro-touches shorter than threshold
        if dwell_s < min_dwell_s:
            continue

        zid = r.get("zone_id") or ""
        zinfo = zone_lookup.get(zid)
        ztype = zinfo["type"] if zinfo else "workstation"
        zname = zinfo["name"] if zinfo else r.get("zone", zid)

        zname_lower = (zname or "").lower()
        if zinfo is None or ztype == "workstation":
            if "danger" in zname_lower or "hazard" in zname_lower:
                ztype = "hazard"
            elif "restricted" in zname_lower or "taqiqlangan" in zname_lower:
                ztype = "restricted_area"
            elif "break" in zname_lower or "dam olish" in zname_lower:
                ztype = "break_area"

        if zone_type and ztype != zone_type:
            continue

        # Aggregate summary
        if ztype not in summary_by_type:
            summary_by_type[ztype] = {"dwell_s": 0.0, "visits": 0}
        summary_by_type[ztype]["dwell_s"] += dwell_s
        summary_by_type[ztype]["visits"] += 1

        # Aggregate by zone
        if zid not in by_zone_data:
            by_zone_data[zid] = {
                "zone_id": zid,
                "zone_name": zname,
                "zone_type": ztype,
                "cameras": [r.get("camera", "")],
                "dwell_s": 0.0,
                "visits": 0,
                "max_dwell_s": 0.0,
            }
        by_zone_data[zid]["dwell_s"] += dwell_s
        by_zone_data[zid]["visits"] += 1
        by_zone_data[zid]["max_dwell_s"] = max(by_zone_data[zid]["max_dwell_s"], dwell_s)

        # Aggregate hourly
        try:
            dt = datetime.fromtimestamp(start_at, tz=tz)
            h_idx = dt.hour
            hourly[h_idx]["visits"] += 1
            hourly[h_idx]["total_dwell_s"] += dwell_s
            if ztype == "workstation":
                hourly[h_idx]["workstation_dwell_s"] += dwell_s
            elif ztype == "break_area":
                hourly[h_idx]["break_dwell_s"] += dwell_s
            else:
                hourly[h_idx]["other_dwell_s"] += dwell_s
        except Exception:
            pass

        # Build session record (up to 500 for pagination)
        if len(recent_sessions) < 500:
            start_dt = datetime.fromtimestamp(start_at, tz=tz)
            end_dt = datetime.fromtimestamp(ended_at, tz=tz) if (ended_at and not is_active) else None
            recent_sessions.append({
                "id": r["id"],
                "zone_id": zid,
                "zone_name": zname,
                "zone_type": ztype,
                "camera": r.get("camera", ""),
                "track_id": r.get("track_id"),
                "start_ts": start_at,
                "start_time": start_dt.strftime("%H:%M:%S"),
                "end_time": "Active" if (is_active or not end_dt) else end_dt.strftime("%H:%M:%S"),
                "dwell_s": round(dwell_s, 1),
                "dwell_min": round(dwell_s / 60.0, 1),
                "state": "open" if is_active else r.get("state", "closed"),
            })

        # Collect violation snapshots for safety report (restricted & danger zones)
        if ztype in ("restricted_area", "hazard") and len(violations) < 200:
            start_dt = datetime.fromtimestamp(start_at, tz=tz)
            violations.append({
                "id": r["id"],
                "zone_id": zid,
                "zone_name": zname,
                "zone_type": ztype,
                "camera": r.get("camera", ""),
                "track_id": r.get("track_id"),
                "start_time": start_dt.strftime("%H:%M:%S"),
                "date": start_dt.strftime("%Y-%m-%d"),
                "dwell_s": round(dwell_s, 1),
                "has_image": bool(r.get("image_path")),
                "image_path": r.get("image_path"),
                "image_url": f"/api/zones/events/{r['id']}/image" if r.get("image_path") else None,
            })

    # Include any in-memory active visits not yet present in database rows
    seen_keys = {r.get("event_key") for r in rows if r.get("event_key")}
    for v_id, v in active_by_key.items():
        if v_id in seen_keys:
            continue
        zid = getattr(v, "zone_id", None)
        if not zid or zid not in zone_lookup:
            continue
        zinfo = zone_lookup[zid]
        ztype = zinfo["type"]
        if zone_type and ztype != zone_type:
            continue
        start_at = float(getattr(v, "first_in_wall", None) or now)
        dwell_s = max(float(getattr(v, "credit", 0.0)), now - start_at)
        if dwell_s < min_dwell_s:
            continue

        if ztype not in summary_by_type:
            summary_by_type[ztype] = {"dwell_s": 0.0, "visits": 0}
        summary_by_type[ztype]["dwell_s"] += dwell_s
        summary_by_type[ztype]["visits"] += 1

        if zid not in by_zone_data:
            by_zone_data[zid] = {
                "zone_id": zid,
                "zone_name": zinfo["name"],
                "zone_type": ztype,
                "cameras": zinfo["cameras"],
                "dwell_s": 0.0,
                "visits": 0,
                "max_dwell_s": 0.0,
            }
        by_zone_data[zid]["dwell_s"] += dwell_s
        by_zone_data[zid]["visits"] += 1
        by_zone_data[zid]["max_dwell_s"] = max(by_zone_data[zid]["max_dwell_s"], dwell_s)

        if len(recent_sessions) < 500:
            start_dt = datetime.fromtimestamp(start_at, tz=tz)
            cam = v.key[0] if (isinstance(getattr(v, "key", None), tuple) and len(v.key) > 0) else (zinfo["cameras"][0] if zinfo["cameras"] else "")
            tid = v.key[3] if (isinstance(getattr(v, "key", None), tuple) and len(v.key) > 3) else None
            recent_sessions.insert(0, {
                "id": f"live_{v.id}",
                "zone_id": zid,
                "zone_name": zinfo["name"],
                "zone_type": ztype,
                "camera": cam,
                "track_id": tid,
                "start_ts": start_at,
                "start_time": start_dt.strftime("%H:%M:%S"),
                "end_time": "Active",
                "dwell_s": round(dwell_s, 1),
                "dwell_min": round(dwell_s / 60.0, 1),
                "state": "open",
            })

    # Calculate averages and totals
    total_dwell = sum(item["dwell_s"] for item in summary_by_type.values())
    total_visits = sum(item["visits"] for item in summary_by_type.values())

    for tkey, tval in summary_by_type.items():
        vcount = tval["visits"]
        tval["avg_dwell_s"] = round(tval["dwell_s"] / vcount, 1) if vcount > 0 else 0.0
        tval["dwell_s"] = round(tval["dwell_s"], 1)

    zone_list = list(by_zone_data.values())
    for zd in zone_list:
        vcount = zd["visits"]
        zd["avg_dwell_s"] = round(zd["dwell_s"] / vcount, 1) if vcount > 0 else 0.0
        zd["dwell_s"] = round(zd["dwell_s"], 1)
        zd["max_dwell_s"] = round(zd["max_dwell_s"], 1)
    zone_list.sort(key=lambda x: (x["zone_type"] != "workstation", -x["dwell_s"]))

    return {
        "server_time": now,
        "from_ts": from_ts,
        "to_ts": to_ts,
        "total_dwell_s": round(total_dwell, 1),
        "total_visits": total_visits,
        "summary": summary_by_type,
        "zones": zone_list,
        "hourly": hourly,
        "sessions": recent_sessions,
        "violations": violations,
    }


def _empty_analytics_result(from_ts: float, to_ts: float, zone_lookup: dict) -> dict[str, Any]:
    return {
        "from_ts": from_ts,
        "to_ts": to_ts,
        "total_dwell_s": 0.0,
        "total_visits": 0,
        "summary": {
            "workstation": {"dwell_s": 0.0, "visits": 0, "avg_dwell_s": 0.0},
            "break_area": {"dwell_s": 0.0, "visits": 0, "avg_dwell_s": 0.0},
            "restricted_area": {"dwell_s": 0.0, "visits": 0, "avg_dwell_s": 0.0},
            "hazard": {"dwell_s": 0.0, "visits": 0, "avg_dwell_s": 0.0},
        },
        "zones": [],
        "hourly": [
            {"hour": h, "label": f"{h:02d}:00", "workstation_dwell_s": 0.0, "break_dwell_s": 0.0, "other_dwell_s": 0.0, "total_dwell_s": 0.0, "visits": 0}
            for h in range(24)
        ],
        "sessions": [],
        "violations": [],
    }


def export_zone_analytics_csv(analytics_data: dict[str, Any]) -> str:
    """Exports zone session and summary data to a standard CSV string."""
    buf = io.StringIO()
    writer = csv.writer(buf)

    # 1. Header & Summary
    writer.writerow(["NUMENOR ZONE ANALYTICS REPORT"])
    writer.writerow(["Generated At", datetime.now(_get_tz()).strftime("%Y-%m-%d %H:%M:%S")])
    writer.writerow([])

    writer.writerow(["ZONE SUMMARY"])
    writer.writerow(["Zone Name", "Zone Type", "Cameras", "Total Dwell (Minutes)", "Total Dwell (Seconds)", "Visits", "Avg Dwell (Seconds)", "Max Dwell (Seconds)"])
    for z in analytics_data.get("zones", []):
        cams = ", ".join(z.get("cameras", []))
        dwell_s = z.get("dwell_s", 0.0)
        writer.writerow([
            z.get("zone_name", ""),
            z.get("zone_type", ""),
            cams,
            round(dwell_s / 60.0, 1),
            dwell_s,
            z.get("visits", 0),
            z.get("avg_dwell_s", 0.0),
            z.get("max_dwell_s", 0.0),
        ])

    writer.writerow([])
    writer.writerow(["RECENT SESSIONS"])
    writer.writerow(["Session ID", "Zone Name", "Zone Type", "Camera", "Track ID", "Start Time", "End Time", "Dwell (Minutes)", "Dwell (Seconds)", "State"])
    for s in analytics_data.get("sessions", []):
        writer.writerow([
            s.get("id", ""),
            s.get("zone_name", ""),
            s.get("zone_type", ""),
            s.get("camera", ""),
            s.get("track_id", ""),
            s.get("start_time", ""),
            s.get("end_time", ""),
            s.get("dwell_min", 0.0),
            s.get("dwell_s", 0.0),
            s.get("state", ""),
        ])

    return buf.getvalue()
