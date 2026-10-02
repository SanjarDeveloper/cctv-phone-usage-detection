"""Shift and break models for factory scheduling."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, time
from typing import Any


@dataclass
class BreakInterval:
    name: str
    start: str  # "HH:MM" 24h format, e.g. "12:00"
    end: str  # "HH:MM" 24h format, e.g. "13:00"
    grace_minutes: int = 1  # tolerance buffer around break boundaries

    def start_time(self) -> time:
        h, m = (int(x) for x in self.start.split(":"))
        return time(h, m)

    def end_time(self) -> time:
        h, m = (int(x) for x in self.end.split(":"))
        return time(h, m)


@dataclass
class Shift:
    id: str
    name: str
    start: str  # "HH:MM", e.g. "08:00"
    end: str  # "HH:MM", e.g. "17:00"
    days_of_week: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4, 5])  # 0=Mon..6=Sun
    breaks: list[BreakInterval] = field(default_factory=list)
    active: bool = True

    def start_time(self) -> time:
        h, m = (int(x) for x in self.start.split(":"))
        return time(h, m)

    def end_time(self) -> time:
        h, m = (int(x) for x in self.end.split(":"))
        return time(h, m)

    def is_overnight(self) -> bool:
        return self.start_time() > self.end_time()


@dataclass
class ShiftSchedule:
    timezone: str = "Asia/Tashkent"
    shifts: list[Shift] = field(default_factory=list)

    @classmethod
    def default(cls) -> ShiftSchedule:
        # Default single factory shift: 08:00 - 17:00, lunch 12:00-13:00, tea break 15:00-15:15
        s1 = Shift(
            id="day_shift",
            name="Kunduzgi smena",
            start="08:00",
            end="17:00",
            days_of_week=[0, 1, 2, 3, 4, 5],
            breaks=[
                BreakInterval(name="Tushlik", start="12:00", end="13:00", grace_minutes=2),
                BreakInterval(name="Choy tanaffusi", start="15:00", end="15:15", grace_minutes=1),
            ],
            active=True,
        )
        return cls(timezone="Asia/Tashkent", shifts=[s1])

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ShiftSchedule:
        tz = data.get("timezone", "Asia/Tashkent")
        shifts = []
        for s in data.get("shifts", []):
            breaks = [BreakInterval(**b) for b in s.get("breaks", [])]
            shift_dict = dict(s)
            shift_dict["breaks"] = breaks
            shifts.append(Shift(**shift_dict))
        return cls(timezone=tz, shifts=shifts)
