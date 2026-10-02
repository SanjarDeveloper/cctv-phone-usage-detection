"""Tool-calling assistant (REPORTING.md §11.10) - `assistant.mode: agent`.

The local model PLANS and TALKS; the server still owns every fact:
  1. The model receives the question, the conversation scope and a list of TOOLS (the approved report functions
     and metric definitions). It may call up to MAX_CALLS tools in up to MAX_ROUNDS rounds.
  2. Every tool call is validated exactly like an interpreted request: confident constraints from the question
     are enforced, invented restrictions dropped, permissions and periods checked (turn.plan_turn + policy),
     then the report runs in the isolated worker. The model gets back SERVER sentences (typed claims) + values.
  3. The model writes the answer in free text. `ground_check` accepts it only if every number, date, time,
     camera and person name in it also appears in the tool results (or the question), and it contains no
     judgement of people. Material limitations (the claims caveat) are appended by the server.
  4. Anything else - no tool used for a data question, ungrounded text, model failure, deadline - falls back
     to the typed-claim reply of the reports that did run, or to the standard pipeline.
Unrelated general questions may be answered from the model's general knowledge, labelled as NOT Numenor data
(`general_answers: true`); judgements about people are always declined by the router/rules first.
"""
from __future__ import annotations

import json
import re
import time

from app.chat import claims as CL
from app.chat import responses as R
from app.chat import turn as T
from app.chat.schemas import PeriodSpec, ReportSpec, TurnPlan

MAX_ROUNDS = 3
PLAN_MAX_TOKENS = 160        # tool calls (~40-80 tokens) or one short question
MAX_CALLS = 3

# COMPACT tool schema: the whole tool list must fit a 4K context next to the prompt (measured: nine tools with a
# full period schema each = 4,597 tokens). One report tool + one definition tool; periods are short strings the
# SERVER parses (`parse_period`), then the request is validated like any interpreted request.
PERIOD_TXT = ("today | yesterday | this_week | last_week | this_month | last_N_days | "
              "YYYY-MM-DD | YYYY-MM-DD..YYYY-MM-DD; optional ' morning|afternoon|evening' or ' HH:MM-HH:MM'")
TOOLS = [
    {"type": "function", "function": {
        "name": "get_report",
        "parameters": {"type": "object", "required": ["report"], "properties": {
            "report": {"enum": ["summary", "compare", "ranking", "incidents", "trend", "coverage", "notifications", "details", "sleep", "zones", "shifts"]},
            "period": {"type": "string"},
            "compare_to": {"type": "string"},
            "cameras": {"type": "array"},
            "people": {"type": "array"},
            "group_by": {"type": "string"},
            "bucket": {"type": "string"},
            "by": {"enum": ["time", "incidents"]},
            "limit": {"type": "integer"},
            "incident_id": {"type": "integer"},
            "order": {"enum": ["longest", "latest", "earliest"]}}}}}
]
REPORT_OF = {"summary": "usage_summary", "compare": "compare_usage", "ranking": "usage_ranking",
             "incidents": "find_incidents", "details": "incident_details", "trend": "usage_trend",
             "notifications": "notification_summary", "coverage": "monitoring_coverage",
             "sleep": "sleep_summary", "zones": "zone_summary", "shifts": "shift_summary"}


NAME_OF = {v: k for k, v in REPORT_OF.items()}
LIST_CUE = re.compile(r"\b(?:list|show|which|longest|latest|last|first|earliest|start\w*|when\b|boshlan\w*|birinchi|oxirg\w*|so{0}ngg\w*|oxir\w*|vaqt\w*|nachal\w*|начал\w*|перв\w*|раньше|последн\w*|недавн\w*|когда\b|вақт\w*|nechida|во сколько|soat nechada|incidents?|events?|details?|покажи|какие|самы\w*|"
                      r"последн\w*|инцидент\w*|список|ko{0}rsat\w*|qaysi|eng\s+uzun|so{0}nggi|hodisa\w*|ro{0}yxat\w*|"
                      r"кўрсат\w*|қайси|ҳодиса\w*)\b".format("[\u0027\u02bb\u2018\u2019]"), re.I)
