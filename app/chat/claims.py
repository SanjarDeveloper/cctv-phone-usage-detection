"""Typed claims: natural replies whose facts are written ONLY by the server (REPORTING.md §11.8).

Pipeline for one answer:
  1. `build_claims(records, lang)` turns each executed request (plan + report output + its rendered card)
     into typed claims. A claim binds subject, metric, period, camera scope, value and unit, and carries a
     complete, localized sentence rendered HERE from the same formatters as the evidence card. Relations
     (more/less/same, ranking order, ties, missing data, limitations) are computed in code, never by a model.
  2. The model (optional) only ARRANGES: it returns {"text": "..."} made of claim placeholders {C1}.. plus
     short connecting words. `validate` rejects any text that states something itself: digits, names,
     cameras, time words, units, comparisons, quantifiers, negations, causes/judgements, unknown or repeated
     claims, or a missing REQUIRED claim (the direct answer and every material limitation).
  3. `compose(claims)` is the deterministic reply used when the model is off, fails or is rejected - so the
     user always gets a natural reply and every fact in it is a server sentence.
No second model judges the first one; validation is deterministic.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.chat import responses as R


@dataclass
class Claim:
    id: str
    kind: str                     # headline | camera_split | top_camera | runner_up | unassigned | comparison | caveat
    text: str                     # complete localized sentence, rendered by the server
    required: bool = False
    fields: dict = field(default_factory=dict)   # the typed binding (subject, metric, period, cameras, value, unit)

    def prompt(self) -> dict:
        return {"id": self.id, "kind": self.kind, "required": self.required, "sentence": self.text}


# limitations that change what a number MEANS: they must be stated whenever present
MATERIAL = ("live_in_progress", "missing_durations", "interrupted", "boundary_ambiguous", "partial_period",
            "employee_exclusion_assigned_only", "employee_filter_assigned_only", "coverage")

S = {  # extra fact sentences; every value is formatted by the card formatters
    "camera_split": {"en": "By camera: {parts}.", "ru": "По камерам: {parts}.", "uz": "Kameralar bo'yicha: {parts}."},
    "top_camera": {"en": "Most of it was recorded on {cam} ({v}).", "ru": "Больше всего — на камере {cam} ({v}).",
                   "uz": "Eng ko'p telefon ishlatilgan kamera — {cam} ({v})."},
    "runner_up": {"en": "Next is {who} with {v}.", "ru": "Далее — {who}: {v}.", "uz": "Keyingisi — {who}: {v}."},
    "unassigned": {"en": "{v} is not assigned to anyone yet.", "ru": "{v} пока ни за кем не закреплено.",
                   "uz": "{v} hali hech kimga biriktirilmagan."},
    "cmp_more": {"en": "That is {d} more than {b}.", "ru": "Это на {d} больше, чем {b}.", "uz": "Bu {b} davriga nisbatan {d} ko'proq."},
    "cmp_less": {"en": "That is {d} less than {b}.", "ru": "Это на {d} меньше, чем {b}.", "uz": "Bu {b} davriga nisbatan {d} kamroq."},
    "cmp_same": {"en": "That is the same as {b}.", "ru": "Это столько же, сколько {b}.", "uz": "Bu {b} bilan bir xil."},
    # ONE caveat sentence for every material limitation (all of them can only make the real figure higher)
    "caveat": {"en": "Please note: {items}, so the true figure may be higher.",
               "ru": "Обратите внимание: {items}, поэтому реальная цифра может быть выше.",
               "uz": "E'tibor bering: {items}, shuning uchun haqiqiy ko'rsatkich yuqoriroq bo'lishi mumkin."},
    "and": {"en": " and ", "ru": " и ", "uz": " va "},
    "more_lims": {"en": " ({n} more in the details)", "ru": " (ещё {n} — в подробностях)", "uz": " (yana {n} tasi tafsilotlarda)"},
    # natural direct answer for a plain usage total (no person filter / exclusion / zero case)
    "sum_nat": {"en": "{lead}, Numenor has recorded {d} of supported phone use {where}, in {inc}.",
                "ru": "{lead} Numenor зафиксировал {d} подтверждённого использования телефона {where} ({inc}).",
                "uz": "{lead} {where} jami {n} ta hodisada {d} telefon ishlatilishi qayd etildi."},
    "so_far_today": {"en": "So far today ({w})", "ru": "Сегодня на данный момент ({w})", "uz": "Bugun hozirgacha ({w})"},
    "where_all": {"en": "across the monitored cameras", "ru": "по всем отслеживаемым камерам", "uz": "kuzatilayotgan kameralarda"},
    "where_cams": {"en": "on {c}", "ru": "на камере {c}", "uz": "{c} kamerasida"},
    "on_cams": {"en": "on {c}", "ru": "камера {c}", "uz": "{c} kamerasi"},
    "for_people": {"en": "for {p}", "ru": "сотрудник {p}", "uz": "{p} uchun"},
}
CAVEAT = {
    "live": {"en": ("{n} incident still in progress", "{n} incidents still in progress"),
             "ru": "ещё идут инциденты: {n}", "uz": "hali davom etayotgan hodisalar: {n}"},
    "no_time": {"en": ("{n} older incident without an exact duration", "{n} older incidents without an exact duration"),
                "ru": "инциденты без точной длительности: {n}", "uz": "aniq davomiyligi yo'q hodisalar: {n}"},
    "interrupted": {"en": ("{n} incident cut short by a restart", "{n} incidents cut short by a restart"),
                    "ru": "инциденты, прерванные перезапуском: {n}", "uz": "qayta ishga tushirish bilan uzilgan hodisalar: {n}"},
    "cov_unknown": {"en": "detection uptime unknown for {p} of the period", "ru": "время работы обнаружения неизвестно для {p} периода",
                    "uz": "davrning {p} qismida aniqlash ishlagani noma'lum"},
    "cov_low": {"en": "detection running for only {p} of the period", "ru": "обнаружение работало лишь {p} периода",
                "uz": "aniqlash davrning faqat {p} qismida ishlagan"},
}


def _caveat_item(key, lang, **kw):
    v = CAVEAT[key][lang]
    if isinstance(v, tuple):
        v = v[0 if kw.get("n") == 1 else 1]
    return v.format(**kw)


def _lower_first(s: str) -> str:
    return s[:1].lower() + s[1:] if s[:1].isupper() and not s[1:2].isupper() else s


def build_claims(records: list[dict], lang: str) -> list[Claim]:
    """records: [{"plan", "status", "result", "answer"}] of ONE turn, in request order (ok ones only)."""
    out: list[Claim] = []

    def add(kind, text, required=False, **fields):
        out.append(Claim(f"C{len(out) + 1}", kind, text.strip(), required, fields))

    for rec in records:
        if rec.get("status") != "ok" or not rec.get("result"):
            continue
        r, card = rec["result"], rec.get("answer") or {}
        rep, tz, res = r.get("report"), r.get("timezone", ""), r.get("result") or {}
        period = R.period_label(r["period"], lang, tz) if r.get("period") else None
        cams = (r.get("cameras") or {}).get("included") or []
        base = {"report": rep, "period": period, "cameras": cams,
                "employees": (r.get("filters") or {}).get("employees"),
                "exclude_employees": (r.get("filters") or {}).get("exclude_employees")}
        # 1. the direct answer = the card headline (same text the card shows), or - for a plain usage total -
        #    the same numbers in a natural sentence ("So far today, Numenor has recorded ...")
        nat = _natural_summary(r, rec, lang, cams)
        if nat:
            add("headline", nat, True, **base, metric="supported_s", value=res.get("supported_s"), unit="s",
                incidents=res.get("incidents"))
        elif card.get("headline"):
            head = card["headline"]
            already_scoped = any(head.lower().startswith(x) for x in (
                "bugun", "kecha", "ofisda", "eng ko'p", "eng uzun", "eng birinchi", "oxirgi",
                "сегодня", "вчера", "в офисе", "больше всего", "самый", "первое", "последнее",
                "today", "yesterday", "in the office", "the first", "the last", "the longest"
            ))
            if period and rep != "compare_usage" and not already_scoped:
                spec = (rec.get("plan").spec if rec.get("plan") is not None else {}) or {}
                scope = [period]
                if spec.get("cameras") or spec.get("exclude_cameras"):
                    scope.append(S["on_cams"][lang].format(c=", ".join(cams)))
                if base["employees"]:
                    scope.append(S["for_people"][lang].format(p=", ".join(base["employees"])))
                sep = ", " if re.match(r"^[^.:]{0,40}:", head) else ": "
                head = ", ".join(scope) + sep + _lower_first(head)
            add("headline", head, True, **base)
        # 2. extra typed facts
        if rep == "usage_summary":
            per = res.get("per_camera") or {}
            nz = {c: v for c, v in per.items() if v["supported_s"] > 0}
            if len(per) > 1 and len(nz) >= 1:
                top = max(nz.items(), key=lambda kv: kv[1]["supported_s"])
                tie = [c for c, v in nz.items() if v["supported_s"] == top[1]["supported_s"]]
                zero_cams = [c for c, v in per.items() if v["supported_s"] == 0]
                if len(nz) == 1 and zero_cams:
                    zero_str = ", ".join(zero_cams)
                    zero_msg = {"en": f"On {zero_str} no phone use was recorded.",
                                "ru": f"На {zero_str} использование телефона не зафиксировано.",
                                "uz": f"{zero_str} kamerasida telefon foydalanishi qayd etilmadi."}[lang]
                    add("top_camera", S["top_camera"][lang].format(cam=top[0], v=R.fmt_dur(top[1]["supported_s"], lang)) + " " + zero_msg,
                        **base, camera=top[0], metric="supported_s", value=top[1]["supported_s"], unit="s")
                elif len(tie) == 1:
                    add("top_camera", S["top_camera"][lang].format(cam=top[0], v=R.fmt_dur(top[1]["supported_s"], lang)),
                        **base, camera=top[0], metric="supported_s", value=top[1]["supported_s"], unit="s")
                parts = ", ".join(f"{c} {R.fmt_dur(v['supported_s'], lang)}" for c, v in per.items())
                if len(tie) == 1 and len(per) == 2:
                    parts = None
            if len(per) > 1 and len(nz) > 1 and parts:
                add("camera_split", S["camera_split"][lang].format(parts=parts), **base, metric="supported_s",
                    value={c: v["supported_s"] for c, v in per.items()}, unit="s")
            if res.get("unassigned") is not None and not res.get("excluded"):   # the exclusion headline says it
                add("unassigned", S["unassigned"][lang].format(v=R.fmt_dur(res["unassigned"]["supported_s"], lang)),
                    **base, metric="supported_s", value=res["unassigned"]["supported_s"], unit="s", subject="unassigned")
        elif rep == "compare_usage":
            d = res.get("delta_supported_s", 0.0)
            b = R.period_label(r["compare_period"], lang, tz)
            key = "cmp_more" if d > 0 else "cmp_less" if d < 0 else "cmp_same"
            add("comparison", S[key][lang].format(d=R.fmt_dur(abs(d), lang), b=_lower_first(b)),
                **base, metric="supported_s", value=d, unit="s", direction=key[4:], other_period=b)
        elif rep == "usage_ranking":
            rows = r.get("rows") or []
            by_count = (r.get("ranking") or {}).get("metric") == "incident_count"
            key = "incidents" if by_count else "supported_s"
            if len(rows) >= 2 and rows[1][key] > 0 and rows[1][key] != rows[0][key]:
                third_tie = len(rows) > 2 and rows[2][key] == rows[1][key]
                if not third_tie:
                    v = str(rows[1]["incidents"]) if by_count else R.fmt_dur(rows[1]["supported_s"], lang)
                    add("runner_up", S["runner_up"][lang].format(who=rows[1]["label"], v=v), **base, rank=2,
                        subject=rows[1]["label"], metric=key, value=rows[1][key])
            un = r.get("unassigned")
            if un is not None and not r.get("insufficient_identity") and un.get("supported_s", 0) > 0:
                add("unassigned", S["unassigned"][lang].format(v=R.fmt_dur(un["supported_s"], lang)), **base,
                    metric="supported_s", value=un["supported_s"], unit="s", subject="unassigned")
        # 3. material limitations -> ONE required caveat sentence (the card keeps the full list)
        comp, lim = res.get("completeness") or {}, set(r.get("limitations") or [])
        items = []
        if "live_in_progress" in lim and comp.get("live"):
            items.append(_caveat_item("live", lang, n=comp["live"]))
        no_time = (comp.get("missing", 0) if "missing_durations" in lim else 0) + \
                  (comp.get("ambiguous", 0) if "boundary_ambiguous" in lim else 0)
        if no_time:
            items.append(_caveat_item("no_time", lang, n=no_time))
        if "interrupted" in lim and comp.get("interrupted"):
            items.append(_caveat_item("interrupted", lang, n=comp["interrupted"]))
        cov = res.get("coverage") or {}
        zero_unmonitored = res.get("incidents") == 0 and cov and cov.get("monitored_share", 0) == 0
        if cov and not zero_unmonitored:                   # that headline already says detection did not run
            if cov.get("unknown_share", 0) > 0.05:
                items.insert(0, _caveat_item("cov_unknown", lang, p=R.pct(cov["unknown_share"], lang)))
            elif cov.get("monitored_share", 1) < 0.95:
                items.insert(0, _caveat_item("cov_low", lang, p=R.pct(cov["monitored_share"], lang)))
        if items:
            # the reply states ONE material limitation (the first above: coverage outranks the others because it
            # is the largest possible understatement); the card keeps the complete list
            text = S["caveat"][lang].format(items=items[0])
            if len(items) > 1:
                text = text.rstrip(".") + S["more_lims"][lang].format(n=len(items) - 1) + "."
            add("caveat", text, True, **base, codes=sorted(lim & set(MATERIAL)), coverage=bool(cov), listed=len(items))
    return out


def _natural_summary(r: dict, rec: dict, lang: str, cams: list) -> str | None:
    res = r.get("result") or {}
    if r.get("report") != "usage_summary" or not res.get("incidents") or r.get("_focus") == "incidents":
        return None
    if res.get("unassigned") is not None or (r.get("filters") or {}).get("employees"):
        return None                                             # person scope keeps the card's precise wording
    p, tz = r.get("period") or {}, r.get("timezone", "")
    spec = (rec.get("plan").spec if rec.get("plan") is not None else {}) or {}
    if p.get("kind") == "today" and p.get("partial") and p.get("windows") and not p.get("part"):
        a, b = p["windows"][0][0], p["windows"][-1][1]
        lead = S["so_far_today"][lang].format(w=f"{R.fmt_hm(a, tz)}–{R.fmt_hm(b, tz)}")
    else:
        lead = R.period_label(p, lang, tz)
        lead = lead + ("," if lang in ("ru", "uz") else "")
    where = S["where_cams"][lang].format(c=", ".join(cams)) if spec.get("cameras") or spec.get("exclude_cameras") \
        else S["where_all"][lang]
    n = res["incidents"]
    inc = R.n_inc(n, lang) if lang != "uz" else ""
    return S["sum_nat"][lang].format(lead=lead, d=R.fmt_dur(res["supported_s"], lang), where=where, inc=inc, n=n)


def compose(claims: list[Claim], max_optional: int = 4) -> str:
    """Deterministic natural reply: every direct answer, up to `max_optional` supporting facts, every required
    limitation - in that order. Used when the model is off, fails or is rejected."""
    heads = [c for c in claims if c.kind == "headline"]
    extra = [c for c in claims if c.kind in ("top_camera", "runner_up", "unassigned", "comparison")][:max_optional]
    lims = [c for c in claims if c.kind == "caveat"]
    return tidy(" ".join(c.text for c in heads + extra + lims))


# ---------------------------------------------------------------- constrained arrangement
# The model may only choose claim ids and these vetted connectors (each passes `validate` by construction,
# see tests/test_claims.py). Measured on 2026-09-25: with free text, Qwen3.5-2B copied or re-worded the
# claim sentences instead of using placeholders in 20 of 21 replies (all rejected).
CONNECTORS = {
    "en": ["Here is what I found.", "Also,", "In addition,", "For context,", "In short,", "Here are the details."],
    "ru": ["Вот что я нашёл.", "Кроме того,", "Также", "Для контекста:", "Коротко:", "Подробнее:"],
    "uz": ["Mana natijalar.", "Bundan tashqari,", "Shuningdek,", "Qisqacha:", "Batafsil:"],
}


def arrangement_schema(claims: list[Claim], lang: str) -> dict:
    """JSON schema (-> llama.cpp grammar) that admits ONLY this turn's claim ids and the vetted connectors."""
    return {"type": "object", "additionalProperties": False, "required": ["parts"],
            "properties": {"parts": {"type": "array", "minItems": 1, "maxItems": 12, "items": {"anyOf": [
                {"type": "object", "additionalProperties": False, "required": ["claim"],
                 "properties": {"claim": {"enum": [c.id for c in claims]}}},
                {"type": "object", "additionalProperties": False, "required": ["say"],
                 "properties": {"say": {"enum": CONNECTORS[lang]}}}]}}}}


