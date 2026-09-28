"""Camera geometry for same-day re-identification (docs/REID.md §4) - pure numpy, no DeepStream.

A calibration maps ONE camera's image (pixels of the processed frame) to a shared floor plane (metres) with a
planar homography fitted from manually measured floor points. Each camera is fitted on ITS OWN points; the points do
not have to be visible in both cameras, but all are measured in the SAME office coordinate system. It is only
trusted when:
  - it was fitted from >= 4 well-spread, non-collinear points (checked: spread + conditioning) and validated on
    >= 2 independent HELD-OUT points (reprojection error in metres reported),
  - the processed-frame size it was made for is the size the pipeline uses now (otherwise: `transform_changed`),
  - the camera has not moved since (background-structure check against the calibration reference image),
  - the projected point is a visible ground contact (ankles), never a seated person's box bottom.
Lens distortion: the Xiaomi C302 is a moderate wide-angle lens; `undistort` coefficients are optional and the
held-out error decides whether the plain homography is good enough - never assumed.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field

import numpy as np


def fit_homography(img_pts, floor_pts) -> np.ndarray:
    """Normalised DLT. img_pts / floor_pts: N x 2 (N >= 4). Returns 3x3 H with floor ~ H @ img."""
    a, b = np.asarray(img_pts, float), np.asarray(floor_pts, float)
    if len(a) < 4 or len(a) != len(b):
        raise ValueError("need >= 4 corresponding points")

    def norm(p):
        c = p.mean(0)
        s = np.sqrt(2) / max(np.mean(np.linalg.norm(p - c, axis=1)), 1e-9)
        return np.array([[s, 0, -s * c[0]], [0, s, -s * c[1]], [0, 0, 1]])
    Ta, Tb = norm(a), norm(b)
    ah = (Ta @ np.c_[a, np.ones(len(a))].T).T
    bh = (Tb @ np.c_[b, np.ones(len(b))].T).T
    rows = []
    for (x, y, _), (u, v, _) in zip(ah, bh):
        rows.append([-x, -y, -1, 0, 0, 0, u * x, u * y, u])
        rows.append([0, 0, 0, -x, -y, -1, v * x, v * y, v])
    _, s, vt = np.linalg.svd(np.asarray(rows))
    if s[-2] < 1e-9:
        raise ValueError("degenerate point set (collinear?)")
    H = np.linalg.inv(Tb) @ vt[-1].reshape(3, 3) @ Ta
    return H / H[2, 2]


def _hull_area(pts) -> float:
    p = sorted(map(tuple, np.asarray(pts, float)))
    if len(p) < 3:
        return 0.0

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lo, hi = [], []
    for q in p:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], q) <= 0:
            lo.pop()
        lo.append(q)
    for q in reversed(p):
        while len(hi) >= 2 and cross(hi[-2], hi[-1], q) <= 0:
            hi.pop()
        hi.append(q)
    h = lo[:-1] + hi[:-1]
    return 0.5 * abs(sum(h[i][0] * h[(i + 1) % len(h)][1] - h[(i + 1) % len(h)][0] * h[i][1] for i in range(len(h))))


def degenerate(img_pts, floor_pts, frame_size, min_spread=0.10) -> str | None:
    """Why a point set cannot give a trustworthy homography, or None."""
    a, b = np.asarray(img_pts, float), np.asarray(floor_pts, float)
    if len(a) < 4 or len(a) != len(b):
        return "need_4_points"
    if len({tuple(x) for x in a.round(1)}) < len(a):
        return "duplicate_points"
    W, H = frame_size
    if _hull_area(a) < min_spread * W * H:
        return "points_not_spread"                  # clustered points extrapolate badly
    for pts in (a, b):
        c = pts - pts.mean(0)
        sv = np.linalg.svd(c, compute_uv=False)
        if sv[-1] < 1e-3 * sv[0]:
            return "collinear_points"
    return None


def project(H: np.ndarray, pts) -> np.ndarray:
    p = np.c_[np.asarray(pts, float), np.ones(len(pts))] @ H.T
    return p[:, :2] / p[:, 2:3]


def reprojection_error(H, img_pts, floor_pts) -> list[float]:
    return [float(x) for x in np.linalg.norm(project(H, img_pts) - np.asarray(floor_pts, float), axis=1)]


def point_in_polygon(pt, poly) -> bool:
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-12) + x1:
            inside = not inside
    return inside


# ---------------------------------------------------------------- camera movement (calibration health)
def structure_signature(gray: np.ndarray, size=(96, 54)) -> np.ndarray:
    """Downscaled gradient-magnitude image of the static scene: robust to lighting, sensitive to pose change."""
    g = np.asarray(gray, np.float32)
    h, w = g.shape
    ys = (np.arange(size[1]) * h / size[1]).astype(int)
    xs = (np.arange(size[0]) * w / size[0]).astype(int)
    small = g[np.ix_(ys, xs)]
    gx, gy = np.zeros_like(small), np.zeros_like(small)
    gx[:, 1:-1] = small[:, 2:] - small[:, :-2]
    gy[1:-1, :] = small[2:, :] - small[:-2, :]
    m = np.hypot(gx, gy)
    m -= m.mean()
    return m / (np.linalg.norm(m) + 1e-9)


def structure_similarity(a: np.ndarray, b: np.ndarray) -> float:
    return float((a * b).sum())


# ---------------------------------------------------------------- calibration record
@dataclass
class Calibration:
    camera: str
    version: int
    img_pts: list                      # fit points (pixels of the processed frame)
    floor_pts: list                    # metres on the shared floor plan
    holdout_img: list = field(default_factory=list)
    holdout_floor: list = field(default_factory=list)
    frame_size: tuple = (2304, 1296)               # processed frame the pixel coordinates refer to
    source_size: tuple = ()                        # snapshot / camera resolution the points were read on
    transform: str = "scale (nvstreammux, no padding): processed = source * frame_size / source_size"
    distortion: str = "not modelled - held-out error decides whether the plain homography is adequate"
    created: float = 0.0
    measured_by: str = ""                          # who took the tape measurements (free text, no personal data)
    min_spread: float = 0.10                       # fit points must span >= 10 % of the frame area
    overlap: list = field(default_factory=list)       # floor polygon seen by both cameras (metres)
    exclusions: list = field(default_factory=list)    # floor polygons never used (occluders, mirrors, doors)
    zones: dict = field(default_factory=dict)         # name -> floor polygon (entry/exit)
    max_holdout_error_m: float = 0.35
    H: list | None = None
    holdout_error_m: list = field(default_factory=list)
    reference_sig_sha: str | None = None
    status: str = "unvalidated"        # unvalidated | valid | invalid_fit | moved

    def fit(self) -> "Calibration":
        why = degenerate(self.img_pts, self.floor_pts, self.frame_size, self.min_spread)
        if why:
            self.status, self.H, self.holdout_error_m = f"invalid_fit:{why}", None, []
            return self
        H = fit_homography(self.img_pts, self.floor_pts)
        self.H = H.tolist()
        if len(self.holdout_img) < 2:
            self.status, self.holdout_error_m = "unvalidated", []
            return self
        self.holdout_error_m = reprojection_error(H, self.holdout_img, self.holdout_floor)
        self.status = "valid" if max(self.holdout_error_m) <= self.max_holdout_error_m else "invalid_fit"
        return self

    @property
    def usable(self) -> bool:
        return self.status == "valid" and self.H is not None

    def check_transform(self, frame_w: int, frame_h: int) -> "Calibration":
        """The pipeline's processed frame must be the one the points refer to (resolution / crop changes)."""
        if tuple(self.frame_size) != (frame_w, frame_h) and self.status == "valid":
            self.status = "transform_changed"
        return self

    def to_floor(self, px) -> tuple | None:
        if not self.usable:
            return None
        x, y = project(np.asarray(self.H), [px])[0]
        if any(point_in_polygon((x, y), p) for p in self.exclusions):
            return None
        return float(x), float(y)

    def in_overlap(self, floor_xy) -> bool:
        return bool(self.overlap) and floor_xy is not None and point_in_polygon(floor_xy, self.overlap)

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.to_json().encode()).hexdigest()[:12]


