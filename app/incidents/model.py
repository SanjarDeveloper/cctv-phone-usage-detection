"""Common versioned incident contract (Phase 4 Foundation).

Separates:
  A. Observed activity
  B. Policy assessment (initially 'not_evaluated')
  C. Human review
  D. Notification delivery
"""
from __future__ import annotations

import dataclasses
import time
from typing import Any, Literal

SCHEMA_VERSION = 1

SourceEventType = Literal["phone", "posture", "zone"]
LifecycleState = Literal["active", "resolved", "interrupted", "unknown"]
PolicyStatus = Literal["not_evaluated", "compliant", "violation", "excused"]
ReviewStatus = Literal["unreviewed", "correct", "false_alarm", "unclear"]
DeliveryState = Literal["not_sent", "pending", "delivered", "failed", "partial", "suppressed", "historical"]


@dataclasses.dataclass
class ObservedActivity:
    activity_type: str
    observed: bool = True
    first_observed_at: float = 0.0
    supported_duration_s: float = 0.0
    elapsed_span_s: float | None = None
    confidence: float | None = None
    details: dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class PolicyAssessment:
    status: PolicyStatus = "not_evaluated"
    policy_name: str | None = None
    evaluated_at: float | None = None
    reason: str | None = None
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class HumanReview:
    status: ReviewStatus = "unreviewed"
    reviewed_by: str | None = None
    reviewed_at: float | None = None
    notes: str | None = None


@dataclasses.dataclass
class NotificationDelivery:
    state: DeliveryState = "not_sent"
    channels: list[dict[str, Any]] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class Incident:
    schema_version: int
    incident_id: str
    source_event_type: SourceEventType
    source_event_id: str
    site_id: str
    camera_ids: list[str]
    module: str
    incident_type: str
    lifecycle_state: LifecycleState

    first_observed_at: float
    qualified_at: float
    last_supported_at: float | None
    ended_at: float | None
    end_reason: str | None
    supported_duration_s: float
    elapsed_span_s: float | None

    local_track_refs: list[dict[str, Any]]
    global_identity_ref: str | None
    zone_ref: dict[str, Any] | None
    evidence_refs: list[dict[str, Any]]

    version_info: dict[str, Any]
    quality_info: dict[str, Any]
    coverage_context: dict[str, Any]

    # 4 distinct pillars
    observed_activity: ObservedActivity
    policy_assessment: PolicyAssessment
    human_review: HumanReview
    notification_delivery: NotificationDelivery

    created_at: float
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)
