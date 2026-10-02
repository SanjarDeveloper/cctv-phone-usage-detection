"""Desk occupancy state machine (backend only; the browser never decides). docs/WORKSPACES.md.

A desk is a camera-image zone of zone_type "desk" (one employee's workspace, labelled by name - nobody is identified).
Per frame every person contributes their visible TORSO keypoints from pose (shoulders + hips, conf >= kp_conf);
a person is at a desk when at least half of those points are inside its polygon, and every person belongs to AT
MOST ONE desk: the one holding most of their points, ties going to the desk under their hips (the camera looks down
at an angle, so a farther desk can cover the shoulders of someone sitting at the nearer one). Only when pose found no torso
point for that person at all, one point 80 % down the detector box is used. The desk state is updated only on frames
where pose ran (pose_interval), so a frame without pose is never mistaken for "no torso". A desk is "occupied" when
any person is at it - independent of tracker ids, so track fragmentation does not matter.

States per desk (what the timeline records):
  unknown   camera not delivering frames / just started / desk just (re)drawn - never counted as away
  away      nobody inside for >= away_s
  working   present, no other signal
  phone     present and an occupant has a CONFIRMED phone-use episode
  sleeping  present and an occupant is in possible_sleeping_posture
Present starts after present_s of (almost) continuous occupancy; inside gaps shorter than gap_s keep the run going.
The present -> away switch is back-dated to the last frame anyone was inside, and away -> present to the start of the
qualifying run, so the timeline shows when people actually sat down / left, not when the debounce fired.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

from app.reid.geometry import point_in_polygon

PRESENT = ("working", "phone", "sleeping")
LABELS = ("unknown", "away") + PRESENT
TORSO = (5, 6, 11, 12)          # COCO: left/right shoulder, left/right hip


HIPS = (11, 12)


def _n(x, y, W, H):
    return (min(max(x / W, 0.0), 1.0), min(max(y / H, 0.0), 1.0))


def torso_points(box, kps, W: int, H: int, kp_conf: float = 0.3):
    """(normalised points, source, hip flags). source "pose": the visible torso keypoints of this person; "box": pose
    found no torso point, one point 80 % down the detector box (counted as a hip: it is where the person sits)."""
    pts, hips = [], []
    if kps is not None:
        try:
            for i in TORSO:
                x, y, c = float(kps[i][0]), float(kps[i][1]), float(kps[i][2])
                if c >= kp_conf and box[0] - 5 <= x <= box[2] + 5 and box[1] - 5 <= y <= box[3] + 5:  # THIS person's
                    pts.append(_n(x, y, W, H))
                    hips.append(i in HIPS)
        except (IndexError, TypeError, ValueError):
            pts, hips = [], []
    if pts:
        return pts, "pose", hips
    return [_n((box[0] + box[2]) / 2, box[1] + 0.8 * (box[3] - box[1]), W, H)], "box", [True]


def at_desk(points, polygon) -> bool:
    """At least half of the person's torso points are inside the desk outline."""
    inside = sum(1 for p in points if point_in_polygon(p, polygon))
    return inside * 2 >= len(points) and inside > 0


def assign(points, hips, desks) -> str | None:
    """The ONE desk this person is at: among desks holding at least half of their points, the one with most points,
    then most hip points, then the first drawn. None when no desk qualifies."""
    best, key = None, None
    for d in desks:
        ins = [point_in_polygon(p, d.polygon) for p in points]
        n = sum(ins)
        if n == 0 or n * 2 < len(points):
            continue
        k = (n, sum(1 for i, h in zip(ins, hips) if i and h))
        if key is None or k > key:
            best, key = d.id, k
    return best


@dataclass
class Desk:
    id: str
    camera: str
    polygon: list
    label: str = "unknown"
    since: float = 0.0               # wall time the current label started
    run_start: float | None = None   # start of the current occupied run (debounce)
    last_in: float | None = None     # last wall time anyone was inside
    first_seen: float = 0.0          # first frame after (re)start - away needs away_s of evidence
    occupants: list = field(default_factory=list)
    activity: str = "working"


