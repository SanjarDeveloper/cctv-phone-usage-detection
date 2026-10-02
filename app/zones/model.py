"""Zone schema + validation (docs/ZONES.md). World metres (app/spatial/frames.py).

Rule meaning: GROUND-POSITION OCCUPANCY - a person's estimated floor contact point is inside the floor polygon. The
3D volume drawn in the viewer is a visual aid, NOT volumetric body-intrusion detection; hands reaching into
machinery are out of scope.
"""
from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass, field

import numpy as np

from app.reid.geometry import point_in_polygon

NOTIFY = ("dashboard", "telegram")
RULES = ("standing", "anyone")          # camera-image zones: standing people only (feet + knees seen) | anyone whose foot point is inside
ZONE_TYPES = ("hazard", "workstation", "break_area", "restricted_area", "desk")
ENGINE_SKIP = ("desk",)                 # desks belong to app/workspaces (occupancy timers), never to the danger-zone engine
LIMITS = {"confirm_s": (0.0, 30.0), "exit_s": (0.2, 30.0), "max_gap_s": (0.1, 2.0), "min_obs": (1, 50),
          "margin_m": (0.0, 2.0), "max_sigma_m": (0.05, 3.0)}


@dataclass
class Zone:
    id: str
    name: str
    polygon: list                          # world metres (space=world) or normalised 0..1 image coords (space=image)
    enabled: bool = True
    cameras: list = field(default_factory=list)   # [] = every camera with a validated calibration
    confirm_s: float = 2.0                 # DWELL TEST setting for the office trial - not a factory hazard threshold
    exit_s: float = 1.5                    # supported outside evidence needed to leave
    max_gap_s: float = 0.6                 # longer gaps between supported observations earn no credit
    min_obs: int = 3                       # supported inside observations needed to confirm
    margin_m: float = 0.15                 # boundary hysteresis
    max_sigma_m: float = 0.4               # observations less certain than this are never authoritative evidence
    notify: str = "dashboard"              # dashboard | telegram (telegram needs explicit approval + global switch)
    allow_outside_room: bool = False
    space: str = "world"                   # world | image (one camera's picture; needs no calibration)
    rule: str = "standing"                 # image zones only: standing (default, fewest false alarms) | anyone (also seated / feet hidden)
    zone_type: str = "hazard"              # hazard | workstation | break_area | restricted_area | desk (one employee's workspace)
    version: int = 1
    updated_at: float = 0.0
    updated_by: str = ""

    def contains(self, xy) -> bool:
        return point_in_polygon(xy, self.polygon)


@dataclass
class Room:
    width_m: float = 12.0
    depth_m: float = 8.0
    height_m: float = 3.0
    measured: bool = False                 # False until the operator enters tape-measured dimensions


@dataclass
class ZoneSet:
    room: Room = field(default_factory=Room)
    zones: list = field(default_factory=list)
    version: int = 0

    def to_dict(self):
        return {"room": asdict(self.room), "zones": [asdict(z) for z in self.zones], "version": self.version}


def _segments_intersect(p1, p2, p3, p4) -> bool:
    def o(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return 0 if abs(v) < 1e-12 else (1 if v > 0 else -1)
    return o(p1, p2, p3) != o(p1, p2, p4) and o(p3, p4, p1) != o(p3, p4, p2)


def polygon_area(poly) -> float:
    return 0.5 * abs(sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1]
                         for i in range(len(poly))))


def simple_polygon(poly) -> bool:
    n = len(poly)
    for i in range(n):
        for j in range(i + 1, n):
            if abs(i - j) in (1, n - 1):
                continue
            if _segments_intersect(poly[i], poly[(i + 1) % n], poly[j], poly[(j + 1) % n]):
                return False
    return True


def migrate(d: dict) -> dict:
    """Old twin body (width_m/depth_m/zones/alignments) -> new ZoneSet body. Alignments are returned separately."""
    if "room" in (d or {}):
        return d
    d = dict(d or {})
    return {"room": {"width_m": d.get("width_m", 12.0), "depth_m": d.get("depth_m", 8.0), "height_m": d.get("height_m", 3.0),
                     "measured": False},
            "zones": [{k: z[k] for k in ("id", "name", "polygon", "enabled", "cameras", "space", "rule", "zone_type") if k in z} for z in d.get("zones") or []],
            "version": d.get("version", 0)}


