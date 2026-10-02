"""Tests for factory shifts and break evaluations."""
from datetime import datetime
from zoneinfo import ZoneInfo

from app.shifts.engine import ShiftEngine
from app.shifts.model import BreakInterval, Shift, ShiftSchedule


def test_default_shift_and_breaks():
    tz = ZoneInfo("Asia/Tashkent")
    sched = ShiftSchedule.default()
    engine = ShiftEngine(sched, storage_path="/tmp/test_shifts.json")

    # Wednesday 10:30 -> working time in day_shift
    t_work = datetime(2026, 9, 30, 10, 30, tzinfo=tz).timestamp()
    st = engine.status(t_work)
    assert st["state"] == "working"
    assert st["is_work_time"] is True
    assert st["shift_id"] == "day_shift"
    assert st["break"] is None

    # Wednesday 12:30 -> lunch break
    t_lunch = datetime(2026, 9, 30, 12, 30, tzinfo=tz).timestamp()
    in_break, bname = engine.is_in_break(t_lunch)
    assert in_break is True
    assert bname == "Tushlik"
    st_lunch = engine.status(t_lunch)
    assert st_lunch["state"] == "break"
    assert st_lunch["is_work_time"] is False

    # Wednesday 11:59 (within 2 min grace of 12:00) -> counted as break
    t_grace = datetime(2026, 9, 30, 11, 59, tzinfo=tz).timestamp()
    in_break, _ = engine.is_in_break(t_grace)
    assert in_break is True

    # Wednesday 15:05 -> tea break
    t_tea = datetime(2026, 9, 30, 15, 5, tzinfo=tz).timestamp()
    in_break, bname = engine.is_in_break(t_tea)
    assert in_break is True
    assert bname == "Choy tanaffusi"

    # Wednesday 18:30 -> after shift
    t_after = datetime(2026, 9, 30, 18, 30, tzinfo=tz).timestamp()
    st_after = engine.status(t_after)
    assert st_after["state"] == "off_shift"
    assert st_after["is_work_time"] is False

    # Sunday 11:00 -> weekend (day 6 is not in 0..5)
    t_sun = datetime(2026, 10, 4, 11, 0, tzinfo=tz).timestamp()
    st_sun = engine.status(t_sun)
    assert st_sun["state"] == "off_shift"


def test_overnight_shift():
    tz = ZoneInfo("Asia/Tashkent")
    night_shift = Shift(
        id="night_shift",
        name="Tungi smena",
        start="21:00",
        end="06:00",
        days_of_week=[0, 1, 2, 3, 4],  # Mon..Fri nights
        breaks=[
            BreakInterval(name="Tungi tanaffus", start="02:00", end="03:00", grace_minutes=2),
        ],
    )
    sched = ShiftSchedule(timezone="Asia/Tashkent", shifts=[night_shift])
    engine = ShiftEngine(sched, storage_path="/tmp/test_night_shifts.json")

    # Monday 22:30 -> working in night shift
    t1 = datetime(2026, 9, 28, 22, 30, tzinfo=tz).timestamp()
    st1 = engine.status(t1)
    assert st1["state"] == "working"
    assert st1["shift_id"] == "night_shift"

    # Tuesday 02:30 -> night break (early morning after midnight)
    t2 = datetime(2026, 9, 29, 2, 30, tzinfo=tz).timestamp()
    st2 = engine.status(t2)
    assert st2["state"] == "break"
    assert st2["break"] == "Tungi tanaffus"

    # Tuesday 05:30 -> still working in night shift
    t3 = datetime(2026, 9, 29, 5, 30, tzinfo=tz).timestamp()
    st3 = engine.status(t3)
    assert st3["state"] == "working"


def test_schedule_serialization():
    sched = ShiftSchedule.default()
    d = sched.to_dict()
    assert d["timezone"] == "Asia/Tashkent"
    assert len(d["shifts"]) == 1

    loaded = ShiftSchedule.from_dict(d)
    assert loaded.timezone == "Asia/Tashkent"
    assert len(loaded.shifts) == 1
    assert loaded.shifts[0].breaks[0].name == "Tushlik"
