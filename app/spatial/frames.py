"""Coordinate frames and conversions (all unit-tested in tests/test_spatial.py).

WORLD (office), metres, right-handed:
  origin  = the floor at the room corner chosen as origin during calibration (written down with the measurements)
  +X      = along the first reference wall, +Y = along the second wall into the room, +Z = up (floor Z = 0)
PROCESSED IMAGE, pixels: the frame the pipeline analyses (video.width x video.height, e.g. 2304 x 1296), origin
  top-left, +x right, +y down. nvstreammux scales the camera frame to it WITHOUT padding (enable-padding=0), so
  processed = source * (W / src_w, H / src_h). A snapshot / camera frame with another size is converted explicitly.
RENDER (Three.js), right-handed Y-up: render = (world.x, world.z, -world.y). Browser code (ui/static/js/spatial.js)
  implements the same function; tests keep both identical.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class FrameTransform:
    """Source image (camera / snapshot) -> processed frame. Crop is (x0, y0, w, h) in SOURCE pixels, applied
    before scaling; padding is (left, top) in PROCESSED pixels added after scaling (0 for nvstreammux here)."""
    src_w: int
    src_h: int
    dst_w: int
    dst_h: int
    crop: tuple = (0, 0, 0, 0)
    pad: tuple = (0, 0)

    def _crop(self):
        x0, y0, w, h = self.crop
        return x0, y0, (w or self.src_w), (h or self.src_h)

    def to_processed(self, pt):
        x0, y0, w, h = self._crop()
        sx, sy = (self.dst_w - 2 * self.pad[0]) / w, (self.dst_h - 2 * self.pad[1]) / h
        return ((pt[0] - x0) * sx + self.pad[0], (pt[1] - y0) * sy + self.pad[1])

    def to_source(self, pt):
        x0, y0, w, h = self._crop()
        sx, sy = (self.dst_w - 2 * self.pad[0]) / w, (self.dst_h - 2 * self.pad[1]) / h
        return ((pt[0] - self.pad[0]) / sx + x0, (pt[1] - self.pad[1]) / sy + y0)

    def as_dict(self):
        return {"src_w": self.src_w, "src_h": self.src_h, "dst_w": self.dst_w, "dst_h": self.dst_h,
                "crop": list(self.crop), "pad": list(self.pad)}


def world_to_render(p):
    x, y, z = (list(p) + [0.0])[:3]
    return (float(x), float(z), -float(y))


def render_to_world(r):
    x, y, z = r
    return (float(x), -float(z), float(y))


def apply_h(H, pt):
    v = np.asarray(H, float) @ np.array([pt[0], pt[1], 1.0])
    if abs(v[2]) < 1e-12:
        raise ValueError("point maps to infinity")
    return (float(v[0] / v[2]), float(v[1] / v[2]))


def world_sigma(H, px, sigma_px: float) -> float:
    """Position uncertainty (m) of a pixel with isotropic `sigma_px` error, through the local Jacobian of H."""
    e = 1.0
    x0 = np.array(apply_h(H, px))
    jx = (np.array(apply_h(H, (px[0] + e, px[1]))) - x0) / e
    jy = (np.array(apply_h(H, (px[0], px[1] + e))) - x0) / e
    return float(sigma_px * max(np.linalg.norm(jx), np.linalg.norm(jy)))