class WorkspaceTracker:
    def __init__(self, cfg: dict | None = None, on_segment=None):
        """on_segment(desk_id, camera, label, start, end) is called for every CLOSED segment (any thread)."""
        self.lock = threading.RLock()
        self.desks: dict[str, Desk] = {}
        self.on_segment = on_segment or (lambda *a: None)
        self.last_frame: dict[str, float] = {}
        self.configure(cfg or {})

    def configure(self, cfg: dict):
        self.enabled = bool(cfg.get("enabled", True))
        self.present_s = float(cfg.get("present_s", 5.0))
        self.away_s = float(cfg.get("away_s", 60.0))
        self.gap_s = float(cfg.get("gap_s", 3.0))
        self.lost_s = float(cfg.get("lost_s", 15.0))
        self.min_segment_s = float(cfg.get("min_segment_s", 1.0))
        self.cameras = [str(c) for c in (cfg.get("cameras") or ["office2"])]   # workspaces run on these cameras only

    # ---------------------------------------------------------------- configuration
    def set_desks(self, zones, wall: float):
        """zones: every Zone of the zoneset; only enabled image zones of type desk are tracked. A changed polygon or
        camera closes the desk's segment and restarts it as unknown (renames keep the history: same id)."""
        with self.lock:
            want = {z.id: z for z in zones
                    if getattr(z, "zone_type", "") == "desk" and z.enabled and z.space == "image" and z.cameras
                    and z.cameras[0] in self.cameras}
            for did in list(self.desks):
                d, z = self.desks[did], want.get(did)
                if z is None or z.polygon != d.polygon or z.cameras[0] != d.camera:
                    self._close(d, wall)
                    del self.desks[did]
            for did, z in want.items():
                if did not in self.desks:
                    self.desks[did] = Desk(did, z.cameras[0], [list(p) for p in z.polygon], "unknown", wall,
                                           first_seen=wall)

    # ---------------------------------------------------------------- per frame (video thread, cheap)
    def update(self, camera: str, people: list, wall: float):
        """people: [(tid, [(x, y), ...] normalised torso points, phone: bool, sleeping: bool, hip flags)]"""
        if not self.enabled or camera not in self.cameras:
            return
        with self.lock:
            prev = self.last_frame.get(camera)
            self.last_frame[camera] = wall
            mine = [d for d in self.desks.values() if d.camera == camera]
            seat = {p[0]: assign(p[1], p[4] if len(p) > 4 else [True] * len(p[1]), mine) for p in people}
            for d in self.desks.values():
                if d.camera != camera:
                    continue
                if prev is None or wall - prev > self.lost_s:      # camera came back: evidence starts again
                    if d.label != "unknown":
                        self._switch(d, "unknown", prev if prev is not None else wall)
                    d.first_seen, d.run_start, d.last_in = wall, None, None
                inside = [p for p in people if seat.get(p[0]) == d.id]
                d.occupants = [p[0] for p in inside]
                if inside:
                    if d.run_start is None or (d.last_in is not None and wall - d.last_in > self.gap_s):
                        d.run_start = wall
                    d.last_in = wall
                    d.activity = ("phone" if any(p[2] for p in inside) else
                                  "sleeping" if any(p[3] for p in inside) else "working")
                present = d.label in PRESENT
                if not present:
                    if d.run_start is not None and d.last_in == wall and wall - d.run_start >= self.present_s:
                        self._switch(d, d.activity, d.run_start)
                    elif d.label == "unknown" and not inside and wall - max(d.first_seen, d.last_in or 0) >= self.away_s:
                        self._switch(d, "away", max(d.first_seen, d.last_in or d.first_seen))
                else:
                    if d.last_in is not None and wall - d.last_in >= self.away_s:
                        self._switch(d, "away", d.last_in)
                        d.run_start = None
                    elif inside and d.activity != d.label:
                        self._switch(d, d.activity, wall)

    def tick(self, wall: float):
        """Housekeeping thread: a camera with no frames for lost_s turns its desks unknown (never 'away')."""
        with self.lock:
            for d in self.desks.values():
                last = self.last_frame.get(d.camera)
                if d.label != "unknown" and (last is None or wall - last > self.lost_s):
                    self._switch(d, "unknown", last if last is not None else wall)
                    d.run_start = d.last_in = None

    def close_all(self, wall: float):
        with self.lock:
            for d in self.desks.values():
                self._close(d, wall)
                d.label, d.since = "unknown", wall

    # ---------------------------------------------------------------- segments
    def _switch(self, d: Desk, label: str, at: float):
        at = max(at, d.since)                       # back-dating never reaches into the previous segment's start
        self._close(d, at)
        d.label, d.since = label, at

    def _close(self, d: Desk, end: float):
        if d.label != "unknown" and end - d.since >= self.min_segment_s:
            try:
                self.on_segment(d.id, d.camera, d.label, d.since, end)
            except Exception:                        # storage trouble must never break the video thread
                pass

    def view(self, camera: str | None = None) -> list:
        with self.lock:
            return [{"id": d.id, "camera": d.camera, "label": d.label, "since": d.since,
                     "occupants": list(d.occupants), "pending": d.label not in PRESENT and d.run_start is not None
                     and d.last_in is not None and d.last_in - d.run_start > 0}
                    for d in self.desks.values() if camera is None or d.camera == camera]
