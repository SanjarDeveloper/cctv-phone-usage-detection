"""Regression tests for the Qwen3.5-2B upgrade fixes (2026-09-25): employee exclusion, relative weekdays,
conversation scope, multi-part binding, explicit execution records, one absolute deadline, cancellable
queue waits, strict local-URL check, truncated/invalid model output, narration off by default.
Direct service calls on the synthetic fixture - no real model, no network."""
import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from analytics_fixture import AS_OF, build
from app.analytics.identity import Identity
from app.analytics.queries import TooLarge
from app.chat import provider as P
from app.chat import service as svc
from app.chat.provider import MockTurnProvider, is_local_url
from app.chat.schemas import TurnPlan
from app.chat.service import Assistant

CAMS = [{"name": "office2", "alerts": True, "vlm": True}, {"name": "office3", "alerts": True, "vlm": True},
        {"name": "office1", "alerts": False, "vlm": False}]


def make(tmp: Path, emp=("superadmin",), people=(), provider=None, **acfg):
    db = tmp / "ev.db"
    build(str(db))
    for n in people:
        Identity(str(db)).create(n, "t")
    cfg = {"reporting": {"timezone": "Asia/Tashkent"}, "episode": {"usage_s": 3.0, "pos_ttl_s": 1.2, "end_s": 6.0},
           "assistant": {"roles": ["admin", "superadmin"], "employee_report_roles": list(emp), "provider": {"name": "rules"},
                         "rate_per_minute": 10_000, "report_timeout_s": 30, **acfg}}
    a = Assistant(lambda: cfg, str(db), str(tmp / "a.db"), session_id=lambda: "s1", get_cams=lambda: CAMS)
    a.clock = lambda: AS_OF
    if provider is not None:
        a._provider, a._provider_cfg = provider, json.dumps(cfg["assistant"]["provider"], sort_keys=True)
    return a, cfg


def ask(a, cid, q, role="superadmin", lang="en"):
    return asyncio.run(a.ask(a.access_for("u", role), cid, question=q, lang=lang))


def conv(a):
    return a.create_conversation("u")["id"]


# ---------------------------------------------------------------- A. employee exclusion
def test_everyone_except_alice_counts_only_other_assigned_people(tmp_path):
    a, _ = make(tmp_path)
    for q, lang in (("How much phone usage today for everyone except Alice?", "en"),
                    ("Сколько использования телефона сегодня у всех, кроме Alice?", "ru"),
                    ("Bugun Alice'dan tashqari hamma qancha telefon ishlatdi?", "uz")):
        r = ask(a, conv(a), q, lang=lang)
        it = r["interpreted"][0]
        assert r["kind"] == "report" and it["exclude_employees"] == ["Alice"] and not it.get("employees")
        assert it["values"] == {"supported_s": 6.0, "incidents": 1, "unassigned_s": 20.0}   # Carol only; 20 s unassigned
    assert "unassigned" in r["headline"] or "biriktirilmagan" in r["headline"]


def test_exclusion_needs_the_employee_permission(tmp_path):
    a, _ = make(tmp_path)
    r = ask(a, conv(a), "How much phone usage today for everyone except Alice?", role="admin")
    assert r["kind"] == "denied" and "Alice" not in json.dumps(r)


# ---------------------------------------------------------------- B. relative weekdays
@pytest.mark.parametrize("q,lang,want", [
    ("How much phone usage last Tuesday?", "en", "2026-09-22"),
    ("How many incidents on Monday?", "en", "2026-09-21"),
    ("How much usage on Thursday?", "en", "2026-09-24"),               # bare weekday == today -> today
    ("How much usage last Thursday?", "en", "2026-09-17"),             # "last" -> strictly before today
    ("Сколько использования было в прошлый вторник?", "ru", "2026-09-22"),
    ("O'tgan seshanba qancha foydalanish bo'lgan?", "uz", "2026-09-22"),
    ("How much usage 3 days ago?", "en", "2026-09-21")])
def test_relative_weekdays_resolve_server_side(tmp_path, q, lang, want):
    a, _ = make(tmp_path)
    r = ask(a, conv(a), q, lang=lang)
    assert r["kind"] == "report" and r["interpreted"][0]["period_spec"] == {"kind": "date", "date": want}
    assert not any("today is shown" in n for n in r["notes"])


