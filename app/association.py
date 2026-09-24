"""Phone -> person association.

Every phone detection comes from the secondary detector running on ONE tracked person's crop,
and DeepStream records that person as the detection's parent. Overlapping person crops make
the same physical phone appear several times with different parents. This module turns those
detections into at most one phone per person and at most one person per phone:

  1. cluster detections of the same physical phone (IoU),
  2. candidate owners = the parents of the cluster (fallback when parent metadata is missing:
     people whose box contains the phone centre),
  3. choose the owner:
       * a reliable wrist within `max_wrist_dist_sw` shoulder widths -> nearest wrist wins,
       * otherwise a single candidate owner keeps it,
       * otherwise the owner whose box contains the phone most centrally, if clearly better,
       * otherwise the phone is AMBIGUOUS: nobody gets it as evidence (all get `ambiguous`,
         which makes them eligible for verification, never for credit).

Wrist proximity is supporting evidence only. Missing pose / wrists = `wrist="unknown"`,
never "not using". Pure Python/numpy, no DeepStream imports: unit-tested anywhere.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

L_SH, R_SH, L_WR, R_WR = 5, 6, 9, 10

# evidence levels, strongest first (the scheduler's priority uses the same order)
NEAR = "phone_near_wrist"      # attributed phone, reliable wrist close to it
UNSURE = "phone_pose_unknown"  # attributed phone, wrists not visible / no pose: uncertain
FAR = "phone_far_from_wrist"   # attributed phone, visible wrists far away (desk phone?)
AMBIG = "phone_ambiguous"      # a phone between several people, owner unclear
NONE = "no_phone"


@dataclass
class PhoneDet:
    box: tuple                  # x1, y1, x2, y2 in frame pixels
    conf: float
    parent: int | None = None   # tracker id of the person crop it was found in (DeepStream parent)


@dataclass
class Evidence:
    level: str = NONE
    phone_box: tuple | None = None
    conf: float = 0.0
    dist_sw: float | None = None      # wrist distance in shoulder widths (None = unknown)
    wrist: str = "unknown"            # "near" | "far" | "unknown"

    @property
    def has_phone(self) -> bool:
        return self.level in (NEAR, UNSURE, FAR)

    @property
    def candidate(self) -> bool:
        """Worth verifying soon (desk-phone FAR is checked too, at lower priority)."""
        return self.level != NONE


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def cluster_phones(dets: list[PhoneDet], iou: float = 0.4) -> list[dict]:
    """Same physical phone seen in several person crops -> one cluster.
    Returns [{box, conf, parents:set}], highest confidence first."""
    out: list[dict] = []
    for d in sorted(dets, key=lambda d: -d.conf):
        for c in out:
            if _iou(c["box"], d.box) >= iou:
                if d.parent is not None:
                    c["parents"].add(d.parent)
                break
        else:
            out.append({"box": tuple(float(v) for v in d.box), "conf": float(d.conf),
                        "parents": {d.parent} if d.parent is not None else set()})
    return out


def wrist_distance(person_box, kpts, phone_box, kp_conf: float) -> float | None:
    """Distance wrist -> phone box in shoulder widths; None when no reliable wrist."""
    if kpts is None:
        return None
    wrists = [kpts[i, :2] for i in (L_WR, R_WR) if kpts[i, 2] >= kp_conf]
    if not wrists:
        return None
    sw = 0.0
    if kpts[L_SH, 2] >= kp_conf and kpts[R_SH, 2] >= kp_conf:
        sw = float(np.linalg.norm(kpts[L_SH, :2] - kpts[R_SH, :2]))
    sw = max(sw, 0.30 * (person_box[2] - person_box[0]), 1.0)   # side views collapse the shoulders
    best = float("inf")
    for w in wrists:
        dx = max(phone_box[0] - w[0], 0.0, w[0] - phone_box[2])
        dy = max(phone_box[1] - w[1], 0.0, w[1] - phone_box[3])
        best = min(best, float(np.hypot(dx, dy)) / sw)
    return best


def _centrality(person_box, phone_box) -> float:
    """1 = phone centre in the middle of the person box, 0 = on its edge, <0 outside."""
    cx, cy = (phone_box[0] + phone_box[2]) / 2, (phone_box[1] + phone_box[3]) / 2
    w, h = person_box[2] - person_box[0], person_box[3] - person_box[1]
    if w <= 0 or h <= 0:
        return -1.0
    fx = min(cx - person_box[0], person_box[2] - cx) / (w / 2)
    fy = min(cy - person_box[1], person_box[3] - cy) / (h / 2)
    return min(fx, fy)


def associate(persons: dict, kpts: dict, dets: list[PhoneDet], kp_conf: float = 0.30,
              max_wrist_dist_sw: float = 1.2, clear_margin: float = 0.25) -> dict:
    """persons: {track_id: box}, kpts: {track_id: [17,3] or None}, dets: phone detections.
    Returns {track_id: Evidence} for every person."""
    ev = {tid: Evidence() for tid in persons}
    offers: list[tuple] = []            # (rank, -conf, dist, tid, cluster_idx, Evidence)
    for ci, c in enumerate(cluster_phones(dets)):
        owners = [p for p in c["parents"] if p in persons]
        if not owners:                   # no (visible) parent: fall back to geometry
            owners = [t for t, b in persons.items() if _centrality(b, c["box"]) > 0]
        if not owners:
            continue
        dists = {t: wrist_distance(persons[t], kpts.get(t), c["box"], kp_conf) for t in owners}
        near = sorted((d, t) for t, d in dists.items() if d is not None and d <= max_wrist_dist_sw)
        if near:
            d, t = near[0]
            offers.append((0, -c["conf"], d, t, ci, Evidence(NEAR, c["box"], c["conf"], d, "near")))
            continue
        if len(owners) > 1:
            cen = sorted(((_centrality(persons[t], c["box"]), t) for t in owners), reverse=True)
            if cen[0][0] - cen[1][0] < clear_margin:
                for t in owners:         # nobody is credited; everyone involved gets verified
                    if ev[t].level == NONE:
                        ev[t] = Evidence(AMBIG, c["box"], c["conf"], None, "unknown")
                continue
            owners = [cen[0][1]]
        t = owners[0]
        d = dists[t]
        if d is None:
            offers.append((1, -c["conf"], 0.0, t, ci, Evidence(UNSURE, c["box"], c["conf"], None, "unknown")))
        else:
            offers.append((2, -c["conf"], d, t, ci, Evidence(FAR, c["box"], c["conf"], d, "far")))
    # one phone per person (the strongest), one person per phone
    used_t, used_c = set(), set()
    for rank, _, _, t, ci, e in sorted(offers, key=lambda o: o[:3]):
        if t in used_t or ci in used_c:
            continue
        used_t.add(t); used_c.add(ci)
        ev[t] = e
    return ev
