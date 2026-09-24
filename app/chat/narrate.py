"""Grounded narration: the model writes the conversational sentence, the SERVER supplies every fact.

1. `build_facts` turns approved report results into a numbered list of facts {F1: "41 s", ...} using
   the same deterministic formatters as the evidence cards (plus comparison DIRECTION facts computed in
   code, e.g. "more" / "больше" / "ko'proq").
2. The model returns {"text": "... {F1} ... {F3} ..."}.
3. `validate` rejects the text unless: every placeholder exists; there are NO digits, camera names,
   person names, incident ids or month names outside placeholders; comparisons appear only through a
   direction fact; there are no causal claims or judgements about people; length and markup are bounded.
4. `render` substitutes the facts. On any failure the caller shows the deterministic report and says the
   conversational reply could not be verified - it never shows the unverified text.
"""
from __future__ import annotations

import re

from app.chat import responses as R

COMPARATIVE = (r"\b(?:more|less|fewer|higher|lower|greater|smaller|increase\w*|decrease\w*|rose|fell|"
               r"doubl\w*|tripl\w*|twice|same|equal|больше|меньше|выше|ниже|вырос\w*|снизил\w*|увеличил\w*|"
               r"уменьшил\w*|вдвое|столько же|одинаков\w*|ko'proq|kamroq|ko'paydi|kamaydi|oshdi|ikki baravar|bir xil)\b")
CAUSAL_JUDGEMENT = (r"\b(?:because|due to|caused|since they|lazy|laziness|unproductive|productiv\w*|slack\w*|"
                    r"discipline\w*|punish\w*|fire[ds]?|misconduct|motivat\w*|should be|must be|потому что|из-за|"
                    r"поэтому|ленив\w*|продуктив\w*|наказ\w*|уволь\w*|дисциплин\w*|мотивац\w*|sababli|chunki|"
                    r"dangasa\w*|jazo\w*|ishdan bo'shat\w*|intizom\w*|samarador\w*)\b")
PLACEHOLDER = re.compile(r"\{(F\d{1,2})\}")
DIRECTION = {"en": ("more", "less", "the same"), "ru": ("больше", "меньше", "столько же"),
             "uz": ("ko'proq", "kamroq", "bir xil")}


class Facts:
    def __init__(self):
        self.items: list[tuple[str, str, str]] = []           # (id, value, meaning)
        self.names: set = set()                               # literals that must never appear unplaced

    def add(self, value, meaning: str, name: bool = False) -> str:
        fid = f"F{len(self.items) + 1}"
        self.items.append((fid, str(value), meaning))
        if name:
            self.names.add(str(value))
        return fid

    def as_prompt(self) -> list[dict]:
        return [{"id": f, "meaning": m, "value_type": "name" if v in self.names else "value"} for f, v, m in self.items]

    def values(self) -> dict:
        return {f: v for f, v, _ in self.items}


