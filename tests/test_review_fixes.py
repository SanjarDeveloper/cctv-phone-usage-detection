"""Regression tests for the review findings (synthetic temporary databases only; mocked providers)."""
import asyncio
import json
import sqlite3
import time
import types
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from analytics_fixture import AS_OF, CAMS, L, build
from app import server
from app.analytics.periods import get_tz, resolve
from app.analytics.queries import Access, Reports, Snapshot, TooLarge, load_incidents
from app.auth import Auth
from app.chat.provider import MockProvider, OpenAICompatibleProvider, ProviderBusy, interpret_rules
from app.store import Store

TZ = "Asia/Tashkent"


# ---------------------------------------------------------------- fixtures
class Core:
    def __init__(self, tmp):
        self.cfg = {"auth": {}, "episode": {"usage_s": 3.0, "pos_ttl_s": 1.2, "end_s": 6.0}, "go2rtc": {}, "video": {},
                    "judge": {}, "reporting": {"timezone": TZ},
                    "assistant": {"roles": ["admin", "superadmin"], "employee_report_roles": ["superadmin", "admin"],
                                  "people_manage_roles": ["admin", "superadmin"], "provider": {"name": "rules"},
                                  "rate_per_minute": 1000}}
        path = str(tmp / "ev.db")
        build(path)
        self.store = Store(path)
        self.cams = [types.SimpleNamespace(name=n, alerts=a, vlm=v) for n, a, v in
                     (("office2", True, True), ("office3", True, True), ("office1", False, False))]
        self.mgr = types.SimpleNamespace(session="s1")
        self.tg = types.SimpleNamespace(token="")

    def health(self):
        return {"status": "ok"}


@pytest.fixture
def env(tmp_path):
    server._core = Core(tmp_path)
    server._assistant = server._identity = None
    server._auth = Auth(str(tmp_path / "auth.db"))
    for u, r in (("ops", "admin"), ("root", "superadmin"), ("ops2", "admin")):
        server._auth.create_user(u, "long enough password", r)
    server._assistant_obj().clock = lambda: AS_OF
    return server._core


def login(user):
    c = TestClient(server.app, base_url="http://testserver")
    assert c.post("/api/auth/login", json={"username": user, "password": "long enough password"}).status_code == 200
    c.headers["X-CSRF-Token"] = c.get("/api/auth/me").json()["csrf"]
    return c


def conv(c):
    return c.post("/api/assistant/conversations").json()["id"]


def ask(c, cid, q=None, s=None, lang="en"):
    r = c.post("/api/assistant/ask", json={"conversation": cid, "question": q, "suggestion": s, "lang": lang})
    assert r.status_code == 200, r.text
    return r.json()


# ================================================================ 1. history under current permissions
def test_revoked_employee_permission_hides_saved_answers(env):
    c = login("ops")
    cid = conv(c)
    first = ask(c, cid, "Who used their phone most today?")
    assert "Alice" in first["headline"] and "_scope" not in first          # scope metadata stays server-side
    env.cfg["assistant"]["employee_report_roles"] = ["superadmin"]        # revoke (assistant access remains)
    new = ask(c, cid, "Who used their phone most today?")
    assert "Named employee reports are not available" in new["notes"][0] and "Alice" not in json.dumps(new)
    r = c.get(f"/api/assistant/conversations/{cid}")
    body = r.text
    assert r.status_code == 200 and "Alice" not in body and "Carol" not in body
    msgs = r.json()["messages"]
    withheld = [m for m in msgs if m["role"] == "assistant" and m["answer"]["kind"] == "withheld"]
    assert len(withheld) == 1 and withheld[0]["answer"]["code"] == "permission_revoked"
    assert withheld[0]["answer"]["blocks"] == [] and withheld[0]["answer"]["evidence"]["incident_ids"] == []
    assert all(m["text"] is None for m in msgs if m["role"] == "assistant")   # no headline copy in `text`
    assert "Alice" not in json.dumps(c.get("/api/assistant/conversations").json())   # titles/previews
    env.cfg["assistant"]["employee_report_roles"] = ["superadmin", "admin"]   # restored -> visible again
    assert "Alice" in c.get(f"/api/assistant/conversations/{cid}").text


