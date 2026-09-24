"""Reporting periods resolved in backend code, in one explicit timezone, at one fixed `as_of`.

A resolved period is a list of half-open wall-clock windows [start, end) (epoch seconds). Multi-day
periods with a day part ("mornings of last week") are several windows. Nothing here reads the clock:
callers pass `as_of`, so one answer uses one consistent snapshot.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone, tzinfo

MAX_DAYS = 92                 # longest period a report may cover

DEFAULT_DAY_PARTS = {"morning": ("06:00", "12:00"), "afternoon": ("12:00", "18:00"),
                     "evening": ("18:00", "24:00")}
PERIOD_KINDS = ("today", "yesterday", "date", "range", "last_n_days", "this_week", "last_week", "this_month")
PARTS = ("morning", "afternoon", "evening", "work")


class PeriodError(ValueError):
    """The request is valid in shape but cannot be resolved (e.g. 'during work' without a schedule)."""

    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


def get_tz(name: str) -> tzinfo:
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        if name == "Asia/Tashkent":                   # fixed UTC+5, no DST: safe fallback without tzdata
            return timezone(timedelta(hours=5), "Asia/Tashkent")
        raise PeriodError("bad_timezone", f"unknown timezone {name!r}")


@dataclass
class Period:
    kind: str
    label: str                                     # canonical, language-neutral description
    windows: list = field(default_factory=list)    # [(start, end)] epoch seconds, half-open, clipped at as_of
    full_windows: list = field(default_factory=list)   # the same windows before clipping at as_of
    days: list = field(default_factory=list)       # ISO dates covered
    part: str | None = None
    partial: bool = False                          # clipped at as_of (the period is still running)
    tz: str = ""
    from_time: str | None = None
    to_time: str | None = None

    @property
    def start(self) -> float:
        return self.windows[0][0] if self.windows else 0.0

    @property
    def end(self) -> float:
        return self.windows[-1][1] if self.windows else 0.0

    @property
    def seconds(self) -> float:
        return sum(b - a for a, b in self.windows)

    def as_dict(self) -> dict:
        return {"kind": self.kind, "label": self.label, "part": self.part, "partial": self.partial,
                "from_time": self.from_time, "to_time": self.to_time,
                "timezone": self.tz, "days": self.days, "start": self.start, "end": self.end,
                "windows": [[round(a, 3), round(b, 3)] for a, b in self.windows]}


def _hm(s: str) -> dtime | None:
    if s in ("24:00", "24:0"):
        return None                                # end of day
    h, m = s.split(":")
    return dtime(int(h), int(m))


def _at(d: date, hm: str, tz) -> float:
    t = _hm(hm)
    if t is None:
        return datetime.combine(d + timedelta(days=1), dtime(0, 0), tz).timestamp()
    return datetime.combine(d, t, tz).timestamp()


def _day_windows(d: date, part: str | None, tz, day_parts: dict, work: dict | None) -> list:
    if part is None:
        return [(_at(d, "00:00", tz), _at(d, "24:00", tz))]
    if part == "work":
        if not work:
            raise PeriodError("no_work_schedule", "No working hours are configured, so 'during work' cannot be "
                                                  "calculated. Ask for a whole day or a part of day instead.")
        if d.weekday() not in work.get("days", [0, 1, 2, 3, 4]):
            return []
        return [(_at(d, work["start"], tz), _at(d, work["end"], tz))]
    a, b = day_parts[part]
    return [(_at(d, a, tz), _at(d, b, tz))]


def resolve(spec: dict, as_of: float, tz_name: str = "Asia/Tashkent", day_parts: dict | None = None,
            work: dict | None = None) -> Period:
    """spec: {kind, date?, start?, end?, n?, part?}. Dates are local ISO dates (YYYY-MM-DD)."""
    tz = get_tz(tz_name)
    day_parts = day_parts or DEFAULT_DAY_PARTS
    kind, part = spec.get("kind", "today"), spec.get("part")
    if kind not in PERIOD_KINDS:
        raise PeriodError("bad_period", f"unsupported period {kind!r}")
    if part is not None and part not in PARTS:
        raise PeriodError("bad_part", f"unsupported part of day {part!r}")
    today = datetime.fromtimestamp(as_of, tz).date()

    def pdate(s):
        try:
            return date.fromisoformat(str(s))
        except (TypeError, ValueError):
            raise PeriodError("bad_date", f"invalid date {s!r}")

    if kind == "today":
        days, label = [today], "today"
    elif kind == "yesterday":
        days, label = [today - timedelta(days=1)], "yesterday"
    elif kind == "date":
        d = pdate(spec.get("date"))
        days, label = [d], d.isoformat()
    elif kind == "range":
        a, b = pdate(spec.get("start")), pdate(spec.get("end"))
        if b < a:
            a, b = b, a
        if (b - a).days + 1 > MAX_DAYS:                # validate BEFORE allocating the day list
            raise PeriodError("too_long", f"at most {MAX_DAYS} days")
        if b > today:
            raise PeriodError("future", "that period has not ended yet")
        days = [a + timedelta(days=i) for i in range((b - a).days + 1)]
        label = f"{a.isoformat()}..{b.isoformat()}"
    elif kind == "last_n_days":
        n = int(spec.get("n") or 7)
        if not 1 <= n <= MAX_DAYS:
            raise PeriodError("too_long", f"at most {MAX_DAYS} days")
        days = [today - timedelta(days=i) for i in range(n - 1, -1, -1)]
        label = f"last_{n}_days"
    elif kind == "this_week":
        mon = today - timedelta(days=today.weekday())
        days, label = [mon + timedelta(days=i) for i in range(today.weekday() + 1)], "this_week"
    elif kind == "last_week":
        mon = today - timedelta(days=today.weekday() + 7)
        days, label = [mon + timedelta(days=i) for i in range(7)], "last_week"
    else:  # this_month
        days, label = [today.replace(day=1) + timedelta(days=i) for i in range(today.day)], "this_month"
    if len(days) > MAX_DAYS:
        raise PeriodError("too_long", f"at most {MAX_DAYS} days")
    if days and days[0] > today:
        raise PeriodError("future", "that period has not started yet")
    full = [w for d in days for w in _day_windows(d, part, tz, day_parts, work)]
    ft, tt = spec.get("from_time"), spec.get("to_time")
    if ft or tt:                                   # a clock window inside every day ("before noon", "9-11")
        if ft and tt and _at(date(2000, 1, 3), ft, timezone.utc) >= _at(date(2000, 1, 3), tt, timezone.utc):
            raise PeriodError("bad_time_window", "the start time must be before the end time")
        cut = []
        for a, b in full:
            d = datetime.fromtimestamp(a, tz).date()
            lo = _at(d, ft, tz) if ft else a
            hi = _at(d, tt, tz) if tt else b
            if min(b, hi) > max(a, lo):
                cut.append((max(a, lo), min(b, hi)))
        full = cut
        if not full:
            raise PeriodError("empty_window", "that time window is outside the selected part of the day")
    wins, partial = [], False
    for a, b in full:
        if a >= as_of:
            partial = True
            continue
        if b > as_of:
            partial = True
            b = as_of
        wins.append((a, b))
    if full and not wins:
        # the whole requested window is still ahead ("this afternoon" asked at 11:40): not a zero
        raise PeriodError("future", "that period has not started yet")
    if part:
        label += f":{part}"
    if ft or tt:
        label += f"@{ft or '00:00'}-{tt or '24:00'}"
    return Period(kind, label, _merge(wins), _merge(full), [d.isoformat() for d in days], part, partial, tz_name, ft, tt)


def _merge(wins: list) -> list:
    """Adjacent windows (whole consecutive days) become one: same seconds, far fewer clip operations."""
    out = []
    for a, b in wins:
        if out and abs(out[-1][1] - a) < 1e-6:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def equivalent_elapsed(ref: Period, other: Period, as_of: float) -> Period:
    """Clip `other` so it covers the same elapsed part of each window as a still-running `ref`
    ("today until 11:40" vs "yesterday until 11:40"). Returns `other` unchanged if ref is complete."""
    if not ref.partial or not ref.full_windows:
        return other
    a0, b0 = ref.full_windows[-1]
    if not a0 <= as_of < b0:
        return other
    offset = as_of - a0
    wins = [(a, min(b, a + offset)) for a, b in other.windows]
    return Period(other.kind, other.label + "@same_elapsed", [w for w in wins if w[1] > w[0]], other.full_windows,
                  other.days, other.part, True, other.tz)


def clip(a: float, b: float, windows: list) -> float:
    """Seconds of [a, b) inside the windows."""
    return sum(max(0.0, min(b, y) - max(a, x)) for x, y in windows)


def within(t: float, windows: list) -> bool:
    return any(x <= t < y for x, y in windows)


def union_seconds(intervals: list, windows: list) -> float:
    """Length of the union of intervals, restricted to the windows (no double counting)."""
    iv = sorted((max(a, x), min(b, y)) for a, b in intervals for x, y in windows if min(b, y) > max(a, x))
    total, cur_a, cur_b = 0.0, None, None
    for a, b in iv:
        if cur_b is None or a > cur_b:
            if cur_b is not None:
                total += cur_b - cur_a
            cur_a, cur_b = a, b
        else:
            cur_b = max(cur_b, b)
    if cur_b is not None:
        total += cur_b - cur_a
    return total


def local_iso(t: float, tz_name: str) -> str:
    return datetime.fromtimestamp(t, get_tz(tz_name)).isoformat(timespec="seconds")


def local_day(t: float, tz_name: str) -> str:
    return datetime.fromtimestamp(t, get_tz(tz_name)).date().isoformat()


def local_hour(t: float, tz_name: str) -> int:
    return datetime.fromtimestamp(t, get_tz(tz_name)).hour