def parts_to_text(parts: list, lang: str) -> str:
    """[{"claim": "C1"} | {"say": connector}] -> placeholder text (re-checked by `validate`)."""
    out = []
    for p in parts if isinstance(parts, list) else []:
        if isinstance(p, dict) and set(p) == {"claim"}:
            out.append("{%s}" % p["claim"])
        elif isinstance(p, dict) and set(p) == {"say"} and p["say"] in CONNECTORS[lang]:
            out.append(p["say"])
        else:
            return "<invalid part>"
    return " ".join(out)


def normalize_arrangement(text: str, lang: str) -> str:
    """Deterministic tidy-up of a grammar-constrained arrangement: a repeated claim keeps its first place,
    connectors after the last claim are dropped. Never adds or changes a fact."""
    seen, out = set(), []
    for tok in re.split(r"(\{C\d{1,2}\})", text):
        m = PH.fullmatch(tok.strip()) if tok.strip() else None
        if m:
            if m.group(1) in seen:
                continue
            seen.add(m.group(1))
        out.append(tok)
    s = "".join(out)
    last = max((m.end() for m in PH.finditer(s)), default=0)
    tail = s[last:].strip()
    if tail and tail in CONNECTORS[lang] or all(x.strip() in CONNECTORS[lang] for x in re.split(r"(?<=[.,:])\s+", tail) if x.strip()):
        s = s[:last]
    return re.sub(r"\s+", " ", s).strip()


