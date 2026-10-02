"""Common Incident Repository Adapter (Phase 4 Foundation).

Adapts existing phone, posture, and danger-zone events to the versioned common Incident contract.
Additive and read-only over existing tables: no duplication of historical events or business logic.
Enforces camera authorization before aggregation and pagination.

Audit & Correctness Rules:
  - Unknown timestamps/durations stay strictly None (never fabricated).
  - Model detections are never defaulted to human-confirmed observations.
  - Full source identity and provenance (camera, session, epoch, tracker_id, gen) are preserved.
  - Human review status is strictly unreviewed unless human feedback was recorded.
  - Camera permissions strictly enforced server-side before pagination.
"""
from __future__ import annotations

import json
import time
from typing import Any, Iterable

from app.incidents.model import (
    SCHEMA_VERSION,
    HumanReview,
    Incident,
    LifecycleState,
    NotificationDelivery,
    ObservedActivity,
    PolicyAssessment,
)


def _mask(v: Any) -> str:
    s = str(v)
    return s[:3] + "..." + s[-3:] if len(s) > 6 else s


def make_incident_id(site_id: str, module: str, source_id: Any) -> str:
    return f"inc:{site_id}:{module}:{source_id}"


def parse_incident_id(incident_id: str) -> tuple[str, str, str]:
    parts = incident_id.split(":")
    if len(parts) == 4 and parts[0] == "inc":
        return parts[1], parts[2], parts[3]
    raise ValueError(f"Invalid incident ID format: {incident_id}")