def build_facts(results: list[dict], lang: str) -> Facts:
    """Facts from approved report outputs (the same numbers the evidence cards show)."""
    F = Facts()
    w = R.W[lang]
    for out in results:
        rep, tz = out.get("report"), out.get("timezone", "")
        res = out.get("result") or {}
        if out.get("period"):
            F.add(R.period_label(out["period"], lang, tz), "period of the report", name=True)
        cams = (out.get("cameras") or {}).get("included") or []
        if cams:
            F.add(", ".join(cams), "cameras included", name=True)
        emps = (out.get("filters") or {}).get("employees")
        if emps:
            F.add(", ".join(emps), "person filter (reviewed assignments only)", name=True)
        if rep == "usage_summary":
            F.add(R.fmt_dur(res.get("supported_s"), lang), "supported phone use (person-time)")
            F.add(R.n_inc(res.get("incidents", 0), lang), "number of incidents")
            if res.get("anyone_using_s") is not None:
                F.add(R.fmt_dur(res["anyone_using_s"], lang), "time anyone was using a phone")
        elif rep == "compare_usage":
            a, b = res["a"], res["b"]
            F.add(R.period_label(out["compare_period"], lang, tz), "the other period", name=True)
            F.add(R.fmt_dur(a["supported_s"], lang), "supported use in the first period")
            F.add(R.fmt_dur(b["supported_s"], lang), "supported use in the other period")
            d = res["delta_supported_s"]
            F.add(DIRECTION[lang][0 if d > 0 else 1 if d < 0 else 2], "first period compared with the other: direction")
            F.add(R.fmt_dur(abs(d), lang), "size of the difference")
        elif rep == "usage_ranking":
            rows = out.get("rows") or []
            by_count = out.get("ranking", {}).get("metric") == "incident_count"
            if out.get("insufficient_identity"):
                F.add(w["unassigned"], "no reviewed person assignments exist for this period", name=True)
            for i, r in enumerate(rows[:2]):
                F.add(r["label"], f"rank {i + 1} " + ("camera" if out["ranking"]["group_by"] == "camera" else "person"), name=True)
                F.add(str(r["incidents"]) if by_count else R.fmt_dur(r["supported_s"], lang), f"rank {i + 1} value")
            if out.get("unassigned") is not None and not out.get("insufficient_identity"):
                F.add(R.fmt_dur(out["unassigned"]["supported_s"], lang), "supported use not assigned to anyone")
        elif rep == "find_incidents":
            rows = out.get("rows") or []
            F.add(str(len(rows)), "incidents listed")
            if rows:
                F.add(f"#{rows[0]['key']}", "first incident in the list", name=True)
                F.add(R.fmt_dur(rows[0]["supported_s"], lang), "its supported use")
        elif rep == "notification_summary":
            by = res.get("by_state", {})
            F.add(str(res.get("alerts", 0)), "alerts sent")
            F.add(str(by.get("failed", 0) + by.get("partial", 0)), "alerts not delivered to every recipient")
        elif rep == "monitoring_coverage":
            mon = [v for v in (res.get("per_camera") or {}).values() if v["phone_monitoring"]]
            if mon:
                F.add(R.pct(min(v["monitored_share"] for v in mon), lang), "lowest share of the period with detection running")
        elif rep == "usage_trend":
            ser = res.get("series") or []
            if ser:
                peak = max(ser, key=lambda x: x["supported_s"])
                F.add(str(peak["bucket"]), "busiest time bucket", name=True)
                F.add(R.fmt_dur(peak["supported_s"], lang), "its supported use")
    return F


def validate(text: str, facts: Facts, forbidden_literals: set) -> str | None:
    """None if acceptable, else the reason (logged as a code, never shown)."""
    if not isinstance(text, str) or not text.strip():
        return "empty"
    if len(text) > 600 or re.search(r"[<>`]|\]\(|https?:", text):
        return "markup_or_length"
    ids = PLACEHOLDER.findall(text)
    known = facts.values()
    if any(i not in known for i in ids):
        return "unknown_placeholder"
    bare = PLACEHOLDER.sub(" ", text)
    low = bare.lower()
    for lit in forbidden_literals | facts.names:          # names first: "office2" is a name, not just a number
        if lit and len(lit) >= 3 and lit.lower() in low:
            return "name_outside_fact"
    if re.search(r"\d", bare):
        return "number_outside_fact"
    if re.search(COMPARATIVE, low):
        return "comparison_outside_fact"
    if re.search(CAUSAL_JUDGEMENT, low):
        return "cause_or_judgement"
    if re.search(r"\{[^}]*\}", bare):
        return "malformed_placeholder"
    if facts.items and not ids:
        return "no_facts_used"
    return None


def render(text: str, facts: Facts) -> str:
    vals = facts.values()
    return PLACEHOLDER.sub(lambda m: vals[m.group(1)], text).strip()


SYSTEM = """You write the reply of the Numenor phone-usage assistant, in {lang_name}, in 1-3 short, friendly sentences
that directly answer the user's question.

You receive FACTS, each with an id like F1. Every number, duration, percentage, date, period, camera name,
person name and incident number you mention MUST be written as its placeholder, e.g. {{F2}} - never as text.
Comparisons ("more", "less", "the same") may ONLY be expressed through the direction fact placeholder.
Do not explain causes, do not guess why anyone used a phone, and never judge people (productivity,
motivation, discipline, misconduct). Do not add facts that are not in the list. If the facts do not answer
the question, say briefly what the report shows instead.

Return JSON only: {{"text": "..."}}"""
LANG_NAME = {"en": "English", "ru": "Russian", "uz": "Uzbek (Latin script)"}
