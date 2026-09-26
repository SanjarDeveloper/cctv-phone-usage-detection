"""Per-message response language, dialogue acts and re-rendering (REPORTING.md §11.11). Synthetic data only."""
import asyncio
import json
import sqlite3

import pytest

from analytics_fixture import AS_OF, build
from app.chat import dialogue as DLG
from app.chat import language as L
from app.chat import responses as R
from app.chat.service import Assistant

P = ["office1", "office2", "office3", "Alice", "Bob", "Carol"]


@pytest.mark.parametrize("q,prev,dash,want,reason", [
    ("Bugun telefondan qancha foydalanilgan?", None, "en", "uz", "message_language"),
    ("А вчера?", "uz", "en", "ru", "message_language"),
    ("Now only office2.", "ru", "en", "en", "message_language"),
    ("office3", "uz", "ru", "uz", "previous_language"),              # a camera id never decides
    ("Carol", "uz", "en", "uz", "previous_language"),                # a name never decides
    ("2026-09-20", "ru", "en", "ru", "previous_language"),           # a date never decides
    ("SELECT * FROM events", "uz", "en", "uz", "previous_language"),  # code never decides
    ("ok", "uz", "en", "uz", "previous_language"),
    ("office3", None, "ru", "ru", "dashboard_fallback"),             # new conversation, no signal
    ("Answer in Russian: how much today?", None, "uz", "ru", "explicit_instruction"),
    ("Ответь на английском и покажи вчерашний итог", None, "ru", "en", "explicit_instruction"),
    ("What does \"qo'llab-quvvatlangan foydalanish\" mean?", None, "uz", "en", "message_language"),  # quoted text ignored
    ("Bugun office2 dagi usage qancha bo'ldi?", None, "en", "uz", "message_language"),              # dominant language
    ("Wie viel heute?", "ru", "en", "ru", "previous_language"),      # unsupported -> documented fallback, no guess
])
def test_precedence(q, prev, dash, want, reason):
    d = L.resolve(q, previous=prev, dashboard=dash, protected=P)
    assert (d.response, d.reason) == (want, reason)


def test_cyrillic_is_not_assumed_russian():
    assert L.resolve("Кеча қанча бўлган?", dashboard="ru").response == "uz"
    d = L.resolve("Бугун телефондан қанча фойдаланилган?", dashboard="ru")
    assert (d.response, d.script) == ("uz", "cyrl")
    assert L.resolve("Сколько сегодня?", previous="uz").response == "ru"
    # Cyrillic without any Russian or Uzbek signal is unresolved, never a silent Russian guess
    assert L.resolve("Офис", previous="uz", previous_script="cyrl").reason == "previous_language"


def test_instruction_is_presentation_not_the_task():
    d = L.resolve("Answer in Russian and show yesterday's total", protected=P)
    assert d.response == "ru" and d.explicit and "yesterday" in d.task and "Russian" not in d.task
    assert L.resolve("по-русски, пожалуйста").task == ""
    assert L.resolve("Write it in Cyrillic", previous="uz").script == "cyrl"


def test_transliteration_keeps_identifiers():
    s = L.to_cyrillic("Bugun office2 kamerasida Alice uchun 41 soniya (2026-09-24, #12). O'ZBEK", P)
    assert "office2" in s and "Alice" in s and "2026-09-24" in s and "41" in s and "#12" in s
    assert "Бугун" in s and "камерасида" in s and "ЎЗБЕК" in s
    assert L.to_latin("Кеча қанча бўлган?") == "Kecha qancha bo'lgan?"
    assert "(Asia/Tashkent)" in L.to_cyrillic("11:40 holatiga ko'ra (Asia/Tashkent)")        # timezone id kept


def test_dialogue_acts():
    assert DLG.act("Start over") == "reset" and DLG.act("начнём заново") == "reset"
    assert DLG.act("Rahmat!") == "thanks" and DLG.act("спасибо большое") == "thanks"
    assert DLG.act("Repeat that") == "rerender" and DLG.act("Show that in hours") == "rerender"
    assert DLG.act("", instruction_only=True) == "rerender"
    assert DLG.act("Show that incident") is None and DLG.act("repeat that for office3") is None
    assert DLG.act("How many total hours today?") is None
    assert DLG.presentation("How many total hours did employees use their phones today?")["unit"] == "h"
    assert DLG.presentation("in hours and minutes please")["unit"] == "hm"


def test_units_are_formatted_by_the_server():
    tok = R.UNIT.set("h")
    try:
        assert R.fmt_dur(41, "en") == "0.01 h" and R.fmt_dur(7200, "ru") == "2,00 ч" and R.fmt_dur(5, "en") == "< 0.01 h"
    finally:
        R.UNIT.reset(tok)
    assert R.fmt_dur(41, "en") == "41 s"


# ---------------------------------------------------------------- end to end (rules interpreter)
CAMS = [{"name": "office2", "alerts": True, "vlm": True}, {"name": "office3", "alerts": True, "vlm": True}]