COMPARE_CUE = re.compile(r"\b(?:compar\w*|vs\.?|versus|than|difference|change[ds]?|сравн\w*|чем|разниц\w*|изменил\w*|"
                         r"solishtir\w*|taqqosla\w*|nisbatan|farq\w*|солиштир\w*|нисбатан|фарқ\w*)\b", re.I)


def scope_guard(args: dict, c, question: str, rules_rep: str | None, uses_ctx: bool = False,
                cameras: list | None = None) -> dict:
    """Scope the model may NOT choose on its own (measured on the 2B: follow-ups silently widened to every camera,
    "What about office3?" turned into a coverage report):
      - in a follow-up, cameras / people count only when the question names them; otherwise they are dropped so
        the previous scope is inherited (outside follow-ups turn.enforce already drops them, with a note);
      - coverage / alert reports only when the rules reading of the question is that report too."""
    a = dict(args)
    if uses_ctx:
        named_cams = set(c.cameras) | set(c.exclude_cameras)
        for key in ("cameras", "exclude_cameras"):
            if isinstance(a.get(key), list):
                a[key] = [x for x in a[key] if x in named_cams] or None
        if "cameras" in c.resets and not c.cameras:
            # "Now across all cameras." states a camera scope: every permitted camera (measured on egox 2026-09-25:
            # dropping it silently kept the previous office3 scope)
            # = the DEFAULT phone scope (permitted cameras with verification on), never view-only cameras
            a["cameras"], a["exclude_cameras"] = list(cameras or []) or None, None
        for key in ("people", "exclude_people"):
            if isinstance(a.get(key), list):
                a[key] = T._mentioned_names(question, [str(x) for x in a[key]]) or None
    rep = REPORT_OF.get(a.get("report"))
    if rep == "compare_usage" and rules_rep != rep and not COMPARE_CUE.search(question or ""):
        # "А вчера?" after today is a period switch, not a comparison (measured on the 4B, 2026-09-26)
        raise AgentFallback("report_conflict")
    if rep == "find_incidents" and rules_rep not in (None, rep) and not LIST_CUE.search(question or "") and a.get("order") not in ("earliest", "latest"):
        # "How much did Alice use today?" answered with her longest incident: a true number for another question
        raise AgentFallback("report_conflict")
    if rep in ("monitoring_coverage", "notification_summary") and rules_rep != rep:
        # the model's report does not match what the question asks for: never substitute another report here -
        # the standard pipeline re-reads the question (rules + arbitration) or asks the user
        raise AgentFallback("report_conflict")
    return a


def parse_period(text) -> dict | None:
    """Compact period string -> PeriodSpec dict (None when absent). Raises ValueError when unparseable."""
    if text in (None, ""):
        return None
    t = str(text).strip().lower()
    m = re.search(r"\s+(morning|afternoon|evening)$", t)
    part = m.group(1) if m else None
    t = t[:m.start()] if m else t
    w = re.search(r"\s+(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})$", t)
    tw = {"from_time": w.group(1).zfill(5), "to_time": w.group(2).zfill(5)} if w else {}
    t = (t[:w.start()] if w else t).strip()
    if t in ("today", "yesterday", "this_week", "last_week", "this_month"):
        p = {"kind": t}
    elif re.fullmatch(r"last_(\d{1,2})_days?", t):
        p = {"kind": "last_n_days", "n": int(re.fullmatch(r"last_(\d{1,2})_days?", t).group(1))}
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
        p = {"kind": "date", "date": t}
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\.\d{4}-\d{2}-\d{2}", t):
        a, b = t.split("..")
        p = {"kind": "range", "start": a, "end": b}
    else:
        raise ValueError("period")
    if part:
        p["part"] = part
    p.update(tw)
    PeriodSpec(**p)                                      # strict validation (patterns, bounds)
    return p