def test_future_or_unresolved_time_expression_is_never_today(tmp_path):
    a, _ = make(tmp_path)
    assert ask(a, conv(a), "How much phone usage next Friday?")["kind"] == "clarify"
    r = ask(a, conv(a), "How much phone usage the week before last?")
    assert r["kind"] == "clarify" and r["code"] == "which_period"


def test_model_date_for_a_weekday_must_match_the_server(tmp_path):
    wrong = json.dumps({"intent": "answer", "requests": [{"report": "usage_summary", "period": {"kind": "date", "date": "2026-09-15"}}]})
    a, _ = make(tmp_path, provider=MockTurnProvider([wrong]))
    r = ask(a, conv(a), "How much phone usage last Tuesday?")
    assert r["kind"] == "clarify" and r["code"] == "which_period"


# ---------------------------------------------------------------- C. conversation scope
def test_follow_up_ranking_keeps_the_camera_scope(tmp_path):
    a, _ = make(tmp_path)
    cid = conv(a)
    ask(a, cid, "Bugun xodimlar jami qancha vaqt telefon ishlatishdi?", lang="uz")
    r2 = ask(a, cid, "Faqat office2 uchun.", lang="uz")
    assert r2["interpreted"][0]["cameras"] == ["office2"] and r2["interpreted"][0]["values"]["supported_s"] == 36.0
    r3 = ask(a, cid, "Eng ko'p kim ishlatgan?", lang="uz")
    it = r3["interpreted"][0]
    assert r3["kind"] == "report" and it["report"] == "usage_ranking" and it["cameras"] == ["office2"]
    assert it["period_spec"] == {"kind": "today"}
    assert any("office2" in n or "kamera" in n.lower() for n in r3["notes"]) or r3["notes"]
    r4 = ask(a, cid, "Now across all cameras.")
    assert r4["interpreted"][0]["cameras"] == ["office2", "office3"] and r4["interpreted"][0]["period_spec"] == {"kind": "today"}


def test_inherited_person_filter_is_refused_after_revocation(tmp_path):
    a, cfg = make(tmp_path)
    cid = conv(a)
    r1 = ask(a, cid, "How much phone usage today for Carol?")
    assert r1["interpreted"][0]["employees"] == ["Carol"] and r1["interpreted"][0]["values"]["supported_s"] == 6.0
    cfg["assistant"]["employee_report_roles"] = []
    r2 = ask(a, cid, "And yesterday?")
    assert r2["kind"] == "denied" and "Carol" not in json.dumps(r2)


# ---------------------------------------------------------------- D. multi-part binding
@pytest.mark.parametrize("q,lang", [("Show phone usage on office2 today and office3 yesterday.", "en"),
                                    ("Покажи использование на office2 сегодня и на office3 вчера.", "ru"),
                                    ("Bugun office2 va kecha office3 dagi foydalanishni ko'rsat.", "uz")])
def test_each_clause_keeps_its_own_scope(tmp_path, q, lang):
    a, _ = make(tmp_path)
    r = ask(a, conv(a), q, lang=lang)
    it = r["interpreted"]
    assert [(x["cameras"], x["period_spec"]["kind"]) for x in it] == [(["office2"], "today"), (["office3"], "yesterday")]
    assert [x["values"]["supported_s"] for x in it] == [36.0, 0.0]


def test_model_merging_clauses_is_overridden(tmp_path):
    merged = json.dumps({"intent": "answer", "requests": [{"report": "usage_summary", "cameras": ["office2", "office3"],
                                                           "period": {"kind": "today"}}]})
    a, _ = make(tmp_path, provider=MockTurnProvider([merged]))
    r = ask(a, conv(a), "Show phone usage on office2 today and office3 yesterday.")
    assert [x["cameras"] for x in r["interpreted"]] == [["office2"], ["office3"]]
    assert a.last_trace["override_reason"] == "multi_clause_scope"


