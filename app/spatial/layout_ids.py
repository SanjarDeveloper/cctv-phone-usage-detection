"""Display numbering of desks and chairs (D1..Dn, C1..Cn), computed from the layout and NEVER stored in it.
Mirror of ui/static/js/layout_ids.js - tests/test_layout_ids.py runs both on the same layout and compares them."""
from __future__ import annotations

import math


def dist_to_object(o: dict, x: float, y: float) -> float:
    th = math.radians(o.get("rot") or 0)
    dx, dy = x - o["x"], y - o["y"]
    lx, lz = dx * math.cos(th) + dy * math.sin(th), dx * math.sin(th) - dy * math.cos(th)
    return math.hypot(max(abs(lx) - o["w"] / 2, 0), max(abs(lz) - o["d"] / 2, 0))


def chair_facing(o: dict) -> tuple[float, float]:
    """Unit vector in world (X, Y) the chair faces: its front is local +z."""
    th = math.radians(o.get("rot") or 0)
    return math.sin(th), -math.cos(th)


def _along_y(o: dict) -> bool:
    return abs(math.sin(math.radians(o.get("rot") or 0))) > 0.7


def assign_ids(objs: list) -> dict:
    """-> {"desks": {object_id: "D1"}, "chairs": {object_id: {"label": "C1", "desk": "D1" | None}}}"""
    desks = [o for o in objs if o["type"] == "desk"]
    desks.sort(key=lambda o: (0 if _along_y(o) else 1, (o["x"], o["y"]) if _along_y(o) else (o["y"], o["x"])))
    out: dict = {"desks": {d["id"]: f"D{i + 1}" for i, d in enumerate(desks)}, "chairs": {}}
    chairs = [o for o in objs if o["type"] == "chair"]
    owner = {}
    for c in chairs:
        best, bd = -1, 2.5
        for i, d in enumerate(desks):
            dist = dist_to_object(d, c["x"], c["y"])
            if dist < bd - 1e-9:
                bd, best = dist, i
        owner[c["id"]] = best
    n = 0
    for i in list(range(len(desks))) + [-1]:
        group = [c for c in chairs if owner[c["id"]] == i]
        row = i >= 0 and _along_y(desks[i])
        group.sort(key=lambda c: (c["y"], c["x"]) if (row or i == -1) else (c["x"], c["y"]))
        for c in group:
            n += 1
            out["chairs"][c["id"]] = {"label": f"C{n}", "desk": f"D{i + 1}" if i >= 0 else None}
    return out
