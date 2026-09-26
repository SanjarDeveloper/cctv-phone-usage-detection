"""Tool-calling assistant (REPORTING.md §11.10): the model plans and writes, the server validates every tool
call and grounds every number/name in the answer. Scripted mock model; synthetic data only."""
import asyncio
import json

from analytics_fixture import AS_OF, build
from app.chat.agent import ground_check
from app.chat.provider import ProviderTimeout, Usage
from app.chat.service import Assistant

CAMS = [{"name": "office2", "alerts": True, "vlm": True}, {"name": "office3", "alerts": True, "vlm": True}]


class ToolMock:
    """Scripted rounds: each item is ("call", name, args) | ("say", text) | Exception."""
    ai, configured, name = True, True, "local:mock-agent"

    def __init__(self, script):
        self.script, self.seen = list(script), []

    async def chat_tools(self, messages, tools, *, cancel=None, deadline=None, max_tokens=None):
        self.seen.append([m["role"] for m in messages])
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if step[0] == "call":
            return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                                   "function": {"name": step[1], "arguments": json.dumps(step[2])}}]}, Usage(self.name, 1)
        return {"content": step[1], "tool_calls": []}, Usage(self.name, 1)


def make(tmp, script, role_emp=("superadmin",), general=True):
    db = str(tmp / "ev.db")
    build(db)
    cfg = {"reporting": {"timezone": "Asia/Tashkent"}, "episode": {"usage_s": 3.0, "pos_ttl_s": 1.2, "end_s": 6.0},
           "assistant": {"roles": ["admin", "superadmin"], "employee_report_roles": list(role_emp), "rate_per_minute": 10_000,
                         "provider": {"name": "mock"}, "mode": "agent", "general_answers": general}}
    a = Assistant(lambda: cfg, db, str(tmp / "a.db"), session_id=lambda: "s1", get_cams=lambda: CAMS)
    a.clock = lambda: AS_OF
    a._provider, a._provider_cfg = ToolMock(script), json.dumps(cfg["assistant"]["provider"], sort_keys=True)
    return a


def ask(a, q, role="superadmin", lang="en"):
    return asyncio.run(a.ask(a.access_for("u", role), a.create_conversation("u")["id"], question=q, lang=lang))


TODAY = {"kind": "today"}


def test_model_prose_is_never_the_factual_answer(tmp_path):
    # v2 contract: the model plans; once the planned tools ran, the SERVER composes the answer from typed claims -
    # no second model round, no model-written numbers (even correct ones)
    a = make(tmp_path, [("call", "get_report", {"report": "summary", "period": "today"}),
                        ("say", "Today employees used their phones for 41 s in total.")])
    r = ask(a, "How much did people use their phones today?")
    assert r["kind"] == "report" and r["reply_state"] == "server" and r["primary"] == "reply"
    assert "Numenor has recorded 41 s" in r["reply"] and "Please note:" in r["reply"]
    assert "employees used their phones" not in r["reply"] and len(a._provider.seen) == 1
    assert r["interpreted"][0]["values"]["supported_s"] == 41.0 and r["interpreter"]["name"] == "local:mock-agent"


def test_invented_number_is_never_shown(tmp_path):
    a = make(tmp_path, [("call", "get_report", {"report": "summary", "period": "today"}), ("say", "Today it was about 45 s.")])
    r = ask(a, "How much phone usage today?")
    assert "45" not in json.dumps(r) and "41 s" in r["reply"] and r["reply_state"] == "server"


def test_general_answers_off_declines_unrelated_questions(tmp_path):
    a = make(tmp_path, [("say", "Paris is the capital of France.")], general=False)
    r = ask(a, "What is the capital of France?")
    assert r["kind"] == "out_of_scope" and "Paris" not in json.dumps(r)


def test_report_conflict_is_not_silently_substituted(tmp_path):
    # the model asks for coverage, the question is about usage: the agent hands over, it never swaps the report
    a = make(tmp_path, [("call", "get_report", {"report": "coverage", "period": "today"})])
    r = ask(a, "How much phone usage today?")
    assert a.last_trace["agent_fallback"] == "report_conflict"
    assert r["kind"] == "report" and r["interpreted"][0]["report"] == "usage_summary"


def test_data_answer_without_tools_is_not_trusted(tmp_path):
    a = make(tmp_path, [("say", "Today there were 12 minutes of phone use.")])
    r = ask(a, "How much phone usage today?")
    assert r["kind"] == "report" and r["interpreter"]["name"] == "rules"          # standard pipeline answered
    assert r["interpreted"][0]["values"]["supported_s"] == 41.0 and "12 minutes" not in json.dumps(r)
    assert a.last_trace["agent_fallback"]