def make(tmp):
    db = str(tmp / "ev.db")
    build(db)
    cfg = {"reporting": {"timezone": "Asia/Tashkent"}, "episode": {"usage_s": 3.0, "pos_ttl_s": 1.2, "end_s": 6.0},
           "assistant": {"roles": ["admin", "superadmin"], "employee_report_roles": ["superadmin"],
                         "rate_per_minute": 10_000, "provider": {"name": "rules"}, "narrate": "template"}}
    a = Assistant(lambda: cfg, db, str(tmp / "a.db"), session_id=lambda: "s1", get_cams=lambda: CAMS)
    a.clock = lambda: AS_OF
    return a, cfg


def ask(a, conv, q, role="superadmin", dash="en"):
    return asyncio.run(a.ask(a.access_for("u", role), conv, question=q, lang=dash))


def test_language_switch_keeps_scope_and_is_saved_per_message(tmp_path):
    a, _ = make(tmp_path)
    conv = a.create_conversation("u")["id"]
    r1 = ask(a, conv, "Bugun office3 da qancha?")
    r2 = ask(a, conv, "А вчера?")
    assert r1["lang"]["response"] == "uz" and r2["lang"]["response"] == "ru"
    assert r2["interpreted"][0]["cameras"] == ["office3"] and r2["interpreted"][0]["period_spec"]["kind"] == "yesterday"
    hist = a.get_conversation("u", conv, a.access_for("u", "superadmin"), "en")["messages"]
    assert [m["answer"]["lang"]["response"] for m in hist if m["role"] == "assistant"] == ["uz", "ru"]   # not re-rendered


def test_uzbek_cyrillic_answer_keeps_identifiers(tmp_path):
    a, _ = make(tmp_path)
    conv = a.create_conversation("u")["id"]
    r = ask(a, conv, "Бугун office2 да қанча бўлди?", dash="ru")
    assert r["lang"] == {**r["lang"], "response": "uz", "script": "cyrl"}
    assert "office2" in r["reply"] and "қайд" in r["reply"] and r["interpreted"][0]["values"]["supported_s"] == 36.0


def test_repeat_in_other_language_rerenders_the_same_result(tmp_path):
    a, _ = make(tmp_path)
    conv = a.create_conversation("u")["id"]
    r1 = ask(a, conv, "What was the total phone time today?")
    a.clock = lambda: AS_OF + 600                         # later: a re-query would be a different as-of
    r2 = ask(a, conv, "Repeat that in Russian")
    assert r2["lang"]["response"] == "ru" and r2.get("rerendered")
    assert r2["as_of_ts"] == r1["as_of_ts"] and r2["interpreted"][0]["values"] == r1["interpreted"][0]["values"]
    r3 = ask(a, conv, "Show that in hours")
    assert r3["presentation"]["unit"] == "h" and "0.01 h" in r3["reply"]


def test_rerender_is_reauthorised(tmp_path):
    a, cfg = make(tmp_path)
    conv = a.create_conversation("u")["id"]
    ask(a, conv, "How much did Alice use her phone today?")
    cfg["assistant"]["employee_report_roles"] = ["nobody"]      # permission revoked
    r = ask(a, conv, "Repeat that")
    assert not r.get("rerendered") and "Alice" not in json.dumps(r)


def test_reset_thanks_and_help_keep_or_clear_scope(tmp_path):
    a, _ = make(tmp_path)
    conv = a.create_conversation("u")["id"]
    ask(a, conv, "How much on office2 today?")
    assert ask(a, conv, "Thanks!")["kind"] == "thanks"
    assert ask(a, conv, "And yesterday?")["interpreted"][0]["cameras"] == ["office2"]      # thanks kept scope
    assert ask(a, conv, "Start over")["kind"] == "reset"
    assert sorted(ask(a, conv, "How much yesterday?")["interpreted"][0]["cameras"]) == ["office2", "office3"]


def test_offered_follow_up_runs_on_yes(tmp_path):
    a, _ = make(tmp_path)
    conv = a.create_conversation("u")["id"]
    r1 = ask(a, conv, "How much phone usage today?")
    assert r1["followup"]["key"] == "fu_by_camera" and r1["reply"].endswith(r1["followup"]["text"])
    r2 = ask(a, conv, "yes")
    assert r2["kind"] == "report" and r2["interpreted"][0]["report"] == "usage_ranking"
    assert r2["interpreted"][0]["period_spec"] == {"kind": "today"}


def test_audit_and_state_hold_no_question_text(tmp_path):
    a, _ = make(tmp_path)
    conv = a.create_conversation("u")["id"]
    ask(a, conv, "How much phone usage today? secret-marker")
    db = sqlite3.connect(str(tmp_path / "a.db"))
    assert "secret-marker" not in json.dumps(db.execute("SELECT * FROM query_audit").fetchall())
    assert "secret-marker" not in db.execute("SELECT context FROM conversations").fetchone()[0]
