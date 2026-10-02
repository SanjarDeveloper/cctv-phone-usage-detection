"""Assistant orchestration: conversation ownership -> interpretation -> policy -> report -> answer.

Failure isolation: everything runs in the web process with its own read-only connections and a
separate assistant.db; the detection pipeline, verifier and Telegram outbox never wait on it. A
failure here returns a friendly error answer and an audit row, nothing else.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from types import SimpleNamespace

from app.analytics.periods import local_day
from app.analytics.queries import Access, Reports, Snapshot, TooLarge
from app.chat import policy, responses
from app.chat.provider import (GREETING, UNRELATED, Cancelled, ProviderError, RulesProvider, _has,
                               build as build_provider, interpret_rules_turn)
from app.chat import intent as IR
from app.chat.responses import MSG, SUGGESTIONS, render, simple, t
from app.chat.schemas import Interpretation, ReportSpec, TurnPlan, to_turn
from app.chat import turn as T
from app.chat import narrate as N
from app.chat import claims as CL
from app.chat import dialogue as DLG
from app.chat import language as LANG
from app.analytics.schema import migrate_assistant

log = logging.getLogger("phonewatch.assistant")

MAX_QUESTION = 500
MAX_MESSAGES = 200            # per conversation (oldest pruned)
MAX_CONVERSATIONS = 50        # per user (oldest pruned)
RESULTS_MAX_BYTES = 60_000    # last executed results kept for re-rendering (repeat / translate / other unit)
HISTORY_TURNS = 2             # recent user messages the model sees (read from the messages table, never stored in state)

SUGGESTED_SPECS = {
    "usage_today": {"report": "usage_summary", "period": {"kind": "today"}, "focus": "time"},
    "incidents_yesterday": {"report": "usage_summary", "period": {"kind": "yesterday"}, "focus": "incidents"},
    "camera_most": {"report": "usage_ranking", "group_by": "camera", "period": {"kind": "today"}},
    "longest_today": {"report": "find_incidents", "order": "longest", "limit": 10, "period": {"kind": "today"}},
    "people_today": {"report": "usage_ranking", "group_by": "employee", "period": {"kind": "today"}},
    "compare_morning": {"report": "compare_usage", "period": {"kind": "today", "part": "morning"},
                        "compare_to": {"kind": "yesterday", "part": "morning"}},
    "false_alarms": {"report": "find_incidents", "review": "false_alarm", "order": "latest",
                     "period": {"kind": "last_n_days", "n": 7}},
    "failed_alerts": {"report": "notification_summary", "period": {"kind": "today"}},
    "coverage_today": {"report": "monitoring_coverage", "period": {"kind": "today"}},
}


class RateLimited(Exception):
    pass


class _AgentAnswered(Exception):
    """control flow: the tool-calling agent already built the answer"""


class Capacity:
    """Admission control for work that may outlive its caller (a timed-out report keeps running in its
    worker): a slot is released only by the job's own completion callback, never by the waiter."""

    def __init__(self, limit: int):
        self.limit, self.inflight = max(1, int(limit)), 0
        self._lock = threading.Lock()

    def try_acquire(self) -> bool:
        with self._lock:
            if self.inflight >= self.limit:
                return False
            self.inflight += 1
            return True

    def release(self, *_):
        with self._lock:
            self.inflight = max(0, self.inflight - 1)


def execute_report(db_path, as_of, session, access, cams_cfg, tz, spec, periods) -> dict:
    """Run one approved report on one read-only snapshot. Module-level so it can run in a separate
    worker process: report arithmetic then never competes with the detection probe for the GIL."""
    with Snapshot(db_path, as_of, session) as snap:
        R = Reports(snap, access, cams_cfg, tz)
        if spec.get("employee_ids"):
            R.employees = dict(zip(spec["employee_ids"], spec.get("employees") or spec["employee_ids"]))
        if spec.get("exclude_employee_ids"):
            R.exclude_employees = dict(zip(spec["exclude_employee_ids"],
                                           spec.get("exclude_employees") or spec["exclude_employee_ids"]))
        P = periods.get("period")
        kw = dict(cameras=spec.get("cameras"), review=spec.get("review", "default"),
                  include_detector_only=bool(spec.get("include_detector_only")))
        rep = spec["report"]
        if rep == "usage_summary":
            return R.get_usage_summary(P, **kw)
        if rep == "compare_usage":
            return R.compare_usage(P, periods["compare_to"], **kw)
        if rep == "usage_ranking":
            out = R.get_usage_ranking(P, spec.get("group_by", "camera"), spec.get("metric", "supported_duration"),
                                      spec.get("limit", 10), **kw)
            if out.get("insufficient_identity"):
                out["_fallback"] = R.find_incidents(P, order="longest", limit=10, **kw)
            return out
        if rep == "usage_trend":
            return R.get_usage_trend(P, spec.get("bucket", "hour"), **kw)
        if rep == "find_incidents":
            return R.find_incidents(P, order=spec.get("order", "longest"), limit=spec.get("limit", 10), **kw)
        if rep == "incident_details":
            return R.get_incident_details(spec["incident_id"])
        if rep == "notification_summary":
            return R.get_notification_summary(P, cameras=spec.get("cameras"))
        if rep == "monitoring_coverage":
            return R.get_monitoring_coverage(P, cameras=spec.get("cameras"))
        if rep == "sleep_summary":
            return R.get_sleep_summary(P, cameras=spec.get("cameras"))
        if rep == "zone_summary":
            return R.get_zone_summary(P, cameras=spec.get("cameras"))
        if rep == "shift_summary":
            return R.get_shift_summary(P)
        raise ValueError("unsupported report")


def answer_scope(out: dict, spec: dict) -> dict:
    """What a rendered answer reveals, saved with it so history can be re-authorised later."""
    employee = bool(out.get("ranking", {}).get("group_by") == "employee" and not out.get("denied")
                    and not out.get("insufficient_identity")) or "employee" in (out.get("incident") or {})
    cams = list((out.get("cameras") or {}).get("included") or [])
    if out.get("incident", {}).get("camera"):
        cams.append(out["incident"]["camera"])
    if out.get("_fallback"):
        cams += (out["_fallback"].get("cameras") or {}).get("included") or []
    return {"employee": employee, "cameras": sorted(set(cams)), "report": spec.get("report")}


