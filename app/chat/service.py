"""Assistant orchestration: conversation ownership -> interpretation -> policy -> report -> answer.

Failure isolation: everything runs in the web process with its own read-only connections and a
separate assistant.db; the detection pipeline, verifier and Telegram outbox never wait on it. A
failure here returns a friendly error answer and an audit row, nothing else.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sqlite3
import threading
import time
from collections import deque

from app.analytics.periods import local_day
from app.analytics.queries import Access, Reports, Snapshot, TooLarge
from app.chat import policy, responses
from app.chat.provider import Cancelled, ProviderError, RulesProvider, build as build_provider
from app.chat.responses import MSG, SUGGESTIONS, render, simple, t
from app.chat.schemas import Interpretation, ReportSpec
from app.analytics.schema import migrate_assistant

log = logging.getLogger("phonewatch.assistant")

MAX_QUESTION = 500
MAX_MESSAGES = 200            # per conversation (oldest pruned)
MAX_CONVERSATIONS = 50        # per user (oldest pruned)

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


def execute_report(db_path, as_of, session, access, cams_cfg, tz, spec, periods) -> dict:
    """Run one approved report on one read-only snapshot. Module-level so it can run in a separate
    worker process: report arithmetic then never competes with the detection probe for the GIL."""
    with Snapshot(db_path, as_of, session) as snap:
        R = Reports(snap, access, cams_cfg, tz)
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

    def _pool(self):
        """assistant.isolate_reports (default on in production config): a spawned worker process pool."""
        if not self.cfg.get("isolate_reports", False):
            return None
        if getattr(self, "_proc_pool", None) is None:
            import multiprocessing
            from concurrent.futures import ProcessPoolExecutor
            self._proc_pool = ProcessPoolExecutor(max_workers=int(self.cfg.get("report_workers", 2)),
                                                  mp_context=multiprocessing.get_context("spawn"))
        return self._proc_pool

    # ------------------------------------------------------------ permissions
    def access_for(self, username: str, role: str) -> Access | None:
        c = self.cfg
        if not c.get("enabled", True) or role not in c.get("roles", ["admin", "superadmin"]):
            return None
        cams = tuple(x["name"] for x in self.get_cams())
        return Access(username, role, cams, role in c.get("employee_report_roles", ["superadmin"]))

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
        usage, interpreter = None, "-"
        try:
            if suggestion:
                if suggestion == "what_supported":
                    interp = Interpretation(intent="metric_help", term="supported_use")
                else:
                    interp = Interpretation(intent="report", report=ReportSpec(**SUGGESTED_SPECS[suggestion]))
                interpreter = "suggested"
                shown_q = SUGGESTIONS[suggestion][lang]
            else:
                p = self.provider
                if getattr(p, "ai", False) and not getattr(p, "configured", True):
                    p = RulesProvider()               # never pretend: the answer is labelled "basic matching"
                today = local_day(self.clock(), self.rcfg.get("timezone", "Asia/Tashkent"))
                interp, usage = await p.interpret(
                    question, cameras=list(access.cameras), context=context, today=today, lang=lang, cancel=cancel)
                interpreter = p.name
                if getattr(p, "ai", False):
                    # a model may paraphrase; it may not drop, widen or invent explicit constraints
                    from datetime import date as _d
                    from app.chat.constraints import extract
                    code = policy.constraint_conflict(interp, extract(question, list(access.cameras), _d.fromisoformat(today)))
                    if code:
                        interp = Interpretation(intent="clarify", clarify=code)
            if cancel.is_set():
                raise Cancelled()
            answer, new_ctx, outcome, rep_name = await self._execute(interp, context, access, lang, cancel)
        except Cancelled:
            answer, new_ctx, outcome, rep_name = simple("error", t(MSG, "e_cancelled", lang), code="cancelled"), \
                None, "cancelled", None
        except ProviderError as e:
            self.stats["provider_errors"] += 1
            interpreter = self.provider.name
            answer, new_ctx, outcome, rep_name = simple("error", t(MSG, "e_" + e.code, lang), code=e.code), \
                None, e.code, None
        except Exception:
            self.stats["errors"] += 1
            log.exception("assistant request failed")
            answer, new_ctx, outcome, rep_name = simple("error", t(MSG, "e_error", lang), code="error"), \
                None, "error", None
        finally:
            self._cancels.pop(key, None)
        info = self.interpreter_info()
        answer["interpreter"] = {"name": interpreter, "ai": interpreter not in ("rules", "suggested", "-")
                                 and info["ai"], "suggested": interpreter == "suggested"}
        ms = int((time.perf_counter() - t0) * 1000)
        answer["audit_id"] = self._audit(
            **audit, interpreter=interpreter, intent=answer.get("kind"), report=rep_name,
            spec=json.dumps(new_ctx)[:2000] if new_ctx else None, outcome=outcome, latency_ms=ms,
            provider_ms=usage.ms if usage else None, tokens_in=usage.tokens_in if usage else None,
            tokens_out=usage.tokens_out if usage else None)
        scope = answer.pop("_scope", None) or {"employee": False, "cameras": []}
        await asyncio.to_thread(self._save, access.username, conv_id, shown_q, answer,
                                new_ctx if outcome == "ok" else None, scope)
        return answer

    async def _execute(self, interp: Interpretation, context, access: Access, lang: str, cancel):
        rc = self.rcfg
        tz = rc.get("timezone", "Asia/Tashkent")
        as_of = self.clock()                              # ONE clock reading per answer
        plan = policy.plan(interp, context, access, as_of=as_of, tz=tz, day_parts=rc.get("day_parts"),
                           work=rc.get("work_schedule"))
        rule = self.get_cfg().get("episode", {})
        if plan.kind == "out_of_scope":
            return simple("out_of_scope", t(MSG, "judgement" if plan.code == "judgement" else "out_of_scope", lang)), \
                None, "out_of_scope", None
        if plan.kind == "metric_help":
            txt = t(responses.HELP, plan.term, lang, ttl=rule.get("pos_ttl_s", 1.2), usage=rule.get("usage_s", 3.0),
                    end=rule.get("end_s", 6.0))
            a = simple("metric_help", txt)
            if plan.declined_unrelated:
                a["notes"].append(t(MSG, "declined_part", lang))
            return a, None, "ok", "metric_definition"
        if plan.kind == "clarify":
            kw = {"cams": ", ".join(access.cameras)} if plan.code == "which_camera" else {}
            a = simple("clarify", t(MSG, "c_" + plan.code, lang, **kw), code=plan.code)
            a["_scope"] = {"employee": False, "cameras": list(access.cameras) if kw else []}
            return a, None, "clarify", None
        if plan.kind == "denied":
            fb = policy.plan(Interpretation(intent="report", report=ReportSpec(**plan.fallback)), None, access,
                             as_of=as_of, tz=tz, day_parts=rc.get("day_parts"), work=rc.get("work_schedule"))
            a, ctx, _, _ = await self._run(fb, access, lang, as_of, tz, rule, cancel)
            a["notes"].insert(0, t(MSG, "denied_employee", lang))
            a["kind"] = "report"
            return a, ctx, "denied", "find_incidents"
        return await self._run(plan, access, lang, as_of, tz, rule, cancel)

    async def _run(self, plan, access, lang, as_of, tz, rule, cancel):
        spec = plan.spec
        cams_cfg = self.get_cams()

        async with self.report_sem:
            if cancel.is_set():
                raise Cancelled()
            args = (self.db_path, as_of, self.session_id(), access, cams_cfg, tz, spec, plan.periods)
            pool = self._pool()
            t1 = time.perf_counter()
            try:
                job = (asyncio.to_thread(execute_report, *args) if pool is None
                       else asyncio.get_running_loop().run_in_executor(pool, execute_report, *args))
                out = await asyncio.wait_for(job, timeout=float(self.cfg.get("report_timeout_s", 30)))
            except asyncio.TimeoutError:
                a = simple("incomplete", t(MSG, "e_report_timeout", lang), code="report_timeout")
                a["_scope"] = {"employee": False, "cameras": []}
                return a, None, "incomplete", spec["report"]
            except TooLarge as e:
                a = simple("incomplete", t(MSG, "e_too_large", lang, n=e.n, limit=e.limit), code="too_large")
                a["_scope"] = {"employee": False, "cameras": []}
                return a, None, "incomplete", spec["report"]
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
        answer["_scope"] = answer_scope(out, spec)
        return answer, spec, "ok", spec["report"]
