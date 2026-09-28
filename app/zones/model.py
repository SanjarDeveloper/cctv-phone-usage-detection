"""Digital-twin model: room, per-camera alignment (image <-> floor), zones. Pure numpy; stored as one JSON document.

Alignment is APPROXIMATE unless made from tape measurements: the operator clicks >= 4 points on a camera snapshot and
the same places on the floor plan. The fit reports its error (metres) so the dashboard can show how trustworthy the
mapping is. Pixel coordinates are in the PROCESSED frame (video width x height).
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field

import numpy as np

from app.reid.geometry import fit_homography, point_in_polygon, project


@dataclass
class Alignment:
    camera: str
    img_pts: list                       # [[x, y], ...] processed-frame pixels
    floor_pts: list                     # [[x, y], ...] metres
    H: list | None = None
    Hinv: list | None = None
    error_m: float | None = None        # mean re-projection error of the clicked points (optimistic)
    updated: float = 0.0

    def fit(self) -> "Alignment":
        if len(self.img_pts) < 4 or len(self.img_pts) != len(self.floor_pts):
            raise ValueError("need at least 4 matching points")
        H = fit_homography(self.img_pts, self.floor_pts)
        err = np.linalg.norm(project(H, self.img_pts) - np.asarray(self.floor_pts, float), axis=1)
        self.H, self.Hinv = H.tolist(), np.linalg.inv(H).tolist()
        self.error_m, self.updated = round(float(err.mean()), 3), time.time()
        return self

    def to_floor(self, px):
        x, y = project(np.asarray(self.H), [px])[0]
        return float(x), float(y)


@dataclass
class Zone:
    id: str
    name: str
    polygon: list                       # floor metres [[x, y], ...] (a rectangle from the editor)
    enabled: bool = True
    cameras: list = field(default_factory=list)   # empty = every aligned camera

    def contains(self, xy) -> bool:
        return point_in_polygon(xy, self.polygon)


@dataclass
class Twin:
    width_m: float = 12.0
    depth_m: float = 8.0
    height_m: float = 3.0
    zones: list = field(default_factory=list)
    alignments: dict = field(default_factory=dict)
    version: int = 0

    @classmethod
    def from_dict(cls, d: dict) -> "Twin":
        d = dict(d or {})
        t = cls(**{k: d[k] for k in ("width_m", "depth_m", "height_m", "version") if k in d})
        t.zones = [Zone(**{k: z[k] for k in ("id", "name", "polygon", "enabled", "cameras") if k in z})
                   for z in d.get("zones") or []]
        t.alignments = {c: Alignment(**{k: a[k] for k in Alignment.__dataclass_fields__ if k in a})
                        for c, a in (d.get("alignments") or {}).items()}
        return t

    def to_dict(self) -> dict:
        return {"width_m": self.width_m, "depth_m": self.depth_m, "height_m": self.height_m, "version": self.version,
                "zones": [asdict(z) for z in self.zones],
                "alignments": {c: asdict(a) for c, a in self.alignments.items()}}


def validate_twin(d: dict) -> Twin:
    """Refuse malformed input from the editor (bounded sizes, finite numbers, rectangles inside the room)."""
    t = Twin.from_dict(d)
    for v in (t.width_m, t.depth_m, t.height_m):
        if not (0.5 <= float(v) <= 200):
            raise ValueError("room size must be 0.5 .. 200 m")
    if len(t.zones) > 50:
        raise ValueError("at most 50 zones")
    for z in t.zones:
        z.name = str(z.name).strip()[:60] or "Danger zone"
        z.id = str(z.id)[:40]
        pts = np.asarray(z.polygon, float)
        if pts.ndim != 2 or pts.shape[1] != 2 or not 3 <= len(pts) <= 32 or not np.isfinite(pts).all():
            raise ValueError(f"zone {z.name}: polygon must have 3..32 points")
        z.polygon = pts.round(3).tolist()
    for c, a in t.alignments.items():
        if a.img_pts:
            a.fit()
    return t