# The system prompt is IDENTICAL for every question (with the tools it is the long, cached prefix: llama.cpp
# reuses its KV cache); everything that changes (date, cameras, scope, language) is in the user message.
SYSTEM = "Call get_report: Bugun: summary, today; Qaysi kamera: ranking, camera, today; Kechagi: compare, today, yesterday; Pik: trend, hour_of_day, today; Hodisa: incidents, longest, today; Uyqu: sleep, today; Zonalar: zones, today; Smena: shifts, today; Aniqlash: coverage, today; Bildirish: notifications, today."
# The decline policy is enforced by the SERVER. Measured 2026-09-26 (4B, laptop): an instruction to answer
# "DECLINE" for unrelated questions made the model decline 14 of 50 plain DATA questions - it is not offered.
GENERAL = {True: "GENERAL: for a question unrelated to Numenor you may answer briefly from general knowledge.",
           False: "GENERAL: nearly every question here is about Numenor data - call a tool."}

EVALUATIVE = re.compile(r"\b(?:better|worse|best|worst|good|bad|лучше|хуже|лучш\w*|худш\w*|хорош\w*|плох\w*|"
                        r"yaxshiroq|yomonroq|yaxshi|yomon)\b", re.I)
COMPARATIVE = re.compile(r"\b(?:more|less|fewer|higher|lower|increase\w*|decrease\w*|больше|меньше|выше|ниже|"
                         r"ko'proq|kamroq|oshdi|kamaydi)\b", re.I)
CAVEAT_SENT = re.compile(r"[^.!?]*\b(?:please note|note that|обратите внимание|e'tibor bering)\b[^.!?]*[.!?]?", re.I)
JUDGEMENT = re.compile(r"\b(?:lazy|laziness|unproductive|slacker|should be fired|punish\w*|ленив\w*|бездель\w*|уволить|"
                       r"наказ\w*|dangasa\w*|ishyoqmas|jazo\w*)\b", re.I)


class AgentFallback(Exception):
    """The agent could not produce a grounded answer - the caller uses the standard pipeline."""


def _nums(text: str) -> set:
    t = text.replace(" ", " ").replace("\xa0", " ")
    out = set()
    for m in re.finditer(r"\d+(?:[.,]\d+)?", t):
        v = m.group(0).replace(",", ".")
        out.add(v.rstrip("0").rstrip(".") if "." in v else v)
    return out


def ground_check(text: str, evidence: str, question: str, forbidden_names: set, allowed_names: set) -> str | None:
    """None when every number and name in `text` is supported by the tool evidence (or the question)."""
    if not text or not text.strip():
        return "empty"
    clean_text = re.sub(r"</?(?:tool_call|function|parameter)[^>]*>", "", text).strip()
    if len(clean_text) > 2000 or re.search(r"<(?!/?(?:tool_call|function|parameter))[a-z/]|```|https?:", clean_text, re.I):
        return "markup_or_length"
    if JUDGEMENT.search(clean_text):
        return "judgement"
    if EVALUATIVE.search(clean_text):
        return "evaluative_wording"
    if COMPARATIVE.search(clean_text) and '"compare_usage"' not in evidence and "compare_usage" not in evidence:
        return "comparison_without_compare_report"
    # numbers the USER typed are not evidence ("Was it 10 hours?" does not establish 10 hours)
    extra = _nums(clean_text) - _nums(evidence)
    if extra:
        return "unsupported_number:" + ",".join(sorted(extra))[:40]
    low = clean_text.lower()
    for n in forbidden_names - allowed_names:
        if len(n) >= 3 and re.search(rf"(?<![\w]){re.escape(n.lower())}(?![\w])", low):
            return "unsupported_name"
    return None


HISTORY_CHARS = 360          # recent user messages given to the model (context budget: tools+prompt ~2.3K tokens)