def test_model_two_requests_with_combined_cameras_is_corrected_per_clause(tmp_path):
    both = json.dumps({"intent": "answer", "requests": [
        {"report": "usage_summary", "cameras": ["office2", "office3"], "period": {"kind": "today"}},
        {"report": "usage_summary", "cameras": ["office2", "office3"], "period": {"kind": "yesterday"}}]})
    a, _ = make(tmp_path, provider=MockTurnProvider([both]))
    r = ask(a, conv(a), "Show phone usage on office2 today and office3 yesterday.")
    # each request keeps only the camera of ITS clause; the extra camera is dropped and disclosed
    assert [x["cameras"] for x in r["interpreted"]] == [["office2"], ["office3"]]
    assert any("was ignored" in n for n in r["notes"])


# ---------------------------------------------------------------- execution records
def test_failed_first_report_never_shifts_results(tmp_path, monkeypatch):
    a, _ = make(tmp_path)
    real = svc.execute_report

    def flaky(db, as_of, session, access, cams, tz, spec, periods):
        if spec.get("cameras") == ["office2"]:
            raise TooLarge("incidents", 9999, 5000)
        return real(db, as_of, session, access, cams, tz, spec, periods)
    monkeypatch.setattr(svc, "execute_report", flaky)
    r = ask(a, conv(a), "Show phone usage on office2 today and office3 yesterday.")
    it = r["interpreted"]
    assert [x["status"] for x in it] == ["too_large", "ok"]
    assert it[1]["cameras"] == ["office3"] and it[1]["period_spec"] == {"kind": "yesterday"} and it[1]["values"]["supported_s"] == 0.0
    assert "values" not in it[0] and r.get("partial_parts")


def test_no_report_starts_after_the_deadline(tmp_path, monkeypatch):
    a, _ = make(tmp_path, turn_deadline_s=0)
    calls = []
    monkeypatch.setattr(svc, "execute_report", lambda *x: calls.append(1))
    r = ask(a, conv(a), "How much phone usage today?")
    assert not calls and r["kind"] == "incomplete"


# ---------------------------------------------------------------- provider reliability
def test_local_url_uses_exact_hosts():
    assert is_local_url("http://127.0.0.1:8766/v1") and is_local_url("http://[::1]:8766/v1")
    for u in ("http://127.0.0.1.evil.example/v1", "http://localhost.evil/v1", "https://127.0.0.1/v1",
              "http://u:p@127.0.0.1/v1", "http://10.1.1.1:8766/v1", "http://127.0.0.1:0/v1"):
        assert not is_local_url(u), u
    p = P.LocalLlamaProvider({"enabled": True, "base_url": "http://127.0.0.1.evil.example/v1", "model": "m"})
    assert not p.configured


def test_queue_wait_is_cancellable_and_bounded():
    async def go():
        p = P.LocalLlamaProvider({"enabled": True, "base_url": "http://127.0.0.1:1/v1", "model": "m", "max_waiting": 1,
                                  "timeout_s": 30, "max_concurrency": 1})     # production: one generation slot
        await p.sem.acquire()                                  # the single slot is busy
        assert p.sem.locked()
        cancel = asyncio.Event()
        t = time.monotonic()
        task = asyncio.ensure_future(p._chat([], {}, 10, cancel))
        await asyncio.sleep(0.05)
        cancel.set()
        with pytest.raises(P.Cancelled):
            await task
        assert time.monotonic() - t < 1 and p.waiting == 0
        with pytest.raises(P.ProviderTimeout):                 # deadline already spent: never queue or start
            await p._chat([], {}, 10, None, deadline=time.monotonic())
    asyncio.run(go())


def _sse(chunks, finish):
    lines = [f'data: {json.dumps({"choices": [{"delta": {"content": c}}]})}' for c in chunks]
    lines.append(f'data: {json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]})}')
    lines.append("data: [DONE]")
    return "\n\n".join(lines) + "\n\n"


@pytest.mark.parametrize("body,finish", [
    ('{"intent":"answer","requests":[{"report":"usage_summ', "length"),            # truncated
    ('{"intent":"answer","requests":[],"extra":1}', "stop"),                        # extra field
    ('{"intent":"answer","requests":[{"period":{"kind":"today","from_time":"25:00"}}]}', "stop"),  # invalid time
    ('not json at all', "stop")])