class CalibrationHealth:
    """Per camera: calibration status + movement check. A camera movement invalidates the calibration and disables
    geometry-based automatic matches until it is recalibrated (status is visible on the dashboard)."""

    def __init__(self, cal: Calibration | None, reference_sig: np.ndarray | None, moved_below: float = 0.80):
        self.cal, self.ref, self.moved_below = cal, reference_sig, moved_below
        self.last_similarity: float | None = None
        self.moved = False

    def check(self, gray_frame: np.ndarray) -> str:
        if self.cal is None:
            return "uncalibrated"
        if self.ref is not None:
            self.last_similarity = structure_similarity(self.ref, structure_signature(gray_frame))
            if self.last_similarity < self.moved_below:
                self.moved = True                   # sticky: only a recalibration clears it
        return self.state

    @property
    def state(self) -> str:
        if self.cal is None:
            return "uncalibrated"
        if self.moved:
            return "moved"
        return self.cal.status

    @property
    def geometry_ok(self) -> bool:
        return self.state == "valid"


# ---------------------------------------------------------------- ground contact
def ground_point(box, kps, kp_conf: float, frame_h: float, min_conf=0.5, bottom_margin=0.01):
    """The floor contact of a person, or None. Only VISIBLE ankles count: a box bottom may be a desk or chair
    edge (office2 desks) and is never projected as if it were a foot. kps: 17 x 3 COCO (x, y, conf) or None."""
    if kps is None:
        return None
    k = np.asarray(kps, float)
    if k.shape[0] < 17:
        return None
    la, ra = k[15], k[16]                                      # COCO left / right ankle
    vis = [a for a in (la, ra) if a[2] >= max(min_conf, kp_conf)]
    if not vis:
        return None
    if box[3] >= frame_h * (1 - bottom_margin):                # truncated at the bottom edge
        return None
    x = float(np.mean([a[0] for a in vis]))
    y = float(max(a[1] for a in vis))
    return x, y
