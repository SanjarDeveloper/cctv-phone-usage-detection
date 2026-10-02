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
  {"v": 3, "scope": {period, cameras, exclude_cameras, employees, exclude_employees, review},
   "last": [spec, ...], "pending": {"requests": [...], "code": str, "options": [...]} | null}
Only structured specs are stored - never answer text, numbers or names beyond what the user asked.

Conversation SCOPE is separate from the report type: the filters of the last single-request answer carry
into later turns until the user states another value for that dimension or resets it ("all cameras",
"everyone"). Carried filters are disclosed in the answer (note "scope_carried") and re-authorised every
turn - an inherited person filter without the permission is refused, never silently dropped.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import dataclass, field

from app.chat import policy
from app.chat.constraints import Constraints, normalize, people_mentions
from app.chat.schemas import MAX_REQUESTS, Interpretation, ReportSpec, TurnPlan

CONTEXT_FIELDS = ("period", "compare_to", "cameras", "exclude_cameras", "employees", "exclude_employees", "review",
                  "include_detector_only")
SCOPE_FIELDS = ("period", "cameras", "exclude_cameras", "employees", "exclude_employees", "review")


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
def scope_of(spec: dict) -> dict:
    return {k: copy.deepcopy(spec[k]) for k in SCOPE_FIELDS if spec.get(k) not in (None, [], "default")}


def load_state(ctx: dict | None) -> dict:
    """Report scope (scope/last/pending), dialogue state (`dlg`: response language + script, recent user messages,
    the one offered follow-up) and the last executed results (`results`, for re-rendering) are kept separately."""
    if not ctx:
        return {"v": 3, "scope": {}, "last": [], "pending": None}
    if ctx.get("v") in (2, 3):
        last = list(ctx.get("last") or [])
        scope = ctx.get("scope") if ctx.get("v") == 3 else (scope_of(last[0]) if len(last) == 1 else {})
        out = {"v": 3, "scope": dict(scope or {}), "last": last, "pending": ctx.get("pending")}
        if isinstance(ctx.get("dlg"), dict):
            out["dlg"] = ctx["dlg"]
        if isinstance(ctx.get("results"), list):
            out["results"] = ctx["results"]
        return out
    last = [ctx] if ctx.get("report") else []                               # single-spec legacy context
    return {"v": 3, "scope": scope_of(ctx) if last else {}, "last": last, "pending": None}