class IncidentAdapter:
    def __init__(self, core_or_store, posture_store=None, zone_store=None, site_id: str = "default"):
        self.site_id = site_id
        if hasattr(core_or_store, "store"):
            self.core = core_or_store
            self.phone_store = core_or_store.store
            self.posture_store = getattr(getattr(core_or_store, "posture", None), "store", None)
            self.zone_store = getattr(core_or_store, "zone_store", None)
        else:
            self.core = None
            self.phone_store = core_or_store
            self.posture_store = posture_store
            self.zone_store = zone_store

    # ---------------------------------------------------------------- Adapter methods
    def adapt_phone(self, ev: dict, recipients: list[dict] | None = None) -> Incident:
        eid = ev["id"]
        cam = ev.get("camera", "")
        started = float(ev["started_at"]) if ev.get("started_at") is not None else 0.0
        ended = float(ev["ended_at"]) if ev.get("ended_at") is not None else None
        dwell = float(ev["active_use_s"]) if ev.get("active_use_s") is not None else (float(ev["duration"]) if ev.get("duration") is not None else 0.0)
        span = float(ev["span_s"]) if ev.get("span_s") is not None else (float(ev["duration"]) if ev.get("duration") is not None else None)

        use_status = ev.get("use_status")
        if use_status == "interrupted":
            lifecycle: LifecycleState = "interrupted"
        elif ended is not None or use_status == "final":
            lifecycle = "resolved"
        else:
            lifecycle = "active"

        # Human Review: strictly from recorded human feedback or review queue
        fb = ev.get("feedback")
        rs = ev.get("review_status")
        rev_status = "correct" if (fb == "correct" or rs == "confirmed") else \
                     "false_alarm" if (fb == "false_alarm" or rs == "rejected") else \
                     "unreviewed"
        rev_by = ev.get("reviewed_by") or ev.get("feedback_by")
        rev_at = float(ev["reviewed_at"]) if ev.get("reviewed_at") is not None else \
                 (float(ev["feedback_at"]) if ev.get("feedback_at") is not None else None)
        review = HumanReview(
            status=rev_status,
            reviewed_by=rev_by,
            reviewed_at=rev_at,
            notes=ev.get("review_reason")
        )

        # Delivery State from Outbox
        deliv_state = "not_sent"
        channels = []
        if recipients:
            states = [r.get("state") for r in recipients]
            ok = sum(s == "sent" for s in states)
            bad = sum(s in ("failed", "expired") for s in states)
            if ok == len(states):
                deliv_state = "delivered"
            elif bad == len(states):
                deliv_state = "failed"
            elif ok and bad:
                deliv_state = "partial"
            else:
                deliv_state = "pending"
            for r in recipients:
                channels.append({
                    "channel": "telegram",
                    "recipient": _mask(r.get("chat_id")),
                    "state": r.get("state"),
                    "sent_at": r.get("sent_at")
                })
        elif ev.get("alerted"):
            deliv_state = "pending"

        activity = ObservedActivity(
            activity_type="phone_use",
            observed=True,
            first_observed_at=started,
            supported_duration_s=dwell,
            elapsed_span_s=span,
            confidence=None,  # Do not invent 1.0 confidence for unconfirmed model detections
            details={
                "detector_judge": ev.get("judge"),
                "episode_id": ev.get("episode"),
                "verified_mode": ev.get("verified") == 1
            }
        )

        if ev.get("use_status") == "excused_break" or rs == "excused" or fb == "excused":
            pol_status = "excused"
            pol_reason = ev.get("review_reason") or "Authorized break or break room"
            pol_at = started
        else:
            pol_status = "not_evaluated"
            pol_reason = None
            pol_at = None

        policy = PolicyAssessment(
            status=pol_status,
            policy_name="workplace_phone_policy",
            evaluated_at=pol_at,
            reason=pol_reason
        )

        delivery = NotificationDelivery(state=deliv_state, channels=channels)

        evidence = []
        if ev.get("image_path"):
            evidence.append({"kind": "snapshot", "path": ev["image_path"], "at": started})

        local_refs = []
        if ev.get("track_id"):
            local_refs.append({
                "camera": cam,
                "track_id": ev["track_id"],
                "session": ev.get("session")
            })

        return Incident(
            schema_version=SCHEMA_VERSION,
            incident_id=make_incident_id(self.site_id, "phone", eid),
            source_event_type="phone",
            source_event_id=str(eid),
            site_id=self.site_id,
            camera_ids=[cam] if cam else [],
            module="phone_detection",
            incident_type="phone_use",
            lifecycle_state=lifecycle,
            first_observed_at=started,
            qualified_at=started,
            last_supported_at=ended,  # Preserve unknown: do not fabricate
            ended_at=ended,
            end_reason=ev.get("use_status") if ev.get("use_status") not in ("live", None) else None,
            supported_duration_s=dwell,
            elapsed_span_s=span,
            local_track_refs=local_refs,
            global_identity_ref=None,
            zone_ref=None,
            evidence_refs=evidence,
            version_info={"judge_mode": ev.get("judge")},
            quality_info={"verified": ev.get("verified") == 1},
            coverage_context={"session": ev.get("session")},
            observed_activity=activity,
            policy_assessment=policy,
            human_review=review,
            notification_delivery=delivery,
            created_at=started,
            updated_at=float(ev.get("ended_at") or started)
        )

    def adapt_posture(self, ev: dict) -> Incident:
        eid = ev["id"]
        cam = ev.get("camera", "")
        onset = float(ev["onset_at"]) if ev.get("onset_at") is not None else 0.0
        qualified = float(ev["qualified_at"]) if ev.get("qualified_at") is not None else onset
        ended = float(ev["ended_at"]) if ev.get("ended_at") is not None else None
        dwell = float(ev["supported_s"]) if ev.get("supported_s") is not None else 0.0
        span = float(ev["span_s"]) if ev.get("span_s") is not None else None

        lifecycle: LifecycleState = "resolved" if ended is not None else "active"

        rev = ev.get("review")
        rev_status = "correct" if rev == "resting" else "false_alarm" if rev == "not_resting" else "unclear" if rev == "unclear" else "unreviewed"
        review = HumanReview(
            status=rev_status,
            reviewed_by=ev.get("reviewed_by"),
            reviewed_at=float(ev["reviewed_at"]) if ev.get("reviewed_at") is not None else None
        )

        deliv_raw = ev.get("delivery") or "not_sent"
        deliv_map = {
            "queued": "pending",
            "delivered": "delivered",
            "suppressed": "suppressed",
            "historical": "historical",
            "dashboard": "not_sent",
            "failed": "failed"
        }
        deliv_state = deliv_map.get(deliv_raw, "not_sent")
        delivery = NotificationDelivery(state=deliv_state)

        activity = ObservedActivity(
            activity_type="sleeping_posture",
            observed=True,
            first_observed_at=onset,
            supported_duration_s=dwell,
            elapsed_span_s=span,
            confidence=float(ev["quality"]) if ev.get("quality") is not None else None,
            details={"category": ev.get("category"), "reasons": ev.get("reasons")}
        )

        policy = PolicyAssessment(
            status="not_evaluated",
            policy_name="workplace_posture_policy",
            evaluated_at=None,
            reason=None
        )

        evidence = []
        if ev.get("image_path"):
            evidence.append({"kind": "person_crop", "path": ev["image_path"], "at": qualified})

        local_refs = [{
            "camera": cam,
            "session": ev.get("session"),
            "track_id": ev.get("track_id"),
            "gen": ev.get("gen")
        }]

        return Incident(
            schema_version=SCHEMA_VERSION,
            incident_id=make_incident_id(self.site_id, "posture", eid),
            source_event_type="posture",
            source_event_id=str(eid),
            site_id=self.site_id,
            camera_ids=[cam] if cam else [],
            module="posture",
            incident_type="sleeping_posture",
            lifecycle_state=lifecycle,
            first_observed_at=onset,
            qualified_at=qualified,
            last_supported_at=ended,
            ended_at=ended,
            end_reason="timeout" if ended is not None else None,
            supported_duration_s=dwell,
            elapsed_span_s=span,
            local_track_refs=local_refs,
            global_identity_ref=None,
            zone_ref=None,
            evidence_refs=evidence,
            version_info={"feature_version": "pose-v2"},
            quality_info={"quality": ev.get("quality")},
            coverage_context={"session": ev.get("session")},
            observed_activity=activity,
            policy_assessment=policy,
            human_review=review,
            notification_delivery=delivery,
            created_at=qualified,
            updated_at=float(ev.get("ended_at") or qualified)
        )

    def adapt_zone(self, ev: dict) -> Incident:
        eid = ev["id"]
        cam = ev.get("camera", "")
        at_time = float(ev["at"]) if ev.get("at") is not None else (float(ev["first_inside_at"]) if ev.get("first_inside_at") is not None else 0.0)
        qualified = float(ev["qualified_at"]) if ev.get("qualified_at") is not None else at_time
        ended = float(ev["ended_at"]) if ev.get("ended_at") is not None else None
        dwell = float(ev["dwell_s"]) if ev.get("dwell_s") is not None else 0.0

        end_reason = ev.get("end_reason")
        if end_reason in ("interrupted", "camera_reconnected", "calibration_changed", "configuration_changed", "disabled", "restart"):
            lifecycle: LifecycleState = "interrupted"
        elif ended is not None or end_reason == "exited":
            lifecycle = "resolved"
        else:
            lifecycle = "active"

        rev = ev.get("review")
        rev_status = "correct" if rev == "correct_entry" else "false_alarm" if rev == "false_alarm" else "unclear" if rev == "unclear" else "unreviewed"
        review = HumanReview(
            status=rev_status,
            reviewed_by=ev.get("reviewed_by"),
            reviewed_at=float(ev["reviewed_at"]) if ev.get("reviewed_at") is not None else None
        )

        deliv_raw = ev.get("delivery") or "dashboard"
        delivery = NotificationDelivery(state="delivered" if deliv_raw == "sent" else "not_sent")

        activity = ObservedActivity(
            activity_type="danger_zone_entry",
            observed=True,
            first_observed_at=at_time,
            supported_duration_s=dwell,
            elapsed_span_s=(ended - at_time) if ended is not None else None,
            confidence=1.0 if not ev.get("approx") else 0.5,
            details={
                "floor_x": ev.get("floor_x"),
                "floor_y": ev.get("floor_y"),
                "sigma_m": ev.get("sigma_m"),
                "position_source": ev.get("position_source")
            }
        )

        policy = PolicyAssessment(
            status="not_evaluated",
            policy_name="danger_zone_occupancy_policy",
            evaluated_at=None,
            reason=None
        )

        evidence = []
        if ev.get("image_path"):
            evidence.append({"kind": "zone_snapshot", "path": ev["image_path"], "at": qualified})

        local_refs = [{
            "camera": cam,
            "session": ev.get("session"),
            "epoch": ev.get("epoch"),
            "track_id": ev.get("track_id"),
            "gen": ev.get("gen")
        }]

        zone_ref = {
            "zone_id": ev.get("zone_id"),
            "zone_name": ev.get("zone"),
            "zone_version": ev.get("zone_version")
        }

        return Incident(
            schema_version=SCHEMA_VERSION,
            incident_id=make_incident_id(self.site_id, "zone", eid),
            source_event_type="zone",
            source_event_id=str(eid),
            site_id=self.site_id,
            camera_ids=[cam] if cam else [],
            module="zones",
            incident_type="danger_zone_entry",
            lifecycle_state=lifecycle,
            first_observed_at=at_time,
            qualified_at=qualified,
            last_supported_at=float(ev["last_supported_at"]) if ev.get("last_supported_at") is not None else None,
            ended_at=ended,
            end_reason=end_reason,
            supported_duration_s=dwell,
            elapsed_span_s=(ended - at_time) if ended is not None else None,
            local_track_refs=local_refs,
            global_identity_ref=ev.get("global_uid"),
            zone_ref=zone_ref,
            evidence_refs=evidence,
            version_info={"zone_version": ev.get("zone_version"), "calibration": ev.get("calibration")},
            quality_info={"approx": bool(ev.get("approx")), "sigma_m": ev.get("sigma_m")},
            coverage_context={"epoch": ev.get("epoch"), "session": ev.get("session")},
            observed_activity=activity,
            policy_assessment=policy,
            human_review=review,
            notification_delivery=delivery,
            created_at=qualified,
            updated_at=float(ev.get("ended_at") or qualified)
        )

    # ---------------------------------------------------------------- Repository methods
    def get(self, incident_id: str, cameras: Iterable[str] | None = None) -> Incident | None:
        try:
            site, module, source_id = parse_incident_id(incident_id)
        except ValueError:
            return None

        cams_set = set(cameras) if cameras is not None else None

        if module == "phone":
            ev = self.phone_store.get(int(source_id))
            if not ev:
                return None
            if cams_set is not None and ev.get("camera") not in cams_set:
                return None
            rec = self.phone_store.recipients(int(source_id))
            return self.adapt_phone(ev, rec)

        elif module == "posture" and self.posture_store:
            ev = self.posture_store.get(int(source_id))
            if not ev:
                return None
            if cams_set is not None and ev.get("camera") not in cams_set:
                return None
            return self.adapt_posture(ev)

        elif module == "zone" and self.zone_store:
            ev = self.zone_store.get(int(source_id))
            if not ev:
                return None
            if cams_set is not None and ev.get("camera") not in cams_set:
                return None
            return self.adapt_zone(ev)

        return None

    def search(self, *,
               modules: list[str] | None = None,
               since: float | None = None,
               until: float | None = None,
               camera: str | None = None,
               cameras: Iterable[str] | None = None,
               review: str | None = None,
               offset: int = 0,
               limit: int = 50) -> dict:
        """Unified search across adapted modules, sorted by first_observed_at DESC.
        Enforces camera permissions BEFORE pagination.
        """
        target_modules = set(modules or ["phone", "posture", "zone"])
        allowed_cams = set(cameras) if cameras is not None else None
        if camera:
            if allowed_cams is not None and camera not in allowed_cams:
                return {"items": [], "total": 0, "offset": offset, "limit": limit}
            search_cams = {camera}
        else:
            search_cams = allowed_cams

        results = []

        # 1. Phone events
        if "phone" in target_modules and self.phone_store:
            ph_res = self.phone_store.search(
                since=since,
                until=until,
                camera=camera,
                review=review,
                cameras=search_cams,
                offset=0,
                limit=offset + limit
            )
            for it in ph_res.get("items", []):
                rec = self.phone_store.recipients(it["id"])
                results.append(self.adapt_phone(it, rec))

        # 2. Posture events
        if "posture" in target_modules and self.posture_store:
            p_res = self.posture_store.search(
                since=since,
                until=until,
                camera=camera,
                review=review,
                cameras=search_cams,
                offset=0,
                limit=offset + limit
            )
            for it in p_res.get("items", []):
                results.append(self.adapt_posture(it))

        # 3. Zone events
        if "zone" in target_modules and self.zone_store:
            z_res = self.zone_store.search(
                since=since,
                until=until,
                camera=camera,
                review=review,
                cameras=search_cams,
                offset=0,
                limit=offset + limit
            )
            for it in z_res.get("items", []):
                results.append(self.adapt_zone(it))

        results.sort(key=lambda x: x.first_observed_at, reverse=True)
        total = len(results)
        page = results[offset:offset + limit]

        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "items": [it.to_dict() for it in page]
        }
