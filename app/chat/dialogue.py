"""Dialogue acts and presentation preferences (REPORTING.md §11.11) - deterministic, no model call.

  act(task)           -> "reset" | "thanks" | "rerender" | None
      reset     "start over", "new conversation", "начнём заново", "boshidan boshlaymiz"   (clears report scope)
      thanks    "thanks", "спасибо", "rahmat"                                           (changes nothing)
      rerender  "repeat that", "translate it", "show that in hours", "повтори", "takrorla" - the SAME authorised
                result is rendered again (original as-of time), never re-queried; a new scope word makes it a
                normal follow-up instead
  presentation(task)  -> {"unit": "h" | "hm" | "min" | None, "short": bool}
Unit conversion and formatting stay server-side (responses.fmt_dur under responses.UNIT).
"""
from __future__ import annotations

import re

A = "['ʻʼ‘’]"
RESET = re.compile(r"^\s*(?:let'?s\s+)?(?:start\s+over|start\s+again|reset(?:\s+(?:the\s+)?(?:filters|context|conversation))?|"
                   r"new\s+(?:conversation|topic)|clear\s+(?:the\s+)?(?:filters|context)|forget\s+(?:that|everything)|"
                   r"начн[её]м\s+(?:сначала|заново)|начать\s+(?:сначала|заново)|давай\s+сначала|сброс\w*(?:\s+фильтр\w*)?|"
                   r"сначала|заново|boshidan\s+boshla\w*|qaytadan\s+boshla\w*|yangi\s+suhbat|filtrlarni\s+tozala\w*|"
                   r"бошидан\s+бошла\w*)\s*[.!]*\s*$", re.I)
THANKS = re.compile(r"^\s*(?:(?:ok(?:ay)?|great|good|perfect|хорошо|отлично|yaxshi|zo'r)[,!.\s]+)?"
                    r"(?:thanks?(?:\s+you)?(?:\s+very\s+much|\s+a\s+lot)?|thx|спасибо(?:\s+большое)?|благодарю|"
                    rf"rahmat|raxmat|katta\s+rahmat|tashakkur|раҳмат|рахмат|ташаккур)\s*[.!]*\s*$", re.I)
REF = r"(?:that|it|this|the\s+(?:same|last|previous)(?:\s+\w+)?|это|его|её|то\s+же|buni|shuni|uni|бу(?:ни)?)"
RERENDER = re.compile(
    rf"^\s*(?:please\s+|пожалуйста\s+|iltimos\s+)?(?:(?:repeat|say|show|give|translate|write|put|convert|express)\s+{REF}"
    rf"(?:\s+again)?|(?:повтори\w*|переведи\w*|покажи|напиши|переведи)\s+{REF}|{REF}\s+(?:again|ещё\s+раз)|"
    rf"(?:повтори\w*|takrorla\w*|такрорла\w*)|{REF}\s+(?:takrorla\w*|tarjima\s+qil\w*|ko{A}rsat\w*|yoz\w*))\b", re.I)
FILLER = (rf"\b(?:please|again|one\s+more\s+time|once\s+more|now|repeat|say|show|give|translate|write|put|convert|express|"
          rf"me|us|пожалуйста|ещё\s+раз|еще\s+раз|снова|повтори\w*|переведи\w*|покажи|напиши|iltimos|yana|qayta|"
          rf"takrorla\w*|tarjima\s+qil\w*|ko{A}rsat\w*|yoz\w*|такрорла\w*|кўрсат\w*)\b")
UNIT_HM = re.compile(rf"hours?\s+and\s+minutes|час\w*\s+и\s+минут\w*|soat\s+va\s+daqiqa\w*|h\s*:\s*mm", re.I)
UNIT_H = re.compile(rf"\bin\s+hours\b|\bas\s+hours\b|\bhow\s+many\s+(?:total\s+)?hours\b|\bв\s+часах\b|сколько\s+часов|"
                    rf"\bsoat(?:da|larda|ga)\b|\bnecha\s+soat\b|\bсоат(?:да|ларда)\b|\bнеча\s+соат\b", re.I)
UNIT_MIN = re.compile(r"\bin\s+minutes\b|\bhow\s+many\s+minutes\b|\bв\s+минутах\b|сколько\s+минут|\bdaqiqa(?:da|larda)\b|"
                      r"\bnecha\s+daqiqa\b|\bдақиқа(?:да|ларда)\b", re.I)
SHORT = re.compile(r"\bshort(?:\s+answer)?\b|\bbriefly\b|\bin\s+short\b|\bone\s+line\b|коротко|кратко|вкратце|qisqacha|"
                   r"qisqa\s+qilib|қисқача", re.I)
# a rerender request that also names new scope is a normal follow-up ("show that for office3", "повтори за вчера")
SCOPE_WORD = re.compile(r"\b(?:office\d+|cam\w*\d+|yesterday|today|week|month|вчера|сегодня|недел\w*|месяц\w*|kecha|bugun|"
                        r"hafta\w*|oy\w*|\d{4}-\d{2}-\d{2}|morning|evening|утр\w*|вечер\w*|ertalab|kechqurun)\b", re.I)


# "yes" to the ONE follow-up the assistant offered on the previous turn (the offer is stored as an executable spec)
YES = re.compile(r"^\s*(?:yes|yeah|yep|sure|ok(?:ay)?|please(?:\s+do)?|yes,?\s+please|go\s+ahead|да|давай|конечно|"
                 rf"ага|покажи|ha|xa|ha,?\s+iltimos|mayli|albatta|ko{A}rsat|ҳа|майли|албатта)\s*[.!]*\s*$", re.I)


def presentation(task: str) -> dict:
    t = task or ""
    unit = "hm" if UNIT_HM.search(t) else "h" if UNIT_H.search(t) else "min" if UNIT_MIN.search(t) else None
    return {"unit": unit, "short": bool(SHORT.search(t))}


def act(task: str, *, instruction_only: bool = False) -> str | None:
    """instruction_only: the message was ONLY a language instruction ("по-русски", "Answer in English")."""
    t = (task or "").strip()
    if instruction_only and not t:
        return "rerender"
    if RESET.match(t):
        return "reset"
    if THANKS.match(t):
        return "thanks"
    # re-render ONLY when nothing but a reference to the previous answer + presentation words is left:
    # "repeat that", "show that in hours", "повтори", "в часах" - but not "show that incident", "repeat for office3"
    p = presentation(t)
    bare = re.sub(rf"{UNIT_HM.pattern}|{UNIT_H.pattern}|{UNIT_MIN.pattern}|{SHORT.pattern}|{REF}|{FILLER}|[.,!?:;]",
                  " ", t, flags=re.I)
    if bare.strip() or SCOPE_WORD.search(t) or re.search(r"how\s+many|сколько|necha|неча", t, re.I):
        return None
    if RERENDER.search(t) or p["unit"] or p["short"]:
        return "rerender"
    return None
