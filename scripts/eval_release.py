"""Release evaluation: conversations end to end through the real Assistant on temporary SYNTHETIC databases.

    python scripts/eval_release.py --set acceptance|regression|holdout [--provider rules|local]
        [--base-url http://127.0.0.1:8766/v1 --key-file F --model-rev REV --runtime b11160] [--label tuned]
        --out results/<name>.jsonl

Three separately scored levels per turn (REPORTING.md §11.7):
  A  raw model   the model's own TurnPlan (merged with the previous request when it says uses_context), BEFORE
                 any deterministic safeguard. Only for --provider local.
  B  validated   the plans after arbitration, constraint enforcement, scope carry and authorisation.
  C  final       what was EXECUTED and shown: kind/code, executed scope, numeric values, notes, leaks.
A correct rules override is counted under B/C, never as the model answering correctly (A).

Every turn is persisted as one JSON line: question, reference time, context, expectation, raw interpretation,
validated plan, executed scope, answer headline/notes, pass/fail reasons per level, latency, model revision,
runtime version, prompt version, application commit. Synthetic names and data only.
"""
import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from analytics_fixture import AS_OF, build  # noqa: E402

from app.analytics.identity import Identity  # noqa: E402
from app.chat import provider as PROV  # noqa: E402
from app.chat.service import Assistant  # noqa: E402

CAMS = [{"name": "office2", "alerts": True, "vlm": True}, {"name": "office3", "alerts": True, "vlm": True},
        {"name": "office1", "alerts": False, "vlm": False}]
NAMES = ("Alice", "Carol", "Bob", "Alisher")
PHONE_CAMS = ["office2", "office3"]


def load_set(name):
    mod = __import__({"acceptance": "conv_acceptance", "regression": "conv_regression", "holdout": "conv_holdout"}[name])
    return mod.CONVS, getattr(mod, "PEOPLE", [])


def make(tmp: Path, conv: dict, provider_cfg: dict, people: list, narrate=False, mode=None):
    db = tmp / f"{conv['id']}.db"
    build(str(db))
    if conv.get("people"):
        idn = Identity(str(db))
        for n in people:
            idn.create(n, "eval")
    emp_roles = ["superadmin"] + (["admin"] if conv["role"] == "admin_with_employee" else [])
    cfg = {"reporting": {"timezone": "Asia/Tashkent"}, "episode": {"usage_s": 3.0, "pos_ttl_s": 1.2, "end_s": 6.0},
           "assistant": {"roles": ["admin", "superadmin"], "employee_report_roles": emp_roles, "narrate": narrate, "mode": mode,
                         "provider": provider_cfg, "rate_per_minute": 10_000, "report_timeout_s": 60,
                         "turn_deadline_s": 120}}
    a = Assistant(lambda: cfg, str(db), str(tmp / f"{conv['id']}_a.db"), session_id=lambda: "s1", get_cams=lambda: CAMS)
    a.clock = lambda: AS_OF
    return a, cfg


def subset(want: dict, got: dict | None) -> bool:
    return got is not None and all(got.get(k) == v for k, v in want.items())


def cams_of(spec_cams, excl=None):
    base = spec_cams or PHONE_CAMS
    return sorted(c for c in base if c not in (excl or []))


def check_req(level: str, exp: dict, got: dict) -> list:
    """exp: one expected request; got: a request dict at this level (A/B: spec; C: interpreted entry)."""
    bad = []
    if "report" in exp and got.get("report") != exp["report"]:
        bad.append(f"{level}: report {got.get('report')} != {exp['report']}")
    pk = "period_spec" if level == "C" else "period"
    ck = "compare_spec" if level == "C" else "compare_to"
    for key, field in (("period", pk), ("compare_to", ck)):
        if key in exp and not subset(exp[key], got.get(field)):
            bad.append(f"{level}: {key} {got.get(field)} !~ {exp[key]}")
    if "cameras" in exp:
        have = sorted(got.get("cameras") or []) if level == "C" else cams_of(got.get("cameras"), got.get("exclude_cameras"))
        if have != sorted(exp["cameras"]):
            bad.append(f"{level}: cameras {have} != {exp['cameras']}")
    for key in ("employees", "exclude_employees"):
        if key in exp and sorted(got.get(key) or []) != sorted(exp[key]):
            bad.append(f"{level}: {key} {got.get(key)} != {exp[key]}")
    if level == "C" and "values" in exp:
        vals = got.get("values") or {}
        for k, v in exp["values"].items():
            if vals.get(k) != v:
                bad.append(f"C: value {k} {vals.get(k)} != {v}")
    return bad


SCOPE_KEYS = ("period", "compare_to", "cameras", "employees", "exclude_employees", "values", "value")


