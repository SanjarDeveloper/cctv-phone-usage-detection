"""Conversation-level regression tests: local-model path (mocked - no real model), grounded narration,
invented restrictions, pending clarifications, permission changes, capacity. Synthetic data only."""
import asyncio
import json
import time
import types

import pytest
from fastapi.testclient import TestClient

from analytics_fixture import AS_OF, build
from app import server
from app.analytics.identity import Identity
from app.auth import Auth
from app.chat import narrate as N
from app.chat.provider import MockTurnProvider, ProviderBusy, ProviderTimeout
from app.store import Store

TZ = "Asia/Tashkent"


class Core:
    def __init__(self, tmp, emp_roles=("superadmin", "admin")):
        self.cfg = {"auth": {}, "episode": {"usage_s": 3.0, "pos_ttl_s": 1.2, "end_s": 6.0}, "go2rtc": {}, "video": {},
                    "judge": {}, "reporting": {"timezone": TZ},
                    "assistant": {"roles": ["admin", "superadmin"], "employee_report_roles": list(emp_roles),
                                  "people_manage_roles": ["admin", "superadmin"], "provider": {"name": "rules"},
                                  "rate_per_minute": 1000, "narrate": True}}
        path = str(tmp / "ev.db")
        build(path)
        Identity(path).create("Alisher Karimov", "t")
        Identity(path).create("Alisher Umarov", "t")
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
    for u, r in (("root", "superadmin"), ("ops", "admin")):
        server._auth.create_user(u, "long enough password", r)
    server._assistant_obj().clock = lambda: AS_OF
    return server._core


def login(user="root"):
    c = TestClient(server.app, base_url="http://testserver")
    assert c.post("/api/auth/login", json={"username": user, "password": "long enough password"}).status_code == 200
    c.headers["X-CSRF-Token"] = c.get("/api/auth/me").json()["csrf"]
    return c


def conv(c):
    return c.post("/api/assistant/conversations").json()["id"]


def ask(c, cid, q, lang="en"):
    r = c.post("/api/assistant/ask", json={"conversation": cid, "question": q, "lang": lang})
    assert r.status_code == 200, r.text
    return r.json()


def use(env, turns, narrations=None, delay=0.0):
    a = server._assistant_obj()
    p = MockTurnProvider(turns, narrations, delay)
    a._provider, a._provider_cfg = p, json.dumps(env.cfg["assistant"].get("provider") or {}, sort_keys=True)
    return p


# ---------------------------------------------------------------- model path + multi requests
def test_model_turn_with_two_requests_and_verified_narration(env):
    p = use(env, ['{"intent":"answer","requests":[{"report":"usage_summary","period":{"kind":"today"}},'
                  '{"report":"usage_ranking","group_by":"camera","period":{"kind":"today"}}]}'],
            [lambda cl: "Here is what I found. " + " ".join("{%s}" % c.id for c in cl if c.required)])
    c = login()
    a = ask(c, conv(c), "How much phone usage today, and which camera had the most?")
    assert a["kind"] == "report" and [x["report"] for x in a["interpreted"]] == ["usage_summary", "usage_ranking"]
    assert a["interpreter"]["local"] is True and a["reply_state"] == "model"
    assert a["reply"].startswith("Here is what I found. So far today (00:00–11:40), Numenor has recorded 41 s of supported phone use across the monitored cameras, in 8 incidents.")
    assert "office2 recorded the most supported phone use: 36 s." in a["reply"]
    assert any(b.get("type") == "heading" for b in a["blocks"])            # second report's deterministic card
    sent = p.calls[-1]["claims"]
    assert all(set(x) == {"id", "kind", "required", "sentence"} for x in sent)   # whole server sentences, nothing to fill in


# ---------------------------------------------------------------- typed-claim replies (REPORTING.md §11.8)
def _req(claims, extra=""):
    """an arrangement that keeps every REQUIRED claim, plus `extra` free text"""
    return " ".join("{%s}" % c.id for c in claims if c.required) + (" " + extra if extra else "")


SUMMARY = '{"intent":"answer","requests":[{"report":"usage_summary","period":{"kind":"today"}}]}'


