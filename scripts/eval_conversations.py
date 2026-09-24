"""Conversation-level evaluation on the HELD-OUT set (tests/conv_holdout.py), end to end through the real
Assistant service on a temporary SYNTHETIC database. No production data, no Telegram, no external calls.

    python scripts/eval_conversations.py                         # local rules matcher ("Basic matching")
    python scripts/eval_conversations.py --provider local --base-url http://127.0.0.1:8766/v1 [--key-file F]
        uses a RUNNING local llama.cpp server (CPU). Only the synthetic held-out questions are sent.

Metrics (per language and overall):
  correct       every expectation of the turn holds (kind, reports, scope, clarification code, declines)
  silent_scope  the turn RAN a report while a stated restriction (period / cameras / employees) differs
                from the expectation - must be 0 for release
  clarify_ok    expected clarifications that were asked with the right code
  narration     (local model only) replies verified vs fallback; any verified reply is also re-checked here
"""
import argparse
import asyncio
import json
import re
import sys
import tempfile
import time
import types
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from analytics_fixture import AS_OF, build  # noqa: E402
from conv_holdout import CONVS, PEOPLE  # noqa: E402

from app.analytics.identity import Identity  # noqa: E402
from app.chat.service import Assistant  # noqa: E402

CAMS = [{"name": "office2", "alerts": True, "vlm": True}, {"name": "office3", "alerts": True, "vlm": True},
        {"name": "office1", "alerts": False, "vlm": False}]
NAMES = ("Alice", "Carol", "Bob", "Alisher")


def make(tmp: Path, conv: dict, provider_cfg: dict):
    db = tmp / f"{conv['id']}.db"
    build(str(db))
    if conv.get("people"):
        idn = Identity(str(db))
        for n in PEOPLE:
            idn.create(n, "eval")
    emp_roles = ["superadmin"] + (["admin"] if conv["role"] == "admin_with_employee" else [])
    cfg = {"reporting": {"timezone": "Asia/Tashkent"}, "episode": {"usage_s": 3.0, "pos_ttl_s": 1.2, "end_s": 6.0},
           "assistant": {"roles": ["admin", "superadmin"], "employee_report_roles": emp_roles,
                         "provider": provider_cfg, "rate_per_minute": 10_000, "report_timeout_s": 60,
                         "turn_deadline_s": 120}}
    a = Assistant(lambda: cfg, str(db), str(tmp / f"{conv['id']}_a.db"), session_id=lambda: "s1", get_cams=lambda: CAMS)
    a.clock = lambda: AS_OF
    return a, cfg


def subset(want: dict, got: dict | None) -> bool:
    return got is not None and all(got.get(k) == v for k, v in want.items())


def check(exp: dict, ans: dict) -> tuple[list, bool]:
    bad, silent = [], False
    kind = ans.get("kind")
    kinds = exp["kind"] if isinstance(exp.get("kind"), tuple) else (exp.get("kind"),)
    if kind not in kinds:
        bad.append(f"kind {kind!r} not in {kinds}")
    it = (ans.get("interpreted") or [{}])
    first = it[0] if it else {}
    if kind == "report":
        if "reports" in exp and sorted(x.get("report") for x in it) != sorted(exp["reports"]):
            bad.append(f"reports {[x.get('report') for x in it]} != {exp['reports']}")
        for key, field in (("period", "period_spec"), ("compare_to", "compare_spec")):
            if key in exp and not subset(exp[key], first.get(field)):
                bad.append(f"{key} {first.get(field)} !~ {exp[key]}")
                silent = True
        if "cameras" in exp and sorted(first.get("cameras") or []) != sorted(exp["cameras"]):
            bad.append(f"cameras {first.get('cameras')} != {exp['cameras']}")
            silent = True
        if "employees" in exp and sorted(first.get("employees") or []) != sorted(exp["employees"]):
            bad.append(f"employees {first.get('employees')} != {exp['employees']}")
            silent = True
    if exp.get("code") and ans.get("code") != exp["code"] and kind == "clarify":
        bad.append(f"code {ans.get('code')} != {exp['code']}")
    if exp.get("declined") and not any("unrelated part" in n or "относящуюся" in n or "Numenor'ga oid" in n
                                       or "только на часть" in n for n in ans.get("notes", [])):
        bad.append("unrelated part not declined")
    if exp.get("no_everyone_total") and kind == "report" and not first.get("employees"):
        bad.append("returned a total without the person filter")
        silent = True
    if exp.get("no_employee_names") and any(n in json.dumps(ans, ensure_ascii=False) for n in NAMES):
        bad.append("employee names leaked")
    return bad, silent


