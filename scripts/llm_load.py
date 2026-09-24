"""Bounded synthetic chat load against a LOCAL llama.cpp server, using the real Numenor prompts.

Only the synthetic questions in tests/conv_holdout.py are sent - no employee data, no production DB.
Measures per request: time to interpretation (turn JSON complete), total time incl. narration,
prompt/completion tokens, generation tokens/s; and queueing when --concurrency > 1.

    python scripts/llm_load.py --base-url http://127.0.0.1:8766/v1 --key-file KEY [--requests 20]
        [--concurrency 1] [--narrate] [--json out.json]
"""
import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from conv_holdout import CONVS  # noqa: E402

from app.chat import narrate as N  # noqa: E402
from app.chat.provider import LocalLlamaProvider  # noqa: E402

CAMS = ["office2", "office3", "office1"]


async def one(p, q, lang, narrate):
    t0 = time.perf_counter()
    turn, u1 = await p.interpret_turn(q, cameras=CAMS, context={"previous_requests": [], "awaiting_clarification": None},
                                      today="2026-09-24", lang=lang)
    t1 = time.perf_counter()
    u2 = None
    if narrate:
        F = N.Facts()
        F.add("Today (00:00–11:40)", "period of the report", name=True)
        F.add("41 s", "supported phone use (person-time)")
        F.add("8 incidents", "number of incidents")
        _, u2 = await p.narrate(q, F, lang)
    t2 = time.perf_counter()
    return {"interpret_s": t1 - t0, "total_s": t2 - t0, "prompt_tokens": u1.tokens_in, "completion_tokens": u1.tokens_out,
            "gen_tps": (u1.tokens_out or 0) / max(1e-3, u1.ms / 1000), "narrate_tokens": u2.tokens_out if u2 else None,
            "intent": turn.intent}


async def main_async(a):
    p = LocalLlamaProvider({"enabled": True, "base_url": a.base_url, "api_key_file": a.key_file, "timeout_s": a.timeout,
                            "max_concurrency": 1, "max_waiting": 64})
    qs = [(q, c["lang"]) for c in CONVS for q, _ in c["turns"]][:a.requests]
    sem = asyncio.Semaphore(a.concurrency)
    out = []

    async def run(q, lang):
        async with sem:
            try:
                out.append(await one(p, q, lang, a.narrate))
            except Exception as e:                       # noqa: BLE001 - recorded, not hidden
                out.append({"error": type(e).__name__})
    t0 = time.perf_counter()
    await asyncio.gather(*[run(q, l) for q, l in qs])
    wall = time.perf_counter() - t0
    ok = [x for x in out if "error" not in x]
    pct = lambda xs, q: sorted(xs)[min(len(xs) - 1, int(q * len(xs)))] if xs else None   # noqa: E731
    rep = {"requests": len(out), "errors": len(out) - len(ok), "wall_s": round(wall, 1),
           "interpret_p50_s": round(statistics.median([x["interpret_s"] for x in ok]), 2) if ok else None,
           "interpret_p90_s": round(pct([x["interpret_s"] for x in ok], .9), 2) if ok else None,
           "total_p50_s": round(statistics.median([x["total_s"] for x in ok]), 2) if ok else None,
           "total_p90_s": round(pct([x["total_s"] for x in ok], .9), 2) if ok else None,
           "gen_tokens_per_s_p50": round(statistics.median([x["gen_tps"] for x in ok]), 1) if ok else None,
           "prompt_tokens_p50": statistics.median([x["prompt_tokens"] or 0 for x in ok]) if ok else None,
           "completion_tokens_p50": statistics.median([x["completion_tokens"] or 0 for x in ok]) if ok else None}
    print(json.dumps(rep, indent=1))
    if a.json:
        Path(a.json).write_text(json.dumps({"summary": rep, "requests": out}, indent=1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8766/v1")
    ap.add_argument("--key-file")
    ap.add_argument("--requests", type=int, default=20)
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=90)
    ap.add_argument("--narrate", action="store_true")
    ap.add_argument("--json")
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