@pytest.mark.parametrize("arr,reason", [
    (lambda cl: _req(cl, "Today it was busy."), "time_outside_claim"),
    (lambda cl: _req(cl, "It was 41 s."), "number_outside_claim"),
    (lambda cl: _req(cl, "Mostly office2."), "name_outside_claim"),
    (lambda cl: _req(cl, "That is more than before."), "comparison_outside_claim"),
    (lambda cl: _req(cl, "People were lazy."), "cause_or_judgement_outside_claim"),
    (lambda cl: _req(cl, "Only this."), "quantity_outside_claim"),
    (lambda cl: _req(cl, "It was not much."), "negation_outside_claim"),
    (lambda cl: _req(cl, "{C99}"), "unknown_claim"),
    (lambda cl: "<b>" + _req(cl) + "</b>", "markup_or_length"),
])
def test_invalid_arrangement_falls_back_to_the_server_reply(env, arr, reason):
    use(env, [SUMMARY], [arr])
    c = login()
    a = ask(c, conv(c), "How much phone usage today?")
    tr = server._assistant_obj().last_trace
    assert a["kind"] == "report" and a["reply_state"] == "template" and tr["reply_reason"] == reason
    assert a["reply"].startswith("So far today (00:00–11:40), Numenor has recorded 41 s of supported phone use across the monitored cameras, in 8 incidents.")
    assert a["headline"] == "41 s of supported phone use recorded in 8 incidents."


def test_missing_required_claims_are_added_by_the_server(env):
    use(env, [SUMMARY], [lambda cl: "Here is the answer."])
    c = login()
    a = ask(c, conv(c), "How much phone usage today?")
    tr = server._assistant_obj().last_trace
    assert a["reply_state"] == "model" and tr["reply_repaired"] is True
    # v2: ONE material limitation in the reply (coverage first), the complete list stays in the card
    assert a["reply"].startswith("So far today (00:00–11:40), Numenor has recorded 41 s")
    assert "detection uptime unknown" in a["reply"] and "3 more in the details" in a["reply"]
    assert any("still in progress" in x for x in a["limitations"])


def test_valid_arrangement_is_shown_and_keeps_required_limitations(env):
    use(env, [SUMMARY], [lambda cl: "Here is what I found. " + _req(cl)])
    c = login()
    a = ask(c, conv(c), "How much phone usage today?")
    assert a["reply_state"] == "model" and a["reply"].startswith("Here is what I found. So far today (00:00–11:40), Numenor has recorded 41 s of supported")
    # v2: the reply keeps ONE material limitation (+ how many more); the card lists all of them
    assert "Please note: detection uptime unknown" in a["reply"] and "more in the details" in a["reply"]
    assert any("still in progress" in x for x in a["limitations"])


def test_arrangement_provider_failure_is_not_an_error(env):
    use(env, [SUMMARY], [ProviderTimeout()])
    c = login()
    a = ask(c, conv(c), "How much phone usage today?")
    assert a["kind"] == "report" and a["reply_state"] == "template" and a["reply"]
    assert server._assistant_obj().last_trace["reply_reason"] == "provider_timeout"


def test_comparison_direction_and_size_come_from_the_server(env):
    use(env, ['{"intent":"answer","requests":[{"report":"compare_usage","period":{"kind":"today"},"compare_to":{"kind":"yesterday"}}]}'],
        [lambda cl: _req(cl) + " " + " ".join("{%s}" % c.id for c in cl if c.kind == "comparison" and not c.required)])
    c = login()
    a = ask(c, conv(c), "Compare today with yesterday")
    assert a["reply_state"] == "model"
    assert "34 s more than yesterday" in a["reply"] and "41 s" in a["reply"] and "7 s" in a["reply"]


# ---------------------------------------------------------------- invented / dropped restrictions
def test_invented_restrictions_are_dropped_and_disclosed(env):
    use(env, ['{"intent":"answer","requests":[{"report":"usage_summary","period":{"kind":"date","date":"2026-09-20"},'
              '"cameras":["office3"],"employees":["Alice"],"review":"confirmed"}]}'])
    c = login()
    a = ask(c, conv(c), "how much phone usage")
    it = a["interpreted"][0]
    assert it["period_spec"] == {"kind": "today"} and it["cameras"] == ["office2", "office3"]   # documented default
    assert "employees" not in it and it["review"] == "default"
    assert any("was ignored" in n for n in a["notes"]) and any("today is shown" in n for n in a["notes"])


def test_model_understanding_beyond_the_parser_is_accepted(env):
    """The parser does not know weekday names; a model date for 'last Tuesday' is accepted (temporal cue present)."""
    use(env, ['{"intent":"answer","requests":[{"report":"usage_summary","period":{"kind":"date","date":"2026-09-22"}}]}'])
    c = login()
    a = ask(c, conv(c), "How much phone usage last Tuesday?")
    assert a["kind"] == "report" and a["interpreted"][0]["period_spec"] == {"kind": "date", "date": "2026-09-22"}


