"""Typed claims (REPORTING.md §11.8): the four narration failures reported in review cannot be expressed,
relations are computed by the server, material limitations are always kept. Synthetic data only."""
import asyncio
import json

from analytics_fixture import AS_OF, build
from app.chat import claims as CL
from app.chat.provider import MockTurnProvider
from app.chat.service import Assistant

CAMS = [{"name": "office2", "alerts": True, "vlm": True}, {"name": "office3", "alerts": True, "vlm": True}]


def make(tmp, arrangement=None, turn=None):
    tmp.mkdir(parents=True, exist_ok=True)
    db = str(tmp / "ev.db")
    build(db)
    cfg = {"reporting": {"timezone": "Asia/Tashkent"}, "episode": {"usage_s": 3.0, "pos_ttl_s": 1.2, "end_s": 6.0},
           "assistant": {"roles": ["superadmin"], "employee_report_roles": ["superadmin"], "rate_per_minute": 10_000,
                         "provider": {"name": "rules"}, "narrate": "model" if arrangement else "template"}}
    a = Assistant(lambda: cfg, db, str(tmp / "a.db"), session_id=lambda: "s1", get_cams=lambda: CAMS)
    a.clock = lambda: AS_OF
    if arrangement:
        a._provider = MockTurnProvider([turn], [arrangement])
        a._provider_cfg = json.dumps(cfg["assistant"]["provider"], sort_keys=True)
    return a


def ask(a, q):
    return asyncio.run(a.ask(a.access_for("u", "superadmin"), a.create_conversation("u")["id"], question=q))


def test_total_is_person_time_never_the_elapsed_anyone_value(tmp_path):
    r = ask(make(tmp_path), "How much phone usage today?")
    assert r["reply_state"] == "template" and "41 s" in r["reply"] and "28 s" not in r["reply"]


def test_people_and_values_stay_paired(tmp_path):
    r = ask(make(tmp_path), "Who used their phone most today?")
    assert "Alice, 10 s" in r["reply"] and "Next is Carol with 6 s." in r["reply"]


def test_every_answer_states_its_own_period(tmp_path):
    r = ask(make(tmp_path / "a"), "How much phone usage yesterday?")
    assert r["reply"].startswith("Yesterday (")
    r = ask(make(tmp_path / "b"), "Show phone usage on office2 today and office3 yesterday.")
    assert r["reply"].startswith("So far today (00:00–11:40), Numenor has recorded 36 s of supported phone use on office2")
    assert " Yesterday (23 Sep 2026) (00:00–24:00), on office3:" in r["reply"]


def test_carried_scope_is_stated_in_the_reply(tmp_path):
    a = make(tmp_path)
    acc = a.access_for("u", "superadmin")
    cid = a.create_conversation("u")["id"]
    for q in ("How much phone usage today?", "Only office3.", "Who used it the most?"):
        r = asyncio.run(a.ask(acc, cid, question=q))
    assert r["reply"].startswith("Today (00:00–11:40), on office3, most assigned supported phone use: Alice, 5 s")


def _rec(res, report="usage_summary", **kw):
    r = {"report": report, "timezone": "Asia/Tashkent", "period": {"kind": "today", "days": ["2026-09-24"]},
         "cameras": {"included": ["office2", "office3"]}, "filters": {}, "result": res, "limitations": [], "as_of": AS_OF, **kw}
    return {"status": "ok", "result": r, "answer": {"headline": "H."}}


def test_units_come_from_the_card_formatter():
    cl = CL.build_claims([_rec({"supported_s": 135.0, "incidents": 3, "per_camera": {
        "office2": {"supported_s": 125.0, "incidents": 2}, "office3": {"supported_s": 10.0, "incidents": 1}}})], "en")
    txt = " ".join(c.text for c in cl)
    assert "(2 min 5 s)" in txt and "125" not in txt


def test_ties_are_never_ranked():
    rows = [{"label": "office2", "supported_s": 5.0, "incidents": 1}, {"label": "office3", "supported_s": 5.0, "incidents": 1}]
    cl = CL.build_claims([_rec({}, report="usage_ranking", rows=rows, ranking={"group_by": "camera", "metric": "supported_duration"})], "en")
    assert not any(c.kind == "runner_up" for c in cl)
    per = {"office2": {"supported_s": 5.0, "incidents": 1}, "office3": {"supported_s": 5.0, "incidents": 1}}
    cl = CL.build_claims([_rec({"supported_s": 10.0, "incidents": 2, "per_camera": per})], "en")
    assert not any(c.kind == "top_camera" for c in cl)


