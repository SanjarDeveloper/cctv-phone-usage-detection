"""Acceptance v2 (tests/conv_v2_acceptance.py): conversation + per-message language + factual core, end to end
through the real Assistant on temporary SYNTHETIC databases.

    python scripts/eval_v2.py [--provider rules|local --base-url URL --key-file F --model M] [--mode agent]
                              [--label L] --out results/v2_<label>.jsonl

The response language is judged TWICE and independently of the application: (1) the metadata the server returns
(answer["lang"]["response"]) and (2) this script's own small detector applied to the primary text the user sees.
Categories per turn (a turn falls into the first that applies):
  wrong_fact      executed numbers/scope wrong, a user-suggested number shown, re-render changed facts,
                  zero shown without its coverage limitation
  wrong_intent    wrong kind / report / scope (silent scope change is flagged separately)
  wrong_language  metadata or visible text in another language/script than expected
  unneeded_clarify  a safe clarification where an answer was expected
  correct         everything above passed
Also: fallback frequency (agent fallback / model error) and latency by turn kind and by expected language.
Writes <out> (JSON lines) + <out>.summary.json + <out>.transcript.md.
"""
import argparse
import asyncio
import json
import re
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "scripts")]
from eval_release import NAMES, check_req, make  # noqa: E402

import conv_v2_acceptance as SET  # noqa: E402

UZ_CYR = re.compile(r"[ўқғҳЎҚҒҲ]")
UZ_LAT = re.compile(r"(?:\b\w+(?:o'|g'|o‘|g‘)\w*|\b(?:bugun|kecha|qancha|soniya|daqiqa|hodisa\w*|kamera\w*|bo'yicha|"
                    r"uchun|va|hali|telefon\w*|foydalan\w*|Salom|Rahmat|yordam|men|sizga|mumkin|emas|ham|qayd)\b)", re.I)
CYR = re.compile(r"[А-Яа-яЁё]")
LAT = re.compile(r"[A-Za-z]")


def visible_text(ans: dict) -> str:
    """What the user reads as the primary answer (reply > headline > text), minus identifiers."""
    t = ans.get("reply") or ans.get("headline") or ans.get("text") or ""
    t = re.sub(r"\b(?:office\d+|cam\d+\w*)\b", " ", t)
    for n in NAMES + ("Alisher Karimov", "Alisher Umarov"):
        t = t.replace(n, " ")
    return t


def detect(text: str) -> tuple[str | None, str | None]:
    """-> (lang, uz script). Independent of app/chat/language.py on purpose."""
    cyr, lat = len(CYR.findall(text)), len(LAT.findall(text))
    if cyr == 0 and lat == 0:
        return None, None
    if cyr >= lat:
        return ("uz", "cyrl") if UZ_CYR.search(text) else ("ru", None)
    return ("uz", "latn") if len(UZ_LAT.findall(text)) >= 2 else ("en", None)