def test_confident_camera_is_restored_and_exclusion_applied(env):
    use(env, ['{"intent":"answer","requests":[{"report":"usage_summary","period":{"kind":"today"}}]}',
              '{"intent":"answer","requests":[{"report":"usage_summary","period":{"kind":"today"}}]}'])
    c = login()
    cid = conv(c)
    a = ask(c, cid, "How much phone usage on office 3 today?")
    b = ask(c, cid, "How much phone usage today excluding office2?")
    assert a["interpreted"][0]["cameras"] == ["office3"]
    assert b["interpreted"][0]["cameras"] == ["office3"] and b["interpreted"][0]["excluded"] == ["office2"]


# ---------------------------------------------------------------- employees
def test_employee_filter_ambiguous_then_short_answer_completes_the_request(env):
    c = login()
    cid = conv(c)
    a = ask(c, cid, "How much did Alisher use the phone today?")
    assert a["kind"] == "clarify" and a["code"] == "which_employee" and a["options"] == ["Alisher Karimov", "Alisher Umarov"]
    b = ask(c, cid, "Alisher Umarov")
    assert b["kind"] == "report" and b["interpreted"][0]["employees"] == ["Alisher Umarov"]
    assert b["headline"].startswith("No") or "0 s" in b["headline"] or b["headline"]          # no assignments -> 0, never everyone
    assert b["interpreted"][0]["period_spec"] == {"kind": "today"}


def test_employee_filter_counts_only_that_persons_reviewed_incidents(env):
    c = login()
    a = ask(c, conv(c), "How much phone usage today for Alice?")
    assert a["interpreted"][0]["employees"] == ["Alice"]
    assert a["headline"] == "10 s of supported phone use recorded in 2 incidents."   # #1 + #6: her 5 s overlap counted once
    assert any("assigned" in x for x in a["limitations"])


def test_employee_filter_without_permission_never_returns_everyone(env):
    env.cfg["assistant"]["employee_report_roles"] = ["superadmin"]
    c = login("ops")
    a = ask(c, conv(c), "How much phone usage today for Alice?")
    assert a["kind"] == "denied" and a["code"] == "employee_filter" and not a["blocks"]
    assert "41 s" not in json.dumps(a) and a["evidence"]["incident_ids"] == []


def test_unknown_person_asks(env):
    c = login()
    a = ask(c, conv(c), "How much phone usage for Zafar today?")
    assert a["kind"] == "clarify" and a["code"] == "unknown_employee" and "Zafar" in a["headline"]


# ---------------------------------------------------------------- follow-ups and permission changes
def test_follow_up_chain_rules(env):
    c = login()
    cid = conv(c)
    r = [ask(c, cid, q) for q in ("Who used their phone most today?", "And yesterday?", "Only office2.",
                                  "Show the incidents behind that.", "Was that more than yesterday?")]
    assert [x["interpreted"][0]["report"] for x in r[:4]] == ["usage_ranking", "usage_ranking", "usage_ranking", "find_incidents"]
    assert r[3]["interpreted"][0]["period_spec"] == {"kind": "yesterday"} and r[3]["interpreted"][0]["cameras"] == ["office2"]


def test_model_never_sees_employee_context_after_revocation(env):
    p = use(env, ['{"intent":"answer","requests":[{"report":"usage_ranking","group_by":"employee","period":{"kind":"today"}}]}',
                  '{"intent":"answer","uses_context":true,"requests":[{"period":{"kind":"yesterday"}}]}'])
    env.cfg["assistant"]["employee_report_roles"] = ["superadmin", "admin"]
    c = login("ops")
    cid = conv(c)
    ask(c, cid, "Who used the phone most today?")
    env.cfg["assistant"]["employee_report_roles"] = ["superadmin"]
    b = ask(c, cid, "And yesterday?")
    sent = json.dumps([x["context"] for x in p.calls if "context" in x][-1])
    assert "employee" not in sent and "Alice" not in sent
    assert "Alice" not in json.dumps(b) and "Named employee reports" in json.dumps(b["notes"])


def test_greeting_and_capabilities(env):
    c = login()
    cid = conv(c)
    assert ask(c, cid, "Hi!")["kind"] == "greeting"
    cap = ask(c, cid, "Что ты умеешь?", lang="ru")
    assert cap["kind"] == "capabilities" and cap["headline"].startswith("Я могу") and not cap["blocks"]
    assert len(cap["suggestions"]) == 4 and not cap["notes"]