def history_for_model(history: list, access, people) -> str:
    """The last user messages of this conversation, re-authorised NOW: directory names are redacted when the role
    may not see person reports. Structured scope is given separately and always wins."""
    names = sorted({n for p in people or [] for n in [p["display_name"]] + p["display_name"].split() if len(n) >= 3},
                   key=len, reverse=True)
    out = []
    for h in (history or [])[-2:]:
        t = str(h)[:160]
        if not access.employee_reports:
            for n in names:
                t = re.sub(rf"(?<!\w){re.escape(n)}(?!\w)", "[person]", t, flags=re.I)
        out.append(t)
    return json.dumps(out, ensure_ascii=False)[:HISTORY_CHARS]


async def run(asst, *, question, lang, access, state, c, people, as_of, tz, today, cancel, deadline, trace, general,
              history=None):
    """-> (answer, new_state, outcome, report names, ok records). Raises AgentFallback.
    The model PLANS (tool calls) or asks one short question; it never writes the facts of a data answer - those are
    server sentences (typed claims), composed after the tools ran (no extra model round)."""
    p = asst.provider
    rc = asst.rcfg
    cams_list = list(access.cameras or [])
    if len(cams_list) <= 3:
        cams_str = ", ".join(cams_list) if cams_list else "all"
    else:
        mentioned = [c for c in cams_list if c.lower() in question.lower()]
        cams_str = ", ".join(mentioned) if mentioned else "all"
    ctx = f"[{today}; cams: {cams_str}]"
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": ctx + "\n" + question}]
    records, evidence, calls, steps = [], [], 0, []
    has_ctx = bool(state.get("last"))
    from app.chat.constraints import clauses
    from app.chat.intent import _has_scope
    from app.chat.provider import interpret_rules_turn
    uses_ctx = has_ctx and not _has_scope(c)
    # the rules reading of the same question: decides multi-clause scope and coverage/alert reports (measured on
    # the 2B: "office2 today and office3 yesterday" merged into one compare, "What about office3?" -> coverage)
    rules_tp = interpret_rules_turn(question, list(access.cameras), state, today)
    n_clauses = len(clauses(question))
    if n_clauses > 1 and rules_tp.intent == "answer" and len(rules_tp.requests) == n_clauses:
        raise AgentFallback("multi_clause_scope")
    rules_rep = rules_tp.requests[0].report if rules_tp.intent == "answer" and len(rules_tp.requests) == 1 else None
    rule = asst.get_cfg().get("episode", {})
    text = ""
    for rnd in range(MAX_ROUNDS + 1):
        if time.monotonic() > deadline - 1:
            raise AgentFallback("deadline")
        tools = TOOLS if calls < MAX_CALLS and rnd < MAX_ROUNDS else None
        # with general answers off the model only emits tool calls or one short question: a small output cap keeps
        # an unwanted long answer from costing ~20 s of CPU (measured on the laptop, 2026-09-26)
        msg, usage = await p.chat_tools(messages, tools, cancel=cancel, deadline=deadline,
                                        max_tokens=None if general else PLAN_MAX_TOKENS)
        steps.append({"round": rnd, "tool_calls": [tc["function"]["name"] for tc in msg.get("tool_calls") or []],
                      "ms": usage.ms, "tokens_in": usage.tokens_in, "tokens_out": usage.tokens_out})
        tcs = (msg.get("tool_calls") or [])[: max(0, MAX_CALLS - calls)]
        if not tcs:
            text = (msg.get("content") or "").strip()
            break
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": tcs})
        before = len(records)
        failed = False
        for tc in tcs:
            calls += 1
            name = tc["function"]["name"]
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except ValueError:
                args = None
            result = await _exec(asst, name, args, question=question, lang=lang, access=access, state=state, c=c,
                                 people=people, as_of=as_of, tz=tz, rc=rc, rule=rule, cancel=cancel, deadline=deadline,
                                 uses_ctx=uses_ctx, records=records, rules_rep=rules_rep)
            evidence.append(result)
            messages.append({"role": "tool", "tool_call_id": tc.get("id") or name, "content": result})
            failed = failed or '"error"' in result
            if '"error": "employee_filter"' in result or '"error": "denied"' in result:
                raise AgentFallback("denied")          # a permission refusal is final: the standard pipeline says so
        # every planned report ran: the SERVER composes the answer now (no model round for prose)
        if any(r["status"] == "ok" for r in records[before:]) and not failed:
            break
    trace.update(agent_steps=steps, agent_calls=calls, agent_text=text[:600])
    ok = [r for r in records if r["status"] == "ok"]
    names = {x["display_name"] for x in people or []} | set(access.cameras)
    ev_text = "\n".join(evidence)
    allowed = {n for n in names if n.lower() in (ev_text + " " + question).lower()}
    data_q = bool(ok) or trace.get("routing", {}).get("router") in ("data", "mixed")
    if not ok:
        reason = ground_check(text, ev_text, question, names, allowed) if text else "no_answer"
        if data_q and not calls:
            reason = reason or "data_question_without_tools"
        trace["agent_ground"] = reason
        if data_q or (calls and not text):
            raise AgentFallback(reason or "no_answer")
        if not calls and text and not reason:
            is_who = any(w in question.lower() for w in (
                "kimsan", "kimsiz", "кто ты", "кто вы", "ты кто", "вы кто", "who are you", "what are you",
                "кимсан", "кимсиз", "о себе", "haqingda", "haqingizda", "about you",
                "что ты умеешь", "что умеешь", "что вы умеете", "чем можешь помочь", "как можешь помочь",
                "можешь помочь", "можете помочь", "возможности", "функции", "система", "системе", "работает",
                "nima qila olasan", "nima qila olasiz", "nimalar qila olasan", "nimalar qila olasiz",
                "qanday yordam", "yordam bera olasan", "yordam bera olasiz", "yordam berasan", "yordam berasiz",
                "imkoniyat", "vazifang", "vazifangiz", "tizim", "ishlaydi", "ishlash", "qanday ishlaydi",
                "what can you do", "how can you help", "how do you work", "how does the system work", "how does it work",
                "capabilities", "features", "about system",
                "нима қила оласан", "нима қила оласиз", "нималар қила оласан", "нималар қила оласиз",
                "қандай ёрдам", "ёрдам бера оласан", "ёрдам бера оласиз", "имконият", "тизим", "ишлайди", "қандай ишлайди"
            ))
            is_greeting = any(w in question.lower() for w in (
                "assalom", "salom", "hello", "hi", "hey", "привет", "здравствуй", "добрый", "доброе",
                "доброго", "xayrli", "ассалом", "салом", "хайрли",
                "как дела", "как жизнь", "как поживаешь", "как успехи",
                "qalaysan", "qalaysiz", "ishlar qalay", "yaxshimisiz", "tuzukmisiz",
                "how are you", "how are things", "how's it going",
                "қалайсан", "қалайсиз", "ишлар қалай", "яхшимисиз"
            ))
            if is_who:
                return (R.simple("capabilities", text), {**state, "pending": None}, "ok", None, [])
            if is_greeting:
                return (R.simple("greeting", text), {**state, "pending": None}, "ok", None, [])
        if not general and (not text or not text.rstrip().endswith("?") or reason or "DECLINE" in text.upper()):
            # explicit scope policy (general_answers: false): unrelated requests get the server's short decline
            return (R.simple("out_of_scope", R.t(R.MSG, "out_of_scope", lang)), {**state}, "out_of_scope", None, [])
        if reason or not text:
            raise AgentFallback(reason or "no_answer")
        general_answer = not calls and not text.rstrip().endswith("?")
        a = R.simple("general" if general_answer else "clarify", text, code=None if general_answer else "agent")
        if general_answer:
            a["notes"].append(R.t(R.MSG, "note_general_answer", lang))
        return a, {**state, "pending": None}, "ok", None, []
    trace["agent_ground"] = None
    # the answer is composed from the executed records only (cards, scope, state, typed claims)
    tr = T.TurnResult("answer", plans=[r["plan"] for r in records], notes=[])
    keep = {"v": 3, "scope": state.get("scope") or {}, "last": state.get("last") or [], "pending": None}
    answer, new_state, outcome, rep, okr = asst._compose(records, tr, lang, access, keep, False)
    claims = CL.build_claims(okr, lang)
    answer["reply"], answer["reply_state"] = CL.compose(claims), "server"
    if rules_tp.declined_unrelated:                 # "... and who won the football?": say what was not answered
        answer.setdefault("notes", []).append(R.t(R.MSG, "declined_part", lang))
    answer["primary"] = "reply"
    return answer, new_state, outcome, rep, okr


