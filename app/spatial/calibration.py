"""Calibration tiers, one store, one mapping per camera.

  A approximate   operator-clicked correspondences WITHOUT independent validation: preview only (twin, overlays).
                  Never used for monitoring or identity geometry.
  B validated     ground-plane homography from MEASURED world points: >= 4 well-spread fit points + >= 2 independent
                  validation points, validation error <= max_error_m, fit on the processed frame via an explicit
                  FrameTransform. Monitoring and identity geometry use ONLY this tier, only inside its validation
                  region (the convex hull of the measured points, grown by `region_margin_m`) - no extrapolation.
  C camera model  intrinsics + extrinsics (3x4 projection) for frustums / 3D: NOT available (none measured). Frustums
                  are drawn as explicitly approximate.
Movement / transform changes invalidate B (reference structure signature, processed-frame size).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field

import numpy as np

from app.reid.geometry import degenerate, fit_homography, project, structure_signature, structure_similarity
from app.spatial.frames import FrameTransform


def convex_hull(pts):
    p = sorted(map(tuple, np.asarray(pts, float).tolist()))
    if len(p) < 3:
        return p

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
    return [list(x) for x in lo[:-1] + hi[:-1]]


def signed_distance(pt, poly) -> float:
    """< 0 inside the polygon, > 0 outside; |value| = distance (m) to the nearest edge."""
    from app.reid.geometry import point_in_polygon
    x, y = pt
    d = min(_seg_dist((x, y), poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly)))
    return -d if point_in_polygon((x, y), poly) else d


def _seg_dist(p, a, b):
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L))
    return float(np.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy)))


@dataclass
class CameraCalibration:
    camera: str
    tier: str                                   # approximate | validated
    version: int
    transform: dict                             # FrameTransform.as_dict()
    fit_img: list                               # processed-frame pixels
    fit_world: list                             # metres
    val_img: list = field(default_factory=list)
    val_world: list = field(default_factory=list)
    H: list | None = None
    Hinv: list | None = None
    fit_error_m: float | None = None            # residual on fit points (optimistic, reported only)
    val_errors_m: list = field(default_factory=list)
    val_error_m: float | None = None            # max validation error (the number that matters)
    region: list = field(default_factory=list)  # validation region polygon (world)
    region_margin_m: float = 0.5
    max_error_m: float = 0.35
    status: str = "unfitted"                    # unfitted | approximate | valid | invalid:<why> | moved | transform_changed
    reference_sha: str = ""
    captured_at: float = 0.0
    created: float = 0.0
    created_by: str = ""

    def fit(self) -> "CameraCalibration":
        ft = FrameTransform(**{k: tuple(v) if isinstance(v, list) else v for k, v in self.transform.items()})
        a, b = np.asarray(self.fit_img, float).reshape(-1, 2), np.asarray(self.fit_world, float).reshape(-1, 2)
        if not (np.isfinite(a).all() and np.isfinite(b).all()) or len(a) != len(b):
            self.status = "invalid:nonfinite_or_mismatched"
            return self
        why = degenerate(a, b, (ft.dst_w, ft.dst_h), 0.10)
        if why:
            self.status, self.H = f"invalid:{why}", None
            return self
        H = fit_homography(a, b)
        self.H, self.Hinv = H.tolist(), np.linalg.inv(H).tolist()
        self.fit_error_m = round(float(np.linalg.norm(project(H, a) - b, axis=1).mean()), 3)
        allw = b
        if self.tier == "approximate":
            self.status = "approximate"
        else:
            va, vb = np.asarray(self.val_img, float).reshape(-1, 2), np.asarray(self.val_world, float).reshape(-1, 2)
            if len(va) < 2 or len(va) != len(vb) or not (np.isfinite(va).all() and np.isfinite(vb).all()):
                self.status = "invalid:need_2_validation_points"
                return self
            if min(np.min(np.linalg.norm(b - v, axis=1)) for v in vb) < 0.3:
                self.status = "invalid:validation_point_duplicates_a_fit_point"
                return self
            errs = np.linalg.norm(project(H, va) - vb, axis=1)
            self.val_errors_m = [round(float(e), 3) for e in errs]
            self.val_error_m = round(float(errs.max()), 3)
            self.status = "valid" if self.val_error_m <= self.max_error_m else "invalid:validation_error"
            allw = np.vstack([b, vb])
        self.region = convex_hull(allw)
        self.created = self.created or time.time()
        return self

    @property
    def monitoring_ok(self) -> bool:
        return self.tier == "validated" and self.status == "valid" and self.H is not None

    def in_region(self, xy) -> bool:
        return bool(self.region) and signed_distance(xy, self.region) <= self.region_margin_m

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()[:12]


class CalibrationStore:
    """Versioned per-camera calibrations in SQLite (never overwritten: each save is a new version row)."""

    def __init__(self, path: str, ref_dir: str = "data/calib"):
        self.path, self.ref_dir = path, ref_dir
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=2.0)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS spatial_calibration (camera TEXT NOT NULL, version INTEGER NOT NULL, tier TEXT NOT NULL,
            body TEXT NOT NULL, status TEXT NOT NULL, created REAL, created_by TEXT, active INTEGER DEFAULT 1,
            PRIMARY KEY (camera, version));
        CREATE TABLE IF NOT EXISTS spatial_audit (at REAL, actor TEXT, action TEXT, payload TEXT);
        """)
        self.db.commit()
        self._refs: dict[str, np.ndarray] = {}
        self.state: dict[str, str] = {}          # runtime flags: moved / transform_changed (not persisted as valid)

    def save(self, cal: CameraCalibration, who: str, reference_gray=None) -> CameraCalibration:
        with self._lock:
            v = (self.db.execute("SELECT MAX(version) FROM spatial_calibration WHERE camera=?", (cal.camera,)).fetchone()[0] or 0) + 1
            cal.version, cal.created, cal.created_by = v, time.time(), who[:80]
            if reference_gray is not None:
                sig = structure_signature(reference_gray)
                self._refs[cal.camera] = sig
                cal.reference_sha = hashlib.sha256(sig.tobytes()).hexdigest()[:16]
                import os
                os.makedirs(self.ref_dir, exist_ok=True)
                np.save(f"{self.ref_dir}/ref_{cal.camera}_v{v}.npy", sig)
            self.db.execute("UPDATE spatial_calibration SET active=0 WHERE camera=? AND tier=?", (cal.camera, cal.tier))
            self.db.execute("INSERT INTO spatial_calibration VALUES (?,?,?,?,?,?,?,1)",
                            (cal.camera, v, cal.tier, json.dumps(asdict(cal)), cal.status, cal.created, cal.created_by))
            self.db.execute("INSERT INTO spatial_audit VALUES (?,?,?,?)",
                            (time.time(), who[:80], f"save_{cal.tier}", json.dumps({"camera": cal.camera, "version": v,
                                                                                      "status": cal.status})))
            self.db.commit()
            self.state.pop(cal.camera, None)
        return cal

    def signature(self) -> tuple:
        """Cheap change detector: the running service reloads when another process (or the API) saved a calibration."""
        with self._lock:
            r = self.db.execute("SELECT COUNT(*), COALESCE(MAX(created), 0), COALESCE(SUM(active), 0) FROM spatial_calibration").fetchone()
        return tuple(r)

    def active(self) -> dict:
        """{camera: {"approximate": cal|None, "validated": cal|None}}"""
        out: dict = {}
        with self._lock:
            rows = self.db.execute("SELECT body FROM spatial_calibration WHERE active=1").fetchall()
        for r in rows:
            d = json.loads(r["body"])
            cal = CameraCalibration(**{k: d[k] for k in CameraCalibration.__dataclass_fields__ if k in d})
            out.setdefault(cal.camera, {"approximate": None, "validated": None})[cal.tier] = cal
            if cal.tier == "validated" and cal.camera not in self._refs:
                try:
                    self._refs[cal.camera] = np.load(f"{self.ref_dir}/ref_{cal.camera}_v{cal.version}.npy")
                except OSError:
                    pass
        return out

    def check_camera(self, camera: str, gray_small, frame_size, expected_size, moved_below=0.80) -> str:
        """Runtime invalidation: processed-frame size change or camera movement flags the validated tier."""
        if tuple(frame_size) != tuple(expected_size):
            self.state[camera] = "transform_changed"
        ref = self._refs.get(camera)
        if ref is not None and gray_small is not None:
            if structure_similarity(ref, structure_signature(gray_small)) < moved_below:
                self.state[camera] = "moved"                     # sticky until recalibrated
        return self.state.get(camera, "ok")

    def audit(self, limit=100):
        with self._lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM spatial_audit ORDER BY at DESC LIMIT ?", (limit,))]