def state_for_model(state: dict, access) -> dict:
    """What the model may see of the conversation: structured specs only, re-authorised NOW."""
    out = []
    for s in state.get("last") or []:
        s = {k: v for k, v in s.items() if k in CONTEXT_FIELDS + ("report", "group_by", "order", "bucket", "focus")}
        if not access.employee_reports:
            s.pop("employees", None)
            s.pop("exclude_employees", None)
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
                allowed = c.exclude_cameras if key == "exclude_cameras" else c.cameras + c.exclude_cameras
                keep = [x for x in req[key] if x in allowed or uses_context]
                if len(keep) != len(req[key]):
                    notes.append("dropped_invented_camera")
                req[key] = keep or None
        for key in ("employees", "exclude_employees"):
            if req.get(key):
                keep = _mentioned_names(question, req[key]) or (req[key] if uses_context else [])
                if key == "exclude_employees" and not uses_context:
                    # an exclusion is a restriction only the parser may confirm ("except"/"кроме"/"dan tashqari")
                    cue = {_fold(x) for x in c.exclude_employees}
                    keep = [n for n in keep if _fold(n) in cue]
                if len(keep) != len(req[key]):
                    notes.append("dropped_invented_employee")
                req[key] = keep or None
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
        if req.get("report") == "compare_usage" and uses_context and len(c.periods) == 1 and req.get("period")                 and not policy_period_eq(req["period"], c.periods[0], c.today):
            # "Was that more than yesterday?": the previous period vs the ONE period named now
            if req.get("compare_to") and not policy_period_eq(req["compare_to"], c.periods[0], c.today):
                return req, "which_period"
            req["compare_to"] = c.periods[0]
        elif req.get("report") == "compare_usage":
            if len(c.periods) > 1:
                p0, p1 = c.periods[0], c.periods[1]
                req_p, req_c = req.get("period"), req.get("compare_to")
                if req_p and req_c:
                    if policy_period_eq(req_p, p1, c.today) and policy_period_eq(req_c, p0, c.today):
                        req["period"], req["compare_to"] = p1, p0
                    elif policy_period_eq(req_p, p0, c.today) and policy_period_eq(req_c, p1, c.today):
                        req["period"], req["compare_to"] = p0, p1
                    else:
                        return req, "which_period"
                elif req_p and not req_c:
                    if policy_period_eq(req_p, p0, c.today):
                        req["period"], req["compare_to"] = p0, p1
                    elif policy_period_eq(req_p, p1, c.today):
                        req["period"], req["compare_to"] = p0, p1
                    else:
                        return req, "which_period"
                elif req_c and not req_p:
                    if policy_period_eq(req_c, p1, c.today):
                        req["period"], req["compare_to"] = p0, p1
                    elif policy_period_eq(req_c, p0, c.today):
                        req["period"], req["compare_to"] = p1, p0
                    else:
                        return req, "which_period"
                else:
                    req["period"], req["compare_to"] = p0, p1
            else:
                p0 = c.periods[0]
                if req.get("compare_to") and policy_period_eq(req["compare_to"], p0, c.today):
                    if not req.get("period"):
                        req["period"] = {"kind": "today"}
                elif req.get("period") and policy_period_eq(req["period"], p0, c.today):
                    if not req.get("compare_to"):
                        req["period"], req["compare_to"] = {"kind": "today"}, p0
                elif not req.get("period") and not req.get("compare_to"):
                    req["period"], req["compare_to"] = {"kind": "today"}, p0
                elif not req.get("period"):
                    req["period"] = p0
                elif not policy_period_eq(req["period"], p0, c.today):
                    return req, "which_period"
        elif not req.get("period") or (uses_context and not from_model):
            req["period"] = want
        elif not policy_period_eq(req["period"], want, c.today):
            return req, "which_period"
    if c.review and req.get("review") in (None, "default"):
        req["review"] = c.review
    if c.exclude_employees:
        # a confident exclusion is never run as an inclusion filter (the model may copy the name into employees)
        ex = {_fold(x) for x in c.exclude_employees}
        # also drops phrases such as "everyone except Alice" that a model copies into the INCLUDED list
        req["employees"] = [n for n in req.get("employees") or []
                            if _fold(n) not in ex and not any(re.search(rf"(?<![\w]){re.escape(x)}(?![\w])", _fold(n)) for x in ex)] or None
        req["exclude_employees"] = sorted(set(req.get("exclude_employees") or []) | set(c.exclude_employees))
    if c.employees:
        if not req.get("employees"):
            req["employees"] = list(c.employees)
    return req, None


def _canon(p: dict | None, today: str | None) -> dict:
    """today/yesterday and the equivalent single date compare equal (the model may resolve them itself)."""
    p = dict(p or {})
    if today and p.get("kind") in ("today", "yesterday"):
        from datetime import date, timedelta
        d = date.fromisoformat(today) - timedelta(days=1 if p["kind"] == "yesterday" else 0)
        p = {**p, "kind": "date", "date": d.isoformat()}
    return p


def policy_period_eq(a: dict, b: dict, today: str | None = None) -> bool:
    keys = ("kind", "date", "start", "end", "n", "part", "from_time", "to_time")
    a, b = _canon(a, today), _canon(b, today)
    return all(a.get(k) == b.get(k) for k in keys)


