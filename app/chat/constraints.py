"""Deterministic extraction of EXPLICIT constraints in a question (dates, ranges, relative periods,
cameras, review filters) - shared by the rules interpreter and by the check that any model output
preserves them. Anything that looks like a constraint but cannot be represented reliably becomes an
`issue`, so the Assistant asks instead of silently dropping or broadening it.

Language coverage: English, Russian, Uzbek (Latin)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.analytics.periods import MAX_DAYS

MONTHS = {}
for i, names in enumerate([
        ("january", "jan", "январ", "yanvar"), ("february", "feb", "феврал", "fevral"), ("march", "mar", "март", "mart"),
        ("april", "apr", "апрел", "aprel"), ("may", "ма", "may"), ("june", "jun", "июн", "iyun"),
        ("july", "jul", "июл", "iyul"), ("august", "aug", "август", "avgust"), ("september", "sep", "sept", "сентябр", "sentyabr"),
        ("october", "oct", "октябр", "oktyabr"), ("november", "nov", "ноябр", "noyabr"),
        ("december", "dec", "декабр", "dekabr")], start=1):
    for n in names:
        MONTHS.setdefault(n, i)
_MONTH_RE = ("september|sept|sep|january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|august|aug|"
             "october|oct|november|nov|december|dec|январ\\w*|феврал\\w*|март\\w*|апрел\\w*|ма[яй]|июн\\w*|июл\\w*|"
             "август\\w*|сентябр\\w*|октябр\\w*|ноябр\\w*|декабр\\w*|yanvar|fevral|mart|aprel|iyun|iyul|avgust|"
             "sentyabr|oktyabr|noyabr|dekabr")

REL = [  # (regex, kind) - order matters: longer phrases first
    (r"day before yesterday|позавчера|kecha(?:dan)? oldin|o'tgan kuni", "day_before"),
    (r"yesterday|вчера|вчерашн\w*|kecha(?:gi|-chi)?(?![a-z'])", "yesterday"),
    (r"today|this (?:morning|afternoon|evening)|сегодня|сегодняшн\w*|bugun\w*", "today"),
    (r"last week|previous week|прошл\w* недел\w*|o'tgan hafta\w*", "last_week"),
    (r"this week|эт\w* недел\w*|bu hafta\w*|shu hafta\w*", "this_week"),
    (r"this month|эт\w* месяц\w*|bu oy\w*|shu oy\w*", "this_month"),
]
PARTS = [(r"morning|утр\w*|ertalab\w*", "morning"), (r"afternoon|днём|днем|после обеда|tushdan keyin", "afternoon"),
         (r"evening|вечер\w*|kechqurun\w*", "evening"),
         (r"during work|working hours|work hours|рабоч\w* врем\w*|ish vaqt\w*", "work")]
LAST_N = r"(?:last|past|previous|последни[ехй]|за последни[ех]|oxirgi|so'nggi)\s+(\d{1,6})\s*(?:days?|дн\w*|день|kun\w*)"
RANGE_WORDS = r"(?:\bfrom\b|\bto\b|\btill\b|\buntil\b|\bthrough\b|\bbetween\b|\band\b|\s[-–—]\s|\.\.|\bс\b|\bпо\b|\bдо\b|dan\b|gacha\b|va\b)"
TIME_OF_DAY = (r"\b\d{1,2}:\d{2}\b|\b\d{1,2}\s?(?:am|pm)\b|\bat \d{1,2}\b|\bв \d{1,2} час|\bsoat \d{1,2}\b"
               r"|\b(?:between|from)\s+\d{1,2}\s+(?:and|to|till|until|-)\s+\d{1,2}\b(?!\s*(?:days?|дн|kun|" + _MONTH_RE + r"))"
               r"|\bс\s+\d{1,2}\s+до\s+\d{1,2}\b(?!\s*(?:дн|" + _MONTH_RE + r"))|(?<![\d-])\b\d{1,2}\s*(?:dan|-)\s*(?<![\d-])\d{1,2}\s*gacha\b")
# period words the report periods cannot represent (never replaced by "today")
UNSUPPORTED_PERIOD = (r"last month|previous month|past month|last year|this year|past year|quarter|прошл\w* месяц\w*|"
                      r"прошл\w* год\w*|этот год|в этом году|квартал|o'tgan oy|o'tgan yil|shu yil|bu yil|chorak")
CAMERA_LIKE = r"(?<![\w])((?:office|ofis|офис|cam|camera|kamera|камера|room|xona|zone|zona)[\s_-]?\d+[a-z]?)(?![\w])"


@dataclass
class Constraints:
    periods: list = field(default_factory=list)       # explicit periods in the order written
    cameras: list = field(default_factory=list)       # explicit known cameras (authorised list only)
    unknown_cameras: list = field(default_factory=list)
    review: str | None = None
    issues: list = field(default_factory=list)        # "unparsed_date" | "too_long" | "time_of_day" | "future" | "too_many_dates"

    @property
    def period(self):
        return self.periods[0] if self.periods else None


def normalize(question: str) -> str:
    q = question.lower().replace("ʻ", "'").replace("’", "'").replace("‘", "'").replace("`", "'").replace("ё", "е")
    return " " + " ".join(q.split()) + " "


def _dates(q: str, today: date) -> tuple[list, list]:
    """[(pos, date)] for ISO and written dates; issues for date-like text that cannot be parsed."""
    out, issues = [], []
    for m in re.finditer(r"(\d{4})-(\d{1,2})-(\d{1,2})", q):
        try:
            out.append((m.start(), date(int(m.group(1)), int(m.group(2)), int(m.group(3)))))
        except ValueError:
            issues.append("unparsed_date")
    for m in re.finditer(rf"(\d{{1,2}})(?:st|nd|rd|th|-|\s)?\s*(?:of\s+)?({_MONTH_RE})(?:\s+(\d{{4}}))?"
                         rf"|({_MONTH_RE})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?", q):
        day_s, mon_s, year_s = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(5), m.group(4), m.group(6))
        key = next((k for k in sorted(MONTHS, key=len, reverse=True) if mon_s.startswith(k)), None)
        if key is None or (mon_s in ("may", "ма") and not m.group(1) and not m.group(5)):
            continue
        try:
            d = date(int(year_s) if year_s else today.year, MONTHS[key], int(day_s))
        except ValueError:
            issues.append("unparsed_date")
            continue
        if not year_s and d > today:                   # "December 30" asked in January means last year
            d = date(d.year - 1, d.month, d.day)
        out.append((m.start(), d))
    # month name without a day ("in September") is not representable -> ask
    if not out and re.search(rf"(?<![\w])(?:{_MONTH_RE})(?![\w])", q) and not re.search(r"\bmay i\b|\bmay be\b", q):
        if not re.search(r"(?<![\w])ма[йя](?![\w])", q) or re.search(r"\d", q):
            issues.append("unparsed_date")
    out.sort()
    uniq = []
    for p, d in out:
        if not uniq or uniq[-1][1] != d or p - uniq[-1][0] > 12:
            uniq.append((p, d))
    return uniq, issues


def extract(question: str, cameras: list[str], today: date) -> Constraints:
    q = normalize(question)
    c = Constraints()
    # cameras: known ones by exact word; camera-like tokens that are not known -> unknown (never guessed)
    known = {x.lower(): x for x in cameras}
    for low, name in known.items():
        if re.search(rf"(?<![\w]){re.escape(low)}(?![\w])", q):
            c.cameras.append(name)
    for m in re.finditer(CAMERA_LIKE, q):
        tok = re.sub(r"[\s_-]", "", m.group(1))
        if tok not in {k.replace("_", "").replace("-", "") for k in known} and m.group(1) not in known:
            c.unknown_cameras.append(m.group(1))
    # review filters stated explicitly
    if re.search(r"false alarm|ложн\w* тревог|yolg'on signal", q):
        c.review = "false_alarm"
    elif re.search(r"unreviewed|not reviewed|непроверенн|не проверен|ko'rib chiqilmagan", q):
        c.review = "unreviewed"
    elif re.search(r"confirmed (?:incidents?|only)|only confirmed|подтвержденн\w* (?:инцидент|случа)|tasdiqlangan hodisa", q):
        c.review = "confirmed"
    if re.search(TIME_OF_DAY, q):
        c.issues.append("time_of_day")
    if re.search(UNSUPPORTED_PERIOD, q):
        c.issues.append("unsupported_period")
    part = next((p for rx, p in PARTS if re.search(rx, q)), None)
    dates, issues = _dates(q, today)
    c.issues += issues
    if len(dates) > 2:
        c.issues.append("too_many_dates")
    elif len(dates) == 2:
        between = q[dates[0][0]:dates[1][0]]
        if re.search(RANGE_WORDS, between) and not re.search(r"\bcompare\b|сравн|solishtir|taqqosla|\bvs\b|versus", q):
            a, b = sorted([dates[0][1], dates[1][1]])
            if (b - a).days + 1 > MAX_DAYS:
                c.issues.append("too_long")
            else:
                c.periods.append({"kind": "range", "start": a.isoformat(), "end": b.isoformat()})
        else:                                         # two separate dates (e.g. a comparison)
            c.periods += [{"kind": "date", "date": d.isoformat()} for _, d in dates]
    elif len(dates) == 1:
        c.periods.append({"kind": "date", "date": dates[0][1].isoformat()})
    m = re.search(LAST_N, q)
    if m:
        n = int(m.group(1))
        if not 1 <= n <= MAX_DAYS:
            c.issues.append("too_long")
        else:
            c.periods.append({"kind": "last_n_days", "n": n})
    hits = []
    for rx, kind in REL:
        for mm in re.finditer(rx, q):
            if kind == "yesterday" and q[mm.start():mm.start() + 9] == "kechqurun":
                continue
            if any(h[0] <= mm.start() < h[1] for h in hits):
                continue
            hits.append((mm.start(), mm.end(), kind))
    for _, _, kind in sorted(hits):
        p = {"kind": "date", "date": (today - timedelta(days=2)).isoformat()} if kind == "day_before" else {"kind": kind}
        if p not in c.periods:
            c.periods.append(p)
    if part:
        if not c.periods:
            c.periods.append({"kind": "today"})
        c.periods = [{**p, "part": part} for p in c.periods]
    for p in c.periods:
        d = p.get("date") or p.get("start")
        if d and date.fromisoformat(d) > today:
            c.issues.append("future")
    return c


def period_matches(given: dict | None, explicit: dict | None) -> bool:
    if explicit is None:
        return True
    if given is None:
        return False
    keys = ("kind", "date", "start", "end", "n", "part")
    return all(given.get(k) == explicit.get(k) for k in keys)
