"""The only structures an interpreter (rules or a language model) may return. Validated strictly:
unknown fields are rejected, every value comes from an allowlist or a bounded type. Passing this
schema is necessary but NOT sufficient - `policy.py` checks meaning, identities and permissions."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

REPORTS = ("usage_summary", "usage_ranking", "usage_trend", "compare_usage", "find_incidents",
           "incident_details", "notification_summary", "monitoring_coverage",
           "sleep_summary", "zone_summary", "shift_summary")
TERMS = ("supported_use", "incident", "elapsed_span", "person_time", "anyone_using", "coverage",
         "false_alarm", "unreviewed", "suppressed", "shadow", "track")
CLARIFY = ("which_period", "which_camera", "which_incident", "work_schedule", "ambiguous", "which_employee",
           "unknown_employee")
# explicit character classes: llama.cpp's JSON-schema->grammar converter does not support \d (it then
# accepts ANY string for the field); the server re-validates with the same pattern anyway
HHMM = r"^(?:(?:[01][0-9]|2[0-3]):[0-5][0-9]|24:00)$"      # anchors only at the ends (grammar converter)
MAX_REQUESTS = 3


class PeriodSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["today", "yesterday", "date", "range", "last_n_days", "this_week", "last_week", "this_month"]
    date: Optional[str] = Field(None, max_length=10)
    start: Optional[str] = Field(None, max_length=10)
    end: Optional[str] = Field(None, max_length=10)
    n: Optional[int] = Field(None, ge=1, le=92)
    part: Optional[Literal["morning", "afternoon", "evening", "work"]] = None
    from_time: Optional[str] = Field(None, pattern=HHMM)      # local clock window inside every day of the period
    to_time: Optional[str] = Field(None, pattern=HHMM)


class ReportSpec(BaseModel):
    """All fields optional so a follow-up ("And yesterday?") can carry only what changes."""
    model_config = ConfigDict(extra="forbid")
    report: Optional[Literal[REPORTS]] = None
    period: Optional[PeriodSpec] = None
    compare_to: Optional[PeriodSpec] = None
    cameras: Optional[list[str]] = Field(None, max_length=10)
    exclude_cameras: Optional[list[str]] = Field(None, max_length=10)
    employees: Optional[list[str]] = Field(None, max_length=5)      # names AS WRITTEN; resolved server-side
    exclude_employees: Optional[list[str]] = Field(None, max_length=5)  # "everyone except <name>"; resolved server-side
    review: Optional[Literal["default", "confirmed", "unreviewed", "false_alarm"]] = None
    include_detector_only: Optional[bool] = None
    group_by: Optional[Literal["camera", "employee", "episode"]] = None
    metric: Optional[Literal["supported_duration", "incident_count"]] = None
    order: Optional[Literal["longest", "latest", "earliest"]] = None
    limit: Optional[int] = Field(None, ge=1, le=50)
    bucket: Optional[Literal["hour", "day", "hour_of_day"]] = None
    incident_id: Optional[int] = Field(None, ge=1)
    focus: Optional[Literal["time", "incidents"]] = None


class Interpretation(BaseModel):
    """Single-report interpretation (rules matcher, legacy model adapter)."""
    model_config = ConfigDict(extra="forbid")
    intent: Literal["report", "clarify", "metric_help", "out_of_scope"]
    report: Optional[ReportSpec] = None
    follow_up: bool = False
    clarify: Optional[Literal[CLARIFY]] = None
    term: Optional[Literal[TERMS]] = None
    out_of_scope_reason: Optional[Literal["unrelated", "judgement"]] = None
    declined_unrelated: bool = False       # a mixed question: the unrelated part is declined, the rest answered


class TurnPlan(BaseModel):
    """What the conversational interpreter decides for one user turn (at most MAX_REQUESTS reports)."""
    model_config = ConfigDict(extra="forbid")
    intent: Literal["answer", "clarify", "greeting", "capabilities", "metric_help", "out_of_scope"]
    requests: list[ReportSpec] = Field(default_factory=list, max_length=MAX_REQUESTS)
    uses_context: bool = False              # refers to the previous answer ("and yesterday?", "that", "those")
    clarify: Optional[str] = None
    term: Optional[Literal[TERMS]] = None
    out_of_scope_reason: Optional[Literal["unrelated", "judgement"]] = None
    declined_unrelated: bool = False


def to_turn(i: Interpretation) -> TurnPlan:
    if i.intent == "report":
        return TurnPlan(intent="answer", requests=[i.report] if i.report else [ReportSpec()], uses_context=i.follow_up,
                        declined_unrelated=i.declined_unrelated)
    return TurnPlan(intent=i.intent, clarify=i.clarify, term=i.term, out_of_scope_reason=i.out_of_scope_reason,
                    declined_unrelated=i.declined_unrelated, uses_context=i.follow_up)


def json_schema() -> dict:
    return Interpretation.model_json_schema()


def turn_schema() -> dict:
    return TurnPlan.model_json_schema()


class Narration(BaseModel):
    """The model's reply text: facts ONLY as {F<n>} placeholders from the supplied fact list."""
    model_config = ConfigDict(extra="forbid")
    text: str = Field(..., min_length=1, max_length=600)