def test_comparison_direction_is_computed():
    base = {"a": {"supported_s": 7.0}, "b": {"supported_s": 15.0}, "delta_supported_s": -8.0}
    cl = CL.build_claims([_rec(base, report="compare_usage", compare_period={"kind": "yesterday", "days": ["2026-09-23"]})], "en")
    cmp = [c for c in cl if c.kind == "comparison"][0]
    assert cmp.fields["direction"] == "less" and "8 s less than yesterday" in cmp.text


def test_material_limitations_are_required_and_missing_data_is_said(tmp_path):
    r = ask(make(tmp_path), "How much phone usage on office3 yesterday?")
    assert "no record of detection running" in r["reply"]              # zero is not proof of zero use
    cl = CL.build_claims([_rec({"supported_s": 3.0, "incidents": 1, "completeness": {"live": 1}},
                               limitations=["live_in_progress", "unreviewed_included"])], "en")
    cav = [c for c in cl if c.kind == "caveat"]
    assert len(cav) == 1 and cav[0].required and "1 incident still in progress" in cav[0].text
    assert "unreviewed" not in cav[0].text                                # non-material: card only
    assert CL.validate("{C1}", cl, set()) == "required_claim_missing"


def test_the_reported_narration_errors_cannot_be_expressed():
    cl = CL.build_claims([_rec({"supported_s": 41.0, "incidents": 8})], "en")
    for bad in ("{C1} That is 28 s.",            # another metric's value
                "{C1} Roughly a minute.",        # seconds described as minutes
                "Alice: {C1}",                   # attaching a person
                "Last Tuesday, {C1}"):           # another period
        assert CL.validate(bad, cl, {"Alice", "Carol", "office2"}) is not None, bad
    assert CL.validate("Here is what I found. {C1}", cl, {"Alice"}) is None


def test_every_connector_passes_the_validator_by_construction():
    cl = CL.build_claims([_rec({"supported_s": 41.0, "incidents": 8})], "en")
    for lang, conns in CL.CONNECTORS.items():
        for c in conns:
            assert CL.validate(f"{c} {{C1}}", cl, {"Alice", "office2"}) is None, (lang, c)


def test_parts_are_limited_to_claims_and_connectors():
    assert CL.parts_to_text([{"say": "Also,"}, {"claim": "C2"}], "en") == "Also, {C2}"
    assert CL.parts_to_text([{"say": "Alice used it most."}], "en") == "<invalid part>"
    assert CL.parts_to_text([{"claim": "C1", "say": "x"}], "en") == "<invalid part>"
    s = CL.arrangement_schema(CL.build_claims([_rec({"supported_s": 1.0, "incidents": 1})], "en"), "en")
    items = s["properties"]["parts"]["items"]["anyOf"]
    assert items[0]["properties"]["claim"]["enum"] == ["C1"] and "Here is what I found." in items[1]["properties"]["say"]["enum"]


def test_missing_required_claim_is_added_by_the_server():
    cl = CL.build_claims([_rec({"supported_s": 3.0, "incidents": 1, "completeness": {"live": 1}},
                               limitations=["live_in_progress"])], "en")
    fixed = CL.repair_required("Here is what I found.", cl)
    assert CL.validate(fixed, cl, set()) is None and fixed.startswith("{C1} Here is what I found.")
    assert CL.render("Also, {C1}", cl).startswith("Also, today,")



def test_arrangement_tidy_up_never_changes_facts():
    assert CL.normalize_arrangement("{C1} {C2} {C1} Mana natijalar.", "uz") == "{C1} {C2}"
    assert CL.normalize_arrangement("Here is what I found. {C1} Also, {C2}", "en") == "Here is what I found. {C1} Also, {C2}"
    per = {"office2": {"supported_s": 36.0, "incidents": 7}, "office3": {"supported_s": 5.0, "incidents": 1}}
    kinds = [c.kind for c in CL.build_claims([_rec({"supported_s": 41.0, "incidents": 8, "per_camera": per})], "en")]
    assert "top_camera" in kinds and "camera_split" not in kinds          # two cameras: no redundant split