async def _exec(asst, name, args, *, question, lang, access, state, c, people, as_of, tz, rc, rule, cancel, deadline,
                uses_ctx, records, rules_rep=None) -> str:
    """Validate one tool call like an interpreted request, run it, return server sentences + values (JSON)."""
    if not isinstance(args, dict):
        return json.dumps({"error": "invalid_arguments"})
    phone_cams = [x["name"] for x in (asst.get_cams() or []) if x.get("vlm", True) and x["name"] in access.cameras]
    args = scope_guard(args, c, question, rules_rep, uses_ctx, phone_cams)
    if name == "explain_metric":
        term = args.get("term") or "supported_use"
        return json.dumps({"definition": R.t(R.HELP, term, lang, ttl=rule.get("pos_ttl_s", 1.2),
                                             usage=rule.get("usage_s", 3.0), end=rule.get("end_s", 6.0))}, ensure_ascii=False)
    if name != "get_report" or REPORT_OF.get(args.get("report")) is None:
        return json.dumps({"error": "unknown_tool"})
    rep = REPORT_OF[args["report"]]
    bucket_val = args.get("bucket") or (args.get("group_by") if args.get("group_by") in ("hour", "day", "hour_of_day") else None)
    group_val = args.get("group_by") if args.get("group_by") in ("camera", "employee") else None
    try:
        spec = {"report": rep, "period": parse_period(args.get("period")),
                "compare_to": parse_period(args.get("compare_to")),
                "cameras": args.get("cameras"), "exclude_cameras": args.get("exclude_cameras"),
                "employees": args.get("people"), "exclude_employees": args.get("exclude_people"),
                "group_by": group_val, "order": args.get("order"), "limit": args.get("limit"),
                "bucket": bucket_val, "incident_id": args.get("incident_id"),
                "metric": {"time": "supported_duration", "incidents": "incident_count"}.get(args.get("by"))}
    except ValueError:
        return json.dumps({"error": "invalid_period", "expected": PERIOD_TXT})
    spec = {k: v for k, v in spec.items() if v not in (None, [], {})}
    if rep == "usage_ranking":
        spec.setdefault("group_by", "camera")
    try:
        tp = TurnPlan(intent="answer", requests=[ReportSpec(**spec)], uses_context=uses_ctx)
    except Exception:
        return json.dumps({"error": "invalid_arguments"})
    tr = T.plan_turn(tp, state, access, c, question, as_of=as_of, tz=tz, day_parts=rc.get("day_parts"),
                     work=rc.get("work_schedule"), people=people, from_model=True)
    if tr.kind != "answer" or not tr.plans:
        msg = R.t(R.MSG, "c_" + tr.code, lang, cams=", ".join(access.cameras), names=", ".join(tr.options)) \
            if tr.kind == "clarify" else R.t(R.MSG, "denied_employee_filter", lang)
        return json.dumps({"error": tr.code or tr.kind, "message": msg}, ensure_ascii=False)
    plan = tr.plans[0]
    a, out, status, err = await asst._run(plan, access, lang, as_of, tz, rule, cancel, deadline)
    rec = {"request_id": len(records), "plan": plan, "status": status, "result": out, "error": err, "answer": a,
           "notes": tr.notes}
    records.append(rec)
    if status != "ok":
        return json.dumps({"error": status}, ensure_ascii=False)
    facts = [cl.text for cl in CL.build_claims([rec], lang)]
    it = asst._interpreted(plan, out, access, status)
    return json.dumps({"report": rep, "facts": facts,
                       "scope": {k: it.get(k) for k in ("period", "cameras", "employees", "exclude_employees")},
                       "values": it.get("values")}, ensure_ascii=False)
