"""Spatial service: per frame, turn the pipeline's people into Observations (video thread: arithmetic only).

Independent of zones.enabled: the twin receives positions whenever a camera has any calibration tier; monitoring
consumers (zones, identity geometry) use only `authoritative` observations. Motion state per local track:
  walking   authoritative positions moving >= walk_mps over >= motion_window_s
  standing  authoritative, low motion, standing geometry
  sitting / reclining  body geometry only - UNVALIDATED; reported only if `posture_states` is enabled, else unknown
  unknown   otherwise (never inferred from low motion or chair locations)
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque

from app.spatial.calibration import CalibrationStore
from app.spatial.frames import apply_h, world_sigma
from app.spatial.observation import Observation, ground_estimate


class SpatialService:
    def __init__(self, store: CalibrationStore, frame_w: int, frame_h: int, cfg: dict | None = None):
        self.store, self.W, self.H = store, frame_w, frame_h
        self.lock = threading.Lock()
        self.cals = store.active()
        self.configure(cfg or {})
        self._hist: dict[tuple, deque] = {}        # track key -> (t, world) authoritative positions
        self._last_t: dict[tuple, float] = {}
        self.stats = {"observations": 0, "authoritative": 0, "estimated": 0, "unknown": 0, "predicted": 0,
                      "stale": 0, "out_of_order": 0, "outside_region": 0}

    def configure(self, cfg: dict):
        self.max_age_s = float(cfg.get("max_age_s", 1.0))
        self.walk_mps = float(cfg.get("walk_mps", 0.5))
        self.motion_window_s = float(cfg.get("motion_window_s", 1.0))
        self.posture_states = bool(cfg.get("posture_states", False))

    def reload(self):
        with self.lock:
            self.cals = self.store.active()

    def calibration_status(self, camera: str) -> dict:
        c = self.cals.get(camera) or {}
        v, a = c.get("validated"), c.get("approximate")
        runtime = self.store.state.get(camera)
        mon = bool(v and v.monitoring_ok and not runtime)
        return {"camera": camera, "monitoring": mon,
                "validated": None if not v else {"version": v.version, "status": runtime or v.status,
                                                 "val_error_m": v.val_error_m, "region": v.region},
                "approximate": None if not a else {"version": a.version, "status": a.status, "fit_error_m": a.fit_error_m},
                "label": "validated" if mon else ("approximate preview only" if a and a.H else "uncalibrated")}

    # ---------------------------------------------------------------- video thread
    def frame(self, camera, session, epoch, frame_num, t, wall, people, pose_ran, labels=None):
        """people: [(tracker_id, gen, box, keypoints|None, detection_backed)] -> [Observation]"""
        cams = self.cals.get(camera) or {}
        v, a = cams.get("validated"), cams.get("approximate")
        runtime = self.store.state.get(camera)
        use = v if (v and v.monitoring_ok and not runtime) else (a if a and a.H else None)
        out = []
        for tid, gen, box, kps, det in people:
            key = (camera, session, epoch, tid, gen)
            if t <= self._last_t.get(key, -1e18):
                self.stats["out_of_order"] += 1
                continue
            self._last_t[key] = t
            ge = ground_estimate(box, kps, pose_ran, self.H)
            world, sig, calib = None, None, "none"
            auth = False
            reasons = list(ge.reasons)
            if use is not None and ge.px is not None:
                try:
                    world = apply_h(use.H, ge.px)
                    sig = round(world_sigma(use.H, ge.px, ge.sigma_px) + (use.val_error_m or use.fit_error_m or 0), 3)
                except ValueError:
                    world = None
                calib = f"{use.tier}:{use.version}"
                if world is not None and use.tier == "validated":
                    inside = use.in_region(world)
                    if not inside:
                        self.stats["outside_region"] += 1
                        reasons.append("outside_validated_region")
                    auth = inside and ge.source == "ground_contact" and bool(det)
                elif world is not None:
                    reasons.append("approximate_calibration")
            if not det:
                self.stats["predicted"] += 1
                reasons.append("tracker_prediction")
            lab = (labels or {}).get(tid) or {}
            uid = lab.get("uid") if lab.get("state") in ("confirmed", "manually_corrected") else None
            o = Observation(camera, session, epoch, tid, gen, frame_num, t, wall, bool(det), ge.source,
                            world, sig, calib, auth, reasons, ge.visibility, ge.posture_hint, uid, None, tuple(box),
                            None if ge.px is None else (ge.px[0] / self.W, ge.px[1] / self.H), ge.sigma_px / self.W)
            self.stats["observations"] += 1
            self.stats["authoritative" if auth else ("unknown" if world is None else "estimated")] += 1
            if auth:
                h = self._hist.setdefault(key, deque(maxlen=40))
                h.append((t, world))
            out.append(o)
        if len(self._last_t) > 4000:                   # bounded
            cut = t - 30
            self._last_t = {k: v for k, v in self._last_t.items() if v > cut}
            self._hist = {k: v for k, v in self._hist.items() if v and v[-1][0] > cut}
        return out

    def motion_state(self, o: Observation) -> tuple[str, float]:
        """(state, confidence) for the viewer - measured motion; posture only if enabled (unvalidated)."""
        h = self._hist.get(o.key)
        if o.authoritative and h and len(h) >= 3:
            old = [p for p in h if o.t - p[0] >= self.motion_window_s]
            if old:
                t0, w0 = old[-1]
                sp = math.dist(w0, o.world) / max(1e-3, o.t - t0)
                if sp >= self.walk_mps:
                    return "walking", min(1.0, 0.5 + 0.1 * len(h))
                if o.posture_hint == "standing":
                    return "standing", 0.6
        if self.posture_states and o.posture_hint in ("sitting", "reclining"):
            return o.posture_hint, 0.3                  # unvalidated geometry heuristic
        return "unknown", 0.0

    def camera_reset(self, camera: str):
        self._hist = {k: v for k, v in self._hist.items() if k[0] != camera}
        self._last_t = {k: v for k, v in self._last_t.items() if k[0] != camera}

    def view(self, obs: list) -> list:
        """Anonymous live payload for the twin (no crops, no embeddings)."""
        out = []
        for o in obs:
            st, conf = self.motion_state(o)
            out.append({"cam": o.camera, "epoch": o.epoch, "tid": o.tracker_id, "gen": o.gen, "frame": o.frame,
                        "t": o.wall, "world": None if o.world is None else [round(o.world[0], 3), round(o.world[1], 3)],
                        "sigma": o.sigma_m, "src": o.source, "auth": o.authoritative, "det": o.detection_backed,
                        "calib": o.calibration, "state": st, "state_conf": round(conf, 2),
                        "pid": o.global_uid and o.global_uid[:8]})
        return out
