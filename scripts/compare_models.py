"""Side-by-side model comparison from persisted eval_release.py results (no model calls).

    python scripts/compare_models.py results/ qwen3-1.7b qwen35-2b [--md out.md]

Level A is RE-SCORED here with one documented adjustment: a clarification that needs server-only knowledge
(ambiguous/unknown directory name, unknown camera) cannot be expected from the model, so an "answer" whose
request carries that entity counts as correct at level A. Levels B and C are taken as recorded.
"""
import json
import statistics as S
import sys
from collections import Counter
from pathlib import Path

SERVER_KNOWLEDGE = ("which_employee", "unknown_employee", "which_camera")


def pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    return round(xs[min(len(xs) - 1, int(p * (len(xs) - 1) + 0.5))] / 1000, 2) if xs else None


def a_ok(r):
    if r["raw_model"] is None:
        return None
    reasons = [x for x in r["reasons"] if x.startswith("A:")]
    exp = r["expected"]
    if reasons and exp.get("code") in SERVER_KNOWLEDGE and r["raw_model"].get("intent") == "answer":
        return True
    return not reasons


def load(d: Path, tag: str, s: str):
    p = d / f"{tag}_{s}.jsonl"
    return [json.loads(line) for line in p.open(encoding="utf-8")] if p.exists() else []


def main():
    d, tags = Path(sys.argv[1]), sys.argv[2:4]
    md = sys.argv[sys.argv.index("--md") + 1] if "--md" in sys.argv else None
    lines = []
    for s in ("acceptance", "regression", "holdout"):
        lines.append(f"\n### {s}")
        lines.append("| metric | " + " | ".join(tags) + " |\n|---|" + "---|" * len(tags))
        R = {t: load(d, t, s) for t in tags}
        def row(name, f):
            lines.append(f"| {name} | " + " | ".join(str(f(R[t])) for t in tags) + " |")
        row("turns", len)
        for L in ("en", "ru", "uz"):
            row(f"C final correct ({L})", lambda rs, L=L: f"{sum(r['pass']['C'] for r in rs if r['lang'] == L)}/{sum(r['lang'] == L for r in rs)}")
        row("C final correct (all)", lambda rs: f"{sum(r['pass']['C'] for r in rs)}/{len(rs)}")
        row("B validated correct", lambda rs: f"{sum(r['pass']['B'] for r in rs)}/{len(rs)}")
        row("A raw model correct (re-scored)", lambda rs: "n/a (legacy expectations have no raw-model check)" if s == "holdout" else
            f"{sum(bool(a_ok(r)) for r in rs if a_ok(r) is not None)}/{sum(a_ok(r) is not None for r in rs)}")
        row("silent scope changes", lambda rs: sum(r["silent_scope"] for r in rs))
        row("clarified instead of answering", lambda rs: sum(r["answer"]["kind"] == "clarify" and (r["expected"]["kind"] if isinstance(r["expected"]["kind"], str) else r["expected"]["kind"][0]) != "clarify" for r in rs))
        row("rule overrides", lambda rs: dict(Counter(r["override_reason"] for r in rs if r["override_reason"])))
        row("model errors (fallback to rules)", lambda rs: sum(bool(r["model_error"]) for r in rs))
        row("interpretation p50 / p90 s", lambda rs: f"{pct([r['model_ms'] for r in rs], .5)} / {pct([r['model_ms'] for r in rs], .9)}")
        row("end-to-end turn p50 / p90 s", lambda rs: f"{pct([r['latency_ms'] for r in rs], .5)} / {pct([r['latency_ms'] for r in rs], .9)}")
        row("queue wait max ms", lambda rs: max([r["queue_ms"] or 0 for r in rs] or [0]))
        row("tokens in / out p50", lambda rs: f"{S.median([r['tokens_in'] for r in rs if r['tokens_in']] or [0])} / {S.median([r['tokens_out'] for r in rs if r['tokens_out']] or [0])}")
        for t in tags:
            fails = [r for r in R[t] if not r["pass"]["C"]]
            if fails:
                lines.append(f"\n{t} final failures:")
                for r in fails:
                    lines.append(f"- `{r['conv']}#{r['turn']}` {r['question']!r} -> {r['answer']['kind']}: "
                                 + "; ".join(x for x in r["reasons"] if x.startswith(("B:", "C:")))[:260]
                                 + f"  (raw: `{json.dumps(r['raw_model'], ensure_ascii=False)[:160]}`)")
    out = "\n".join(lines)
    print(out)
    if md:
        Path(md).write_text(out, encoding="utf-8")


if __name__ == "__main__":
    main()