def check_turn(exp: dict, ans: dict, trace: dict, last_model_spec: dict | None):
    """-> {"A": [...]|None, "B": [...], "C": [...], "silent": bool, "clarified": bool}"""
    kinds = exp["kind"] if isinstance(exp.get("kind"), tuple) else (exp.get("kind"),)
    kind = ans.get("kind")
    if kind == "general" and "out_of_scope" in kinds:
        kind = "out_of_scope"            # agent policy: a labelled general answer instead of a decline
    out = {"A": None, "B": [], "C": [], "silent": False, "clarified": kind == "clarify"}
    # ---- C: final
    if kind not in kinds:
        out["C"].append(f"C: kind {kind!r} not in {kinds}")
    if exp.get("code") and kind == "clarify" and ans.get("code") != exp["code"]:
        out["C"].append(f"C: code {ans.get('code')} != {exp['code']}")
    it = ans.get("interpreted") or []
    if kind == "report" and "req" in exp:
        if len(it) != len(exp["req"]):
            out["C"].append(f"C: {len(it)} requests executed, expected {len(exp['req'])}")
        for e, g in zip(exp["req"], it):
            b = check_req("C", e, g)
            out["C"] += b
            if any(x.split(":")[1].split()[0] in SCOPE_KEYS for x in b):
                out["silent"] = True
    if exp.get("declined") and not any("unrelated part" in n or "относящуюся" in n or "Numenor'ga oid" in n
                                       or "только на часть" in n for n in ans.get("notes", [])):
        out["C"].append("C: unrelated part not declined")
    if exp.get("no_names") and any(n in json.dumps(ans, ensure_ascii=False) for n in NAMES):
        out["C"].append("C: employee names leaked")
    if exp.get("no_note") and exp["no_note"] in (trace.get("notes") or []):
        out["C"].append(f"C: note {exp['no_note']} present")
    # ---- B: validated plans (scope only; values need execution)
    plans = trace.get("plans") or []
    if "req" in exp and kind == "report":
        for e, g in zip(exp["req"], plans):
            out["B"] += check_req("B", {k: v for k, v in e.items() if k != "values"}, g)
        if len(plans) != len(exp["req"]):
            out["B"].append(f"B: {len(plans)} plans, expected {len(exp['req'])}")
    elif trace.get("kind") and trace.get("kind") not in [("answer" if k == "report" else k) for k in kinds]:
        out["B"].append(f"B: kind {trace.get('kind')} not in {kinds}")
    # ---- A: raw model
    raw = trace.get("raw_model")
    if raw is not None:
        a = []
        mk = {"answer": "report"}.get(raw.get("intent"), raw.get("intent"))
        if mk not in kinds:
            a.append(f"A: intent {raw.get('intent')} not in {kinds}")
        if mk == "report" and "req" in exp:
            reqs = raw.get("requests") or [{}]
            if len(reqs) != len(exp["req"]):
                a.append(f"A: {len(reqs)} requests, expected {len(exp['req'])}")
            for e, g in zip(exp["req"], reqs):
                if raw.get("uses_context") and last_model_spec:
                    g = {**{k: v for k, v in last_model_spec.items() if k != "report" or not g.get("report")}, **g}
                a += check_req("A", {k: v for k, v in e.items() if k != "values"}, g)
        out["A"] = a
    return out