def repair_required(text: str, claims: list[Claim]) -> str:
    """A model that left out a REQUIRED claim: the server adds it (answers first, caveat last). Only claim
    placeholders are added - never text."""
    have = set(PH.findall(text))
    heads = " ".join("{%s}" % c.id for c in claims if c.required and c.kind == "headline" and c.id not in have)
    tail = " ".join("{%s}" % c.id for c in claims if c.required and c.kind != "headline" and c.id not in have)
    return " ".join(x for x in (heads, text, tail) if x)


# ---------------------------------------------------------------- validation of a model arrangement
PH = re.compile(r"\{(C\d{1,2})\}")
FORBIDDEN = {  # outside placeholders the model may not STATE anything
    "comparison": r"\b(?:more|less|fewer|most|least|higher|lower|greater|smaller|bigger|increase\w*|decrease\w*|rose|fell|drop\w*|"
                  r"doubl\w*|twice|same|equal|top|first|second|last|больше|меньше|выше|ниже|вырос\w*|снизил\w*|вдвое|"
                  r"одинаков\w*|столько|первы\w*|втор\w*|последн\w*|ko'proq|kamroq|ko'p|kam|oshdi|kamaydi|bir xil|birinchi|"
                  r"ikkinchi|eng)\b",
    "quantity": r"\b(?:only|all|every|none|no one|nobody|nothing|several|many|few|some|about|around|almost|nearly|just|"
                r"total|whole|entire|half|always|never|often|rarely|только|все|всего|всех|никто|ничего|несколько|много|мало|"
                r"около|почти|целый|половин\w*|всегда|никогда|часто|faqat|hamma|barcha|hech|bir necha|ko'plab|taxminan|"
                r"deyarli|jami|butun|yarim|doim|hech qachon|tez-tez)\b",
    "negation": r"\b(?:not|no|n't|without|не|нет|без|emas|yo'q|siz)\b|n't\b",
    "time": r"\b(?:today|yesterday|tomorrow|morning|afternoon|evening|night|week\w*|month\w*|year\w*|day\w*|hour\w*|minute\w*|"
            r"second\w*|monday|tuesday|wednesday|thursday|friday|saturday|sunday|now|recent\w*|earlier|later|сегодня|вчера|"
            r"завтра|утр\w*|днём|вечер\w*|ноч\w*|недел\w*|месяц\w*|год\w*|дн\w*|час\w*|минут\w*|секунд\w*|сейчас|недавн\w*|"
            r"bugun|kecha|ertaga|ertalab|kechqurun|tun|hafta\w*|oy|yil|kun\w*|soat|daqiqa|soniya|hozir)\b",
    "cause_or_judgement": r"\b(?:because|due|caused?|reason|so that|therefore|lazy|laziness|productiv\w*|unproductive|slack\w*|"
                          r"disciplin\w*|punish\w*|fire[ds]?|misconduct|motivat\w*|should|must|потому|из-за|поэтому|причин\w*|"
                          r"ленив\w*|продуктив\w*|наказ\w*|уволь\w*|дисциплин\w*|мотивац\w*|должн\w*|sababli|chunki|sabab\w*|"
                          r"dangasa\w*|jazo\w*|intizom\w*|samarador\w*|kerak)\b",
    "unit": r"%|\b(?:sec|secs|min|mins|hrs?|percent|процент\w*|сек|мин|foiz)\b",
}
MAX_FREE_WORDS = 24