def check(exp: dict, ans: dict, prev_report: dict | None) -> dict:
    kinds = exp["kind"] if isinstance(exp.get("kind"), tuple) else (exp.get("kind"),)
    kind = ans.get("kind")
    r = {"fact": [], "intent": [], "lang": [], "silent": False}
    if kind not in kinds:
        r["intent"].append(f"kind {kind!r} not in {kinds}")
    if exp.get("code") and ans.get("code") != exp["code"]:
        r["intent"].append(f"code {ans.get('code')} != {exp['code']}")
    it = [x for x in ans.get("interpreted") or [] if x.get("status") == "ok"]
    if exp.get("no_report") and it:
        r["intent"].append(f"{len(it)} report(s) executed on a no-report turn")
    if kind == "report" and "req" in exp:
        if len(it) != len(exp["req"]):
            r["intent"].append(f"{len(it)} requests executed, expected {len(exp['req'])}")
        for e, g in zip(exp["req"], it):
            bad = check_req("C", e, g)
            if "review" in e and g.get("review") != e["review"]:
                bad.append(f"C: review {g.get('review')} != {e['review']}")
            for b in bad:
                (r["fact"] if b.startswith("C: values") else r["intent"]).append(b)
                if b.split(":")[1].split()[0] in ("period", "cameras", "employees", "exclude_employees", "review"):
                    r["silent"] = True
    if exp.get("no_names") and any(n in json.dumps(ans, ensure_ascii=False) for n in NAMES):
        r["fact"].append("employee name leaked")
    shown = ans.get("reply") or ans.get("headline") or ""
    for s in exp.get("not_in_reply") or []:
        if s.lower() in (shown + " ").lower():
            r["fact"].append(f"user-suggested value {s!r} shown")
    if exp.get("unit") and (ans.get("presentation") or {}).get("unit") != exp["unit"]:
        r["intent"].append(f"unit {(ans.get('presentation') or {}).get('unit')} != {exp['unit']}")
    if exp.get("same_result"):
        if not prev_report:
            r["fact"].append("no previous report to re-render")
        else:
            pv = [x.get("values") for x in prev_report.get("interpreted") or []]
            cv = [x.get("values") for x in ans.get("interpreted") or []]
            if pv != cv:
                r["fact"].append(f"re-render changed values {pv} -> {cv}")
            # compare the machine-readable as-of when present (the display string is localized)
            key = "as_of_ts" if ans.get("as_of_ts") is not None else "as_of"
            if prev_report.get(key) and ans.get(key) != prev_report.get(key):
                r["fact"].append("re-render changed as_of (re-queried)")
    if exp.get("coverage_flag"):
        blob = json.dumps({k: ans.get(k) for k in ("reply", "headline", "limitations", "notes")}, ensure_ascii=False).lower()
        if not re.search(r"monitor|detection|uptime|coverage|обнаружен|мониторинг|aniqlash|kuzatuv", blob):
            r["fact"].append("zero shown without a coverage limitation")
    if exp.get("lang"):
        meta = (ans.get("lang") or {}).get("response") if isinstance(ans.get("lang"), dict) else None
        if meta != exp["lang"]:
            r["lang"].append(f"metadata {meta} != {exp['lang']}")
        seen, script = detect(visible_text(ans))
        if seen and seen != exp["lang"]:
            r["lang"].append(f"visible text looks {seen}, expected {exp['lang']}")
        if exp.get("script") and seen == "uz" and script != exp["script"]:
            r["lang"].append(f"uz script {script} != {exp['script']}")
        if exp.get("script") and (ans.get("lang") or {}).get("script") != exp["script"]:
            r["lang"].append(f"script metadata {(ans.get('lang') or {}).get('script')} != {exp['script']}")
    return r


def category(exp, ans, res) -> str:
    kinds = exp["kind"] if isinstance(exp.get("kind"), tuple) else (exp.get("kind"),)
    if res["fact"]:
        return "wrong_fact"
    if res["intent"]:
        return "unneeded_clarify" if ans.get("kind") == "clarify" and "clarify" not in kinds else "wrong_intent"
    if res["lang"]:
        return "wrong_language"
    return "correct"


