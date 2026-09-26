"""Pose-only observable-posture features (EXPERIMENTAL; REPORTING/ docs/POSTURE.md).

Input: one person's COCO-17 keypoints (x, y, conf) in frame pixels + person box, and the previous observation of
the same track (for motion). Output: one Observation with an interpretable category, a polarity
(positive / negative / unknown), a quality score and the measurements behind it.

What pose CAN show (and is used):   head position relative to the shoulders (head_down), a wrist next to the
                                    head (head_supported, supporting only), torso orientation from shoulders to
                                    hips (reclined_or_lying_candidate), keypoint motion normalized by shoulder
                                    width (low_motion).
What pose CANNOT show (never faked): eye closure (COCO eye points are positions, not lids) -> eyes_closed_observed
                                    is UNAVAILABLE; sleep itself; what the person is doing with their hands.
Missing / low-confidence keypoints are UNKNOWN - never "head down", never negative evidence.
A head-down posture with a phone in hand is an explicit CONFOUNDER: the observation is unknown (pauses the
clock), it does not cancel or reset anything.
None of the numbers below is a probability; all thresholds are experimental (config `sleep_posture.features`).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

NOSE, L_EYE, R_EYE, L_EAR, R_EAR, L_SH, R_SH, L_EL, R_EL, L_WR, R_WR, L_HIP, R_HIP = range(13)
HEAD = (NOSE, L_EYE, R_EYE, L_EAR, R_EAR)

POS, NEG, UNK = "positive", "negative", "unknown"

# categories (a person gets ONE primary category per observation; supporting flags are listed separately)
HEAD_DOWN = "head_down"
HEAD_RESTING = "head_resting_candidate"          # head at/below shoulder level with a hand at the head
RECLINED = "reclined_or_lying_candidate"
UPRIGHT = "upright"
MOVING = "moving"
INSUFFICIENT = "insufficient_visibility"
CONFOUNDED = "confounded_phone_in_hand"
FROZEN = "frozen_frame"
UNAVAILABLE = ("eyes_closed_observed",)            # needs a face/eye detector that is not installed

TARGET = (HEAD_DOWN, HEAD_RESTING, RECLINED)


@dataclass
class FeatureConfig:
    kp_conf: float = 0.30          # keypoint visible when conf >= this (same as the phone rule)
    min_shoulder_px: float = 18.0  # shoulder width below this -> person too small to judge posture
    head_down_ratio: float = -0.15  # (head_y - shoulder_y) / shoulder_width above this = head at/below shoulder line
    head_rest_ratio: float = 0.10   # ... above this = head clearly below the shoulder line (resting candidate)
    head_hand_sw: float = 0.9      # a wrist within this many shoulder widths of the head = "head supported"
    recline_deg: float = 55.0      # torso (hips -> shoulders) this far from vertical = reclined/lying candidate
    low_motion_sw_s: float = 0.12  # keypoint speed below this (shoulder widths / s) = low motion
    min_dt_motion_s: float = 0.2   # motion needs two observations at least this far apart


@dataclass
class Observation:
    t: float                        # capture time (probe monotonic clock - frame ARRIVAL time, see docs)
    category: str
    polarity: str                   # positive | negative | unknown
    quality: float                  # 0..1: share of the needed keypoints that were visible
    reasons: list = field(default_factory=list)
    m: dict = field(default_factory=dict)          # measurements (ratios, angle, speed)
    anchor: tuple | None = None     # (head_x, head_y, mid_shoulder_x, mid_shoulder_y, shoulder_width) for motion
    sig: tuple | None = None        # rounded keypoint signature (frozen-frame detection)


def _vis(k, i, c):
    return k[i][2] >= c


def _mean(pts):
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def extract(kpts, box, t: float, prev: Observation | None, cfg: FeatureConfig, *, phone_in_hand: bool = False) -> Observation:
    """kpts: 17 x (x, y, conf) or None (pose not matched to this person)."""
    if kpts is None:
        return Observation(t, INSUFFICIENT, UNK, 0.0, ["no_pose"])
    k = [(float(p[0]), float(p[1]), float(p[2])) for p in kpts]
    c = cfg.kp_conf
    # exact float identity (network outputs differ on any re-decoded picture); a still person on a live stream still
    # produces tiny differences, a repeated/frozen picture does not. Its rate is reported in health.
    sig = tuple(round(v, 3) for p in k[:13] for v in p[:3])
    if prev is not None and prev.sig is not None and prev.sig == sig:
        # bit-identical keypoints on a new frame: the decoder repeated a frozen picture - never new evidence
        return Observation(t, FROZEN, UNK, 0.0, ["identical_keypoints"], sig=sig)
    sh = [k[i] for i in (L_SH, R_SH) if _vis(k, i, c)]
    head = [k[i] for i in HEAD if _vis(k, i, c)]
    need = 2 + 1                                   # both shoulders + at least one head point
    quality = (len(sh) + min(1, len(head))) / need
    if len(sh) < 2 or not head:
        return Observation(t, INSUFFICIENT, UNK, round(quality, 2),
                           ["shoulders_not_visible" if len(sh) < 2 else "head_not_visible"], sig=sig)
    sw = math.dist(sh[0][:2], sh[1][:2])
    if sw < cfg.min_shoulder_px:
        return Observation(t, INSUFFICIENT, UNK, round(quality, 2), ["person_too_small"], sig=sig)
    msx, msy = _mean(sh)
    hx, hy = _mean(head)
    head_ratio = (hy - msy) / sw                   # image y grows downwards: negative = head above shoulders
    wrists = [k[i] for i in (L_WR, R_WR) if _vis(k, i, c)]
    hand_d = min((math.dist((hx, hy), w[:2]) / sw for w in wrists), default=None)
    supported = hand_d is not None and hand_d <= cfg.head_hand_sw
    hips = [k[i] for i in (L_HIP, R_HIP) if _vis(k, i, c)]
    angle = None
    if len(hips) == 2:
        hx2, hy2 = _mean(hips)
        dx, dy = msx - hx2, msy - hy2               # hips -> shoulders; upright = straight up (dy < 0)
        angle = abs(math.degrees(math.atan2(dx, -dy)))   # 0 = vertical, 90 = horizontal
    speed = None
    if prev is not None and prev.anchor is not None and t - prev.t >= cfg.min_dt_motion_s:
        px, py, pmx, pmy, psw = prev.anchor
        scale = (sw + psw) / 2
        d = max(math.dist((hx, hy), (px, py)), math.dist((msx, msy), (pmx, pmy)))
        speed = d / scale / (t - prev.t)
    m = {"head_ratio": round(head_ratio, 3), "shoulder_px": round(sw, 1),
         "hand_head_sw": None if hand_d is None else round(hand_d, 2),
         "torso_deg": None if angle is None else round(angle, 1), "speed_sw_s": None if speed is None else round(speed, 3)}
    anchor = (hx, hy, msx, msy, sw)
    reasons = []
    if angle is not None and angle >= cfg.recline_deg:
        cat = RECLINED
        reasons.append("torso_far_from_vertical")
    elif head_ratio >= cfg.head_rest_ratio and supported:
        cat = HEAD_RESTING
        reasons += ["head_below_shoulders", "hand_at_head"]
    elif head_ratio >= cfg.head_down_ratio:
        cat = HEAD_DOWN
        reasons.append("head_at_or_below_shoulder_line")
    else:
        cat = UPRIGHT
        reasons.append("head_above_shoulders")
    if supported and cat != HEAD_RESTING:
        reasons.append("hand_at_head")
    low = speed is not None and speed <= cfg.low_motion_sw_s
    if speed is None:
        reasons.append("motion_unknown")
    elif low:
        reasons.append("low_motion")
    else:
        reasons.append("moving")
    q = round(quality, 2)
    if cat in TARGET:
        if phone_in_hand:
            # looking down at a phone is the classic confounder: pause, never count, never cancel
            return Observation(t, CONFOUNDED, UNK, q, reasons + ["phone_in_hand"], m, anchor, sig)
        if speed is None:
            return Observation(t, cat, UNK, q, reasons, m, anchor, sig)          # posture seen, motion not yet
        if low:
            return Observation(t, cat, POS, q, reasons, m, anchor, sig)
        return Observation(t, MOVING, NEG, q, reasons, m, anchor, sig)           # target posture but moving
    # upright head: negative evidence only when it is clearly seen
    return Observation(t, UPRIGHT if (speed is None or low) else MOVING, NEG, q, reasons, m, anchor, sig)


REASON_TEXT = {  # plain language for the dashboard (never "asleep")
    HEAD_DOWN: "Head-down posture with little movement",
    HEAD_RESTING: "Head resting low with a hand at the head, little movement",
    RECLINED: "Reclined or lying posture with little movement",
}