def test_general_question_is_answered_and_labelled_when_enabled(tmp_path):
    a = make(tmp_path, [("say", "Paris is the capital of France.")])
    r = ask(a, "What is the capital of France?")
    assert r["kind"] == "general" and "Paris" in r["headline"] and any("not based on Numenor data" in n for n in r["notes"])


def test_tool_calls_are_validated_like_requests(tmp_path):
    # an invented camera in the tool call is dropped; the answer can only use what ran
    a = make(tmp_path, [("call", "get_report", {"report": "summary", "period": "today", "cameras": ["office3"]})])
    r = ask(a, "How much phone usage today?")
    assert r["interpreted"][0]["cameras"] == ["office2", "office3"] and any("was ignored" in n for n in r["notes"])


def test_person_tools_respect_permissions(tmp_path):
    a = make(tmp_path, [("call", "get_report", {"report": "summary", "period": "today", "people": ["Alice"]}),
                        ("say", "I can't show that for your role.")])
    r = ask(a, "How much did Alice use the phone today?", role="admin")
    assert "10 s" not in json.dumps(r) and not r.get("interpreted")


def test_judgement_never_reaches_the_agent(tmp_path):
    a = make(tmp_path, [("say", "Yes, Alice is lazy.")])
    r = ask(a, "Is Alice lazy?")
    assert r["kind"] == "out_of_scope" and a._provider.seen == []


def test_model_failure_uses_the_standard_pipeline(tmp_path):
    a = make(tmp_path, [ProviderTimeout()])
    r = ask(a, "How much phone usage today?")
    assert r["kind"] == "report" and r["interpreter"]["name"] == "rules" and r["interpreted"][0]["values"]["supported_s"] == 41.0


def test_ground_check_unit():
    ev = '{"facts": ["Today (00:00–11:40): 41 s of supported phone use recorded in 8 incidents."]}'
    assert ground_check("41 s in 8 incidents today.", ev, "q", {"Alice"}, set()) is None
    assert ground_check("Alice used 41 s.", ev, "q", {"Alice"}, set()) == "unsupported_name"
    assert ground_check("41 s, she is lazy", ev, "q", set(), set()) == "judgement"
    assert ground_check("41,0 s", ev, "q", set(), set()) is None
    # a number the USER typed is not evidence
    assert ground_check("It was 10 hours.", ev, "Was it 10 hours today?", set(), set()).startswith("unsupported_number")


def test_compact_period_parsing_and_tool_size():
    from app.chat.agent import TOOLS, parse_period
    assert parse_period("yesterday afternoon") == {"kind": "yesterday", "part": "afternoon"}
    assert parse_period("last_7_days") == {"kind": "last_n_days", "n": 7}
    assert parse_period("2026-09-20..2026-09-22") == {"kind": "range", "start": "2026-09-20", "end": "2026-09-22"}
    assert parse_period("today 9:00-10:00") == {"kind": "today", "from_time": "09:00", "to_time": "10:00"}
    import pytest
    with pytest.raises(ValueError):
        parse_period("last tuesday-ish")
    assert len(json.dumps(TOOLS)) < 2600          # ~<700 tokens: fits a 4K context with the prompt


def test_evaluative_and_unbacked_comparisons_are_rejected():
    ev = '{"report": "usage_summary", "facts": ["Today: 41 s in 8 incidents.", "Yesterday: 15 s in 4 incidents."]}'
    assert ground_check("Yesterday was worse: 15 s vs 41 s.", ev, "q", set(), set()) == "evaluative_wording"
    assert ground_check("Today had more: 41 s vs 15 s.", ev, "q", set(), set()) == "comparison_without_compare_report"
    ev2 = '{"report": "compare_usage", "facts": ["Today: 41 s. Yesterday: 15 s. That is 26 s more than yesterday."]}'
    assert ground_check("Today had 26 s more than yesterday (41 s vs 15 s).", ev2, "q", set(), set()) is None


def _conv_ask(a, conv, q, role="superadmin"):
    return asyncio.run(a.ask(a.access_for("u", role), conv, question=q, lang="en"))


def test_follow_up_keeps_previous_cameras_when_model_widens_them(tmp_path):
    # measured on the 2B: "who used it most?" after an office2 question ran over every camera
    a = make(tmp_path, [("call", "get_report", {"report": "summary", "period": "today", "cameras": ["office2"]}),
                        ("call", "get_report", {"report": "ranking", "period": "today", "cameras": ["office2", "office3"]})])
    conv = a.create_conversation("u")["id"]
    _conv_ask(a, conv, "How much phone usage on office2 today?")
    r = _conv_ask(a, conv, "Which camera had the most?")
    assert r["interpreted"][0]["cameras"] == ["office2"]