def test_bad_model_output_falls_back_to_basic_matching(tmp_path, body, finish):
    tr = httpx.MockTransport(lambda req: httpx.Response(200, text=_sse([body], finish),
                                                        headers={"content-type": "text/event-stream"}))
    p = P.LocalLlamaProvider({"enabled": True, "base_url": "http://127.0.0.1:8766/v1", "model": "m"})
    p.transport = tr
    a, _ = make(tmp_path, provider=p)
    r = ask(a, conv(a), "How much phone usage today?")
    assert r["kind"] == "report" and r["interpreter"]["name"] == "rules"
    assert r["headline"] == "41 s of supported phone use recorded in 8 incidents."
    assert a.last_trace["model_error"] == "provider_bad_output"


def test_schema_patterns_avoid_backslash_d():
    s = json.dumps(TurnPlan.model_json_schema())
    assert "\\\\d" not in s and "[0-9]" in s


def test_narration_is_off_unless_enabled(tmp_path):
    ok = json.dumps({"intent": "answer", "requests": [{"report": "usage_summary", "period": {"kind": "today"}}]})
    m = MockTurnProvider([ok], narrations=["{F1}"])
    a, _ = make(tmp_path, provider=m)
    r = ask(a, conv(a), "How much phone usage today?")
    assert r["kind"] == "report" and "reply" not in r and not any("narrate" in c for c in m.calls)


# ---------------------------------------------------------------- tuned after the first model runs (2026-09-25)
def test_model_cannot_turn_an_included_person_into_an_exclusion(tmp_path):
    # measured: Qwen3-1.7B put "Carol" into exclude_employees for "... for Carol?" -> 0 s displayed instead of 6 s
    bad = json.dumps({"intent": "answer", "requests": [{"report": "usage_summary", "exclude_employees": ["Carol"],
                                                        "period": {"kind": "today"}}]})
    a, _ = make(tmp_path, provider=MockTurnProvider([bad]))
    r = ask(a, conv(a), "How much phone usage today for Carol?")
    it = r["interpreted"][0]
    assert it["employees"] == ["Carol"] and not it.get("exclude_employees") and it["values"]["supported_s"] == 6.0


def test_duplicated_model_requests_are_not_executed(tmp_path):
    dup = json.dumps({"intent": "answer", "requests": [{"report": "find_incidents"}] * 3})
    a, _ = make(tmp_path, provider=MockTurnProvider([dup]))
    r = ask(a, conv(a), "How many incidents were there on Monday?")
    assert len(r["interpreted"]) == 1 and a.last_trace["override_reason"] == "extra_requests"
    assert r["interpreted"][0]["period_spec"] == {"kind": "date", "date": "2026-09-21"}


def test_model_declining_a_usage_question_is_overridden(tmp_path):
    no = json.dumps({"intent": "out_of_scope", "out_of_scope_reason": "unrelated"})
    a, _ = make(tmp_path, provider=MockTurnProvider([no, no]))
    r = ask(a, conv(a), "Сколько использования было в прошлый вторник?", lang="ru")
    assert r["kind"] == "report" and a.last_trace["override_reason"] == "model_declined_domain_question"
    assert ask(a, conv(a), "How much phone usage next Friday?")["kind"] == "clarify"


def test_model_phrase_everyone_except_is_not_an_included_person(tmp_path):
    # measured in production smoke (Qwen3.5-2B): employees=["everyone except Alice"] + exclude_employees=["Alice"]
    raw = json.dumps({"intent": "answer", "requests": [{"report": "usage_summary", "employees": ["everyone except Alice"],
                                                        "exclude_employees": ["Alice"]}]})
    a, _ = make(tmp_path, provider=MockTurnProvider([raw]))
    r = ask(a, conv(a), "How much phone usage today for everyone except Alice?")
    it = r["interpreted"][0]
    assert r["kind"] == "report" and it["exclude_employees"] == ["Alice"] and not it.get("employees")
    assert it["values"]["supported_s"] == 6.0 and it["values"]["unassigned_s"] == 20.0
