"""Pure phone-usage logic: pose decoding, person<->pose matching, phone-in-hand
test and the per-track "used a phone for > N seconds" state machine.

No GStreamer / DeepStream imports here so it can be unit-tested anywhere.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

# COCO keypoint indices (YOLO pose)
NOSE, L_SH, R_SH, L_WR, R_WR = 0, 5, 6, 9, 10


# --------------------------------------------------------------------------- pose
def letterbox_params(frame_w: int, frame_h: int, net: int) -> tuple[float, float, float]:
    """Scale + padding nvinfer uses with maintain-aspect-ratio=1, symmetric-padding=1."""
    s = min(net / frame_w, net / frame_h)
    return s, (net - frame_w * s) / 2.0, (net - frame_h * s) / 2.0


def _iou(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """IoU of one box a[4] (x1,y1,x2,y2) against boxes b[N,4]."""
    ix1 = np.maximum(a[0], b[:, 0]); iy1 = np.maximum(a[1], b[:, 1])
    ix2 = np.minimum(a[2], b[:, 2]); iy2 = np.minimum(a[3], b[:, 3])
    inter = np.clip(ix2 - ix1, 0, None) * np.clip(iy2 - iy1, 0, None)
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / np.maximum(area_a + area_b - inter, 1e-6)


def decode_pose(raw: np.ndarray, frame_w: int, frame_h: int, net: int,
                conf: float = 0.30, iou: float = 0.5, max_det: int = 50):
    """Decode a YOLO-pose output tensor [56, A] into frame coordinates.

    Returns (boxes[N,4] xyxy, kpts[N,17,3] as x,y,conf) after NMS.
    """
    scores = raw[4]
    keep = scores > conf
    if not keep.any():
        return np.zeros((0, 4), np.float32), np.zeros((0, 17, 3), np.float32)
    d = raw[:, keep].T                      # [n, 56]
    s, px, py = letterbox_params(frame_w, frame_h, net)
    cx, cy, w, h = d[:, 0], d[:, 1], d[:, 2], d[:, 3]
    boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], 1)
    boxes[:, [0, 2]] = (boxes[:, [0, 2]] - px) / s
    boxes[:, [1, 3]] = (boxes[:, [1, 3]] - py) / s
    kp = d[:, 5:].reshape(-1, 17, 3).copy()
    kp[:, :, 0] = (kp[:, :, 0] - px) / s
    kp[:, :, 1] = (kp[:, :, 1] - py) / s
    sc = d[:, 4]
    order = np.argsort(-sc)
    picked = []
    while order.size and len(picked) < max_det:
        i = order[0]
        picked.append(i)
        if order.size == 1:
            break
        order = order[1:][_iou(boxes[i], boxes[order[1:]]) < iou]
    return boxes[picked].astype(np.float32), kp[picked].astype(np.float32)


def match_pose(person_box, pose_boxes: np.ndarray, min_iou: float = 0.3) -> int:
    """Index of the pose whose box best overlaps the tracked person box, or -1."""
    if len(pose_boxes) == 0:
        return -1
    ious = _iou(np.asarray(person_box, np.float32), pose_boxes)
    j = int(np.argmax(ious))
    return j if ious[j] >= min_iou else -1


# --------------------------------------------------------------------------- phone in hand
@dataclass
class HandCheck:
    in_hand: bool
    phone_idx: int = -1          # index into the phone list that matched
    dist_sw: float = float("inf")
    reason: str = ""


def phone_in_hand(person_box, kpts, phones: list, kp_conf: float = 0.30,
                  max_wrist_dist_sw: float = 1.2) -> HandCheck:
    """Is any phone box close to one of this person's wrists?

    Distance is normalised by shoulder width so it holds at any camera distance.
    Without a visible wrist we do NOT guess: a phone lying on a desk next to a
    person is the classic false positive.
    """
    if not phones:
        return HandCheck(False, reason="no_phone")
    if kpts is None:
        return HandCheck(False, reason="no_pose")
    wrists = [kpts[i, :2] for i in (L_WR, R_WR) if kpts[i, 2] >= kp_conf]
    if not wrists:
        return HandCheck(False, reason="no_wrist")
    if kpts[L_SH, 2] >= kp_conf and kpts[R_SH, 2] >= kp_conf:
        sw = float(np.linalg.norm(kpts[L_SH, :2] - kpts[R_SH, :2]))
    else:
        sw = 0.0
    # side views collapse the shoulder distance -> fall back to box width
    sw = max(sw, 0.30 * (person_box[2] - person_box[0]), 1.0)
    best = HandCheck(False, reason="phone_far")
    for i, pb in enumerate(phones):
        c = np.array([(pb[0] + pb[2]) / 2, (pb[1] + pb[3]) / 2], np.float32)
        # distance from wrist to the phone BOX (0 if the wrist is inside it)
        for w in wrists:
            dx = max(pb[0] - w[0], 0, w[0] - pb[2])
            dy = max(pb[1] - w[1], 0, w[1] - pb[3])
            d = min(float(np.hypot(dx, dy)), float(np.linalg.norm(c - w))) / sw
            if d < best.dist_sw:
                best = HandCheck(d <= max_wrist_dist_sw, i, d,
                                 "phone_in_hand" if d <= max_wrist_dist_sw else "phone_far")
    return best


def dedupe_phones(phones: list, iou: float = 0.5) -> list:
    """Phones arrive from every person crop they fall into -> merge duplicates.

    phones: [(box, conf)], returns the kept boxes, highest confidence first.
    """
    kept = []
    for box, conf in sorted(phones, key=lambda p: -p[1]):
        b = np.asarray(box, np.float32)
        if kept and (_iou(b, np.asarray(kept, np.float32)) > iou).any():
            continue
        kept.append(tuple(float(v) for v in box))
    return kept


def assign_phones(people: list, phones: list, kp_conf: float = 0.30,
                  max_wrist_dist_sw: float = 1.2) -> list:
    """Give each phone to at most ONE person: the one whose wrist is closest.

    people: [(person_box, kpts or None)], phones: [box] (already de-duplicated).
    Returns one HandCheck per person. Without this, a neighbour sitting within
    1.2 shoulder-widths of someone else's phone was credited with it too.
    """
    checks = [phone_in_hand(b, k, phones, kp_conf, max_wrist_dist_sw) for b, k in people]
    pairs = []                                  # (distance, person, phone) for every candidate
    for pi, (b, k) in enumerate(people):
        for fi, ph in enumerate(phones):
            hc = phone_in_hand(b, k, [ph], kp_conf, max_wrist_dist_sw)
            if hc.in_hand:
                pairs.append((hc.dist_sw, pi, fi))
    out = [HandCheck(False, reason=c.reason if c.reason != "phone_in_hand" else "phone_taken")
           for c in checks]
    used_p, used_f = set(), set()
    for d, pi, fi in sorted(pairs):
        if pi in used_p or fi in used_f:
            continue
        used_p.add(pi); used_f.add(fi)
        out[pi] = HandCheck(True, fi, d, "phone_in_hand")
    return out


# --------------------------------------------------------------------------- temporal
IDLE, IN_HAND, USAGE = "idle", "in_hand", "usage"


@dataclass
class TrackState:
    state: str = IDLE
    first_pos: float = 0.0       # start of the current continuous episode
    last_pos: float = 0.0        # last frame with phone in hand
    last_seen: float = 0.0
    last_box: tuple | None = None
    alerted: bool = False
    episode_id: int = 0
    hits: list = field(default_factory=list)   # (t, bool) sliding window


@dataclass
class Transition:
    kind: str                     # "usage_start" | "usage_end" | "handover"
    track_id: int
    started_at: float
    duration: float
    old_id: int = -1              # handover only: the id this track replaced


class UsageTracker:
    """Per-track evidence -> IDLE / IN_HAND / USAGE.

    * A frame is "positive" when the smoothed hit ratio over `window_s` >= `on_ratio`.
    * Positive frames extend the episode; gaps shorter than `gap_s` are bridged
      (a phone briefly occluded by a hand must not reset the 3 s clock).
    * USAGE is entered once the episode has lasted `usage_seconds` -> one alert.
    * The episode ends after `end_s` without evidence -> next episode alerts again.
    """

    def __init__(self, usage_seconds=3.0, window_s=1.0, on_ratio=0.5,
                 gap_s=1.0, end_s=2.0, forget_s=10.0, handover_s=2.0, handover_iou=0.3):
        self.usage_seconds, self.window_s, self.on_ratio = usage_seconds, window_s, on_ratio
        self.gap_s, self.end_s, self.forget_s = gap_s, end_s, forget_s
        self.handover_s, self.handover_iou = handover_s, handover_iou
        self.tracks: dict[int, TrackState] = {}

    def _handover(self, track_id: int, box, now: float) -> list[Transition]:
        """A NEW id appearing where an active track just vanished is the same person
        (tracker id switch after occlusion / standing up): inherit the timer instead of
        restarting it, so one phone use never produces two alerts."""
        if box is None:
            return []
        best, best_iou = None, self.handover_iou
        for tid, st in self.tracks.items():
            if st.state == IDLE or st.last_box is None or tid == track_id:
                continue
            if not (0 < now - st.last_seen <= self.handover_s):
                continue
            iou = float(_iou(np.asarray(box, np.float32), np.asarray([st.last_box], np.float32))[0])
            if iou >= best_iou:
                best, best_iou = tid, iou
        if best is None:
            return []
        old = self.tracks.pop(best)
        self.tracks[track_id] = TrackState(old.state, old.first_pos, old.last_pos, now, box,
                                           old.alerted, old.episode_id, old.hits)
        return [Transition("handover", track_id, old.first_pos, old.last_pos - old.first_pos, best)]

    def update(self, track_id: int, hit: bool, now: float, box=None) -> list[Transition]:
        out: list[Transition] = []
        if track_id not in self.tracks:
            out += self._handover(track_id, box, now)
        st = self.tracks.setdefault(track_id, TrackState())
        st.last_seen = now
        if box is not None:
            st.last_box = tuple(box)
        st.hits.append((now, hit))
        while st.hits and st.hits[0][0] < now - self.window_s:
            st.hits.pop(0)
        ratio = sum(h for _, h in st.hits) / len(st.hits)
        positive = hit and ratio >= self.on_ratio
        if positive:
            # an active USAGE episode survives gaps up to end_s (one use = one alert);
            # only the 3 s build-up is reset by the shorter gap_s
            limit = self.end_s if st.state == USAGE else self.gap_s
            if st.state == IDLE or now - st.last_pos > limit:
                if st.state == USAGE:
                    out += self._end(track_id, st)
                st.state, st.first_pos, st.alerted = IN_HAND, now, False
                st.episode_id += 1
            st.last_pos = now
            if st.state == IN_HAND and now - st.first_pos >= self.usage_seconds:
                st.state = USAGE
                out.append(Transition("usage_start", track_id, st.first_pos, now - st.first_pos))
        elif st.state != IDLE and now - st.last_pos > (self.end_s if st.state == USAGE else self.gap_s):
            out += self._end(track_id, st)
        return out

    def _end(self, track_id, st: TrackState) -> list[Transition]:
        was_usage = st.state == USAGE
        st.state = IDLE
        if was_usage:
            return [Transition("usage_end", track_id, st.first_pos, st.last_pos - st.first_pos)]
        return []

    def sweep(self, now: float) -> list[Transition]:
        """Close episodes of tracks that left the frame; forget stale tracks."""
        out = []
        for tid, st in list(self.tracks.items()):
            if now - st.last_seen > self.end_s and st.state != IDLE:
                out += self._end(tid, st)
            if now - st.last_seen > self.forget_s:
                del self.tracks[tid]
        return out

    def duration(self, track_id: int, now: float) -> float:
        st = self.tracks.get(track_id)
        if not st or st.state == IDLE:
            return 0.0
        return st.last_pos - st.first_pos
