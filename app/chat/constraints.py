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
    (r"yesterday|вчера|вчерашн\w*|kecha(?:gi\w*|-chi)?(?![a-z'])", "yesterday"),
    (r"today|this (?:morning|afternoon|evening)|сегодня|сегодняшн\w*|bugun\w*", "today"),
    (r"last week|previous week|прошл\w* недел\w*|o'tgan hafta\w*", "last_week"),
    (r"this week|эт\w* недел\w*|bu hafta\w*|shu hafta\w*", "this_week"),
    (r"this month|эт\w* месяц\w*|bu oy\w*|shu oy\w*", "this_month"),
]
PARTS = [(r"morning|утр\w*|ertalab\w*", "morning"), (r"afternoon|(?<!\w[ыие]м\s)(?<!\w[ыие]м\s\s)(?<!за\s)(?<!за\s\s)\b(?:днём|днем)\b|после обеда|tushdan keyin", "afternoon"),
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
    cameras: list = field(default_factory=list)       # explicit known cameras (authorised list only, aliases resolved)
    exclude_cameras: list = field(default_factory=list)
    unknown_cameras: list = field(default_factory=list)
    employees: list = field(default_factory=list)     # directory names mentioned (exact / unique token)
    employee_tokens: list = field(default_factory=list)   # person-like words NOT resolved (unknown or ambiguous)
    exclude_employees: list = field(default_factory=list)  # directory names the user EXCLUDED ("everyone except Alice")
    resets: list = field(default_factory=list)        # scope dimensions explicitly widened: "cameras" | "employees"
    review: str | None = None
    time_window: dict = field(default_factory=dict)   # {"from_time": "HH:MM", "to_time": "HH:MM"}
    temporal: bool = False                            # the question contains ANY time expression
    today: str | None = None                          # reference day (ISO) the relative periods were resolved against
    issues: list = field(default_factory=list)        # "unparsed_date" | "too_long" | "time_of_day" | "future" | ...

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


ALIAS_PREFIX = {"офис": "office", "ofis": "office", "камера": "cam", "kamera": "cam", "camera": "cam"}
EXCLUDE = r"(?:excluding|except(?: for)?|without|other than|apart from|not including|кроме|за исключением|без|исключая)"
EXCLUDE_AFTER = r"(?:dan tashqari|dan boshqa|siz(?![\w]))"
TEMPORAL = (r"\d|today|yesterday|tomorrow|week|month|year|day|morning|afternoon|evening|night|noon|hour|monday|tuesday|"
            r"wednesday|thursday|friday|saturday|sunday|now|recent|latest|сегодня|вчера|завтра|недел|месяц|год|дн|утр|"
            r"вечер|ноч|полдн|обед|час|понедельн|вторник|сред|четверг|пятниц|суббот|воскресен|сейчас|недавн|bugun|kecha|"
            r"ertaga|hafta|oy\b|yil|kun|ertalab|kechqurun|tush|soat|dushanba|seshanba|chorshanba|payshanba|juma|shanba|"
            r"yakshanba|hozir|oxirgi|so'nggi|" + _MONTH_RE)
PERSON_STOP = {"how", "what", "which", "who", "when", "show", "compare", "phone", "usage", "today", "yesterday", "the",
               "and", "office", "camera", "hi", "hello", "numenor", "please", "only", "was", "is", "did", "does", "for",
               "сколько", "кто", "покажи", "сравни", "сегодня", "вчера", "привет", "только", "bugun", "kecha", "kim",
               "salom", "faqat", "qancha", "telefon", "a", "i", "и", "а", "это", "bu", "iphone", "samsung", "telegram",
               "alerts", "incidents", "incident", "ignore", "list", "tell", "what's", "who's"}


def _norm_cam(tok: str) -> str:
    t = tok.lower()
    for k, v in ALIAS_PREFIX.items():
        if t.startswith(k):
            t = v + t[len(k):]
    return re.sub(r"[\s_\-.]", "", t)


def camera_mentions(q: str, cameras: list[str]) -> tuple[list, list, list]:
    """-> (known cameras in order, excluded known cameras, unknown camera-like tokens). Aliases such as
    'office 2', 'office-2', 'офис 2' resolve to 'office2' only when that normalised form is a real camera."""
    by_norm = {}
    for c in cameras:
        by_norm.setdefault(_norm_cam(c), []).append(c)
    found, excluded, unknown = [], [], []
    spans = []
    for c in cameras:                                       # exact names first
        for m in re.finditer(rf"(?<![\w]){re.escape(c.lower())}(?![\w])", q):
            spans.append((m.start(), m.end(), c))
    for m in re.finditer(CAMERA_LIKE, q):
        if any(a <= m.start() < b for a, b, _ in spans):
            continue
        norm = _norm_cam(m.group(1))
        hit = by_norm.get(norm)
        if hit and len(hit) == 1:
            spans.append((m.start(), m.end(), hit[0]))
        elif norm not in {_norm_cam(c) for c in cameras}:
            unknown.append(m.group(1).strip())
    for a, b, c in sorted(spans):
        before, after = q[max(0, a - 22):a], q[b:b + 18]
        if re.search(EXCLUDE + r"\s+(?:camera\s+|камер\w*\s+|kamera\s+)?$", before) or re.match(r"\s*" + EXCLUDE_AFTER, after):
            if c not in excluded:
                excluded.append(c)
        elif c not in found:
            found.append(c)
    return found, excluded, unknown


def time_window(q: str) -> tuple[dict, bool]:
    """Clock window inside a day -> ({from_time, to_time}, unrepresentable)."""
    hm = lambda h, m=0: f"{int(h):02d}:{int(m or 0):02d}"      # noqa: E731
    pm = lambda h, ap: (int(h) % 12 + (12 if ap == "pm" else 0)) if ap else int(h)   # noqa: E731
    w = {}
    if re.search(r"before (?:noon|midday|lunch|12(?::00)?(?!\d))|until (?:noon|midday)|in the morning hours|до (?:полудня|обеда|12(?::00)?\b)|"
                 r"tushgacha|tushdan oldin|soat 12 gacha", q):
        w["to_time"] = "12:00"
    if re.search(r"after (?:noon|midday|lunch)|после полудня|tushdan so'ng", q):
        w["from_time"] = "12:00"
    m = re.search(r"(?:between|from|с)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s+(?:and|to|till|until|до|-)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?(?!\s*(?:days?|дн|kun))", q) \
        or re.search(r"(?<![\d-])(?:soat\s+)?(\d{1,2})(?::(\d{2}))?()\s*(?:dan)\s+(\d{1,2})(?::(\d{2}))?()\s*gacha", q) \
        or re.search(r"(?<![\d:-])(\d{1,2}):(\d{2})()\s*[-–]\s*(\d{1,2}):(\d{2})()", q)
    if m and not re.search(r"\d{4}-\d{1,2}-\d{1,2}", q[m.start():m.end()]):
        h1, h2 = pm(m.group(1), m.group(3)), pm(m.group(4), m.group(6))
        if 0 <= h1 < h2 <= 24:
            w = {"from_time": hm(h1, m.group(2)), "to_time": hm(h2, m.group(5)) if h2 < 24 else "24:00"}
    m2 = re.search(r"(before|until|after|since|до|после)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?(?!\s*(?:days?|дн|kun|\d))", q)
    if m2 and not w:
        h = pm(m2.group(2), m2.group(4))
        if 0 <= h <= 24:
            w = {"to_time": hm(h, m2.group(3))} if m2.group(1) in ("before", "until", "до") else {"from_time": hm(h, m2.group(3))}
    unrep = bool(re.search(r"\bat \d{1,2}(?::\d{2})?\b|\bв \d{1,2} час|\bsoat \d{1,2}(?! dan)(?!:)", q)) and not w
    return w, unrep


def people_mentions(question: str, people: list[str]) -> tuple[list, list]:
    """-> (directory names mentioned exactly or by a unique token, unresolved person-like tokens).
    Never guesses: a token shared by several people is returned as unresolved (ambiguous)."""
    q = normalize(question)
    found, unresolved = [], []
    for name in people:                                     # full names first
        if re.search(rf"(?<![\w]){re.escape(name.lower())}(?![\w])", q):
            found.append(name)
    rest = q
    for name in found:
        rest = rest.replace(name.lower(), " ")
    tokens = {}
    for name in people:
        for tok in name.lower().split():
            if len(tok) >= 3:
                tokens.setdefault(tok, set()).add(name)
    for tok, names in tokens.items():
        if re.search(rf"(?<![\w]){re.escape(tok)}(?![\w'])", rest):
            if len(names) == 1:
                n = next(iter(names))
                if n not in found:
                    found.append(n)
            else:
                unresolved.append(tok)
    # capitalised words in the ORIGINAL text that look like a person and are not in the directory
    for m in re.finditer(r"(?:(?<=\bfor )|(?<=\bby )|(?<=\bdid )|(?<=\bdoes )|(?<=\bhas )|(?<=\bу )|(?<=\bдля ))([A-ZА-ЯЁ][\w'-]{2,})", question):
        w = m.group(1).lower()
        if w not in PERSON_STOP and w not in tokens and not any(w in f.lower() for f in found):
            unresolved.append(m.group(1))
    for m in re.finditer(r"(?:\b(?:except(?: for)?|excluding|other than|apart from|besides|кроме|за исключением|исключая)\s+"
                         r"([A-ZА-ЯЁ][\w-]{2,}))|(?:\b([A-Z][\w-]{2,})'?(?:dan tashqari|dan boshqa))", question):
        w = (m.group(1) or m.group(2))
        wl = w.lower()
        if wl not in PERSON_STOP and not re.search(CAMERA_LIKE, " " + wl + " ") and \
                not any(wl in f.lower() for f in found) and w not in unresolved:
            unresolved.append(w)
    return found, unresolved


# ---------------------------------------------------------------- relative weekdays
# Rules (REPORTING.md §11.4): "last/previous/past <weekday>", "в прошлый <день>", "o'tgan <kun>" and a bare
# "<weekday>" / "on <weekday>" mean the most recent occurrence STRICTLY BEFORE today, except that a bare
# weekday equal to today's weekday means today. "next/coming <weekday>" is in the future -> clarify.
WEEKDAYS = [  # (regex per language, weekday index Monday=0)
    (r"monday|понедельник\w*|(?<![\w'])dushanba\w*", 0), (r"tuesday|вторник\w*|(?<![\w'])seshanba\w*", 1),
    (r"wednesday|сред[аује]|среду|(?<![\w'])chorshanba\w*", 2), (r"thursday|четверг\w*|(?<![\w'])payshanba\w*", 3),
    (r"friday|пятниц\w*|(?<![\w'])juma\w*", 4), (r"saturday|суббот\w*|(?<![\w'])shanba\w*", 5),
    (r"sunday|воскресень\w*|(?<![\w'])yakshanba\w*", 6)]
WD_LAST = r"(?:last|previous|past|this past|прошл\w*|минувш\w*|o'tgan|oldingi)\s+$"
WD_NEXT = r"(?:next|coming|this coming|следующ\w*|будущ\w*|kelasi|keyingi)\s+$"
AGO = r"(\d{1,2})\s*(?:days?\s+ago|дн\w*\s+назад|kun\s+(?:oldin|avval))"


def weekday_dates(q: str, today: date) -> tuple[list, list]:
    """[(pos, end, date)] for weekday expressions; issues ("future") for next/coming weekdays."""
    out, issues = [], []
    for rx, wd in WEEKDAYS:
        for m in re.finditer(rf"(?<![\w]){rx}", q):
            before = q[max(0, m.start() - 16):m.start()]
            back = (today.weekday() - wd) % 7
            if re.search(WD_NEXT, before):
                issues.append("future")
                continue
            if re.search(WD_LAST, before):
                back = back or 7
            out.append((m.start(), m.end(), today - timedelta(days=back)))
    for m in re.finditer(AGO, q):
        n = int(m.group(1))
        if 1 <= n <= MAX_DAYS:
            out.append((m.start(), m.end(), today - timedelta(days=n)))
        else:
            issues.append("too_long")
    return sorted(out), issues


RESET_CAMERAS = r"all cameras|every camera|across all cameras|any camera|все камеры|всем камерам|всех камер|barcha kamera\w*|hamma kamera\w*"
RESET_PEOPLE = r"(?<![\w])(?:everyone|everybody|all employees|all staff|все сотрудники|всех сотрудников|всем сотрудникам|barcha xodim\w*|hamma xodim\w*)(?![\w])"


COMPARE_SPLIT_GUARD = re.compile(
    r"\b(?:compare\w*|vs\.?|versus|than|difference|change[ds]?|сравн\w*|чем|разниц\w*|изменил\w*|"
    r"solishtir\w*|taqqosla\w*|nisbatan|farq\w*|солиштир\w*|нисбатан|фарқ\w*)\b",
    re.I
)


def clauses(question: str) -> list[str]:
    """Split "A today and B yesterday" into clauses ONLY when every part carries its own period mention;
    "office2 and office3 today" stays one clause (the cameras share the period)."""
    if COMPARE_SPLIT_GUARD.search(question):
        return [question]
    parts = re.split(r"\s*(?:,\s*|\s)(?:and|а также|и|va|hamda|, а)\s+", question, flags=re.IGNORECASE)
    parts = [p for p in parts if p.strip()]
    if len(parts) < 2:
        return [question]
    per = [bool(_period_mention(normalize(p))) for p in parts]
    return parts if all(per) else [question]


def _period_mention(q: str) -> bool:
    return bool(re.search("|".join(rx for rx, _ in REL) + "|" + LAST_N + r"|\d{4}-\d{1,2}-\d{1,2}|" +
                          "|".join(rx for rx, _ in WEEKDAYS), q))


def has_temporal_cue(question: str) -> bool:
    return bool(re.search(TEMPORAL, normalize(question)))


def extract(question: str, cameras: list[str], today: date, people: list[str] | None = None) -> Constraints:
    q = normalize(question)
    c = Constraints(today=today.isoformat())
    # cameras: known ones by exact word; camera-like tokens that are not known -> unknown (never guessed)
    c.cameras, c.exclude_cameras, c.unknown_cameras = camera_mentions(q, cameras)
    if people:
        c.employees, c.employee_tokens = people_mentions(question, people)
    else:
        c.employees, c.employee_tokens = people_mentions(question, [])
    for name in list(c.employees):              # "everyone except Alice" / "кроме Alice" / "Alice'dan tashqari"
        for m in re.finditer(rf"(?<![\w]){re.escape(name.lower())}(?![\w])", q):
            before, after = q[max(0, m.start() - 26):m.start()], q[m.end():m.end() + 18]
            if re.search(EXCLUDE + r"\s+$", before) or re.match(r"\s*'?" + EXCLUDE_AFTER, after):
                c.employees.remove(name)
                c.exclude_employees.append(name)
                break
    if re.search(RESET_CAMERAS, q):
        c.resets.append("cameras")
    if re.search(RESET_PEOPLE, q) and not c.employees and not c.exclude_employees:
        c.resets.append("employees")
    c.temporal = has_temporal_cue(question)
    c.time_window, unrep_time = time_window(q)
    # review filters stated explicitly
    if re.search(r"false alarm|ложн\w* тревог|yolg'on signal", q):
        c.review = "false_alarm"
    elif re.search(r"unreviewed|not reviewed|непроверенн|не проверен|ko'rib chiqilmagan", q):
        c.review = "unreviewed"
    elif re.search(r"confirmed (?:incidents?|only)|only confirmed|подтвержденн\w* (?:инцидент|случа)|tasdiqlangan hodisa", q):
        c.review = "confirmed"
    if unrep_time or (re.search(TIME_OF_DAY, q) and not c.time_window):
        c.issues.append("time_of_day")
    if re.search(UNSUPPORTED_PERIOD, q):
        c.issues.append("unsupported_period")
    part_hits = sorted((m.start(), p) for rx, p in PARTS for m in re.finditer(rx, q))
    part = part_hits[0][1] if part_hits else None
    dates, issues = _dates(q, today)
    c.issues += issues
    wds, wissues = weekday_dates(q, today)
    c.issues += wissues
    dates = sorted(dates + [(p, d) for p, _, d in wds])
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
    rel_pos = []
    for pos, end, kind in sorted(hits):
        p = {"kind": "date", "date": (today - timedelta(days=2)).isoformat()} if kind == "day_before" else {"kind": kind}
        if p not in c.periods:
            c.periods.append(p)
            rel_pos.append((pos, end, len(c.periods) - 1))
    if part_hits:
        if not c.periods:
            c.periods.append({"kind": "today"})
            rel_pos.append((part_hits[0][0], part_hits[0][0], 0))
        distinct = {p for _, p in part_hits}
        if len(c.periods) > 1 and len(part_hits) >= 2 and rel_pos:
            # several parts: each attaches to the NEAREST period mention ("today afternoon ... yesterday morning")
            for ppos, pname in part_hits:
                pos, end, i = min(rel_pos, key=lambda r: min(abs(ppos - r[0]), abs(ppos - r[1])))
                c.periods[i] = {**c.periods[i], "part": pname}
        elif len(distinct) == 1:
            # one part word shared by an elliptical comparison ("this morning with yesterday('s)")
            c.periods = [{**p, "part": part} for p in c.periods]
    if c.time_window:
        if not c.periods:
            c.periods.append({"kind": "today"})
        c.periods = [{**p, **c.time_window} for p in c.periods]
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
    keys = ("kind", "date", "start", "end", "n", "part", "from_time", "to_time")
    return all(given.get(k) == explicit.get(k) for k in keys)
