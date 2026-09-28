"""Position observations from existing detector / tracker / pose outputs (no new inference).

Ground evidence (in order):
  ground_contact   an ankle (conf >= 0.5) with its knee AND hip visible in STANDING geometry (hip above knee above
                   ankle, shin near vertical, ankle at the box bottom, box not truncated). Authoritative candidate.
  ankle_uncertain  ankles visible but not standing geometry (sitting, reclining, raised feet): an ankle alone is not
                   proof of floor contact -> estimated, large uncertainty, never authoritative.
  box_bottom       box bottom-centre (feet hidden, e.g. behind a desk) -> estimated, large uncertainty, never
                   authoritative. The box CENTRE is never used.
  unknown          box truncated at the frame bottom, or no usable evidence -> no position.
Pose skipped on this frame (pose interval) is `pose_skipped`, different from pose that ran and found no match.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

L_HIP, R_HIP, L_KNEE, R_KNEE, L_ANK, R_ANK = 11, 12, 13, 14, 15, 16
SIGMA_PX = {"ground_contact": 6.0, "ankle_uncertain": 40.0, "box_bottom": 60.0}


@dataclass
class GroundEstimate:
    px: tuple | None
    source: str                       # ground_contact | ankle_uncertain | box_bottom | unknown
    sigma_px: float
    reasons: list = field(default_factory=list)
    visibility: float = 0.0           # share of lower-body keypoints visible
    posture_hint: str = "unknown"     # standing | sitting | reclining | unknown (geometry only, unvalidated)


def ground_estimate(box, kps, pose_ran: bool, frame_h: int, kp_conf: float = 0.5, bottom_margin: float = 0.01):
    x1, y1, x2, y2 = box
    h = max(1.0, y2 - y1)
    truncated = y2 >= frame_h * (1 - bottom_margin)
    reasons = []
    if not pose_ran:
        reasons.append("pose_skipped")
    elif kps is None:
        reasons.append("pose_missing")
    k = np.asarray(kps, float) if kps is not None else None
    vis = (lambda i: k is not None and k.shape[0] >= 17 and k[i, 2] >= kp_conf)
    lower = [L_HIP, R_HIP, L_KNEE, R_KNEE, L_ANK, R_ANK]
    visibility = sum(1 for i in lower if vis(i)) / 6.0 if k is not None else 0.0
    hint = _posture(k, vis) if k is not None else "unknown"
    if truncated:
        return GroundEstimate(None, "unknown", 0.0, reasons + ["box_truncated_at_bottom"], visibility, hint)
    for ank, knee, hip in ((L_ANK, L_KNEE, L_HIP), (R_ANK, R_KNEE, R_HIP)):
        if vis(ank) and vis(knee) and vis(hip):
            a, kn, hp = k[ank], k[knee], k[hip]
            standing = hp[1] < kn[1] < a[1] and abs(a[0] - kn[0]) < 0.5 * max(1.0, a[1] - kn[1]) \
                and (y2 - a[1]) < 0.08 * h and hint in ("standing", "unknown")
            if standing:
                ax = [k[i, 0] for i in (L_ANK, R_ANK) if vis(i)]
                ay = [k[i, 1] for i in (L_ANK, R_ANK) if vis(i)]
                return GroundEstimate((float(np.mean(ax)), float(max(ay))), "ground_contact", SIGMA_PX["ground_contact"],
                                      reasons, visibility, "standing")
    if vis(L_ANK) or vis(R_ANK):
        ax = [k[i, 0] for i in (L_ANK, R_ANK) if vis(i)]
        ay = [k[i, 1] for i in (L_ANK, R_ANK) if vis(i)]
        return GroundEstimate((float(np.mean(ax)), float(max(ay))), "ankle_uncertain", SIGMA_PX["ankle_uncertain"],
                              reasons + ["ankle_without_standing_geometry"], visibility, hint)
    return GroundEstimate(((x1 + x2) / 2.0, float(y2)), "box_bottom", SIGMA_PX["box_bottom"],
                          reasons + ["feet_not_visible"], visibility, hint)


def _posture(k, vis) -> str:
    """Observable body geometry (NOT a validated classifier): torso angle + thigh angle."""
    sh = [k[i] for i in (5, 6) if vis(i)]
    hp = [k[i] for i in (L_HIP, R_HIP) if vis(i)]
    kn = [k[i] for i in (L_KNEE, R_KNEE) if vis(i)]
    if len(sh) < 1 or len(hp) < 1:
        return "unknown"
    s, hh = np.mean(sh, 0), np.mean(hp, 0)
    torso = abs(np.degrees(np.arctan2(s[0] - hh[0], hh[1] - s[1])))          # 0 = upright
    if torso > 60:
        return "reclining"
    if kn:
        kk = np.mean(kn, 0)
        thigh = abs(np.degrees(np.arctan2(kk[1] - hh[1], abs(kk[0] - hh[0]) + 1e-6)))   # 90 = thigh vertical
        torso_len = max(1.0, np.hypot(*(s[:2] - hh[:2])))
        if thigh < 40 or (kk[1] - hh[1]) < 0.35 * torso_len:
            return "sitting"
        return "standing"
    return "unknown"


@dataclass
class Observation:
    camera: str
    session: str
    epoch: int
    tracker_id: int
    gen: int
    frame: int
    t: float                          # monotonic capture/arrival time (pipeline clock)
    wall: float
    detection_backed: bool            # a detector box this frame (not a tracker prediction / shadow)
    source: str                       # ground_contact | ankle_uncertain | box_bottom | unknown
    world: tuple | None
    sigma_m: float | None
    calibration: str                  # validated:<version> | approximate:<version> | none
    authoritative: bool               # validated calibration, ground contact, detection-backed, inside region
    reasons: list = field(default_factory=list)
    visibility: float = 0.0
    posture_hint: str = "unknown"
    global_uid: str | None = None     # only a CONFIRMED / reviewed identity
    identity_rev: int | None = None
    box: tuple = ()
    foot: tuple | None = None         # ground point in NORMALISED image coords (0..1) - for camera-image zones
    foot_sigma: float = 0.0           # its uncertainty, normalised by frame width

    @property
    def key(self):
        return (self.camera, self.session, self.epoch, self.tracker_id, self.gen)
