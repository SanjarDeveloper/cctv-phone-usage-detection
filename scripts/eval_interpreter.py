"""Offline interpretation evaluation: interpreter -> constraint check -> REAL policy -> compare.

    python scripts/eval_interpreter.py                     # local rules matcher (default, no network)
    python scripts/eval_interpreter.py --provider live --i-have-approval
        uses assistant.provider from config.yaml (openai_compatible). Sends ONLY the synthetic questions in
        tests/interp_cases.py. Run only after the provider, model and data policy are approved.
"""
import argparse
import asyncio
import json
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from interp_cases import CAMERAS, CASES, TODAY  # noqa: E402
from interp_holdout import HOLDOUT  # noqa: E402

from app.analytics.periods import get_tz  # noqa: E402
from app.analytics.queries import Access  # noqa: E402
from app.chat import policy  # noqa: E402
from app.chat.constraints import extract  # noqa: E402
from app.chat.provider import ProviderError, RulesProvider  # noqa: E402
from app.chat.schemas import Interpretation  # noqa: E402

AS_OF = __import__("datetime").datetime.fromisoformat(TODAY + "T11:40:00").replace(tzinfo=get_tz("Asia/Tashkent")).timestamp()


async def run_case(provider, case):
    cid, cat, role, q, ctx, expect = case
    acc = Access("eval", role, tuple(CAMERAS), role == "superadmin")
    try:
        interp, _ = await provider.interpret(q, cameras=CAMERAS, context=ctx, today=TODAY, lang="en")
        if getattr(provider, "ai", False):
            code = policy.constraint_conflict(interp, extract(q, CAMERAS, date.fromisoformat(TODAY)))
            if code:
                interp = Interpretation(intent="clarify", clarify=code)
    except ProviderError as e:
        return {"kind": "error", "code": e.code}
    p = policy.plan(interp, ctx, acc, as_of=AS_OF, tz="Asia/Tashkent", day_parts=None, work=None)
    got = {"kind": p.kind, "code": p.code, "term": p.term, "declined": p.declined_unrelated, **p.spec}
    return got


def check(expect, got):
    bad = []
    for k, v in expect.items():
        g = got.get(k)
        if k == "not_group_by":
            ok = (got.get("group_by") != v) or got.get("kind") == "denied"
            g = got.get("group_by")
        elif k == "kind" and isinstance(v, tuple):
            ok = g in v
        elif k == "cameras":
            ok = sorted(g or []) == sorted(v)
        else:
            ok = g == v
        if not ok:
            bad.append(f"{k}: expected {v!r}, got {g!r}")
    return bad


async def evaluate(provider, cases=None):
    res, per = [], defaultdict(lambda: [0, 0])
    t0 = time.perf_counter()
    for case in cases or CASES:
        got = await run_case(provider, case)
        bad = check(case[5], got)
        per[case[1]][0] += not bad
        per[case[1]][1] += 1
        res.append((case, got, bad))
    return res, per, time.perf_counter() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=("rules", "live"), default="rules")
    ap.add_argument("--i-have-approval", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--set", choices=("main", "holdout"), default="main")
    a = ap.parse_args()
    if a.provider == "live":
        if not a.i_have_approval:
            sys.exit("live evaluation sends the synthetic questions to the configured provider: pass --i-have-approval")
        import yaml
        from app.chat.provider import build
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))["assistant"]
        prov = build(cfg)
        if not getattr(prov, "configured", False):
            sys.exit("assistant.provider is not an approved, configured openai_compatible provider")
    else:
        prov = RulesProvider()
    res, per, secs = asyncio.run(evaluate(prov, HOLDOUT if a.set == "holdout" else CASES))
    ok = sum(1 for _, _, b in res if not b)
    if a.json:
        print(json.dumps({"provider": getattr(prov, "name", "?"), "passed": ok, "total": len(res),
                          "per_category": {k: v for k, v in per.items()}}, indent=1))
    else:
        print(f"interpreter: {getattr(prov, 'name', '?')}   {ok}/{len(res)} cases ({100 * ok / len(res):.1f}%)   {secs:.2f} s")
        for cat, (p, n) in sorted(per.items()):
            print(f"  {cat:14s} {p:3d}/{n:<3d}")
        for (cid, cat, role, q, ctx, exp), got, bad in res:
            if bad:
                print(f"  FAIL {cid} [{cat}] {q!r}: " + "; ".join(bad))


if __name__ == "__main__":
    main()