def validate(d: dict, cameras: list, prev: ZoneSet | None = None, who: str = "") -> ZoneSet:
    d = migrate(d)
    r = d.get("room") or {}
    room = Room(**{k: r[k] for k in Room.__dataclass_fields__ if k in r})
    for v in (room.width_m, room.depth_m, room.height_m):
        if not (isinstance(v, (int, float)) and math.isfinite(v) and 0.5 <= v <= 200):
            raise ValueError("room size must be finite, 0.5 .. 200 m")
    zs = d.get("zones") or []
    if len(zs) > 50:
        raise ValueError("at most 50 zones")
    seen, out = set(), []
    prev_by = {z.id: z for z in (prev.zones if prev else [])}
    for raw in zs:
        z = Zone(**{k: raw[k] for k in Zone.__dataclass_fields__ if k in raw})
        z.id = str(z.id).strip()[:40]
        if not z.id or z.id in seen:
            raise ValueError(f"zone ids must be unique and non-empty ({z.id!r})")
        seen.add(z.id)
        z.name = str(z.name).strip()[:60] or "Danger zone"
        pts = np.asarray(z.polygon, float)
        if pts.ndim != 2 or pts.shape[1] != 2 or not 3 <= len(pts) <= 32:
            raise ValueError(f"{z.name}: polygon needs 3..32 points")
        if not np.isfinite(pts).all():
            raise ValueError(f"{z.name}: coordinates must be finite")
        poly = pts.round(4).tolist()
        if not simple_polygon(poly):
            raise ValueError(f"{z.name}: edges must not cross (self-intersecting polygon)")
        if z.space not in ("world", "image"):
            raise ValueError(f"{z.name}: space must be world or image")
        if z.space == "image":
            if not all(0 <= x <= 1 and 0 <= y <= 1 for x, y in poly):
                raise ValueError(f"{z.name}: image-zone points must be normalised 0..1")
            if len(z.cameras or []) != 1:
                raise ValueError(f"{z.name}: an image zone belongs to exactly one camera")
            if polygon_area(poly) < 0.0005:
                raise ValueError(f"{z.name}: image zone too small")
        elif polygon_area(poly) < 0.04:
            raise ValueError(f"{z.name}: area must be at least 0.04 m2")
        if z.space == "world" and not z.allow_outside_room and not all(-1e-6 <= x <= room.width_m + 1e-6 and -1e-6 <= y <= room.depth_m + 1e-6
                                                for x, y in poly):
            raise ValueError(f"{z.name}: outside the room ({room.width_m} x {room.depth_m} m)")
        z.polygon = poly
        z.cameras = [str(c) for c in z.cameras or []]
        bad = [c for c in z.cameras if c not in cameras]
        if bad:
            raise ValueError(f"{z.name}: unknown camera(s) {bad}")
        for k, (lo, hi) in LIMITS.items():
            v = getattr(z, k)
            if not (isinstance(v, (int, float)) and math.isfinite(v) and lo <= v <= hi):
                raise ValueError(f"{z.name}: {k} must be within {lo}..{hi}")
        if z.notify not in NOTIFY:
            raise ValueError(f"{z.name}: notify must be one of {NOTIFY}")
        if z.rule not in RULES:
            raise ValueError(f"{z.name}: rule must be one of {RULES}")
        if z.zone_type not in ZONE_TYPES:
            raise ValueError(f"{z.name}: zone_type must be one of {ZONE_TYPES}")
        old = prev_by.get(z.id)
        rule = lambda x: (x.polygon, x.enabled, x.cameras, x.confirm_s, x.exit_s, x.max_gap_s, x.min_obs,  # noqa: E731
                          x.margin_m, x.max_sigma_m, x.notify, x.space, x.rule, getattr(x, "zone_type", "hazard"))
        if old is None:
            z.version, z.updated_at, z.updated_by = 1, time.time(), who[:80]
        elif rule(old) != rule(z) or old.name != z.name:
            z.version, z.updated_at, z.updated_by = old.version + 1, time.time(), who[:80]
        else:
            z.version, z.updated_at, z.updated_by = old.version, old.updated_at, old.updated_by
        out.append(z)
    return ZoneSet(room, out, int(d.get("version", 0)))