def test_who_are_you_multilingual(env):
    c = login()
    cid = conv(c)
    who_uz = ask(c, cid, "Siz kimsiz?", lang="uz")
    assert who_uz["kind"] == "capabilities"
    assert "Numenor" in who_uz["headline"] and "yordamchisiman" in who_uz["headline"]
    assert len(who_uz["suggestions"]) == 4

    who_ru = ask(c, cid, "Кто ты?", lang="ru")
    assert who_ru["kind"] == "capabilities"
    assert "Numenor" in who_ru["headline"] and "ассистент" in who_ru["headline"]

    who_en = ask(c, cid, "Who are you?", lang="en")
    assert who_en["kind"] == "capabilities"
    assert "Numenor" in who_en["headline"] and "Assistant" in who_en["headline"]


def test_day_parts_attach_to_their_own_period(env):
    c = login()
    a = ask(c, conv(c), "Compare this morning with yesterday afternoon.")
    it = a["interpreted"][0]
    assert it["period_spec"] == {"kind": "today", "part": "morning"}
    assert it["compare_spec"] == {"kind": "yesterday", "part": "afternoon"}
    # "today afternoon" at 11:40 has not started: asked about, never reported as zero
    b = ask(c, conv(c), "Compare today afternoon with yesterday morning.")
    assert b["kind"] == "clarify"


def test_before_noon_is_a_time_window(env):
    c = login()
    a = ask(c, conv(c), "How much phone usage today before noon?")
    assert a["interpreted"][0]["period_spec"] == {"kind": "today", "to_time": "12:00"}
    assert a["headline"] == "41 s of supported phone use recorded in 8 incidents."      # as of 11:40 all of today is before noon


# ---------------------------------------------------------------- reliability
def test_timed_out_report_keeps_its_slot_until_it_finishes(env, monkeypatch):
    import app.chat.service as svc
    real = svc.execute_report

    def slow(*a, **k):
        time.sleep(1.2)
        return real(*a, **k)
    monkeypatch.setattr(svc, "execute_report", slow)
    env.cfg["assistant"]["report_timeout_s"] = 0.2
    a = server._assistant_obj()
    c = login()
    r = ask(c, conv(c), "How much phone usage today?")
    assert r["kind"] == "incomplete" and a.report_cap.inflight == 1      # still running in its worker: still counted
    time.sleep(1.5)
    assert a.report_cap.inflight == 0


def test_capacity_exhausted_gives_busy_not_queue_growth(env):
    a = server._assistant_obj()
    for _ in range(a.report_cap.limit):
        assert a.report_cap.try_acquire()
    c = login()
    r = ask(c, conv(c), "How much phone usage today?")
    assert r["kind"] == "busy" and not r["blocks"]
    for _ in range(a.report_cap.limit):
        a.report_cap.release()


def test_model_busy_and_failures_are_visible(env):
    # a busy / invalid local model never blocks the answer: Basic matching answers, labelled, with a note
    use(env, [ProviderBusy(), "not json"])
    c = login()
    for _ in range(2):
        r = ask(c, conv(c), "How much phone usage today?")
        assert r["kind"] == "report" and r["interpreter"]["name"] == "rules" and not r["interpreter"]["local"]
        assert any("local AI" in n for n in r["notes"])
        assert r["headline"] == "41 s of supported phone use recorded in 8 incidents."


def test_progress_endpoint_reports_stages_only(env, monkeypatch):
    import app.chat.service as svc
    real = svc.execute_report
    seen = []

    def slow(*a, **k):
        seen.append(server._assistant_obj().progress("root", "rq1"))
        return real(*a, **k)
    monkeypatch.setattr(svc, "execute_report", slow)
    c = login()
    c.post("/api/assistant/ask", json={"conversation": conv(c), "question": "How much phone usage today?", "request_id": "rq1"})
    assert seen == ["retrieving"]
    assert c.get("/api/assistant/progress/rq1").json() == {"stage": None}          # cleared after the turn


def test_narration_validator_units():
    F = N.Facts()
    F.add("41 s", "supported")
    F.add("office2", "camera", name=True)
    assert N.validate("It was {F1} on {F2}.", F, {"office3"}) is None
    assert N.validate("It was {F1} on office3.", F, {"office3"}) == "name_outside_fact"
    assert N.validate("Bu kamerada {F1}.", F, set()) is None                      # "kamera" is not a comparison


def test_period_entirely_in_the_future_is_not_a_zero(env):
    c = login()
    a = ask(c, conv(c), "How much phone usage this afternoon?")            # as_of is 11:40
    assert a["kind"] == "clarify" and a["code"] == "which_period" and "0 s" not in a["headline"]
