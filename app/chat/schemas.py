"""The only structure an interpreter (rules or language model) may return. Validated strictly:
unknown fields are rejected, every value comes from an allowlist or a bounded type. Passing this
schema is necessary but NOT sufficient - `policy.py` checks meaning, identities and permissions."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

REPORTS = ("usage_summary", "usage_ranking", "usage_trend", "compare_usage", "find_incidents",
           "incident_details", "notification_summary", "monitoring_coverage")
TERMS = ("supported_use", "incident", "elapsed_span", "person_time", "anyone_using", "coverage",
         "false_alarm", "unreviewed", "suppressed", "shadow", "track")
CLARIFY = ("which_period", "which_camera", "which_incident", "work_schedule", "ambiguous")


class PeriodSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["today", "yesterday", "date", "range", "last_n_days", "this_week", "last_week", "this_month"]
    date: Optional[str] = Field(None, max_length=10)
    start: Optional[str] = Field(None, max_length=10)
    end: Optional[str] = Field(None, max_length=10)
    n: Optional[int] = Field(None, ge=1, le=92)
    part: Optional[Literal["morning", "afternoon", "evening", "work"]] = None


class ReportSpec(BaseModel):
    """All fields optional so a follow-up ("And yesterday?") can carry only what changes."""
    model_config = ConfigDict(extra="forbid")
    report: Optional[Literal[REPORTS]] = None
    period: Optional[PeriodSpec] = None
    compare_to: Optional[PeriodSpec] = None
    cameras: Optional[list[str]] = Field(None, max_length=10)
    review: Optional[Literal["default", "confirmed", "unreviewed", "false_alarm"]] = None
    include_detector_only: Optional[bool] = None
    group_by: Optional[Literal["camera", "employee", "episode"]] = None
    metric: Optional[Literal["supported_duration", "incident_count"]] = None
    order: Optional[Literal["longest", "latest"]] = None
    limit: Optional[int] = Field(None, ge=1, le=50)
    bucket: Optional[Literal["hour", "day", "hour_of_day"]] = None
    incident_id: Optional[int] = Field(None, ge=1)
    focus: Optional[Literal["time", "incidents"]] = None


class Interpretation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Literal["report", "clarify", "metric_help", "out_of_scope"]
    report: Optional[ReportSpec] = None
    follow_up: bool = False
    clarify: Optional[Literal[CLARIFY]] = None
    term: Optional[Literal[TERMS]] = None
    out_of_scope_reason: Optional[Literal["unrelated", "judgement"]] = None
    declined_unrelated: bool = False       # a mixed question: the unrelated part is declined, the rest answered


def json_schema() -> dict:
    return Interpretation.model_json_schema()
