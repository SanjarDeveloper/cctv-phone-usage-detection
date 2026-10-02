"""Shift and break evaluation engine."""
from __future__ import annotations

import json
import os
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.shifts.model import BreakInterval, Shift, ShiftSchedule


class ShiftEngine:
    def __init__(self, schedule: ShiftSchedule | None = None, storage_path: str = "data/shifts.json"):
        self.storage_path = Path(storage_path)
        if schedule is not None:
            self.schedule = schedule
        else:
            self.schedule = self._load()

    def _load(self) -> ShiftSchedule:
        if self.storage_path.exists():
            try:
                data = json.loads(self.storage_path.read_text(encoding="utf-8"))
                return ShiftSchedule.from_dict(data)
            except Exception:
                pass
        sched = ShiftSchedule.default()
        self._save(sched)
        return sched

    def _save(self, sched: ShiftSchedule | None = None):
        if sched is None:
            sched = self.schedule
        try:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            self.storage_path.write_text(json.dumps(sched.to_dict(), indent=2), encoding="utf-8")
        except OSError:
            pass

    def get_tz(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.schedule.timezone)
        except Exception:
            return ZoneInfo("Asia/Tashkent")

    def local_dt(self, ts: float | None = None) -> datetime:
        tz = self.get_tz()
        if ts is None:
            return datetime.now(tz)
        return datetime.fromtimestamp(ts, tz)

    def is_time_in_range(self, t: time, start: time, end: time, is_overnight: bool = False) -> bool:
        if not is_overnight:
            return start <= t <= end
        return t >= start or t <= end

    def current_shift(self, ts: float | None = None) -> Shift | None:
        dt = self.local_dt(ts)
        cur_time = dt.time()
        weekday = dt.weekday()

        for shift in self.schedule.shifts:
            if not shift.active:
                continue
            is_overnight = shift.is_overnight()
            
            # Check weekday
            # If overnight and cur_time < end_time, the shift actually started on previous day
            effective_weekday = weekday
            if is_overnight and cur_time <= shift.end_time():
                effective_weekday = (weekday - 1) % 7

            if effective_weekday not in shift.days_of_week:
                continue

            if self.is_time_in_range(cur_time, shift.start_time(), shift.end_time(), is_overnight):
                return shift

        return None

    def is_in_break(self, ts: float | None = None) -> tuple[bool, str | None]:
        """Returns (True, break_name) if current time is within a scheduled break (with grace buffer)."""
        shift = self.current_shift(ts)
        if shift is None:
            return False, None

        dt = self.local_dt(ts)
        cur_min_of_day = dt.hour * 60 + dt.minute + dt.second / 60.0

        for b in shift.breaks:
            st = b.start_time()
            et = b.end_time()
            b_start_min = st.hour * 60 + st.minute - b.grace_minutes
            b_end_min = et.hour * 60 + et.minute + b.grace_minutes

            if b_start_min <= cur_min_of_day <= b_end_min:
                return True, b.name

        return False, None

    def status(self, ts: float | None = None) -> dict[str, Any]:
        """Returns structured status of factory shift state."""
        dt = self.local_dt(ts)
        shift = self.current_shift(ts)
        if shift is None:
            return {
                "state": "off_shift",
                "shift": None,
                "break": None,
                "is_work_time": False,
                "local_time": dt.strftime("%Y-%m-%d %H:%M:%S"),
            }

        in_break, break_name = self.is_in_break(ts)
        return {
            "state": "break" if in_break else "working",
            "shift": shift.name,
            "shift_id": shift.id,
            "break": break_name,
            "is_work_time": not in_break,
            "local_time": dt.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def update_schedule(self, data: dict[str, Any]):
        sched = ShiftSchedule.from_dict(data)
        self.schedule = sched
        self._save(sched)
