"""One conversational turn: TurnPlan (from rules or the local model) -> validated, authorised plans.

Order of authority (never reversed):
  1. constraints the deterministic parser recognises CONFIDENTLY (explicit dates/ranges, known cameras
     and aliases, exclusions, clock windows, directory names) must be present in what runs - if the
     interpreter omitted one it is restored, if it contradicts one the user is asked;
  2. restrictions a MODEL adds that the question does not contain (an invented date, camera, person or
     review filter) are dropped and the documented default applies - disclosed in the answer;
  3. everything is then authorised by the existing policy (cameras, roles, periods, employee reports).
The deterministic parser is NOT the language gate: a model interpretation it cannot parse (e.g.
"last Tuesday") is accepted as long as it does not contradict or invent restrictions.

Conversation state (conversations.context, JSON, owner-checked by the service):
  {"v": 2, "last": [spec, ...], "pending": {"requests": [...], "code": str, "options": [...]} | null}
Only structured specs are stored - never answer text, numbers or names beyond what the user asked.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import dataclass, field

from app.chat import policy
from app.chat.constraints import Constraints, normalize, people_mentions
from app.chat.schemas import MAX_REQUESTS, Interpretation, ReportSpec, TurnPlan

CONTEXT_FIELDS = ("period", "compare_to", "cameras", "exclude_cameras", "employees", "review", "include_detector_only")


@dataclass
class TurnResult:
    kind: str                                   # answer | clarify | greeting | capabilities | metric_help | out_of_scope | denied
    plans: list = field(default_factory=list)   # policy.Plan per executable request
    code: str = ""
    options: list = field(default_factory=list)
    term: str = ""
    declined: bool = False
    notes: list = field(default_factory=list)   # disclosed adjustments: default_period, dropped_invented_* ...
    pending: dict | None = None                 # a request waiting for the user's clarification
    denied_plans: list = field(default_factory=list)


# ---------------------------------------------------------------- state
def load_state(ctx: dict | None) -> dict:
    if not ctx:
        return {"v": 2, "last": [], "pending": None}
    if ctx.get("v") == 2:
        return {"v": 2, "last": list(ctx.get("last") or []), "pending": ctx.get("pending")}
    return {"v": 2, "last": [ctx] if ctx.get("report") else [], "pending": None}   # single-spec legacy context


def state_for_model(state: dict, access) -> dict:
    """What the model may see of the conversation: structured specs only, re-authorised NOW."""
    out = []
    for s in state.get("last") or []:
        s = {k: v for k, v in s.items() if k in CONTEXT_FIELDS + ("report", "group_by", "order", "bucket", "focus")}
        if not access.employee_reports:
            s.pop("employees", None)
            if s.get("group_by") == "employee":
                s.pop("group_by")
        s["cameras"] = [c for c in s.get("cameras") or [] if c in access.cameras] or None
        out.append({k: v for k, v in s.items() if v not in (None, [], {})})
    p = state.get("pending")
    return {"previous_requests": out, "awaiting_clarification": p.get("code") if p else None}


# ---------------------------------------------------------------- names
def _fold(s: str) -> str:
    return unicodedata.normalize("NFKC", s).casefold().strip()


def resolve_people(names: list[str], people: list[dict]) -> tuple[dict, str | None, list]:
    """names as written -> ({id: display_name}, clarify code or None, options). Exact full name wins;
    otherwise a token that identifies exactly one ACTIVE person. Never merges or guesses."""
    active = [p for p in people if p.get("active", 1)]
    got, options = {}, []
    for raw in names:
        f = _fold(raw)
        exact = [p for p in active if _fold(p["display_name"]) == f]
        if len(exact) == 1:
            got[exact[0]["id"]] = exact[0]["display_name"]
            continue
        toks = [t for t in f.split() if len(t) >= 2]
        cands = [p for p in active if toks and all(any(w.startswith(t) for w in _fold(p["display_name"]).split()) for t in toks)]
        if len(cands) == 1:
            got[cands[0]["id"]] = cands[0]["display_name"]
        elif len(cands) > 1:
            return {}, "which_employee", sorted(p["display_name"] for p in cands)[:6]
        else:
            return {}, "unknown_employee", [raw[:40]]
    return got, None, options


# ---------------------------------------------------------------- follow-up merge
def _inherit(req: dict, last: dict | None, uses_context: bool) -> dict:
    if not (uses_context and last):
        return req
    base = {k: copy.deepcopy(v) for k, v in last.items() if k in CONTEXT_FIELDS + ("report", "group_by", "order",
                                                                                  "bucket", "focus", "metric", "limit")}
    if req.get("report") and req["report"] != base.get("report"):
        base = {k: v for k, v in base.items() if k in CONTEXT_FIELDS}
    base.update({k: v for k, v in req.items() if v is not None})
    return base


# ---------------------------------------------------------------- constraint enforcement
def _mentioned_names(question: str, names: list[str]) -> list[str]:
    q = normalize(question)
    return [n for n in names if all(re.search(rf"(?<![\w]){re.escape(t)}", q) for t in _fold(n).split() if len(t) >= 2)]


def enforce(req: dict, c: Constraints, question: str, *, idx: int, from_model: bool, uses_context: bool,
            notes: list) -> tuple[dict, str | None]:
    """Apply confident constraints to one request; drop restrictions a model invented."""
    if from_model:
        if req.get("period") and not c.temporal and not uses_context:
            req.pop("period")
            notes.append("dropped_invented_period")
        if req.get("compare_to") and not c.temporal and not uses_context:
            req.pop("compare_to")
            notes.append("dropped_invented_period")
        for key in ("cameras", "exclude_cameras"):
            if req.get(key):
                keep = [x for x in req[key] if x in c.cameras + c.exclude_cameras or uses_context]
                if len(keep) != len(req[key]):
                    notes.append("dropped_invented_camera")
                req[key] = keep or None
        if req.get("employees"):
            keep = _mentioned_names(question, req["employees"]) or (req["employees"] if uses_context else [])
            if len(keep) != len(req["employees"]):
                notes.append("dropped_invented_employee")
            req["employees"] = keep or None
        if req.get("review") and req["review"] != "default" and req["review"] != c.review:
            req.pop("review")
            notes.append("dropped_invented_filter")
    if c.unknown_cameras:
        return req, "which_camera"
    if c.issues:
        return req, "which_period"
    # explicit cameras / exclusions recognised with confidence
    if c.cameras and idx == 0 or (c.cameras and not req.get("cameras")):
        if req.get("cameras") and set(req["cameras"]) != set(c.cameras) and not uses_context:
            return req, "which_camera"
        req["cameras"] = list(c.cameras)
    if c.exclude_cameras:
        req["exclude_cameras"] = sorted(set(req.get("exclude_cameras") or []) | set(c.exclude_cameras))
        if req.get("cameras"):
            req["cameras"] = [x for x in req["cameras"] if x not in req["exclude_cameras"]] or None
    # explicit periods
    if c.periods:
        want = c.periods[idx] if idx < len(c.periods) and req.get("report") != "compare_usage" else c.periods[0]
        if req.get("report") == "compare_usage" and uses_context and len(c.periods) == 1 and req.get("period")                 and not policy_period_eq(req["period"], c.periods[0]):
            # "Was that more than yesterday?": the previous period vs the ONE period named now
            if req.get("compare_to") and not policy_period_eq(req["compare_to"], c.periods[0]):
                return req, "which_period"
            req["compare_to"] = c.periods[0]
        elif req.get("report") == "compare_usage":
            if not req.get("period"):
                req["period"] = c.periods[0]
            elif not policy_period_eq(req["period"], c.periods[0]):
                return req, "which_period"
            if len(c.periods) > 1:
                if not req.get("compare_to"):
                    req["compare_to"] = c.periods[1]
                elif not policy_period_eq(req["compare_to"], c.periods[1]):
                    return req, "which_period"
        elif not req.get("period") or (uses_context and not from_model):
            req["period"] = want
        elif not policy_period_eq(req["period"], want):
            return req, "which_period"
    if c.review and req.get("review") in (None, "default"):
        req["review"] = c.review
    if c.employees:
        if not req.get("employees"):
            req["employees"] = list(c.employees)
    return req, None


def policy_period_eq(a: dict, b: dict) -> bool:
    keys = ("kind", "date", "start", "end", "n", "part", "from_time", "to_time")
    return all((a or {}).get(k) == (b or {}).get(k) for k in keys)


# ---------------------------------------------------------------- the turn
def plan_turn(turn: TurnPlan, state: dict, access, c: Constraints, question: str, *, as_of: float, tz: str,
              day_parts, work, people: list[dict] | None, from_model: bool) -> TurnResult:
    if turn.intent in ("greeting", "capabilities"):
        return TurnResult(turn.intent)
    if turn.intent == "out_of_scope":
        return TurnResult("out_of_scope", code=turn.out_of_scope_reason or "unrelated")
    if turn.intent == "metric_help":
        return TurnResult("metric_help", term=turn.term or "supported_use", declined=turn.declined_unrelated)
    if turn.intent == "clarify":
        return TurnResult("clarify", code=turn.clarify or "ambiguous",
                          pending={"requests": [r.model_dump(exclude_none=True) for r in turn.requests] or
                                   [{"report": "usage_summary"}], "code": turn.clarify or "ambiguous", "options": []})
    last = state.get("last") or []
    reqs = [r.model_dump(exclude_none=True) for r in turn.requests][:MAX_REQUESTS] or [{}]
    notes: list = []
    res = TurnResult("answer", declined=turn.declined_unrelated, notes=notes)
    # a person the parser saw but could not resolve (ambiguous / not in the directory / no permission)
    person_asked = bool(c.employees or c.employee_tokens or any(r.get("employees") for r in reqs))
    if person_asked and not access.employee_reports:
        res.kind, res.code = "denied", "employee_filter"
        return res
    for i, raw in enumerate(reqs):
        req = _inherit(raw, last[min(i, len(last) - 1)] if last else None, turn.uses_context)
        req, code = enforce(req, c, question, idx=i, from_model=from_model, uses_context=turn.uses_context, notes=notes)
        if code:
            return TurnResult("clarify", code=code, pending={"requests": [req], "code": code, "options": []}, notes=notes)
        # employees -> reviewed directory ids (never tracker ids, never everyone's total)
        emp_map = None
        names = list(req.get("employees") or [])
        if c.employee_tokens and not names:
            names = [t for t in c.employee_tokens]
        if names:
            emp_map, ecode, opts = resolve_people(names, people or [])
            if ecode:
                return TurnResult("clarify", code=ecode, options=opts,
                                  pending={"requests": [req], "code": ecode, "options": opts}, notes=notes)
        # exclusions within the AUTHORISED phone-monitoring cameras
        if req.get("exclude_cameras"):
            unknown = [x for x in req["exclude_cameras"] if x not in access.cameras]
            if unknown:
                return TurnResult("clarify", code="which_camera", pending={"requests": [req], "code": "which_camera",
                                                                          "options": []}, notes=notes)
            base = req.get("cameras") or list(access.phone_cameras)
            req["cameras"] = [x for x in base if x not in req["exclude_cameras"]]
            if not req["cameras"]:
                return TurnResult("clarify", code="which_camera", pending={"requests": [req], "code": "which_camera",
                                                                          "options": []}, notes=notes)
        if not req.get("period") and not turn.uses_context and "default_period" not in notes \
                and req.get("report") not in ("incident_details",) and not (req.get("review") == "false_alarm"):
            notes.append("default_period")
        spec_for_policy = {k: v for k, v in req.items() if k not in ("employees", "exclude_cameras")}
        p = policy.plan(Interpretation(intent="report", report=ReportSpec(**spec_for_policy)), None, access,
                        as_of=as_of, tz=tz, day_parts=day_parts, work=work)
        if p.kind == "clarify":
            return TurnResult("clarify", code=p.code, pending={"requests": [req], "code": p.code, "options": []}, notes=notes)
        if p.kind == "denied":
            res.denied_plans.append(p)
            continue
        if p.kind != "report":
            continue
        p.spec["exclude_cameras"] = req.get("exclude_cameras")
        if emp_map:
            p.spec["employees"] = sorted(emp_map.values())
            p.spec["employee_ids"] = sorted(emp_map)
        res.plans.append(p)
    if not res.plans and res.denied_plans:
        res.kind, res.code = "denied", "employee_reports"
    return res


def fill_pending(pending: dict, c: Constraints, question: str, people: list[dict] | None) -> list[dict] | None:
    """A short reply that answers the pending clarification -> the completed requests, else None."""
    code = pending.get("code")
    reqs = copy.deepcopy(pending.get("requests") or [])
    if not reqs:
        return None
    # only a SHORT reply that consists of the missing value (+ filler words) fills the slot; a complete new
    # question is interpreted as a new question
    from app.chat.provider import _leftover
    q = normalize(question)
    for p in people or []:
        for tok in p["display_name"].lower().split():
            q = re.sub(rf"(?<![\w]){re.escape(tok)}(?![\w])", " ", q)
    extra = [w for w in _leftover(q, list(c.cameras) + list(c.exclude_cameras) + list(c.unknown_cameras))
             if w not in ("then", "instead", "yes", "да", "ha", "mean", "i", "meant", "тогда", "unda")]
    if extra or len(q.split()) > 8:
        return None
    r = reqs[0]
    if code == "which_camera" and c.cameras and not c.unknown_cameras:
        r["cameras"] = c.cameras
        r.pop("exclude_cameras", None)
        return reqs
    if code == "which_period" and c.periods and not c.issues:
        r["period"] = c.periods[0]
        if r.get("report") == "compare_usage" and len(c.periods) > 1:
            r["compare_to"] = c.periods[1]
        return reqs
    if code in ("which_employee", "unknown_employee"):
        found, _ = people_mentions(question, [p["display_name"] for p in (people or []) if p.get("active", 1)])
        opts = pending.get("options") or []
        pick = [f for f in found if not opts or f in opts or code == "unknown_employee"]
        if len(pick) == 1:
            r["employees"] = pick
            return reqs
    return None


def arbitrate(model: TurnPlan, rules: TurnPlan, *, has_context: bool) -> tuple[TurnPlan, str]:
    """Where the deterministic layer is STRUCTURALLY confident it wins over the model; otherwise the model
    interprets (paraphrases, dates the parser does not know). Measured reason: on the held-out set the
    1.7B model missed follow-up references, which silently re-ran default-scope reports.
    Returns (plan, "model" | "rules")."""
    if rules.intent == "out_of_scope" and rules.out_of_scope_reason == "judgement":
        return rules, "rules"
    if has_context and rules.uses_context and rules.intent == "answer":
        return rules, "rules"                      # "and yesterday?", "only office2", "that", "more than ..."
    if model.intent in ("greeting", "capabilities") and rules.intent == "out_of_scope":
        return rules, "rules"
    if model.intent == "clarify" and rules.intent == "answer" and rules.requests:
        return rules, "rules"                      # the model gave up on something the parser represents
    if model.intent == "answer" and rules.intent == "out_of_scope" and rules.out_of_scope_reason == "unrelated" \
            and not model.requests:
        return rules, "rules"
    if rules.declined_unrelated and rules.intent == "answer" and \
            (not model.declined_unrelated or len(model.requests) > len(rules.requests)):
        return rules, "rules"                      # mixed question: the unrelated part must be declined
    return model, "model"