class Assistant:
    def __init__(self, get_cfg, db_path: str, assistant_db: str, session_id=lambda: None, get_cams=None):
        self.get_cfg, self.db_path, self.adb_path, self.session_id = get_cfg, db_path, assistant_db, session_id
        # [{"name", "alerts", "vlm"}] of the running configuration
        self.get_cams = get_cams or (lambda: [{"name": c["name"], "alerts": c.get("alerts", True),
                                               "vlm": c.get("vlm", True)} for c in self.get_cfg().get("cameras", [])])
        self._lock = threading.Lock()                     # guards assistant.db writes (small, short)
        self._rate: dict[str, deque] = {}
        self._cancels: dict[str, asyncio.Event] = {}
        self.report_sem = asyncio.Semaphore(2)            # bounded concurrent report executions
        self.stats = {"questions": 0, "errors": 0, "provider_errors": 0, "report_ms_max": 0}
        self._provider = None
        self._provider_cfg = None
        self._last_purge = 0.0
        self.clock = time.time                            # injectable for reproducible tests
        self.report_cap = Capacity(int((get_cfg().get("assistant", {}) or {}).get("report_capacity", 4)))
        self._progress: dict[str, str] = {}
        self.last_trace: dict | None = None               # evaluation only: raw interpretation, overrides, records
        db = self._adb()
        migrate_assistant(db)
        db.close()

    # ------------------------------------------------------------ config
    @property
    def cfg(self) -> dict:
        return self.get_cfg().get("assistant", {}) or {}

    @property
    def rcfg(self) -> dict:
        return self.get_cfg().get("reporting", {}) or {}

    @property
    def provider(self):
        pc = json.dumps(self.cfg.get("provider") or {}, sort_keys=True)
        if self._provider is None or pc != self._provider_cfg:
            self._provider, self._provider_cfg = build_provider(self.cfg), pc
        return self._provider

    def interpreter_info(self) -> dict:
        p = self.provider
        configured = getattr(p, "configured", True)
        return {"name": p.name if configured else "rules", "ai": bool(getattr(p, "ai", False) and configured),
                "provider_unconfigured": bool(getattr(p, "ai", False) and not configured)}

    def _thread_pool(self):
        if getattr(self, "_threads", None) is None:
            from concurrent.futures import ThreadPoolExecutor
            self._threads = ThreadPoolExecutor(max_workers=self.report_cap.limit, thread_name_prefix="report")
        return self._threads

    def _pool(self):
        """assistant.isolate_reports (default on in production config): a spawned worker process pool."""
        if not self.cfg.get("isolate_reports", False):
            return None
        pool = getattr(self, "_proc_pool", None)
        if pool is not None and getattr(pool, "_broken", False):
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            self._proc_pool = None
        if getattr(self, "_proc_pool", None) is None:
            import multiprocessing
            from concurrent.futures import ProcessPoolExecutor
            try:
                self._proc_pool = ProcessPoolExecutor(max_workers=int(self.cfg.get("report_workers", 2)),
                                                      mp_context=multiprocessing.get_context("spawn"))
            except Exception:
                return None
        return self._proc_pool

    # ------------------------------------------------------------ permissions
    def access_for(self, username: str, role: str) -> Access | None:
        c = self.cfg
        if not c.get("enabled", True) or role not in c.get("roles", ["admin", "superadmin"]):
            return None
        cams = tuple(x["name"] for x in self.get_cams())
        phone = tuple(x["name"] for x in self.get_cams() if x.get("vlm", True))
        return Access(username, role, cams, role in c.get("employee_report_roles", ["superadmin"]), phone)

    def can_manage_people(self, role: str) -> bool:
        return role in self.cfg.get("people_manage_roles", ["admin", "superadmin"])

    # ------------------------------------------------------------ assistant.db
    def _adb(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.adb_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def _conv(self, db, conv_id: str, owner: str):
        r = db.execute("SELECT * FROM conversations WHERE id=? AND owner=?", (conv_id, owner)).fetchone()
        return r                                            # another user's id looks exactly like a missing one

    def list_conversations(self, owner: str) -> list[dict]:
        db = self._adb()
        try:
            rows = db.execute("SELECT id, title, created_at, updated_at FROM conversations WHERE owner=? "
                              "ORDER BY updated_at DESC LIMIT ?", (owner, MAX_CONVERSATIONS)).fetchall()
            return [dict(r) for r in rows]
        finally:
            db.close()

    def create_conversation(self, owner: str) -> dict:
        cid = secrets.token_urlsafe(12)
        now = time.time()
        with self._lock:
            db = self._adb()
            try:
                with db:
                    db.execute("INSERT INTO conversations(id, owner, created_at, updated_at, context) VALUES (?,?,?,?,?)",
                               (cid, owner, now, now, "{}"))
                    old = db.execute("SELECT id FROM conversations WHERE owner=? ORDER BY updated_at DESC "
                                     "LIMIT -1 OFFSET ?", (owner, MAX_CONVERSATIONS)).fetchall()
                    for r in old:
                        db.execute("DELETE FROM messages WHERE conversation=?", (r["id"],))
                        db.execute("DELETE FROM conversations WHERE id=?", (r["id"],))
            finally:
                db.close()
        return {"id": cid, "title": None, "created_at": now, "updated_at": now}

    DATALESS = ("out_of_scope", "error", "metric_help")      # answers that never carry incident/employee data

    @staticmethod
    def visible(scope: dict | None, kind: str | None, access: Access) -> str | None:
        """None if the saved answer may be shown to `access` NOW, else the reason it is withheld."""
        if scope is None:                                       # saved before scope tracking: be conservative
            return None if kind in Assistant.DATALESS else "legacy_unscoped"
        if scope.get("employee") and not access.employee_reports:
            return "permission_revoked"
        if set(scope.get("cameras") or []) - set(access.cameras):
            return "permission_revoked"
        return None

    def get_conversation(self, owner: str, conv_id: str, access: Access | None = None, lang: str = "en") -> dict | None:
        """History under CURRENT permissions: an answer whose saved scope is no longer allowed is replaced
        server-side by a withheld notice (no headline, blocks, evidence or ids reach the client)."""
        db = self._adb()
        try:
            c = self._conv(db, conv_id, owner)
            if not c:
                return None
            msgs = db.execute("SELECT id, role, created_at, text, answer, scope FROM messages WHERE conversation=? "
                              "ORDER BY id", (conv_id,)).fetchall()
            out = []
            for m in msgs:
                if m["role"] == "user":
                    out.append({"id": m["id"], "role": "user", "created_at": m["created_at"], "text": m["text"]})
                    continue
                ans = json.loads(m["answer"]) if m["answer"] else None
                scope = json.loads(m["scope"]) if m["scope"] else None
                why = self.visible(scope, (ans or {}).get("kind"), access) if access is not None else "legacy_unscoped"
                if why:
                    ans = simple("withheld", t(MSG, "w_" + why, lang if lang in responses.LANGS else "en"), code=why)
                elif ans is not None:
                    ans.pop("_scope", None)
                out.append({"id": m["id"], "role": "assistant", "created_at": m["created_at"], "text": None,
                            "answer": ans})
            return {"id": c["id"], "title": c["title"], "messages": out}
        finally:
            db.close()

    def delete_conversation(self, owner: str, conv_id: str) -> bool:
        with self._lock:
            db = self._adb()
            try:
                with db:
                    if not self._conv(db, conv_id, owner):
                        return False
                    db.execute("DELETE FROM messages WHERE conversation=?", (conv_id,))
                    db.execute("DELETE FROM conversations WHERE id=?", (conv_id,))
                return True
            finally:
                db.close()

    def _save(self, owner, conv_id, question, answer, context, scope=None):
        now = time.time()
        with self._lock:
            db = self._adb()
            try:
                with db:
                    c = self._conv(db, conv_id, owner)
                    if not c:
                        return
                    db.execute("INSERT INTO messages(conversation, role, created_at, text) VALUES (?,?,?,?)",
                               (conv_id, "user", now, question))
                    db.execute("INSERT INTO messages(conversation, role, created_at, text, answer, scope) "
                               "VALUES (?,?,?,?,?,?)", (conv_id, "assistant", now, None, json.dumps(answer),
                                                        json.dumps(scope or {"employee": False, "cameras": []})))
                    db.execute("UPDATE conversations SET updated_at=?, title=COALESCE(title, ?), context=? WHERE id=?",
                               (now, question[:80], json.dumps(context) if context is not None else c["context"], conv_id))
                    db.execute("DELETE FROM messages WHERE conversation=? AND id NOT IN (SELECT id FROM messages "
                               "WHERE conversation=? ORDER BY id DESC LIMIT ?)", (conv_id, conv_id, MAX_MESSAGES))
            finally:
                db.close()

    def _audit(self, **kw):
        row = {"id": secrets.token_hex(8), "at": time.time(), **kw}
        cols = ("id", "at", "username", "role", "conversation", "interpreter", "intent", "report", "spec", "outcome",
                "latency_ms", "provider_ms", "tokens_in", "tokens_out")
        with self._lock:
            db = self._adb()
            try:
                with db:
                    db.execute(f"INSERT INTO query_audit({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                               tuple(row.get(c) for c in cols))
            finally:
                db.close()
        return row["id"]

    def purge(self, now: float | None = None):
        now = now or time.time()
        keep = float(self.cfg.get("retention_days", 90)) * 86400
        akeep = float(self.cfg.get("audit_retention_days", 180)) * 86400
        with self._lock:
            db = self._adb()
            try:
                with db:
                    db.execute("DELETE FROM messages WHERE created_at<?", (now - keep,))
                    db.execute("DELETE FROM conversations WHERE updated_at<? AND id NOT IN "
                               "(SELECT DISTINCT conversation FROM messages)", (now - keep,))
                    db.execute("DELETE FROM query_audit WHERE at<?", (now - akeep,))
            finally:
                db.close()

    # ------------------------------------------------------------ limits / cancel
    def _check_rate(self, user: str):
        per_min = int(self.cfg.get("rate_per_minute", 20))
        q = self._rate.setdefault(user, deque())
        now = time.monotonic()
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= per_min:
            raise RateLimited()
        q.append(now)

    def progress(self, user: str, request_id: str) -> str | None:
        return self._progress.get(f"{user}:{request_id}")

    def _people(self, access: Access) -> list[dict] | None:
        if not access.employee_reports:
            return None
        try:
            from app.analytics.identity import Identity
            return Identity(self.db_path).list(include_inactive=False)
        except Exception:
            log.exception("people directory unavailable")
            return []

    def cancel(self, user: str, request_id: str) -> bool:
        ev = self._cancels.get(f"{user}:{request_id}")
        if ev:
            ev.set()
            return True
        return False

    # ------------------------------------------------------------ main entry
    async def ask(self, access: Access, conv_id: str, *, question: str = "", suggestion: str = "",
                  lang: str = "en", request_id: str = "") -> dict:
        t0 = time.perf_counter()
        lang = lang if lang in responses.LANGS else "en"
        self.stats["questions"] += 1
        if time.time() - self._last_purge > 3600:
            self._last_purge = time.time()
            try:
                await asyncio.to_thread(self.purge)
            except Exception:
                log.exception("assistant purge failed")
        db = self._adb()
        try:
            conv = self._conv(db, conv_id, access.username)
        finally:
            db.close()
        if conv is None:
            raise KeyError("conversation")
        context = json.loads(conv["context"] or "{}") or None
        audit = {"username": access.username, "role": access.role, "conversation": conv_id}
        question = " ".join(str(question or "").split())[:MAX_QUESTION]
        shown_q = question
        try:
            self._check_rate(access.username)
        except RateLimited:
            ans = simple("error", t(MSG, "e_rate_limited", lang), code="rate_limited")
            self._audit(**audit, interpreter="-", outcome="rate_limited", latency_ms=0)
            return ans

        if suggestion and suggestion not in SUGGESTIONS:
            raise ValueError("unknown suggestion")
        if not suggestion and not question:
            raise ValueError("empty question")
        cancel = asyncio.Event()
        key = f"{access.username}:{request_id or secrets.token_hex(4)}"
        self._cancels[key] = cancel
        stage = lambda st: self._progress.__setitem__(key, st)      # noqa: E731  (stage names only, never facts)
        usage, interpreter, from_model = None, "-", False
        rc = self.rcfg
        tz = rc.get("timezone", "Asia/Tashkent")
        as_of = self.clock()                                            # ONE clock reading per answer
        deadline = time.monotonic() + float(self.cfg.get("turn_deadline_s", 60))
        state = T.load_state(context)
        new_state, outcome, rep_name, results = None, "error", None, []
        trace: dict = {"as_of": as_of, "context_in": T.state_for_model(state, access)}
        routing: dict = {}
        trace["routing"] = routing
        agent_done = False
        mixed_help, dq = False, question
        ld, pres, act, unit_token, offer_new, people = None, {"unit": None, "short": False}, None, None, None, None
        dash_lang = lang
        try:
            stage("understanding")
            people = self._people(access)
            # ---- per-message response language + dialogue act (REPORTING.md §11.11); no model call
            dlg = state.get("dlg") or {}
            ld = LANG.resolve(question, previous=dlg.get("lang"), previous_script=dlg.get("script"),
                              dashboard=dash_lang, protected=self._protected(people))
            lang = ld.response
            if ld.explicit:
                question = ld.task                   # the instruction is presentation; the rest is the task
                dq = question
            if ld.message == "uz" and ld.message_script == "cyrl":
                question = dq = LANG.to_latin(question)   # interpretation reads Latin; the reply keeps Cyrillic
            pres = DLG.presentation(question)
            unit_token = responses.UNIT.set(pres["unit"])
            trace["language"] = ld.meta()
            act = None if suggestion else DLG.act(question, instruction_only=ld.explicit)
            offer = dlg.get("offer")
            offer_yes = bool(offer) and not suggestion and not act and bool(DLG.YES.match(question or ""))
            routing.update(language=ld.response, language_reason=ld.reason, act=act or ("offer_yes" if offer_yes else None))
            if act in ("thanks", "reset"):
                keep_all = {**state, "pending": state.get("pending")}
                answer = simple(act, t(MSG, act, lang))
                new_state = keep_all if act == "thanks" else {"v": 3, "scope": {}, "last": [], "pending": None}
                outcome, interpreter = "ok", "rules"
                raise _AgentAnswered()
            if act == "rerender":
                rr = await self._rerender(state, access, lang, question, people, cancel, deadline, trace)
                if rr:
                    answer, new_state, outcome, rep_name, results = rr
                    interpreter = "rerender"
                elif ld.explicit and not question:
                    answer, new_state, outcome = simple("language", t(MSG, "lang_only", lang)), dict(state), "ok"
                else:
                    answer = simple("clarify", t(MSG, "nothing_to_repeat", lang), code="nothing_to_repeat")
                    new_state, outcome = dict(state), "clarify"
                raise _AgentAnswered()
            if not question and not suggestion:
                raise ValueError("empty question")
            today = local_day(as_of, tz)
            from datetime import date as _d
            from app.chat.constraints import Constraints, extract
            from app.chat.constraints import clauses
            names = [p["display_name"] for p in people or []]
            _d_today = _d.fromisoformat(today)
            c = extract(question, list(access.cameras), _d.fromisoformat(today), names) if question else Constraints()
            parts = clauses(question) if question else [question]
            cc = [extract(x, list(access.cameras), _d.fromisoformat(today), names) for x in parts] if len(parts) > 1 else None
            if offer_yes:                             # "yes" to the follow-up this assistant offered last turn
                tp = TurnPlan(intent="answer", requests=[ReportSpec(**{k: v for k, v in offer.items()
                                                                        if k in ReportSpec.model_fields})])
                interpreter = "followup"
                c = Constraints()
            elif suggestion:
                if suggestion == "what_supported":
                    tp = TurnPlan(intent="metric_help", term="supported_use")
                else:
                    tp = TurnPlan(intent="answer", requests=[ReportSpec(**SUGGESTED_SPECS[suggestion])])
                interpreter = "suggested"
                shown_q = SUGGESTIONS[suggestion][lang]
                c = Constraints()
            else:
                filled = T.fill_pending(state["pending"], c, question, people) if state.get("pending") else None
                p = self.provider
                if getattr(p, "ai", False) and not getattr(p, "configured", True):
                    p = RulesProvider()               # never pretend: the answer is labelled "basic matching"
                # intent router FIRST (REPORTING.md §11.9): help / greeting / bare commands never reach a report
                rt_ = IR.route(question, c, has_context=bool(state.get("last")), greeting_rx=GREETING)
                routing.update(router=rt_.intent, router_reason=rt_.reason)
                dq = question
                if rt_.intent == "mixed":             # interpret ONLY the data clause; help is answered by the server
                    dq, mixed_help = rt_.data_text, True
                    c = extract(dq, list(access.cameras), _d.fromisoformat(today), names)
                    parts = clauses(dq)
                    cc = [extract(x, list(access.cameras), _d.fromisoformat(today), names) for x in parts] \
                        if len(parts) > 1 else None
                if filled:
                    tp = TurnPlan(intent="answer", requests=[ReportSpec(**{k: v for k, v in r.items()
                                                                          if k in ReportSpec.model_fields}) for r in filled])
                    interpreter = p.name
                    routing.update(selected="pending_fill")
                elif self._name_only(dq, c, names, state):
                    # "Carol" after a person report: the same report for the named person (re-authorised below)
                    tp, interpreter = TurnPlan(intent="answer", requests=[ReportSpec(employees=list(c.employees))],
                                               uses_context=True), "rules"
                    routing.update(selected="name_follow_up", reason="directory_name_only")
                elif rt_.intent in ("greeting", "capabilities"):
                    tp, interpreter = TurnPlan(intent=rt_.intent, clarify=rt_.reason), "rules"          # no model call, no report
                    routing.update(selected=rt_.intent, reason="router_confident")
                elif rt_.intent == "vague":
                    tp, interpreter = TurnPlan(intent="clarify", clarify="ambiguous"), "rules"
                    routing.update(selected="clarify", reason="bare_command")
                elif self.cfg.get("mode") == "agent" and hasattr(p, "chat_tools") and not rt_.intent == "mixed" \
                        and not self._judgement(dq):
                    from app.chat import agent as AG
                    stage("retrieving")
                    try:
                        answer, new_state, outcome, rep_name, results = await AG.run(
                            self, question=dq, lang=lang, access=access, state=state, c=c, people=people, as_of=as_of,
                            tz=tz, today=today, cancel=cancel, deadline=deadline, trace=trace,
                            general=bool(self.cfg.get("general_answers", False)),
                            history=self._recent_questions(access.username, conv_id,
                                                            since=(state.get("dlg") or {}).get("since")))
                        interpreter, from_model = p.name, True
                        routing.update(selected="agent", reason="tool_calling")
                        agent_done = True
                    except AG.AgentFallback as e:
                        trace["agent_fallback"] = str(e)
                        routing.update(agent_fallback=str(e))
                    except (ProviderError, ValueError) as e:
                        trace["agent_fallback"] = getattr(e, "code", "bad_output")
                        routing.update(agent_fallback=trace["agent_fallback"])
                    if not agent_done:                  # the standard (rules) pipeline answers instead
                        tp, interpreter = interpret_rules_turn(dq, list(access.cameras), state, today), "rules"
                elif hasattr(p, "interpret_turn"):
                    rt = interpret_rules_turn(dq, list(access.cameras), state, today)
                    try:
                        mt, usage = await p.interpret_turn(dq, cameras=list(access.cameras),
                                                           context=T.state_for_model(state, access), today=today,
                                                           lang=lang, cancel=cancel, deadline=deadline)
                    except (ProviderError, ValueError) as e:
                        # the model failed (timeout, busy, invalid/truncated output): the deterministic
                        # interpreter answers and the answer is labelled "basic matching"
                        trace.update(model_error=getattr(e, "code", "bad_output"))
                        tp, interpreter, from_model = rt, "rules", False
                        self.stats["provider_errors"] += 1
                    else:
                        tp, source, why = T.arbitrate(mt, rt, has_context=bool(state.get("last")),
                                                      clauses=len(cc) if cc else 1)
                        interpreter, from_model = (p.name if source == "model" else p.name + "+rules"), source == "model"
                        trace.update(raw_model=mt.model_dump(exclude_none=True), rules=rt.model_dump(exclude_none=True),
                                     source=source, override_reason=why,
                                     model_ms=usage.ms, queue_ms=usage.queue_ms, tokens_in=usage.tokens_in,
                                     tokens_out=usage.tokens_out)
                elif isinstance(p, RulesProvider):
                    tp = interpret_rules_turn(dq, list(access.cameras), state, today)
                    interpreter = p.name
                elif not hasattr(p, "interpret"):                         # e.g. a tools-only provider
                    tp, interpreter = interpret_rules_turn(dq, list(access.cameras), state, today), "rules"
                else:                                                     # legacy single-report adapter
                    interp, usage = await p.interpret(question, cameras=list(access.cameras),
                                                      context=(state.get("last") or [None])[0], today=today,
                                                      lang=lang, cancel=cancel)
                    tp, interpreter, from_model = to_turn(interp), p.name, True
                if not filled and not agent_done and rt_.intent not in ("greeting", "capabilities", "vague"):
                    tp, gate = self._relevance_gate(tp, rt_, dq, state, trace)
                    if gate:
                        interpreter = "rules" if tp.intent != "answer" else interpreter
                        from_model = from_model and tp.intent == "answer"
                        routing.update(reason=gate)
                    routing.setdefault("selected", tp.intent)
                    routing.setdefault("reason", trace.get("override_reason") or ("model" if from_model else "rules"))
            if cancel.is_set():
                raise Cancelled()
            if agent_done:
                raise _AgentAnswered()
            question_for_plan = dq if not suggestion else question
            tr = T.plan_turn(tp, state, access, c, question_for_plan, as_of=as_of, tz=tz, day_parts=rc.get("day_parts"),
                             work=rc.get("work_schedule"), people=people, from_model=from_model,
                             clause_constraints=cc if not suggestion else None)
            trace.update(turn=tp.model_dump(exclude_none=True), kind=tr.kind, code=tr.code, notes=list(tr.notes),
                         plans=[{k: v for k, v in p.spec.items() if k not in ("employee_ids", "exclude_employee_ids")}
                                for p in tr.plans])
            stage("retrieving")
            answer, new_state, outcome, rep_name, results = await self._answer_turn(tr, state, access, lang, as_of, tz,
                                                                                    cancel, deadline)
            if mixed_help and answer.get("kind") in ("report", "clarify", "denied", "incomplete", "busy"):
                cap = responses.capabilities_answer(lang, access.employee_reports)
                answer["capabilities"] = {"text": cap["headline"], "suggestions": cap["suggestions"],
                                          "suggestions_label": cap["suggestions_label"]}
            # natural reply (REPORTING.md §11.8): assistant.narrate = false | "template" | "model".
            # Facts are ALWAYS server sentences (typed claims); "model" only lets the local model arrange them.
            mode = self.cfg.get("narrate", False)
            mode = "model" if mode is True else mode
            if mode in ("template", "model") and results and answer.get("kind") == "report":
                stage("preparing")
                use_model = mode == "model" and interpreter.startswith("local:") and hasattr(self.provider, "arrange")
                await self._reply(answer, results, question, lang, access, people, cancel, deadline, use_model, trace)
        except _AgentAnswered:
            pass                                          # the tool-calling agent produced the answer above
        except Cancelled:
            answer, new_state, outcome = simple("error", t(MSG, "e_cancelled", lang), code="cancelled"), None, "cancelled"
        except ProviderError as e:
            self.stats["provider_errors"] += 1
            interpreter = self.provider.name
            answer, new_state, outcome = simple("error", t(MSG, "e_" + e.code, lang), code=e.code), None, e.code
        except Exception:
            self.stats["errors"] += 1
            log.exception("assistant request failed")
            answer, new_state, outcome = simple("error", t(MSG, "e_error", lang), code="error"), None, "error"
        finally:
            self._cancels.pop(key, None)
            self._progress.pop(key, None)
        try:
            if trace.get("model_error") and answer.get("kind") not in ("error",):
                answer.setdefault("notes", []).insert(0, t(MSG, "note_model_fallback", lang))
            new_state, offer_new = self._finish(answer, state, new_state, results, question, suggestion, ld, pres, act,
                                                dash_lang, access, people)
        finally:
            if unit_token is not None:
                responses.UNIT.reset(unit_token)
        routing.update(model_intent=(trace.get("raw_model") or {}).get("intent"),
                       rules_intent=(trace.get("rules") or {}).get("intent"), answer_kind=answer.get("kind"),
                       reports_executed=len([x for x in answer.get("interpreted") or [] if x.get("status") == "ok"]),
                       model_error=trace.get("model_error"), override=trace.get("override_reason"),
                       clarify=answer.get("code") if answer.get("kind") == "clarify" else None,
                       ms=int((time.perf_counter() - t0) * 1000))
        log.info("assistant.route %s", json.dumps(routing, sort_keys=True))      # no question text, no names
        trace.update(interpreter=interpreter, records=answer.get("interpreted"), answer_kind=answer.get("kind"),
                     answer_code=answer.get("code"), state_out=new_state)
        self.last_trace = trace
        info = self.interpreter_info()
        answer["interpreter"] = {"name": interpreter, "ai": interpreter not in ("rules", "suggested", "-", "rerender", "followup")
                                 and info["ai"], "suggested": interpreter == "suggested",
                                 "local": interpreter.startswith("local:")}
        ms = int((time.perf_counter() - t0) * 1000)
        answer["audit_id"] = self._audit(
            **audit, interpreter=interpreter, intent=answer.get("kind"), report=rep_name,
            spec=json.dumps({k: new_state.get(k) for k in ("v", "scope", "last", "pending")})[:2000]
            if new_state else None, outcome=outcome, latency_ms=ms,
            provider_ms=usage.ms if usage else None, tokens_in=usage.tokens_in if usage else None,
            tokens_out=usage.tokens_out if usage else None)
        scope = answer.pop("_scope", None) or {"employee": False, "cameras": []}
        await asyncio.to_thread(self._save, access.username, conv_id, shown_q, answer, new_state, scope)
        return answer

    # ------------------------------------------------------------ language / dialogue (REPORTING.md §11.11)
    def _protected(self, people) -> list:
        """Strings that never decide the language and are never transliterated: cameras and directory names."""
        cams = [c["name"] for c in self.get_cams() or []]
        return cams + [n for p in people or [] for n in [p["display_name"]] + p["display_name"].split() if len(n) >= 2]

    @staticmethod
    def _name_only(q: str, c, names: list, state: dict) -> bool:
        """The message is ONLY a directory name (+ filler words) and a previous report exists to apply it to."""
        if not (state.get("last") and c.employees) or c.periods or c.cameras or c.unknown_cameras:
            return False
        from app.chat.provider import FOLLOW_FILLER
        rest = q.lower()
        for n in sorted(names, key=len, reverse=True):
            rest = re.sub(rf"(?<!\w){re.escape(n.lower())}(?!\w)", " ", rest)
        return all(w in FOLLOW_FILLER or w in ("chi", "-chi", "for", "а") for w in re.findall(r"[^\W\d_]+(?:-chi)?", rest))

    def _recent_questions(self, owner: str, conv_id: str, since: float | None = None) -> list[str]:
        """The last user messages of THIS conversation (owner-checked), oldest first, after an explicit reset."""
        db = self._adb()
        try:
            if not self._conv(db, conv_id, owner):
                return []
            rows = db.execute("SELECT text FROM messages WHERE conversation=? AND role='user' AND created_at>? "
                              "ORDER BY id DESC LIMIT ?", (conv_id, float(since or 0), HISTORY_TURNS)).fetchall()
            return [r["text"] for r in reversed(rows) if r["text"]]
        finally:
            db.close()

    def _pack_results(self, records) -> list | None:
        """The executed results of a report turn, kept so "repeat that in Russian" / "in hours" re-renders the
        SAME result (original as-of) instead of re-querying. Bounded; not kept when too large."""
        packed = [{"spec": dict(r["plan"].spec), "out": r["result"]} for r in records
                  if r.get("status") == "ok" and r.get("result") is not None]
        try:
            return packed if packed and len(json.dumps(packed, default=str)) <= RESULTS_MAX_BYTES else None
        except (TypeError, ValueError):
            return None

    async def _rerender(self, state, access, lang, question, people, cancel, deadline, trace):
        """Render the last authorised result again (other language / unit / style). Re-authorised NOW: a result
        outside the current cameras or person permission is never shown again (-> None, normal handling)."""
        stored = state.get("results") or []
        if not stored:
            return None
        for s in stored:
            spec, out = s.get("spec") or {}, s.get("out") or {}
            if not set((out.get("cameras") or {}).get("included") or []) <= set(access.cameras):
                return None
            if (spec.get("employees") or spec.get("exclude_employees") or spec.get("group_by") == "employee") \
                    and not access.employee_reports:
                return None
        rule = self.get_cfg().get("episode", {})
        records = []
        for i, s in enumerate(stored):
            out = copy.deepcopy(s["out"])
            plan = SimpleNamespace(spec=s["spec"], declined_unrelated=False)
            records.append({"request_id": i, "plan": plan, "status": "ok", "result": out, "error": None,
                            "answer": render(out, lang, rule), "notes": []})
        keep = {"v": 3, "scope": state.get("scope") or {}, "last": state.get("last") or [], "pending": None}
        tr = T.TurnResult("answer", plans=[r["plan"] for r in records])
        answer, new_state, outcome, rep, okr = self._compose(records, tr, lang, access, keep, False)
        await self._reply(answer, okr, question, lang, access, people, cancel, deadline, False, trace)
        out0 = records[0]["result"]
        if out0.get("as_of") and out0.get("timezone"):
            answer["notes"].insert(0, t(MSG, "rerendered_as_of", lang, t=responses.fmt_hm(out0["as_of"], out0["timezone"])))
        answer["rerendered"] = True
        trace["rerendered"] = True
        return answer, new_state, outcome, rep, okr

    def _offer(self, answer, records, pres, prev_dlg) -> tuple | None:
        """One optional, SUPPORTED follow-up (never on every turn): -> (message key, executable spec)."""
        if pres.get("short") or answer.get("kind") != "report" or len(records) != 1 or answer.get("rerendered"):
            return None
        spec, out = records[0]["plan"].spec, records[0]["result"] or {}
        res = out.get("result") or {}
        base = {k: copy.deepcopy(spec[k]) for k in ("period", "cameras", "exclude_cameras", "employees",
                                                   "exclude_employees", "review") if spec.get(k)}
        cams = (out.get("cameras") or {}).get("included") or []
        if spec.get("report") == "usage_summary" and len(cams) > 1 and res.get("incidents") \
                and not spec.get("employees") and res.get("unassigned") is None:
            key, new = "fu_by_camera", {**base, "report": "usage_ranking", "group_by": "camera"}
        elif spec.get("report") == "usage_summary" and res.get("incidents") and (spec.get("period") or {}).get("kind") == "today":
            key, new = "fu_compare_yesterday", {**base, "report": "compare_usage", "compare_to": {"kind": "yesterday"}}
        elif spec.get("report") in ("usage_summary", "usage_ranking", "compare_usage") and res.get("incidents"):
            key, new = "fu_incidents", {**base, "report": "find_incidents"}
        else:
            return None
        if prev_dlg.get("last_offer") == key:
            return None
        return key, new

    def _finish(self, answer, state, new_state, records, question, suggestion, ld, pres, act, dash_lang, access, people):
        """Language metadata, presentation, one optional follow-up, Uzbek script, dialogue state. -> (state, offer)."""
        prev = state.get("dlg") or {}
        lang = ld.response if ld else (dash_lang if dash_lang in responses.LANGS else "en")
        script = ld.script if ld else "native"
        answer["lang"] = ld.meta() if ld else {"response": lang, "script": script, "reason": "dashboard_fallback"}
        answer["presentation"] = pres
        offer = self._offer(answer, records, pres, prev) if records else None
        if offer:
            txt = t(MSG, offer[0], lang)
            answer["followup"] = {"key": offer[0], "text": txt}
            if answer.get("reply"):
                answer["reply"] = answer["reply"].rstrip() + " " + txt
        if not answer.get("text") and answer.get("reply"):
            answer["text"] = answer["reply"]
        elif not answer.get("text") and answer.get("headline"):
            answer["text"] = answer["headline"]

        if script == "cyrl":
            localized = LANG.localize_answer(answer, "cyrl", self._protected(people))
            answer.clear()
            answer.update(localized)
        st = dict(new_state) if new_state is not None else dict(state)
        if act == "reset":
            st = {"v": 3, "scope": {}, "last": [], "pending": None}
        packed = self._pack_results(records) if answer.get("kind") == "report" and records else None
        st["results"] = packed if packed else (None if act == "reset" or answer.get("kind") == "report"
                                               else state.get("results"))
        # no message text is stored in the state (the query audit records the state): recent user messages are read
        # from the owner-checked messages table when the model needs them (_recent_questions)
        st["dlg"] = {"lang": lang, "script": script if lang == "uz" else None, "since": time.time() if act == "reset"
                     else prev.get("since"), "offer": offer[1] if offer else None,
                     "last_offer": offer[0] if offer else prev.get("last_offer")}
        return st, offer

    @staticmethod
    def _judgement(q: str) -> bool:
        from app.chat.provider import JUDGEMENT
        return _has(" " + q.lower() + " ", *JUDGEMENT)

    @staticmethod
    def _relevance_gate(tp: TurnPlan, route, q: str, state: dict, trace: dict):
        """A report plan must be RELEVANT before any default period/camera is applied.
        -> (plan, gate reason or None). Never rewrites a rejected plan into another report."""
        rules = TurnPlan.model_validate(trace["rules"]) if trace.get("rules") else None
        has_ctx = bool(state.get("last"))
        if tp.intent in ("greeting", "capabilities") and route.intent in ("data", "mixed"):
            if rules and rules.intent == "answer":
                return rules, "model_non_data_for_data_question"
            return TurnPlan(intent="clarify", clarify="ambiguous"), "model_non_data_for_data_question"
        if tp.intent in ("answer", "clarify") and rules and rules.intent == "metric_help":
            return rules, "definition_request"                 # "what does supported usage mean?"
        if tp.intent == "answer" and route.intent == "unknown" and not has_ctx:
            if _has(" " + q.lower() + " ", *UNRELATED):
                return TurnPlan(intent="out_of_scope", out_of_scope_reason="unrelated"), "unrelated_without_data_cue"
            if rules is not None and rules.intent != "answer":
                return (rules if rules.intent in ("out_of_scope", "clarify", "metric_help") else
                        TurnPlan(intent="clarify", clarify="ambiguous")), "report_without_data_cue"
        return tp, None

    # ------------------------------------------------------------ one turn -> answer
    async def _answer_turn(self, tr, state, access: Access, lang: str, as_of: float, tz: str, cancel, deadline):
        rule = self.get_cfg().get("episode", {})
        keep = {"v": 3, "scope": state.get("scope") or {}, "last": state.get("last") or [], "pending": None}
        # a help / greeting / definition / unrelated turn changes NOTHING in the conversation: scope, last
        # request and a pending clarification all stay (REPORTING.md §11.9)
        keep_all = {**keep, "pending": state.get("pending")}
        if tr.kind == "greeting":
            return simple("greeting", t(MSG, "greeting", lang)), keep_all, "ok", None, []
        if tr.kind == "capabilities":
            if tr.code in ("who_are_you", "how_it_works"):
                return responses.who_are_you_answer(lang), keep_all, "ok", None, []
            return responses.capabilities_answer(lang, access.employee_reports), keep_all, "ok", None, []
        if tr.kind == "out_of_scope":
            return simple("out_of_scope", t(MSG, "judgement" if tr.code == "judgement" else "out_of_scope", lang)), \
                keep_all, "out_of_scope", None, []
        if tr.kind == "metric_help":
            txt = t(responses.HELP, tr.term, lang, ttl=rule.get("pos_ttl_s", 1.2), usage=rule.get("usage_s", 3.0),
                    end=rule.get("end_s", 6.0))
            a = simple("metric_help", txt)
            if tr.declined:
                a["notes"].append(t(MSG, "declined_part", lang))
            return a, keep_all, "ok", "metric_definition", []
        if tr.kind == "clarify":
            kw, emp = {}, False
            if tr.code == "which_camera":
                kw["cams"] = ", ".join(access.cameras)
            if tr.code in ("which_employee", "unknown_employee"):
                kw["names"] = ", ".join(tr.options)
                emp = True
            a = simple("clarify", t(MSG, "c_" + tr.code, lang, **kw), code=tr.code)
            if tr.options and tr.code == "which_employee":
                a["options"] = tr.options
            a["_scope"] = {"employee": emp, "cameras": list(access.cameras) if "cams" in kw else []}
            return a, {**keep, "pending": tr.pending}, "clarify", None, []
        if tr.kind == "denied" and tr.code == "employee_filter":
            # a question about a named person without the permission: never fall back to everyone's total
            return simple("denied", t(MSG, "denied_employee_filter", lang), code="employee_filter"), keep, "denied", None, []
        plans = tr.plans
        denied_note = False
        if tr.kind == "denied":
            fb = [policy.plan(Interpretation(intent="report", report=ReportSpec(**p.fallback)), None, access,
                              as_of=as_of, tz=tz, day_parts=self.rcfg.get("day_parts"),
                              work=self.rcfg.get("work_schedule")) for p in tr.denied_plans if p.fallback]
            plans, denied_note = [p for p in fb if p.kind == "report"], True
        elif tr.denied_plans:
            denied_note = True
        # one explicit record per request: a failed request never shifts a later result onto its scope
        records = []
        for i, plan in enumerate(plans):
            if cancel.is_set():
                raise Cancelled()
            a, out, status, err = await self._run(plan, access, lang, as_of, tz, rule, cancel, deadline)
            records.append({"request_id": i, "plan": plan, "status": status, "result": out, "error": err, "answer": a})
        return self._compose(records, tr, lang, access, keep, denied_note)

    def _compose(self, records, tr, lang, access, keep, denied_note):
        """Execution records -> (answer, new state, outcome, report names, ok records). Shared by the report
        pipeline and the tool-calling agent."""
        scope = {"employee": False, "cameras": []}
        for r in records:
            if r["result"] is not None:
                sc = answer_scope(r["result"], r["plan"].spec)
                scope["employee"] = scope["employee"] or sc["employee"] or bool(r["plan"].spec.get("employees")) \
                    or bool(r["plan"].spec.get("exclude_employees"))
                scope["cameras"] = sorted(set(scope["cameras"]) | set(sc["cameras"]))
        if not records:
            return simple("clarify", t(MSG, "c_ambiguous", lang), code="ambiguous"), keep, "clarify", None, []
        answer = records[0]["answer"]
        for i, r in enumerate(records[1:], start=1):
            extra = r["answer"]
            answer["blocks"].append({"type": "heading", "text": extra.get("headline", ""), "request": i})
            answer["blocks"] += extra.get("blocks", [])
            for k in ("notes", "limitations", "how", "chips"):
                answer[k] = answer.get(k, []) + [x for x in extra.get(k, []) if x not in answer.get(k, [])]
            ev, ex = answer.setdefault("evidence", {"incident_ids": [], "more": 0, "link": None}), extra.get("evidence") or {}
            ev["incident_ids"] = sorted(set(ev.get("incident_ids", [])) | set(ex.get("incident_ids", [])), reverse=True)[:50]
        if any(r["status"] != "ok" for r in records) and any(r["status"] == "ok" for r in records):
            answer["partial_parts"] = True
        answer["interpreted"] = [self._interpreted(r["plan"], r["result"] or {}, access, r["status"]) for r in records]
        # machine-readable as-of (data contract): the SAME value when a result is re-rendered, never re-queried
        answer["as_of_ts"] = next((r["result"].get("as_of") for r in records if r.get("result")), None)
        # short scope titles (period + cameras) - used as headings when the reply is the primary answer
        def _title(r):
            out = r["result"] or {}
            per = responses.period_label(out["period"], lang, out.get("timezone", "")) if out.get("period") else None
            return " · ".join(x for x in (per, ", ".join((out.get("cameras") or {}).get("included") or [])) if x)
        titles = [_title(r) for r in records]
        answer["title"] = titles[0] if titles else None
        for b in answer["blocks"]:
            if b.get("type") == "heading" and b.get("request") is not None and b["request"] < len(titles):
                b["section"] = titles[b["request"]]
        notes = []
        tr_notes = list(tr.notes) + [n for r in records for n in r.get("notes") or []]
        if denied_note:
            notes.append(t(MSG, "denied_employee", lang))
        if "default_period" in tr_notes:
            notes.append(t(MSG, "note_default_period", lang))
        if any(n.startswith("dropped_invented") for n in tr_notes):
            notes.append(t(MSG, "note_dropped_invented", lang))
        carried = sorted({d for n in tr_notes if n.startswith("scope_carried:") for d in n.split(":", 1)[1].split(",")})
        if carried:
            notes.append(t(MSG, "note_scope_carried", lang, dims=", ".join(t(MSG, "dim_" + d, lang) for d in carried)))
        if any(r["plan"].spec.get("exclude_employees") for r in records):
            notes.append(t(MSG, "note_exclusion_unassigned", lang))
        if tr.declined:
            notes.append(t(MSG, "declined_part", lang))
        answer["notes"] = notes + answer.get("notes", [])
        answer["_scope"] = scope
        specs = [{k: v for k, v in r["plan"].spec.items() if k not in ("employee_ids", "exclude_employee_ids")}
                 for r in records]
        new_scope = T.scope_of(specs[0]) if len(specs) == 1 else {}
        ok = [r for r in records if r["status"] == "ok"]
        outcome = "denied" if tr.kind == "denied" else "ok" if ok else records[0]["status"]
        if not ok:
            answer = records[0]["answer"]
            answer["interpreted"] = [self._interpreted(r["plan"], {}, access, r["status"]) for r in records]
            answer["notes"] = notes + answer.get("notes", [])
            answer["_scope"] = scope
        return answer, {"v": 3, "scope": new_scope, "last": specs, "pending": None}, outcome, \
            ",".join(r["plan"].spec["report"] for r in records), ok

    def _interpreted(self, plan, out: dict, access: Access, status: str = "ok") -> dict:
        s = plan.spec
        d = {"status": status, "report": s.get("report"), "period": (out.get("period") or {}).get("label"),
             "period_spec": s.get("period"), "compare_spec": s.get("compare_to"),
             "compare_to": (out.get("compare_period") or {}).get("label"),
             "cameras": (out.get("cameras") or {}).get("included"), "excluded": s.get("exclude_cameras") or [],
             "review": s.get("review", "default"), "timezone": out.get("timezone")}
        if access.employee_reports and s.get("employees"):
            d["employees"] = s["employees"]
        if access.employee_reports and s.get("exclude_employees"):
            d["exclude_employees"] = s["exclude_employees"]
        r = out.get("result") or {}
        if "supported_s" in r:                               # the displayed headline numbers of this request
            d["values"] = {"supported_s": r["supported_s"], "incidents": r.get("incidents")}
            if r.get("unassigned"):
                d["values"]["unassigned_s"] = r["unassigned"]["supported_s"]
        elif "a" in r and "b" in r:
            d["values"] = {"a_supported_s": r["a"]["supported_s"], "b_supported_s": r["b"]["supported_s"],
                           "delta_supported_s": r.get("delta_supported_s")}
        return d

    async def _run(self, plan, access, lang, as_of, tz, rule, cancel, deadline=None):
        """-> (answer, result | None, status ok|busy|timeout|too_large, error code | None)."""
        spec = plan.spec
        cams_cfg = self.get_cams()
        if cancel.is_set():
            raise Cancelled()
        if deadline is not None and time.monotonic() >= deadline:          # never START work after the deadline
            return simple("incomplete", t(MSG, "e_report_timeout", lang), code="report_timeout"), None, "timeout", \
                "deadline"
        if not self.report_cap.try_acquire():
            a = simple("busy", t(MSG, "e_busy", lang), code="busy")
            return a, None, "busy", "capacity"
        args = (self.db_path, as_of, self.session_id(), access, cams_cfg, tz, spec, plan.periods)
        pool = self._pool() or self._thread_pool()
        try:
            job = pool.submit(execute_report, *args)                      # concurrent.futures.Future of the JOB itself
        except Exception:
            try:
                job = self._thread_pool().submit(execute_report, *args)
            except Exception:
                self.report_cap.release()
                raise
        job.add_done_callback(self.report_cap.release)                  # fires only when the job really ends
        fut = asyncio.wrap_future(job)
        t1 = time.perf_counter()
        limit = float(self.cfg.get("report_timeout_s", 30))
        if deadline is not None:
            limit = max(0.5, min(limit, deadline - time.monotonic()))
        waiters = [asyncio.shield(fut), asyncio.ensure_future(cancel.wait())]
        try:
            done, _ = await asyncio.wait(waiters, timeout=limit, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiters[1].cancel()
        if cancel.is_set():
            raise Cancelled()                        # the job keeps its capacity slot until it really ends
        if waiters[0] not in done:
            a = simple("incomplete", t(MSG, "e_report_timeout", lang), code="report_timeout")
            return a, None, "timeout", "report_timeout"
        try:
            out = waiters[0].result()
        except TooLarge as e:
            a = simple("incomplete", t(MSG, "e_too_large", lang, n=e.n, limit=e.limit), code="too_large")
            return a, None, "too_large", "too_large"
        except Exception:
            # Automatic fallback: if spawned process died, execute in thread pool safely
            try:
                out = execute_report(*args)
            except Exception:
                raise
        self.stats["report_ms_max"] = max(self.stats["report_ms_max"], int((time.perf_counter() - t1) * 1000))
        if cancel.is_set():
            raise Cancelled()
        out["_focus"] = spec.get("focus")
        answer = render(out, lang, rule)
        if out.get("_fallback"):
            fb = render(out["_fallback"], lang, rule)
            answer["blocks"] += fb["blocks"]
            answer["evidence"] = fb["evidence"]
        if plan.declined_unrelated:
            answer["notes"].append(t(MSG, "declined_part", lang))
        return answer, out, "ok", None

    async def _reply(self, answer, records, question, lang, access, people, cancel, deadline, use_model, trace):
        """Natural reply from typed claims. The deterministic composition is always available; the model may
        only re-arrange claims and is shown only when `claims.validate` accepts its text."""
        claims = CL.build_claims(records, lang)
        if not claims:
            return
        answer["reply"], answer["reply_state"] = CL.compose(claims), "template"
        # every headline is a REQUIRED claim of the reply -> the reply is the one primary answer (no repetition)
        answer["primary"] = "reply" if any(c.kind == "headline" for c in claims) else "headline"
        trace["claims"] = [{"id": c.id, "kind": c.kind, "required": c.required, **{k: v for k, v in c.fields.items()
                                                                                   if k != "employees"}} for c in claims]
        if not use_model or time.monotonic() > deadline - 1:
            return
        forbidden = set(access.cameras) | {p["display_name"] for p in people or []} | \
            {tok for p in people or [] for tok in p["display_name"].split() if len(tok) >= 3}
        try:
            text, _ = await self.provider.arrange(question, claims, lang, cancel=cancel, deadline=deadline)
        except Cancelled:
            raise
        except (ProviderError, ValueError) as e:
            trace["reply_reason"] = getattr(e, "code", "bad_output")
            return
        text = CL.normalize_arrangement(text, lang)
        reason = CL.validate(text, claims, forbidden)
        if reason == "required_claim_missing":
            text, trace["reply_repaired"] = CL.repair_required(text, claims), True
            reason = CL.validate(text, claims, forbidden)
        trace["reply_model_text"], trace["reply_reason"] = text, reason
        if reason:
            self.stats["narration_rejected"] = self.stats.get("narration_rejected", 0) + 1
            return
        answer["reply"], answer["reply_state"] = CL.render(text, claims), "model"

    async def _narrate(self, answer, outs, question, lang, access, people, cancel, deadline):
        """Model-written reply grounded in server facts; shown only if it validates."""
        facts = N.build_facts(outs, lang)
        forbidden = set(access.cameras) | {p["display_name"] for p in people or []} | \
            {tok for p in people or [] for tok in p["display_name"].split() if len(tok) >= 3}
        answer["reply_state"] = "fallback"
        if time.monotonic() > deadline:
            return
        try:
            text, _ = await self.provider.narrate(question, facts, lang, cancel=cancel)
        except Cancelled:
            raise
        except ProviderError as e:
            answer["reply_fallback_reason"] = e.code
            return
        reason = N.validate(text, facts, forbidden)
        if reason:
            answer["reply_fallback_reason"] = reason
            self.stats["narration_rejected"] = self.stats.get("narration_rejected", 0) + 1
            return
        answer["reply"] = N.render(text, facts)
        answer["reply_state"] = "verified"