def validate(text: str, claims: list[Claim], forbidden_literals: set) -> str | None:
    """None when the arrangement states nothing itself and keeps every required claim, else a reason code."""
    if not isinstance(text, str) or not text.strip():
        return "empty"
    if len(text) > 700 or re.search(r"[<>`*_#\[\]|]|https?:|\n\s*\n", text):
        return "markup_or_length"
    ids = PH.findall(text)
    known = {c.id for c in claims}
    if any(i not in known for i in ids):
        return "unknown_claim"
    if len(ids) != len(set(ids)):
        return "repeated_claim"
    missing = [c.id for c in claims if c.required and c.id not in ids]
    if missing:
        return "required_claim_missing"
    bare = PH.sub(" ", text)
    if re.search(r"\{|\}", bare):
        return "malformed_placeholder"
    low = " " + bare.lower().replace("’", "'") + " "
    for lit in forbidden_literals:
        if lit and len(lit) >= 3 and re.search(rf"(?<![\w]){re.escape(lit.lower())}(?![\w])", low):
            return "name_outside_claim"
    if re.search(r"\d", bare):
        return "number_outside_claim"
    for why, rx in FORBIDDEN.items():
        if re.search(rx, low):
            return why + "_outside_claim"
    if len(re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", bare)) > MAX_FREE_WORDS:
        return "too_much_free_text"
    return None


def render(text: str, claims: list[Claim]) -> str:
    by = {c.id: c.text for c in claims}

    def sub(m):
        s = by[m.group(1)]
        before = text[:m.start()].rstrip()
        return _lower_first(s) if before.endswith((",", ":")) else s    # "Also, today (...)"
    return tidy(PH.sub(sub, text))


def tidy(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\.\s*\.", ".", s)
    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    s = re.sub(r"([.!?])\s+([a-zа-яё'])", lambda m: m.group(1) + " " + m.group(2).upper(), s)
    return s[:1].upper() + s[1:] if s else s


SYSTEM = """You arrange the reply of the Numenor phone-usage assistant in {lang_name}.

You receive the user's question and CLAIMS: complete, verified sentences with ids (C1, C2, ...). You cannot
write sentences yourself. Build the reply as a list of parts; each part is either {{"claim": "<id>"}} or
{{"say": "<one of the allowed connectors>"}}.

- Put the claim that answers the question first; you may start with a connector such as "Here is what I found.".
- Include EVERY claim with required=true exactly once. Add an optional claim only if it helps the answer.
- Keep it short: at most 6 parts.

Return JSON only: {{"parts": [...]}}"""
LANG_NAME = {"en": "English", "ru": "Russian", "uz": "Uzbek (Latin script)"}