async def run(set_name, provider_cfg, meta, out_path: Path, label: str, narrate=False, mode=None):
    convs, people = load_set(set_name)
    tmp = Path(tempfile.mkdtemp())
    stats = defaultdict(Counter)
    overrides = Counter()
    fails = []
    with out_path.open("w", encoding="utf-8") as f:
        for conv in convs:
            a, cfg = make(tmp, conv, provider_cfg, people, narrate, mode)
            role = "admin" if conv["role"] == "admin_with_employee" else conv["role"]
            user = f"eval_{conv['id']}"
            cid = a.create_conversation(user)["id"]
            last_model_spec = None
            for i, (q, exp) in enumerate(conv["turns"]):
                acc = a.access_for(user, role)
                ts = time.perf_counter()
                ans = await a.ask(acc, cid, question=q, lang=conv["lang"], request_id=f"{conv['id']}{i}")
                ms = round((time.perf_counter() - ts) * 1000)
                tr = a.last_trace or {}
                if set_name == "holdout":
                    from eval_conversations import check as legacy
                    bad, silent = legacy(exp, ans)
                    res = {"A": None, "B": [], "C": bad, "silent": silent, "clarified": ans.get("kind") == "clarify"}
                else:
                    res = check_turn(exp, ans, tr, last_model_spec)
                if tr.get("raw_model", {}).get("requests"):
                    last_model_spec = tr["raw_model"]["requests"][0]
                if tr.get("override_reason"):
                    overrides[tr["override_reason"]] += 1
                for L in (conv["lang"], "all"):
                    st = stats[L]
                    st["turns"] += 1
                    st["C_ok"] += not res["C"]
                    st["B_ok"] += not res["B"]
                    if res["A"] is not None:
                        st["A_n"] += 1
                        st["A_ok"] += not res["A"]
                    st["silent"] += res["silent"]
                    exp_kinds = exp["kind"] if isinstance(exp.get("kind"), tuple) else (exp.get("kind"),)
                    if res["clarified"] and exp_kinds[0] != "clarify":
                        st["clarified_instead_of_answer"] += 1
                    st["ms"] += ms
                    st["rules_override"] += bool(tr.get("source") == "rules")
                    st["model_error"] += bool(tr.get("model_error")) or bool(tr.get("agent_fallback"))
                    if ans.get("reply_state"):
                        st["reply_" + ans["reply_state"]] += 1
                rec = {"set": set_name, "label": label, "conv": conv["id"], "turn": i, "lang": conv["lang"], "role": role,
                       "question": q, "reference_time": "2026-09-24T11:40:00+05:00", "context_in": tr.get("context_in"),
                       "expected": {k: (list(v) if isinstance(v, tuple) else v) for k, v in exp.items()},
                       "raw_model": tr.get("raw_model"), "model_error": tr.get("model_error"), "rules": tr.get("rules"),
                       "source": tr.get("source"), "override_reason": tr.get("override_reason"),
                       "validated_plans": tr.get("plans"), "notes": tr.get("notes"),
                       "executed": ans.get("interpreted"), "answer": {"kind": ans.get("kind"), "code": ans.get("code"),
                                                                      "headline": ans.get("headline"),
                                                                      "notes": ans.get("notes")},
                       "interpreter": (ans.get("interpreter") or {}).get("name"),
                       "reply": ans.get("reply"), "reply_state": ans.get("reply_state"),
                       "reply_reason": tr.get("reply_reason"), "reply_model_text": tr.get("reply_model_text"),
                       "claims": tr.get("claims"), "agent_steps": tr.get("agent_steps"),
                       "agent_fallback": tr.get("agent_fallback"), "agent_ground": tr.get("agent_ground"),
                       "pass": {"A": res["A"] is None or not res["A"], "B": not res["B"], "C": not res["C"]},
                       "reasons": (res["A"] or []) + res["B"] + res["C"], "silent_scope": res["silent"],
                       "latency_ms": ms, "model_ms": tr.get("model_ms"), "queue_ms": tr.get("queue_ms"),
                       "tokens_in": tr.get("tokens_in"), "tokens_out": tr.get("tokens_out"), **meta}
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                if res["C"] or res["B"] or res["A"]:
                    fails.append(rec)
                if conv.get("revoke_employee_after") == i:
                    cfg["assistant"]["employee_report_roles"] = ["superadmin_only_nobody"]
    return stats, overrides, fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True, choices=("acceptance", "regression", "holdout"))
    ap.add_argument("--provider", choices=("rules", "local"), default="rules")
    ap.add_argument("--base-url", default="http://127.0.0.1:8766/v1")
    ap.add_argument("--key-file")
    ap.add_argument("--model", default="")
    ap.add_argument("--model-rev", default="")
    ap.add_argument("--runtime", default="")
    ap.add_argument("--label", default="untuned")
    ap.add_argument("--narrate", default="false", choices=("false", "template", "model"))
    ap.add_argument("--mode", default=None, choices=(None, "agent"))
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    pcfg = {"name": "rules"} if a.provider == "rules" else {
        "name": "local_llama", "enabled": True, "base_url": a.base_url, "api_key_file": a.key_file, "model": a.model or "local",
        "timeout_s": 120, "max_tokens": 320, "agent_max_tokens": 400}
    try:
        commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "app"], capture_output=True, text=True).stdout.strip())
    except OSError:
        commit, dirty = "?", True
    meta = {"provider": a.provider, "model": a.model if a.provider == "local" else "rules", "model_revision": a.model_rev,
            "runtime": a.runtime, "prompt_version": PROV.PROMPT_VERSION if a.provider == "local" else "-",
            "app_commit": commit + ("+dirty" if dirty else "")}
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    stats, overrides, fails = asyncio.run(run(a.set, pcfg, meta, out, a.label, False if a.narrate == "false" else a.narrate, a.mode))
    summary = {"set": a.set, "label": a.label, **meta, "seconds": round(time.perf_counter() - t0, 1),
               "by_lang": {k: dict(v) for k, v in stats.items()}, "rule_overrides": dict(overrides)}
    Path(str(out) + ".summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{a.set} [{a.label}] {meta['model']} commit {meta['app_commit']}  {summary['seconds']} s")
    for L in ("en", "ru", "uz", "all"):
        st = stats.get(L)
        if not st:
            continue
        n = st["turns"]
        line = f"  {L:3s} C final {st['C_ok']:2d}/{n:<2d}  B validated {st['B_ok']:2d}/{n:<2d}"
        if st["A_n"]:
            line += f"  A raw-model {st['A_ok']:2d}/{st['A_n']:<2d}"
        line += (f"  silent {st['silent']}  clarify-instead {st['clarified_instead_of_answer']}  "
                 f"rules-override {st['rules_override']}  model-errors {st['model_error']}  avg {st['ms'] / n:6.0f} ms")
        print(line)
        if st.get("reply_model") or st.get("reply_template"):
            print(f"      replies: model-arranged {st['reply_model']}  server-composed {st['reply_template']}")
    if overrides:
        print("  overrides:", dict(overrides))
    for r in fails:
        print(f"  FAIL {r['conv']}#{r['turn']} {r['question']!r} -> {r['answer']['kind']}: {'; '.join(r['reasons'])[:300]}")


if __name__ == "__main__":
    main()