# ---------------------------------------------------------------- the turn
def _carry_scope(req: dict, scope: dict, c: Constraints, notes: list) -> dict:
    """Fill scope dimensions the request does not state from the conversation scope (see module doc)."""
    carried = []
    stated_person = bool(req.get("employees") or req.get("exclude_employees"))
    stated_camera = bool(req.get("cameras") or req.get("exclude_cameras"))
    for k in SCOPE_FIELDS:
        if k not in scope or req.get(k) not in (None, [], "default"):
            continue
        if k in ("cameras", "exclude_cameras") and (stated_camera or "cameras" in c.resets
                                                   or req.get("group_by") == "camera"):
            continue
        if k in ("employees", "exclude_employees") and (stated_person or "employees" in c.resets
                                                       or req.get("group_by") == "employee"):
            continue
        if k == "period" and req.get("report") == "incident_details":
            continue
        req[k] = copy.deepcopy(scope[k])
        carried.append(k)
    if carried:
        notes.append("scope_carried:" + ",".join(carried))
    return req


def plan_turn(turn: TurnPlan, state: dict, access, c: Constraints, question: str, *, as_of: float, tz: str,
              day_parts, work, people: list[dict] | None, from_model: bool,
              clause_constraints: list | None = None) -> TurnResult:
    if turn.intent in ("greeting", "capabilities"):
        return TurnResult(turn.intent, code=turn.clarify or "")
    if turn.intent == "out_of_scope":
        return TurnResult("out_of_scope", code=turn.out_of_scope_reason or "unrelated")
    if turn.intent == "metric_help":
        return TurnResult("metric_help", term=turn.term or "supported_use", declined=turn.declined_unrelated)
    if turn.intent == "clarify":
        return TurnResult("clarify", code=turn.clarify or "ambiguous",
                          pending={"requests": [r.model_dump(exclude_none=True) for r in turn.requests] or
                                   [{"report": "usage_summary"}], "code": turn.clarify or "ambiguous", "options": []})
    last = state.get("last") or []
    scope = state.get("scope") or {}
    reqs = [r.model_dump(exclude_none=True) for r in turn.requests][:MAX_REQUESTS] or [{}]
    notes: list = []
    res = TurnResult("answer", declined=turn.declined_unrelated, notes=notes)
    multi = bool(clause_constraints and len(clause_constraints) > 1)
    if multi and len(reqs) != len(clause_constraints):
        # "A today and B yesterday": each clause must map to its own request - never a shared merged scope
        return TurnResult("clarify", code="ambiguous", notes=notes,
                          pending={"requests": reqs, "code": "ambiguous", "options": []})
    for i, raw in enumerate(reqs):
        ci = clause_constraints[i] if multi else c
        req = _inherit(raw, last[min(i, len(last) - 1)] if last else None, turn.uses_context)
        req, code = enforce(req, ci, question, idx=0 if multi else i, from_model=from_model,
                            uses_context=turn.uses_context, notes=notes)
        if code:
            return TurnResult("clarify", code=code, pending={"requests": [req], "code": code, "options": []}, notes=notes)
        if not multi and len(reqs) == 1 and scope:
            req = _carry_scope(req, scope, ci, notes)
        # person filters (stated or carried) need the employee-report permission NOW - never fall back to
        # everyone's total
        if (req.get("employees") or req.get("exclude_employees") or ci.employee_tokens) and not access.employee_reports:
            res.kind, res.code, res.plans = "denied", "employee_filter", []
            return res
        # employees -> reviewed directory ids (never tracker ids, never everyone's total)
        emp_map = ex_map = None
        names = list(req.get("employees") or [])
        if ci.employee_tokens and not names:
            names = list(ci.employee_tokens)
        if names:
            emp_map, ecode, opts = resolve_people(names, people or [])
            if ecode:
                return TurnResult("clarify", code=ecode, options=opts,
                                  pending={"requests": [req], "code": ecode, "options": opts}, notes=notes)
        if req.get("exclude_employees"):
            ex_map, ecode, opts = resolve_people(list(req["exclude_employees"]), people or [])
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
        if not req.get("period") and req.get("report") not in ("incident_details",) \
                and not (req.get("review") == "false_alarm"):
            if _unresolved_time(question) and not turn.uses_context:
                # an explicit time expression that could not be resolved never becomes "today"
                return TurnResult("clarify", code="which_period", notes=notes,
                                  pending={"requests": [req], "code": "which_period", "options": []})
            if not turn.uses_context and "default_period" not in notes:
                notes.append("default_period")
        spec_for_policy = {k: v for k, v in req.items() if k not in ("employees", "exclude_employees", "exclude_cameras")}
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
        if ex_map:
            p.spec["exclude_employees"] = sorted(ex_map.values())
            p.spec["exclude_employee_ids"] = sorted(ex_map)
        res.plans.append(p)
    if not res.plans and res.denied_plans:
        res.kind, res.code = "denied", "employee_reports"
    return res


