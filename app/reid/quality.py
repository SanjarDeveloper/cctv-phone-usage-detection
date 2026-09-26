"""Crop quality for re-identification evidence (docs/REID.md §3) - pure numpy.

A seated person behind a desk (office2) and an unobstructed walking person (office1) are NOT equivalent evidence.
Quality is a product of explainable factors in [0, 1]; each is reported. `posture` separates full-body (both
ankles and hips visible) from partial views; galleries keep them apart and matching weighs them differently.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

# COCO keypoint indices
SH, HIP, KNEE, ANK = (5, 6), (11, 12), (13, 14), (15, 16)


@dataclass
class Quality:
    score: float
    size: float
    sharp: float
    truncation: float
    visible: float
    crowd: float
    stability: float
    posture: str            # full | upper | unknown

    def as_dict(self):
        return asdict(self)


def _vis(k, idx, c):
    return sum(1 for i in idx if k[i, 2] >= c) / len(idx)


def sharpness(gray: np.ndarray) -> float:
    """Variance of a discrete Laplacian (normalised to ~[0, 1] for typical 2K office crops)."""
    g = np.asarray(gray, np.float32)
    if g.shape[0] < 3 or g.shape[1] < 3:
        return 0.0
    lap = -4 * g[1:-1, 1:-1] + g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:]
    return float(min(1.0, lap.var() / 400.0))


def assess(box, frame_w, frame_h, kps=None, kp_conf=0.4, gray=None, others=(), track_age_s=0.0,
           min_h=96, good_h=256) -> Quality:
    x1, y1, x2, y2 = box
    h = y2 - y1
    size = float(np.clip((h - min_h) / (good_h - min_h), 0, 1))
    m = 4
    edges = sum([x1 <= m, y1 <= m, x2 >= frame_w - m, y2 >= frame_h - m])
    trunc = 1.0 if edges == 0 else 0.5 if edges == 1 else 0.1
    posture, visible = "unknown", 0.5
    if kps is not None:
        k = np.asarray(kps, float)
        sh, hp, kn, an = (_vis(k, i, kp_conf) for i in (SH, HIP, KNEE, ANK))
        visible = float(0.25 * sh + 0.25 * hp + 0.25 * kn + 0.25 * an)
        posture = "full" if hp >= 0.5 and an >= 0.5 else "upper" if sh >= 0.5 else "unknown"
    area = max(1.0, (x2 - x1) * h)
    ov = 0.0
    for o in others:
        ix = max(0.0, min(x2, o[2]) - max(x1, o[0]))
        iy = max(0.0, min(y2, o[3]) - max(y1, o[1]))
        ov = max(ov, ix * iy / area)
    crowd = float(np.clip(1 - 2 * ov, 0, 1))            # another person covering >= 50 % of the crop -> 0
    sharp = sharpness(gray) if gray is not None else 0.5
    stability = float(np.clip(track_age_s / 1.0, 0, 1))  # a track younger than 1 s may be a fragment
    score = size * trunc * (0.4 + 0.6 * visible) * crowd * (0.3 + 0.7 * sharp) * (0.5 + 0.5 * stability)
    return Quality(round(float(score), 4), size, sharp, trunc, visible, crowd, stability, posture)