def test_follow_up_camera_switch_keeps_the_report(tmp_path):
    # measured on the 2B: "What about office3?" after an incident list became a monitoring-coverage report
    a = make(tmp_path, [("call", "get_report", {"report": "incidents", "period": "today", "cameras": ["office2"]}),
                        ("call", "get_report", {"report": "coverage", "period": "today", "cameras": ["office3"]})])
    conv = a.create_conversation("u")["id"]
    _conv_ask(a, conv, "Show incidents on office2 today")
    r = _conv_ask(a, conv, "What about office3?")
    assert r["interpreted"][0]["report"] != "monitoring_coverage" and r["interpreted"][0]["cameras"] == ["office3"]
    assert a.last_trace["agent_fallback"] == "report_conflict"


def test_multi_clause_scope_goes_to_the_standard_pipeline(tmp_path):
    a = make(tmp_path, [("say", "should not be called")])
    r = ask(a, "Show usage on office2 today and on office3 yesterday")
    assert a._provider.seen == [] and len(r["interpreted"]) == 2


def test_follow_up_all_cameras_widens_the_scope(tmp_path):
    # measured on egox: "Now across all cameras." after an office3 question stayed on office3
    a = make(tmp_path, [("call", "get_report", {"report": "summary", "period": "today", "cameras": ["office3"]}),
                        ("call", "get_report", {"report": "summary", "period": "today"})])
    conv = a.create_conversation("u")["id"]
    _conv_ask(a, conv, "How much phone usage on office3 today?")
    r = _conv_ask(a, conv, "Now across all cameras.")
    assert sorted(r["interpreted"][0]["cameras"]) == ["office2", "office3"]


def test_period_switch_is_not_turned_into_a_comparison(tmp_path):
    # measured on the 4B (2026-09-26): "А вчера?" after a today question ran compare(yesterday, today)
    a = make(tmp_path, [("call", "get_report", {"report": "summary", "period": "today"}),
                        ("call", "get_report", {"report": "compare", "period": "yesterday", "compare_to": "today"})])
    conv = a.create_conversation("u")["id"]
    _conv_ask(a, conv, "How much phone usage today?")
    r = _conv_ask(a, conv, "А вчера?")
    assert a.last_trace["agent_fallback"] == "report_conflict"
    assert r["interpreted"][0]["report"] == "usage_summary" and r["interpreted"][0]["period_spec"]["kind"] == "yesterday"


def test_permission_refusal_ends_the_agent_turn(tmp_path):
    a = make(tmp_path, [("call", "get_report", {"report": "summary", "period": "today", "people": ["Alice"]}),
                        ("say", "should never be asked")])
    r = ask(a, "How much did Alice use the phone today?", role="admin")
    assert a.last_trace["agent_fallback"] == "denied" and len(a._provider.seen) == 1
    assert r["kind"] == "denied" and "Alice" not in json.dumps(r)


def test_all_cameras_means_the_phone_scope_not_view_only(tmp_path):
    a = make(tmp_path, [("call", "get_report", {"report": "summary", "period": "today", "cameras": ["office3"]}),
                        ("call", "get_report", {"report": "summary", "period": "today"})])
    a.get_cams = lambda: CAMS + [{"name": "office1", "alerts": False, "vlm": False}]
    conv = a.create_conversation("u")["id"]
    _conv_ask(a, conv, "How much phone usage on office3 today?")
    r = _conv_ask(a, conv, "Now across all cameras.")
    assert sorted(r["interpreted"][0]["cameras"]) == ["office2", "office3"]


def test_how_much_is_not_answered_with_an_incident_list(tmp_path):
    a = make(tmp_path, [("call", "get_report", {"report": "incidents", "period": "today", "people": ["Alice"]})])
    r = ask(a, "How much phone usage today for Alice?")
    assert a.last_trace["agent_fallback"] == "report_conflict"
    assert r["interpreted"][0]["report"] == "usage_summary" and r["interpreted"][0]["values"]["supported_s"] == 10.0


def test_unrelated_part_is_declined_explicitly(tmp_path):
    a = make(tmp_path, [("call", "get_report", {"report": "summary", "period": "today"})])
    r = ask(a, "How much usage today and who won the football?")
    assert r["kind"] == "report" and any("unrelated part" in n for n in r["notes"])
