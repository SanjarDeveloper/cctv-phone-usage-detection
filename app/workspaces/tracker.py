"""Desk occupancy state machine (backend only; the browser never decides). docs/WORKSPACES.md.

A desk is a camera-image zone of zone_type "desk" (one employee's workspace, labelled by name - nobody is identified).
Per frame every person contributes ONE anchor point: the hip midpoint from pose (works for seated people whose feet
are hidden by the desk), else a point 80 % down the person box. A desk is "occupied" in a frame when any anchor is
inside its polygon - independent of tracker ids, so track fragmentation does not matter.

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
L_HIP, R_HIP = 11, 12


def anchor(box, kps, W: int, H: int, kp_conf: float = 0.3):
    """Normalised (x, y) point that decides which desk a person occupies."""
    if kps is not None:
        try:
            lh, rh = kps[L_HIP], kps[R_HIP]
            vis = [p for p in (lh, rh) if float(p[2]) >= kp_conf]
            if vis:
                x = sum(float(p[0]) for p in vis) / len(vis)
                y = sum(float(p[1]) for p in vis) / len(vis)
                if box[0] - 5 <= x <= box[2] + 5 and box[1] - 5 <= y <= box[3] + 5:   # a keypoint of THIS person
                    return (min(max(x / W, 0.0), 1.0), min(max(y / H, 0.0), 1.0)), "hip"
        except (IndexError, TypeError, ValueError):
            pass
    x = (box[0] + box[2]) / 2
    y = box[1] + 0.8 * (box[3] - box[1])
    return (min(max(x / W, 0.0), 1.0), min(max(y / H, 0.0), 1.0)), "box"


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

    # ---------------------------------------------------------------- configuration
    def set_desks(self, zones, wall: float):
        """zones: every Zone of the zoneset; only enabled image zones of type desk are tracked. A changed polygon or
        camera closes the desk's segment and restarts it as unknown (renames keep the history: same id)."""
        with self.lock:
            want = {z.id: z for z in zones
                    if getattr(z, "zone_type", "") == "desk" and z.enabled and z.space == "image" and z.cameras}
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
        """people: [(tid, (x, y) normalised anchor, phone: bool, sleeping: bool)]"""
        if not self.enabled:
            return
        with self.lock:
            prev = self.last_frame.get(camera)
            self.last_frame[camera] = wall
            for d in self.desks.values():
                if d.camera != camera:
                    continue
                if prev is None or wall - prev > self.lost_s:      # camera came back: evidence starts again
                    if d.label != "unknown":
                        self._switch(d, "unknown", prev if prev is not None else wall)
                    d.first_seen, d.run_start, d.last_in = wall, None, None
                inside = [p for p in people if point_in_polygon(p[1], d.polygon)]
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