# words that name a day/period: if one is present but nothing was resolved, ask instead of defaulting to today
UNRESOLVED_TIME = (r"(?<![\w])(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|понедельник|вторник|сред[ау]|"
                   r"четверг|пятниц|суббот|воскресен|dushanba|seshanba|chorshanba|payshanba|juma|shanba|yakshanba|"
                   r"ago|назад|oldin|week|недел|hafta|month|месяц|yesterday|вчера|kecha|today|сегодня|bugun|tomorrow|"
                   r"завтра|ertaga)")


def _unresolved_time(question: str) -> bool:
    return bool(re.search(UNRESOLVED_TIME, normalize(question)))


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


def arbitrate(model: TurnPlan, rules: TurnPlan, *, has_context: bool, clauses: int = 1) -> tuple[TurnPlan, str, str]:
    """Where the deterministic layer is STRUCTURALLY confident it wins over the model; otherwise the model
    interprets (paraphrases, dates the parser does not know). Measured reason: on the held-out set the
    1.7B model missed follow-up references, which silently re-ran default-scope reports.
    Returns (plan, "model" | "rules", reason) - the reason is recorded for every override."""
    if rules.intent == "out_of_scope" and rules.out_of_scope_reason == "judgement":
        return rules, "rules", "judgement_request"
    if clauses > 1 and rules.intent == "answer" and len(rules.requests) == clauses and len(model.requests) != clauses:
        return rules, "rules", "multi_clause_scope"        # each clause needs its own request and scope
    if model.intent == "answer" and rules.intent == "answer" and len(rules.requests) == 1 and model.requests \
            and rules.requests[0].report in ("monitoring_coverage", "notification_summary") \
            and model.requests[0].report != rules.requests[0].report:
        return rules, "rules", "explicit_report_keyword"   # "was detection running?", "which alerts failed?"
    if {model.intent, rules.intent} <= {"greeting", "capabilities"} and model.intent != rules.intent:
        return rules, "rules", "greeting_vs_capabilities"  # exact patterns decide
    if model.intent == "out_of_scope" and model.out_of_scope_reason != "judgement" \
            and rules.intent in ("answer", "clarify", "metric_help"):
        return rules, "rules", "model_declined_domain_question"
    if clauses == 1 and model.intent == "answer" and rules.intent == "answer" \
            and len(model.requests) > max(1, len(rules.requests)):
        return rules, "rules", "extra_requests"            # duplicated / unrequested reports are never executed
    if has_context and rules.uses_context and rules.intent == "answer":
        return rules, "rules", "context_follow_up"         # "and yesterday?", "only office2", "that", "more than ..."
    if model.intent in ("greeting", "capabilities") and rules.intent == "out_of_scope":
        return rules, "rules", "unrelated_not_greeting"
    if model.intent == "clarify" and rules.intent == "answer" and rules.requests:
        return rules, "rules", "model_gave_up"             # the model gave up on something the parser represents
    if model.intent == "answer" and rules.intent == "out_of_scope" and rules.out_of_scope_reason == "unrelated"             and not model.requests:
        return rules, "rules", "unrelated_empty_answer"
    if rules.declined_unrelated and rules.intent == "answer" and             (not model.declined_unrelated or len(model.requests) > len(rules.requests)):
        return rules, "rules", "mixed_unrelated_part"      # mixed question: the unrelated part must be declined
    return model, "model", ""
