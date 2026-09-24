"""Semantic validation between interpretation and execution.

Input: a schema-valid Interpretation (from rules or a model), the conversation's structured context
(owner-checked by the service) and the Access built from the session. Output: a Plan - either an
executable report with resolved periods, or a clarification / denial / help / out-of-scope answer.
Model output never grants anything: cameras must be ones this user may see, employee reports need
the explicit permission, and periods are resolved here with the server clock and timezone.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.analytics.periods import PeriodError, resolve
from app.analytics.queries import Access
from app.chat.schemas import Interpretation, ReportSpec

CONTEXT_KEYS = ("report", "period", "compare_to", "cameras", "review", "include_detector_only", "group_by",
                "metric", "order", "limit", "bucket", "incident_id", "focus")


@dataclass
class Plan:
    kind: str                                  # report | clarify | metric_help | out_of_scope | denied
    spec: dict = field(default_factory=dict)   # merged, validated report spec (becomes the new context)
    periods: dict = field(default_factory=dict)
    code: str = ""                             # clarify / denied / out_of_scope reason
    term: str = ""
    declined_unrelated: bool = False
    fallback: dict | None = None               # a safe alternative report (e.g. longest incidents)


def constraint_conflict(interp: Interpretation, c) -> str | None:
    """Model output must PRESERVE explicit constraints found deterministically in the question
    (app/chat/constraints.py). Returns a clarify code on any conflict - never a silent rewrite."""
    from app.chat.constraints import period_matches
    if c.unknown_cameras:
        return "which_camera"
    if c.issues:
        return "which_period"
    if interp.intent != "report":
        return None
    r = (interp.report.model_dump(exclude_none=True) if interp.report else {})
    if c.cameras and sorted(r.get("cameras") or []) != sorted(c.cameras):
        return "which_camera"
    if r.get("cameras") and not c.cameras:
        return "which_camera"                         # the model invented a camera filter the user did not state
    if c.periods:
        if not period_matches(r.get("period"), c.periods[0]):
            return "which_period"
        if len(c.periods) > 1 and not period_matches(r.get("compare_to"), c.periods[1]):
            return "which_period"
    if c.review and r.get("review") != c.review:
        return "ambiguous"
    return None


def merge(interp: Interpretation, context: dict | None) -> dict:
    new = (interp.report or ReportSpec()).model_dump(exclude_none=True)
    if interp.follow_up and context:
        base = {k: v for k, v in context.items() if k in CONTEXT_KEYS}
        if new.get("report") and new["report"] != base.get("report"):
            # switching report type keeps the scope (period, cameras, review) but not report-specific fields
            base = {k: base[k] for k in ("period", "compare_to", "cameras", "review", "include_detector_only")
                    if k in base}
        base.update(new)
        return base
    return new


def plan(interp: Interpretation, context: dict | None, access: Access, *, as_of: float, tz: str,
         day_parts: dict | None, work: dict | None) -> Plan:
    if interp.intent == "out_of_scope":
        return Plan("out_of_scope", code=interp.out_of_scope_reason or "unrelated")
    if interp.intent == "metric_help":
        return Plan("metric_help", term=interp.term or "supported_use", declined_unrelated=interp.declined_unrelated)
    if interp.intent == "clarify":
        return Plan("clarify", code=interp.clarify or "ambiguous")

    spec = merge(interp, context)
    if interp.follow_up and not context:
        return Plan("clarify", code="ambiguous")
    spec.setdefault("report", "usage_summary")
    spec.setdefault("review", "default")
    spec.setdefault("period", {"kind": "today"})
    rep = spec["report"]

    # cameras: only names this user may see (unknown and forbidden look the same)
    if spec.get("cameras"):
        cams = [c for c in spec["cameras"] if c in access.cameras]
        if len(cams) != len(spec["cameras"]):
            return Plan("clarify", spec=spec, code="which_camera")
        spec["cameras"] = cams

    if rep == "incident_details" and not spec.get("incident_id"):
        return Plan("clarify", spec=spec, code="which_incident")
    if rep == "usage_ranking":
        spec.setdefault("group_by", "camera")
        spec.setdefault("metric", "supported_duration")
        if spec["group_by"] == "episode":
            spec["report"], rep = "find_incidents", "find_incidents"
    if rep == "usage_ranking" and spec["group_by"] == "employee" and not access.employee_reports:
        fb = {**spec, "report": "find_incidents", "order": "longest", "limit": 10}
        fb.pop("group_by", None)
        return Plan("denied", spec=spec, code="employee_reports", fallback=fb)
    if spec.get("review") == "false_alarm" and rep not in ("find_incidents", "usage_summary"):
        spec["report"] = rep = "find_incidents"
    if rep == "compare_usage" and not spec.get("compare_to"):
        p = spec["period"]
        prev = {"today": {"kind": "yesterday"}, "this_week": {"kind": "last_week"}}.get(p["kind"])
        if prev is None:
            return Plan("clarify", spec=spec, code="which_period")
        spec["compare_to"] = {**prev, **({"part": p["part"]} if p.get("part") else {})}
    if rep == "usage_trend":
        spec.setdefault("bucket", "hour" if spec["period"]["kind"] in ("today", "yesterday", "date") else "day")

    try:
        periods = {"period": resolve(spec["period"], as_of, tz, day_parts, work)}
        if rep == "compare_usage":
            periods["compare_to"] = resolve(spec["compare_to"], as_of, tz, day_parts, work)
    except PeriodError as e:
        code = "work_schedule" if e.code == "no_work_schedule" else "which_period"
        return Plan("clarify", spec=spec, code=code)
    if rep == "usage_trend" and spec["bucket"] == "hour" and len(periods["period"].days) > 7:
        return Plan("clarify", spec=spec, code="which_period")      # >7 days of hourly bars: ask (day / hour_of_day)
    return Plan("report", spec=spec, periods=periods, declined_unrelated=interp.declined_unrelated)