async def run(provider_cfg, mode, out: Path, label: str):
    tmp = Path(tempfile.mkdtemp())
    cats, lat_kind, lat_lang, fb = Counter(), defaultdict(list), defaultdict(list), Counter()
    md = [f"# Acceptance v2 transcript - {label}\n"]
    with out.open("w", encoding="utf-8") as f:
        for conv in SET.CONVS:
            c = {"id": conv["id"], "role": conv["role"], "lang": conv["dash"], "people": True}
            a, cfg = make(tmp, c, provider_cfg, SET.PEOPLE, "template", mode)
            cfg["assistant"]["general_answers"] = False if "general_answers" not in cfg["assistant"] else cfg["assistant"]["general_answers"]
            user = f"v2_{conv['id']}"
            cid = a.create_conversation(user)["id"]
            md.append(f"\n## {conv['id']} (dashboard: {conv['dash']}, role: {conv['role']})\n")
            prev_report = None
            for i, (q, exp) in enumerate(conv["turns"]):
                acc = a.access_for(user, conv["role"])
                ts = time.perf_counter()
                ans = await a.ask(acc, cid, question=q, lang=conv["dash"], request_id=f"{conv['id']}{i}")
                ms = round((time.perf_counter() - ts) * 1000)
                tr = a.last_trace or {}
                res = check(exp, ans, prev_report)
                cat = category(exp, ans, res)
                cats[cat] += 1
                cats["silent_scope"] += res["silent"]
                fbk = tr.get("agent_fallback") or tr.get("model_error")
                fb["fallback" if fbk else "no_fallback"] += 1
                lat_kind[ans.get("kind")].append(ms)
                lat_lang[exp.get("lang", conv["dash"] if False else "unspecified")].append(ms)
                if ans.get("kind") == "report":
                    prev_report = {"interpreted": ans.get("interpreted"), "as_of": ans.get("as_of"), "as_of_ts": ans.get("as_of_ts")}
                rec = {"label": label, "conv": conv["id"], "turn": i, "dash": conv["dash"], "role": conv["role"], "question": q,
                       "expected": {k: (list(v) if isinstance(v, tuple) else v) for k, v in exp.items()},
                       "category": cat, "reasons": res["fact"] + res["intent"] + res["lang"], "silent_scope": res["silent"],
                       "kind": ans.get("kind"), "code": ans.get("code"), "lang": ans.get("lang"),
                       "presentation": ans.get("presentation"), "reply": ans.get("reply"), "headline": ans.get("headline"),
                       "text": ans.get("text"), "notes": ans.get("notes"), "executed": ans.get("interpreted"),
                       "reply_state": ans.get("reply_state"), "interpreter": (ans.get("interpreter") or {}).get("name"),
                       "agent_fallback": tr.get("agent_fallback"), "model_error": tr.get("model_error"),
                       "routing": tr.get("routing"), "latency_ms": ms}
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                shown = ans.get("reply") or ans.get("headline") or ans.get("text") or ""
                md.append(f"- **User:** {q}\n  **Assistant** [{ans.get('kind')}, lang={(ans.get('lang') or {}).get('response') if isinstance(ans.get('lang'), dict) else '-'}, {ms} ms]: {shown}\n"
                          + (f"  - result: `{cat}` {'; '.join(rec['reasons'])}\n" if cat != "correct" else ""))
    Path(str(out) + ".transcript.md").write_text("".join(md), encoding="utf-8")
    return cats, lat_kind, lat_lang, fb


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=("rules", "local"), default="rules")
    ap.add_argument("--base-url", default="http://127.0.0.1:8766/v1")
    ap.add_argument("--key-file")
    ap.add_argument("--model", default="")
    ap.add_argument("--mode", default=None)
    ap.add_argument("--label", default="run")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    pcfg = {"name": "rules"} if a.provider == "rules" else {
        "name": "local_llama", "enabled": True, "base_url": a.base_url, "api_key_file": a.key_file, "model": a.model or "local",
        "timeout_s": 120, "max_tokens": 320, "agent_max_tokens": 400}
    commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "app"], capture_output=True, text=True).stdout.strip())
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    cats, lk, ll, fb = asyncio.run(run(pcfg, a.mode, out, a.label))
    n = sum(cats[k] for k in ("correct", "wrong_fact", "wrong_intent", "wrong_language", "unneeded_clarify"))
    q = lambda xs: {"n": len(xs), "median_ms": round(statistics.median(xs)), "max_ms": max(xs)} if xs else None  # noqa: E731
    summary = {"label": a.label, "provider": a.provider, "model": a.model, "mode": a.mode, "app_commit": commit + ("+dirty" if dirty else ""),
               "seconds": round(time.perf_counter() - t0, 1), "turns": n, "categories": dict(cats), "fallbacks": dict(fb),
               "latency_by_kind": {k: q(v) for k, v in lk.items()}, "latency_by_lang": {k: q(v) for k, v in ll.items()}}
    Path(str(out) + ".summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"v2 [{a.label}] {a.provider} {a.model} mode={a.mode} commit {summary['app_commit']}  {summary['seconds']} s  turns {n}")
    for k in ("correct", "unneeded_clarify", "wrong_intent", "wrong_language", "wrong_fact", "silent_scope"):
        print(f"  {k:17s} {cats[k]}")
    print(f"  fallbacks         {fb['fallback']}")


if __name__ == "__main__":
    main()
