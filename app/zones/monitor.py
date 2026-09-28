"""Danger-zone monitor. `frame()` runs on the video thread: dict updates + one 3x3 projection per person, no I/O.

A person's floor position = visible ankles (COCO 15/16) if seen, otherwise the bottom-centre of the box (marked
`approx`). A VISIT starts when the position is inside an enabled zone; it becomes an ALERT after `dwell_s` of
continuous presence (short gaps up to `gap_s` tolerated: detection flicker); it ends after `exit_s` outside/unseen.
One alert per visit (key = camera, epoch, tracker id, generation, zone). The same entry seen by BOTH cameras is one
alert: a second camera's alert for the same zone within `dedup_s` at a floor distance < `dedup_m` is recorded as a
duplicate and not sent.
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass

import numpy as np

from app.zones.model import Twin


@dataclass
class Visit:
    zone: str
    first_t: float
    last_in_t: float
    alerted: bool = False
    floor: tuple = (0.0, 0.0)


def foot_point(box, kps, kp_conf=0.4):
    """-> ((x, y) px, approx: bool). Visible ankles first; the box bottom only as a labelled approximation."""
    if kps is not None:
        k = np.asarray(kps, float)
        if k.shape[0] >= 17:
            vis = [a for a in (k[15], k[16]) if a[2] >= max(0.5, kp_conf)]
            if vis:
                return (float(np.mean([a[0] for a in vis])), float(max(a[1] for a in vis))), False
    return ((box[0] + box[2]) / 2.0, float(box[3])), True


class ZoneMonitor:
    def __init__(self, cfg: dict, twin: Twin):
        self.lock = threading.Lock()
        self.set_twin(twin)
        self.configure(cfg)
        self.visits: dict[tuple, Visit] = {}
        self.recent: list = []                     # (t, zone_id, camera, floor) of fired alerts (dedup)
        self.stats = {"alerts": 0, "duplicates": 0, "visits": 0, "unaligned_frames": 0}

    def configure(self, cfg: dict):
        c = cfg or {}
        self.enabled = bool(c.get("enabled", True))
        self.dwell_s = min(60.0, max(0.0, float(c.get("dwell_s", 2.0))))
        self.gap_s = float(c.get("gap_s", 1.0))
        self.exit_s = float(c.get("exit_s", 3.0))
        self.dedup_s = float(c.get("dedup_s", 20.0))
        self.dedup_m = float(c.get("dedup_m", 1.5))

    def set_twin(self, twin: Twin):
        with getattr(self, "lock", threading.Lock()):
            self.twin = twin

    # ---------------------------------------------------------------- video thread
    def frame(self, camera: str, epoch: int, t: float, people: list, kp_conf: float = 0.4):
        """people: [(tracker_id, gen, box, keypoints or None)] -> (per-tid view dict, [alerts to fire])."""
        if not self.enabled:
            return {}, []
        tw = self.twin
        al = tw.alignments.get(camera)
        if al is None or al.H is None:
            self.stats["unaligned_frames"] += 1
            return {}, []
        zones = [z for z in tw.zones if z.enabled and (not z.cameras or camera in z.cameras)]
        view, fire = {}, []
        H = np.asarray(al.H)
        for tid, gen, box, kps in people:
            (px, py), approx = foot_point(box, kps, kp_conf)
            p = H @ np.array([px, py, 1.0])
            if abs(p[2]) < 1e-9:
                continue
            xy = (float(p[0] / p[2]), float(p[1] / p[2]))
            inside = [z for z in zones if z.contains(xy)]
            view[tid] = {"floor": [round(xy[0], 2), round(xy[1], 2)], "approx": approx,
                         "zones": [z.name for z in inside]}
            for z in inside:
                key = (camera, epoch, tid, gen, z.id)
                v = self.visits.get(key)
                if v is None or t - v.last_in_t > self.gap_s:
                    v = self.visits[key] = Visit(z.id, t, t)
                    self.stats["visits"] += 1
                v.last_in_t, v.floor = t, xy
                if not v.alerted and t - v.first_t >= self.dwell_s:
                    v.alerted = True
                    dup = any(z.id == zid and cam != camera and t - rt <= self.dedup_s and math.dist(f, xy) < self.dedup_m
                              for rt, zid, cam, f in self.recent)
                    self.recent = [r for r in self.recent if t - r[0] <= self.dedup_s] + [(t, z.id, camera, xy)]
                    if dup:
                        self.stats["duplicates"] += 1
                    else:
                        self.stats["alerts"] += 1
                    fire.append({"zone_id": z.id, "zone": z.name, "camera": camera, "track_id": tid, "gen": gen,
                                 "epoch": epoch, "t": t, "dwell_s": round(t - v.first_t, 1), "floor": xy,
                                 "approx": approx, "box": tuple(box), "duplicate": dup})
                view[tid]["alerted"] = view[tid].get("alerted", False) or v.alerted
        for key in [k for k, v in self.visits.items() if t - v.last_in_t > self.exit_s and k[0] == camera]:
            del self.visits[key]
        return view, fire

    def camera_reset(self, camera: str):
        self.visits = {k: v for k, v in self.visits.items() if k[0] != camera}

    def health(self) -> dict:
        tw = self.twin
        return {"enabled": self.enabled, "dwell_s": self.dwell_s, "zones": len([z for z in tw.zones if z.enabled]),
                "aligned_cameras": sorted(c for c, a in tw.alignments.items() if a.H is not None),
                "active_visits": len(self.visits), **self.stats}