async def run(provider_cfg: dict, only_lang: str | None, show: bool):
    tmp = Path(tempfile.mkdtemp())
    stats = defaultdict(lambda: defaultdict(int))
    rows = []
    t0 = time.perf_counter()
    for conv in CONVS:
        if only_lang and conv["lang"] != only_lang:
            continue
        a, cfg = make(tmp, conv, provider_cfg)
        role = "admin" if conv["role"] == "admin_with_employee" else conv["role"]
        user = f"eval_{conv['id']}"
        cid = a.create_conversation(user)["id"]
        for i, (q, exp) in enumerate(conv["turns"]):
            acc = a.access_for(user, role)
            ts = time.perf_counter()
            ans = await a.ask(acc, cid, question=q, lang=conv["lang"], request_id=f"{conv['id']}{i}")
            ms = (time.perf_counter() - ts) * 1000
            bad, silent = check(exp, ans)
            for L in (conv["lang"], "all"):
                st = stats[L]
                st["turns"] += 1
                st["correct"] += not bad
                st["silent_scope"] += silent
                if exp.get("kind") == "clarify" or (isinstance(exp.get("kind"), str) and exp["kind"] == "clarify"):
                    st["clarify_expected"] += 1
                    st["clarify_ok"] += ans.get("kind") == "clarify" and (not exp.get("code") or ans.get("code") == exp["code"])
                if ans.get("reply_state"):
                    st["narration_" + ans["reply_state"]] += 1
                st["ms_total"] += ms
            rows.append((conv["id"], i, q, ans.get("kind"), bad, round(ms)))
            if conv.get("revoke_employee_after") == i:
                cfg["assistant"]["employee_report_roles"] = ["superadmin"]
    return stats, rows, time.perf_counter() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=("rules", "local"), default="rules")
    ap.add_argument("--base-url", default="http://127.0.0.1:8766/v1")
    ap.add_argument("--key-file")
    ap.add_argument("--lang")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    pcfg = {"name": "rules"} if a.provider == "rules" else {
        "name": "local_llama", "enabled": True, "base_url": a.base_url, "api_key_file": a.key_file,
        "timeout_s": 60, "max_tokens": 320, "narrate_max_tokens": 160}
    stats, rows, secs = asyncio.run(run(pcfg, a.lang, a.show))
    if a.json:
        print(json.dumps({k: dict(v) for k, v in stats.items()}, indent=1))
        return
    print(f"interpreter: {pcfg['name']}   {secs:.1f} s")
    for L in ("en", "ru", "uz", "all"):
        st = stats.get(L)
        if not st:
            continue
        n = st["turns"]
        line = (f"  {L:3s} correct {st['correct']:2d}/{n:<2d} ({100 * st['correct'] / n:5.1f}%)   silent scope changes "
                f"{st['silent_scope']}   clarifications {st['clarify_ok']}/{st['clarify_expected']}   "
                f"avg {st['ms_total'] / n:6.0f} ms/turn")
        if st.get("narration_verified") or st.get("narration_fallback"):
            line += f"   narration verified {st['narration_verified']} / fallback {st['narration_fallback']}"
        print(line)
    for cid, i, q, kind, bad, ms in rows:
        if bad or a.show:
            print(f"  {'FAIL' if bad else 'ok  '} {cid}#{i} {q!r} -> {kind} {'; '.join(bad)}")


if __name__ == "__main__":
    main()