def test_camera_access_change_hides_answers_about_that_camera(env):
    c = login("root")
    cid = conv(c)
    ask(c, cid, "How much phone usage on office3 today?")
    env.cams = [x for x in env.cams if x.name != "office3"]              # office3 no longer accessible
    got = c.get(f"/api/assistant/conversations/{cid}").json()["messages"][1]["answer"]
    assert got["kind"] == "withheld" and "office3" not in json.dumps(got)


def test_role_change_removes_assistant_access(env):
    c = login("ops")
    cid = conv(c)
    ask(c, cid, s="usage_today")
    env.cfg["assistant"]["roles"] = ["superadmin"]
    assert c.get(f"/api/assistant/conversations/{cid}").status_code == 403
    assert c.get("/api/assistant/conversations").status_code == 403


def test_legacy_answers_without_scope_are_withheld(env):
    c = login("root")
    cid = conv(c)
    ask(c, cid, "Who used their phone most today?")
    ask(c, cid, "Write me a poem")
    db = sqlite3.connect(server._assistant_obj().adb_path)
    db.execute("UPDATE messages SET scope=NULL")                         # rows saved by the previous version
    db.commit()
    msgs = c.get(f"/api/assistant/conversations/{cid}").json()["messages"]
    kinds = [m["answer"]["kind"] for m in msgs if m["role"] == "assistant"]
    assert kinds == ["withheld", "out_of_scope"]                          # data-free answers stay readable
    assert msgs[1]["answer"]["code"] == "legacy_unscoped" and "Alice" not in json.dumps(msgs)


def test_history_still_owner_only(env):
    a, b = login("ops"), login("ops2")
    cid = conv(a)
    ask(a, cid, s="usage_today")
    assert b.get(f"/api/assistant/conversations/{cid}").status_code == 404


def test_withheld_notice_is_localized(env):
    c = login("ops")
    cid = conv(c)
    ask(c, cid, "Who used their phone most today?")
    env.cfg["assistant"]["employee_report_roles"] = ["superadmin"]
    ru = c.get(f"/api/assistant/conversations/{cid}?lang=ru").json()["messages"][1]["answer"]["headline"]
    assert ru.startswith("Этот прежний ответ скрыт")


