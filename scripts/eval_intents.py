"""Intent-routing evaluation on tests/intent_paraphrases.py through the real Assistant (synthetic DB).

    python scripts/eval_intents.py [--provider local --key-file F] [--label L] --out results/intents_<x>.jsonl

Per question it records the answer kind, the reports ACTUALLY executed (counted by wrapping the report
executor), whether report scaffolding (metric/table/evidence blocks, default-period or dropped-restriction
notes) was shown, the routing trace and latency. Scores: correct / safe clarification / wrong.
"""
import argparse
import asyncio
import json
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from analytics_fixture import AS_OF, build  # noqa: E402
from intent_paraphrases import CASES  # noqa: E402

from app.chat import service as svc  # noqa: E402
from app.chat.service import Assistant  # noqa: E402

CAMS = [{"name": "office2", "alerts": True, "vlm": True}, {"name": "office3", "alerts": True, "vlm": True},
        {"name": "office1", "alerts": False, "vlm": False}]
EXECUTED = []
_real = svc.execute_report


def _counting(*a, **k):
    EXECUTED.append(a[6].get("report"))
    return _real(*a, **k)


svc.execute_report = _counting


def kind_of(ans: dict) -> str:
    k = ans.get("kind")
    if k == "report" and ans.get("capabilities"):
        return "mixed"
    if k == "report":
        return "report:" + ((ans.get("interpreted") or [{}])[0].get("report") or "?")
    return k


async def run(pcfg, out: Path, label: str, mode=None):
    tmp = Path(tempfile.mkdtemp())
    db = tmp / "ev.db"
    build(str(db))
    cfg = {"reporting": {"timezone": "Asia/Tashkent"}, "episode": {"usage_s": 3.0, "pos_ttl_s": 1.2, "end_s": 6.0},
           "assistant": {"roles": ["admin", "superadmin"], "employee_report_roles": ["superadmin"], "provider": pcfg,
                         "rate_per_minute": 10_000, "narrate": "template", "turn_deadline_s": 120, "mode": mode}}
    a = Assistant(lambda: cfg, str(db), str(tmp / "a.db"), session_id=lambda: "s1", get_cams=lambda: CAMS)
    a.clock = lambda: AS_OF
    stats, rows = Counter(), []
    with out.open("w", encoding="utf-8") as f:
        for q, lang, exp in CASES:
            EXECUTED.clear()
            acc = a.access_for("u", "superadmin")
            t = time.perf_counter()
            ans = await a.ask(acc, a.create_conversation("u")["id"], question=q, lang=lang)
            ms = round((time.perf_counter() - t) * 1000)
            got = kind_of(ans)
            if got == "general":
                got = "out_of_scope"      # agent policy: labelled general answer (reported as answered_generally)
                stats["answered_generally"] += 1
            ok = exp if isinstance(exp, tuple) else (exp,)
            primary = ok[0]
            verdict = "correct" if got == primary or (got in ok and got != "clarify") else \
                "safe_clarify" if got == "clarify" and "clarify" in ok else "wrong"
            if got == "clarify" and primary == "clarify":
                verdict = "correct"
            scaffold = any(b.get("type") in ("metrics", "table", "bars") for b in ans.get("blocks", [])) or \
                bool((ans.get("evidence") or {}).get("incident_ids"))
            if primary in ("capabilities", "greeting", "metric_help") and got == primary and (EXECUTED or scaffold):
                verdict = "wrong"          # a help answer must execute and show nothing
            tr = a.last_trace or {}
            stats[verdict] += 1
            stats[f"{lang}_{verdict}"] += 1
            rec = {"label": label, "question": q, "lang": lang, "expected": list(ok), "got": got, "verdict": verdict,
                   "reports_executed": list(EXECUTED), "scaffold": scaffold, "notes": ans.get("notes"),
                   "routing": tr.get("routing"), "raw_model": tr.get("raw_model"), "model_error": tr.get("model_error"),
                   "override_reason": tr.get("override_reason"), "latency_ms": ms,
                   "headline": ans.get("headline"), "text": ans.get("text") or ans.get("reply"),
                   "reply_state": ans.get("reply_state"), "agent_steps": tr.get("agent_steps"),
                   "agent_fallback": tr.get("agent_fallback"), "agent_ground": tr.get("agent_ground")}
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            rows.append(rec)
    return stats, rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=("rules", "local"), default="rules")
    ap.add_argument("--base-url", default="http://127.0.0.1:8766/v1")
    ap.add_argument("--key-file")
    ap.add_argument("--label", default="untuned")
    ap.add_argument("--mode", default=None)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    pcfg = {"name": "rules"} if a.provider == "rules" else {
        "name": "local_llama", "enabled": True, "base_url": a.base_url, "api_key_file": a.key_file, "model": "qwen3.5-2b-q8_0",
        "timeout_s": 120, "max_tokens": 320, "agent_max_tokens": 400}
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    stats, rows = asyncio.run(run(pcfg, out, a.label, a.mode))
    n = len(rows)
    print(f"{a.provider} [{a.label}]  correct {stats['correct']}/{n}  safe-clarify {stats['safe_clarify']}  wrong {stats['wrong']}")
    for L in ("en", "ru", "uz"):
        print(f"  {L}: correct {stats[L + '_correct']}  safe-clarify {stats[L + '_safe_clarify']}  wrong {stats[L + '_wrong']}")
    for r in rows:
        if r["verdict"] != "correct":
            print(f"  {r['verdict'].upper():12s} {r['question']!r} -> {r['got']} (expected {r['expected']}) executed={r['reports_executed']}")


if __name__ == "__main__":
    main()