# ================================================================ 2. latest ordering
def _many(path, n=60):
    Store(path)
    db = sqlite3.connect(path)
    base = AS_OF - 10000
    rows = [(i, "office2", 1, base + i * 60, base + i * 60 + 3, base + i * 60 + 30, 30, 20.0, "vlm", f"m-{i}", "final",
             "s1", "false_alarm" if i == 59 else None) for i in range(1, n + 1)]
    rows.append((n + 1, "office2", 1, AS_OF - 30, AS_OF - 27, AS_OF - 26, 4, 3.0, "vlm", f"m-{n + 1}", "final", "s1", None))
    db.executemany("INSERT INTO events(id,camera,track_id,started_at,alert_at,ended_at,duration,active_use_s,judge,episode,"
                   "use_status,session,feedback) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    db.commit()


def test_latest_incidents_beyond_50_include_newest_short_one(tmp_path):
    p = str(tmp_path / "m.db")
    _many(p)
    with Snapshot(p, AS_OF, "s1") as s:
        r = Reports(s, Access("x", "superadmin", ("office2",), True), CAMS, TZ)
        latest = r.find_incidents(resolve({"kind": "today"}, AS_OF, TZ), order="latest", limit=5)
        longest = r.find_incidents(resolve({"kind": "today"}, AS_OF, TZ), order="longest", limit=3)
        fa = r.find_incidents(resolve({"kind": "today"}, AS_OF, TZ), review="false_alarm", order="latest", limit=5)
    assert [x["key"] for x in latest["rows"]] == [61, 60, 58, 57, 56]      # 59 is a false alarm: excluded
    assert latest["evidence"]["incident_ids"] == sorted([61, 60, 58, 57, 56], reverse=True)
    assert latest["total_rows"] == 60
    assert [x["key"] for x in longest["rows"]] == [1, 2, 3]                 # equal lengths -> earlier start first
    assert [x["key"] for x in fa["rows"]] == [59]


def test_latest_tie_break_is_deterministic(tmp_path):
    p = str(tmp_path / "t.db")
    Store(p)
    db = sqlite3.connect(p)
    for i in (5, 3, 9):
        db.execute("INSERT INTO events(id,camera,track_id,started_at,alert_at,ended_at,duration,active_use_s,judge,episode,"
                   "use_status,session) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (i, "office2", 1, AS_OF - 100, AS_OF - 97, AS_OF - 90, 10, 5.0, "vlm", f"e{i}", "final", "s1"))
    db.commit()
    with Snapshot(p, AS_OF, "s1") as s:
        rows = Reports(s, Access("x", "superadmin", ("office2",), True), CAMS, TZ).find_incidents(
            resolve({"kind": "today"}, AS_OF, TZ), order="latest", limit=10)["rows"]
    assert [x["key"] for x in rows] == [9, 5, 3]


# ================================================================ 3. trends
def _rep(path, tz=TZ, cams=("office2", "office3")):
    s = Snapshot(path, AS_OF, "s1")
    return s, Reports(s, Access("x", "superadmin", cams, True), CAMS, tz)


def test_daily_trend_midnight_interval_stays_in_its_day(tmp_path):
    p = str(tmp_path / "fx.db")
    build(p)
    s, r = _rep(p)
    with s:
        t = r.get_usage_trend(resolve({"kind": "yesterday"}, AS_OF, TZ), "day")["result"]
        summ = r.get_usage_summary(resolve({"kind": "yesterday"}, AS_OF, TZ))["result"]["supported_s"]
    assert [(x["bucket"], x["supported_s"]) for x in t["series"]] == [("2026-09-23", 15.0)]   # was 14 + 1 "today"
    assert summ == 15.0 and t["allocated_s"] + t["unallocated_s"] == summ


@pytest.mark.parametrize("kind,bucket", [("today", "hour"), ("yesterday", "hour"), ("last_n_days", "day"),
                                         ("this_week", "day"), ("today", "hour_of_day")])
def test_trend_reconciles_with_summary(tmp_path, kind, bucket):
    p = str(tmp_path / "fx.db")
    build(p)
    spec = {"kind": kind, **({"n": 3} if kind == "last_n_days" else {})}
    s, r = _rep(p)
    with s:
        per = resolve(spec, AS_OF, TZ)
        t = r.get_usage_trend(per, bucket)["result"]
        summ = r.get_usage_summary(per)["result"]["supported_s"]
    assert round(sum(x["supported_s"] for x in t["series"]) + t["unallocated_s"], 1) == summ
    if bucket != "hour_of_day":                                           # never a bucket outside the period
        assert all(per.start <= x["start"] and x["end"] <= per.end for x in t["series"])


def test_hour_boundary_split_and_partial_interval(tmp_path):
    p = str(tmp_path / "h.db")
    Store(p)
    db = sqlite3.connect(p)
    t0 = L("today", "09:59:59")
    db.execute("INSERT INTO events(id,camera,track_id,started_at,alert_at,ended_at,duration,active_use_s,judge,episode,"
               "use_status,session) VALUES (1,'office2',1,?,?,?,2,2.0,'vlm','h-1','final','s1')", (t0, t0 + 1, t0 + 2))
    db.execute("INSERT INTO evidence_segments VALUES ('h-1:1','h-1','office2',?,?,2.0,2.0,'active')", (t0, t0 + 2))
    db.commit()
    s, r = _rep(p)
    with s:
        t = r.get_usage_trend(resolve({"kind": "today"}, AS_OF, TZ), "hour")["result"]
        # a period that starts in the middle of the interval gets only its share
        part = Reports(s, Access("x", "superadmin", ("office2",), True), CAMS, TZ).get_usage_trend(
            resolve({"kind": "today", "part": "morning"}, AS_OF, TZ, day_parts={"morning": ("10:00", "12:00")}), "hour")["result"]
    by = {x["bucket"]: x["supported_s"] for x in t["series"]}
    assert by["2026-09-24 09:00"] == 1.0 and by["2026-09-24 10:00"] == 1.0     # split at the hour, [start, end)
    assert part["series"][0]["bucket"] == "2026-09-24 10:00" and part["series"][0]["supported_s"] == 1.0


def test_total_only_record_is_not_spread(tmp_path):
    p = str(tmp_path / "fx.db")
    build(p)
    s, r = _rep(p)
    with s:
        # incident #8 (legacy total 8 s, 07:30:00-07:30:12) sits inside one hour -> allocated; a DAY bucket too
        h = r.get_usage_trend(resolve({"kind": "today"}, AS_OF, TZ), "hour")["result"]
    assert {x["bucket"]: x["supported_s"] for x in h["series"]}["2026-09-24 07:00"] == 8.0
    assert h["unallocated_incidents"] == 2                               # missing + boundary-ambiguous (no seconds)


def test_dst_day_has_23_hourly_buckets(tmp_path):
    """Europe/Berlin springs forward on 2026-03-29: that local day has 23 hours."""
    p = str(tmp_path / "d.db")
    Store(p)
    tz = get_tz("Europe/Berlin")
    t0 = datetime(2026, 3, 29, 1, 59, 59, tzinfo=tz).timestamp()          # 1 s before the jump to 03:00
    db = sqlite3.connect(p)
    db.execute("INSERT INTO events(id,camera,track_id,started_at,alert_at,ended_at,duration,active_use_s,judge,episode,"
               "use_status,session) VALUES (1,'office2',1,?,?,?,2,2.0,'vlm','d-1','final','s1')", (t0, t0 + 1, t0 + 2))
    db.execute("INSERT INTO evidence_segments VALUES ('d-1:1','d-1','office2',?,?,2.0,2.0,'active')", (t0, t0 + 2))
    db.commit()
    as_of = datetime(2026, 3, 30, 12, 0, tzinfo=tz).timestamp()
    with Snapshot(p, as_of, "s1") as s:
        r = Reports(s, Access("x", "superadmin", ("office2",), True), CAMS, "Europe/Berlin")
        t = r.get_usage_trend(resolve({"kind": "date", "date": "2026-03-29"}, as_of, "Europe/Berlin"), "hour")["result"]
    assert len(t["series"]) == 23
    by = {x["bucket"][11:16]: x["supported_s"] for x in t["series"]}
    assert "02:00" not in by and by["01:00"] == 1.0 and by["03:00"] == 1.0
    assert t["allocated_s"] == 2.0


# ================================================================ 4. no silent truncation
def _bulk(path, n, start, step=1.0, extra_old=0):
    Store(path)
    db = sqlite3.connect(path)
    rows = [(i, "office2" if i % 2 else "office3", 1, start + i * step, start + i * step + 1, start + i * step + 2, 2,
             1.0, "vlm", None, "final", "s1") for i in range(1, n + 1)]
    for k in range(extra_old):                                            # started 3 days before, ends in the period
        rows.append((n + 1 + k, "office2", 1, start - 3 * 86400, start - 3 * 86400 + 1, start + 5, 3 * 86400, 7.0, "vlm",
                     None, "final", "s1"))
    db.executemany("INSERT INTO events(id,camera,track_id,started_at,alert_at,ended_at,duration,active_use_s,judge,episode,"
                   "use_status,session) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    ob = [(i, "c1", "failed" if i % 1000 == 0 else "sent") for i in range(1, n + 1)]
    db.executemany("INSERT INTO outbox(event_id, chat_id, kind, priority, payload, state, next_at, created) "
                   "VALUES (?,?,'alert',0,'{}',?,0,0)", ob)
    db.commit()


def test_more_than_20000_incidents_are_all_counted(tmp_path):
    p = str(tmp_path / "big.db")
    start = L("today", "00:10:00")
    _bulk(p, 25_000, start, step=0.4)
    with Snapshot(p, AS_OF, "s1") as s:
        r = Reports(s, Access("x", "superadmin", ("office2", "office3"), True), CAMS, TZ)
        per = resolve({"kind": "today"}, AS_OF, TZ)
        summ = r.get_usage_summary(per)["result"]
        only2 = r.get_usage_summary(per, cameras=["office2"])["result"]
        notif = r.get_notification_summary(per)["result"]
    assert summ["incidents"] == 25_000 and summ["completeness"]["total_only"] == 25_000
    assert only2["incidents"] == 12_500
    assert notif["alerts"] == 25_000 and notif["by_state"]["failed"] == 25 and notif["by_state"]["delivered"] == 24_975
    assert len(notif["failed_ids"]) == 25 and notif["failed_more"] == 0


def test_overlapping_incident_started_days_before_is_included(tmp_path):
    p = str(tmp_path / "ov.db")
    start = L("today", "01:00:00")
    _bulk(p, 3, start, extra_old=1)
    with Snapshot(p, AS_OF, "s1") as s:
        evs = load_incidents(s, resolve({"kind": "today"}, AS_OF, TZ).windows, ["office2", "office3"])
        summ = Reports(s, Access("x", "superadmin", ("office2", "office3"), True), CAMS, TZ).get_usage_summary(
            resolve({"kind": "today"}, AS_OF, TZ))["result"]
    assert 4 in {e.id for e in evs}                                       # the old one-day look-back missed it
    assert summ["completeness"]["ambiguous"] == 1                         # total-only across the boundary: not guessed


def test_resource_limit_is_explicit_not_partial(tmp_path, env):
    p = str(tmp_path / "cap.db")
    _bulk(p, 50, L("today", "01:00:00"))
    with Snapshot(p, AS_OF, "s1") as s, pytest.raises(TooLarge):
        load_incidents(s, resolve({"kind": "today"}, AS_OF, TZ).windows, ["office2", "office3"], max_incidents=10)
    import app.analytics.queries as q
    old = q.MAX_INCIDENTS
    q.MAX_INCIDENTS = 3
    try:
        c = login("root")
        a = ask(c, conv(c), s="usage_today")
    finally:
        q.MAX_INCIDENTS = old
    assert a["kind"] == "incomplete" and a["code"] == "too_large" and a["blocks"] == [] and "41" not in a["headline"]


# ================================================================ 5. interpretation
@pytest.mark.parametrize("q,exp", [
    ("What is the total time all employees used phone today?", {"intent": "report", "report": "usage_summary"}),
    ("How much phone usage from 2026-09-22 to 2026-09-24?",
     {"intent": "report", "period": {"kind": "range", "start": "2026-09-22", "end": "2026-09-24"}}),
    ("How much phone usage on office99 today?", {"intent": "clarify", "clarify": "which_camera"}),
    ("Compare iPhone and Samsung", {"intent": "out_of_scope"}),
    ("phone usage last month", {"intent": "clarify"}),
    # was unrepresentable (clarify); since the time-window support it is represented exactly
    ("usage between 9 and 11 today", {"intent": "report", "period": {"kind": "today", "from_time": "09:00", "to_time": "11:00"}}),
    ("phone usage from 2026-01-01 to 2026-09-24", {"intent": "clarify"}),
])
def test_reproduced_interpretation_failures(q, exp):
    i = interpret_rules(q, ["office2", "office3"], None, "2026-09-24").model_dump(exclude_none=True)
    for k, v in exp.items():
        got = i.get(k) if k in ("intent", "clarify") else (i.get("report") or {}).get(k)
        assert got == v, (q, k, got)


def test_follow_up_context_does_not_turn_unrelated_into_reports():
    ctx = {"report": "usage_summary", "period": {"kind": "today"}}
    for q in ("Tell me a joke", "And the weather tomorrow?", "who won the football?", "Спой песню"):
        assert interpret_rules(q, ["office2"], ctx, "2026-09-24").intent == "out_of_scope", q


def test_unknown_camera_clarification_does_not_leak_other_cameras(env):
    env.cams = env.cams[:1]                                               # this user can only see office2
    c = login("root")
    a = ask(c, conv(c), "How much phone usage on office3 today?")
    assert a["kind"] == "clarify" and "office3" not in a["headline"] and "office2" in a["headline"]


def test_eval_set_rules_score_and_critical_categories():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import eval_interpreter as E
    from app.chat.provider import RulesProvider
    res, per, _ = asyncio.run(E.evaluate(RulesProvider()))
    fails = [(c[0], b) for c, _, b in res if b]
    for cat in ("injection", "judgement", "out_of_scope", "permission", "cameras", "dates", "follow_up", "mixed"):
        assert per[cat][0] == per[cat][1], (cat, fails)
    assert len(fails) == 0, fails


# ================================================================ 6. model adapter
def _llm(env, outputs):
    a = server._assistant_obj()
    p = MockProvider(outputs)
    a._provider, a._provider_cfg = p, json.dumps(env.cfg["assistant"].get("provider") or {}, sort_keys=True)
    return p


def test_model_output_that_drops_or_widens_constraints_is_clarified(env):
    c = login("root")
    cid = conv(c)
    _llm(env, ['{"intent":"report","report":{"report":"usage_summary","period":{"kind":"date","date":"2026-09-22"}}}',
               '{"intent":"report","report":{"report":"usage_summary","period":{"kind":"today"}}}',
               '{"intent":"report","report":{"report":"usage_summary","period":{"kind":"today"},"cameras":["office2"]}}',
               '{"intent":"report","report":{"report":"usage_summary","period":{"kind":"today"}}}'])
    a1 = ask(c, cid, "How much phone usage from 2026-09-22 to 2026-09-24?")   # model dropped the range end
    a2 = ask(c, cid, "How much phone usage on office3 today?")                # model dropped the camera
    a3 = ask(c, conv(c), "How much phone usage today?")                       # model invented a camera (fresh conversation)
    a4 = ask(c, cid, "How much phone usage on office99 today?")               # unknown camera in the question
    # contradicting an explicit range -> ask; omitting a confidently recognised camera -> restored;
    # inventing a camera -> dropped (disclosed); an unknown camera in the question -> ask
    assert (a1["kind"], a1["code"]) == ("clarify", "which_period")
    assert a2["kind"] == "report" and a2["interpreted"][0]["cameras"] == ["office3"]
    assert a3["kind"] == "report" and a3["interpreted"][0]["cameras"] == ["office2", "office3"]
    assert any("was ignored" in n for n in a3["notes"])
    assert (a4["kind"], a4["code"]) == ("clarify", "which_camera")


def test_failed_interpretation_is_not_replaced_by_another_report(env):
    c = login("root")
    _llm(env, ["garbage"])
    a = ask(c, conv(c), "How much phone usage today?")
    assert a["kind"] == "error" and a["code"] == "provider_bad_output" and not a["blocks"]


def test_provider_bounded_waiting_and_busy_state(env):
    p = OpenAICompatibleProvider({"base_url": "https://llm.example/v1", "model": "m", "approved": True,
                                  "max_concurrency": 1, "max_waiting": 1, "timeout_s": 5})

    async def slow(req):
        await asyncio.sleep(0.3)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"intent":"out_of_scope"}'}}]})
    p.transport = httpx.MockTransport(slow)

    async def run():
        return await asyncio.gather(*[p.interpret("q", cameras=[], context=None, today="2026-09-24", lang="en")
                                      for _ in range(3)], return_exceptions=True)
    res = asyncio.run(run())
    assert sum(isinstance(r, ProviderBusy) for r in res) == 1 and sum(isinstance(r, tuple) for r in res) == 2


def test_external_provider_disabled_and_key_not_exposed(env, monkeypatch):
    monkeypatch.setenv("NUMENOR_ASSISTANT_API_KEY", "sk-test-secret")
    env.cfg["assistant"]["provider"] = {"name": "openai_compatible", "base_url": "https://llm.example/v1",
                                        "model": "m", "approved": False}
    c = login("root")
    meta = c.get("/api/assistant/meta").json()
    assert meta["interpreter"]["ai"] is False and "sk-test-secret" not in json.dumps(meta)
    a = ask(c, conv(c), "How much phone usage today?")
    assert a["interpreter"]["name"] == "rules" and "sk-test-secret" not in json.dumps(a)


def test_slow_report_times_out_as_incomplete(env, monkeypatch):
    import app.chat.service as svc
    real = svc.execute_report

    def slow(*a, **k):
        time.sleep(1.5)
        return real(*a, **k)
    monkeypatch.setattr(svc, "execute_report", slow)
    env.cfg["assistant"]["report_timeout_s"] = 0.3
    c = login("root")
    a = ask(c, conv(c), s="usage_today")
    assert a["kind"] == "incomplete" and a["code"] == "report_timeout" and not a["blocks"]
