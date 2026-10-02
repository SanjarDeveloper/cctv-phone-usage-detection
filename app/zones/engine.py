"""Danger-zone state machine (backend only; the browser never decides). docs/ZONES.md.

Per (local track key, zone):  outside | candidate_inside | inside | candidate_exit | unknown | interrupted | disabled

Evidence per observation (only AUTHORITATIVE observations are supported evidence: validated calibration, ground
contact, fresh detector box, inside the validated region, sigma <= zone.max_sigma_m):
  d = signed distance to the polygon (< 0 inside)
  inside  evidence if d + sigma < -0            (inside by more than its uncertainty)
  outside evidence if d - sigma > margin_m      (outside by the hysteresis margin plus uncertainty)
  otherwise ambiguous = unknown (neither)
Estimated / non-authoritative positions inside a zone produce a DISPLAY-ONLY "possible entry (estimated)".

Credit: only intervals between consecutive supported inside observations no more than max_gap_s apart; unknown adds
nothing; supported OUTSIDE evidence resets candidate credit; timeouts are evaluated before a new observation is
credited; confirmation needs credit >= confirm_s AND >= min_obs supported observations (never one old observation
followed by silence). Exit needs exit_s of supported outside evidence (credited the same way). No evidence at all for
lost_s -> interrupted (the camera / track is not observed - never reported as "left").
Zone / calibration / policy version change, disable, reconnect -> active visits end as interrupted with a reason.
Events are emitted ONLY after the worker admitted them (see `pending` / `ack`), so nothing is marked handled early.
Cross-camera: every visit is per LOCAL track. Two visits are merged into one person only when both carry the same
VALIDATED global identity; otherwise they stay separate observations (the zone occupancy summary counts
observations, not people).
"""
from __future__ import annotations

import itertools
import threading
import uuid
from dataclasses import dataclass, field

from app.spatial.calibration import signed_distance
from app.zones.model import ENGINE_SKIP

IMAGE_MARGIN = 0.01         # image-zone exit hysteresis, fraction of frame width
UNKNOWN_GRACE_S = 0.5      # candidate survives an unknown stretch up to max_gap_s + this; longer restarts it
STATES = ("outside", "candidate_inside", "inside", "candidate_exit", "unknown", "interrupted", "disabled")


@dataclass
class Visit:
    key: tuple                 # (camera, session, epoch, tracker_id, gen)
    zone_id: str
    zone_version: int
    calib: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    state: str = "outside"
    credit: float = 0.0
    n_in: int = 0
    out_credit: float = 0.0
    first_in_t: float | None = None
    first_in_wall: float | None = None
    last_in_t: float | None = None
    last_sup_t: float | None = None
    last_t: float = 0.0
    prev_ev: str | None = None
    qualified_t: float | None = None
    qualified_wall: float | None = None
    emitted: bool = False      # the qualification event was ADMITTED by the worker
    uid: str | None = None
    last_obs: object = None


class ZoneEngine:
    def __init__(self, zoneset, cfg: dict | None = None):
        self.lock = threading.RLock()
        self.zs = zoneset
        self.visits: dict[tuple, Visit] = {}
        self.possible: dict[tuple, dict] = {}      # estimated positions inside a zone (display only)
        self.ended: list = []                       # (visit, reason, wall) waiting for the worker
        self.configure(cfg or {})
        self.stats = {k: 0 for k in ("stale", "out_of_order", "qualified", "admitted", "admission_retry",
                                     "interrupted", "exited", "possible_estimated")}

    def configure(self, cfg: dict):
        self.enabled = bool(cfg.get("enabled", True))
        self.max_age_s = float(cfg.get("max_age_s", 1.0))
        self.lost_s = float(cfg.get("lost_s", 3.0))
        if not self.enabled:
            self._interrupt_all("disabled", None)

    def set_zoneset(self, zs, now_wall=None):
        """New zone versions: visits of changed / removed zones are interrupted (credit never carries over)."""
        with self.lock:
            new = {z.id: z for z in zs.zones}
            old = {z.id: z for z in self.zs.zones}
            rule = lambda x: (x.polygon, x.enabled, x.cameras, x.confirm_s, x.exit_s, x.max_gap_s, x.min_obs,  # noqa: E731
                              x.margin_m, x.max_sigma_m, x.rule)
            for k, v in list(self.visits.items()):
                z = new.get(v.zone_id)
                if z is None or z.version != v.zone_version or not z.enabled or \
                        (v.zone_id in old and rule(old[v.zone_id]) != rule(z)):
                    self._end(k, v, "configuration_changed", now_wall)
            self.zs = zs

    def calibration_changed(self, camera: str, now_wall=None):
        with self.lock:
            for k, v in list(self.visits.items()):
                if k[0][0] == camera:
                    self._end(k, v, "calibration_changed", now_wall)

    def camera_reset(self, camera: str, now_wall=None):
        with self.lock:
            for k, v in list(self.visits.items()):
                if k[0][0] == camera:
                    self._end(k, v, "camera_reconnected", now_wall)

    def _interrupt_all(self, reason, now_wall):
        with getattr(self, "lock", threading.RLock()):
            for k, v in list(getattr(self, "visits", {}).items()):
                self._end(k, v, reason, now_wall)

    def _end(self, k, v, reason, wall):
        if v.state in ("inside", "candidate_exit") and v.emitted:
            self.ended.append((v, reason, wall))
            self.stats["interrupted" if reason != "exited" else "exited"] += 1
        self.visits.pop(k, None)

    # ---------------------------------------------------------------- per observation (video thread, cheap)
    def observe(self, obs, now: float) -> list:
        """obs: spatial Observation. Returns visits that just QUALIFIED and still need admission."""
        if not self.enabled:
            return []
        if now - obs.t > self.max_age_s:
            self.stats["stale"] += 1
            return []
        out = []
        with self.lock:
            for z in self.zs.zones:
                if not z.enabled or (z.cameras and obs.camera not in z.cameras) or z.zone_type in ENGINE_SKIP:
                    continue
                k = (obs.key, z.id)
                v = self.visits.get(k)
                if v is not None and obs.t <= v.last_t:
                    self.stats["out_of_order"] += 1
                    continue
                if v is not None:
                    self._expire(k, v, obs.t, obs.wall)
                    v = self.visits.get(k)
                ev = self._evidence(obs, z)
                pt = obs.foot if z.space == "image" else obs.world
                if ev is None:
                    if pt is not None and z.contains(pt):
                        self.possible[k] = {"zone": z.id, "cam": obs.camera, "tid": obs.tracker_id,
                                            "t": obs.wall, "src": obs.source}
                        self.stats["possible_estimated"] += 1
                    else:
                        self.possible.pop(k, None)
                    if v is not None:
                        v.last_t, v.prev_ev = obs.t, "unknown"
                    continue
                self.possible.pop(k, None)
                if v is None:
                    if ev != "in":
                        continue
                    v = self.visits[k] = Visit(k, z.id, z.version, obs.calibration)
                v.last_obs = obs
                if obs.global_uid:
                    v.uid = obs.global_uid
                q = self._step(v, z, ev, obs)
                if q:
                    out.append(v)
                if v.state == "outside" and v.credit == 0 and v.n_in == 0:
                    self.visits.pop(k, None)
        return out

    def _evidence(self, obs, z):
        if z.space == "image":            # camera-image zone: a fresh detector box and a foot point on the picture
            if obs.foot is None or not obs.detection_backed or obs.source == "unknown":
                return None
            if z.rule != "anyone" and obs.source != "ground_contact":      # default: standing people only (feet + knees seen)
                return None
            d = signed_distance(obs.foot, z.polygon)
            return "in" if d + obs.foot_sigma < 0 else ("out" if d - obs.foot_sigma > IMAGE_MARGIN else None)
        if not obs.authoritative or obs.world is None or obs.sigma_m is None or obs.sigma_m > z.max_sigma_m:
            return None
        d = signed_distance(obs.world, z.polygon)
        if d + obs.sigma_m < 0:
            return "in"
        if d - obs.sigma_m > z.margin_m:
            return "out"
        return None

    def _step(self, v: Visit, z, ev: str, o) -> bool:
        t = o.t
        credited = v.prev_ev == ev and v.last_sup_t is not None and t - v.last_sup_t <= z.max_gap_s
        dt = (t - v.last_sup_t) if credited else 0.0
        qualified = False
        if ev == "in":
            if v.state == "candidate_inside" and v.last_in_t is not None and t - v.last_in_t > z.max_gap_s + UNKNOWN_GRACE_S:
                v.state = "outside"                          # a long unobservable gap: the candidate starts again
            if v.state in ("outside", "candidate_inside"):
                if v.state == "outside":
                    v.state, v.credit, v.n_in = "candidate_inside", 0.0, 0
                    v.first_in_t, v.first_in_wall = t, o.wall
                v.credit += dt
                v.n_in += 1
                if v.credit >= z.confirm_s and v.n_in >= z.min_obs:
                    v.state, v.qualified_t, v.qualified_wall = "inside", t, o.wall
                    self.stats["qualified"] += 1
                    qualified = True
            elif v.state == "candidate_exit":
                v.state, v.out_credit = "inside", 0.0
            v.last_in_t = t
        else:                                                # supported outside evidence
            if v.state == "candidate_inside":
                v.state, v.credit, v.n_in = "outside", 0.0, 0   # outside resets entry credit
            elif v.state == "inside":
                v.state, v.out_credit = "candidate_exit", 0.0
            elif v.state == "candidate_exit":
                v.out_credit += dt
                if v.out_credit >= z.exit_s:
                    self._end(v.key, v, "exited", o.wall)
        v.last_sup_t, v.last_t, v.prev_ev = t, t, ev
        return qualified

    def _expire(self, k, v: Visit, now: float, wall):
        ref = v.last_sup_t if v.last_sup_t is not None else v.last_t
        if now - ref > self.lost_s:
            if v.state in ("inside", "candidate_exit"):
                self._end(k, v, "not_observed", wall)
            else:
                self.visits.pop(k, None)                    # candidate never qualified: forget, no event

    def tick(self, now: float, wall: float):
        with self.lock:
            for k, v in list(self.visits.items()):
                self._expire(k, v, now, wall)
            for k in [k for k, p in self.possible.items() if wall - p["t"] > 2.0]:
                del self.possible[k]

    # ---------------------------------------------------------------- admission (worker accepted the event)
    def pending(self) -> list:
        with self.lock:
            return [v for v in self.visits.values() if v.state in ("inside", "candidate_exit") and not v.emitted]

    def ack(self, v: Visit):
        with self.lock:
            v.emitted = True
            self.stats["admitted"] += 1

    def take_ended(self) -> list:
        with self.lock:
            out, self.ended = self.ended, []
            return out

    def status(self, cameras_ok: dict, cameras_fresh: dict | None = None) -> list:
        """Per zone: coverage + occupancy (observations, not people). Image zones need only a fresh camera."""
        with self.lock:
            out = []
            for z in self.zs.zones:
                if z.zone_type in ENGINE_SKIP:
                    continue
                ok = (cameras_fresh if cameras_fresh is not None else cameras_ok) if z.space == "image" else cameras_ok
                cams = [c for c in (z.cameras or ok.keys())]
                covered = [c for c in cams if ok.get(c)]
                inside = [v for v in self.visits.values() if v.zone_id == z.id and v.state in ("inside", "candidate_exit")]
                cand = [v for v in self.visits.values() if v.zone_id == z.id and v.state == "candidate_inside"]
                poss = [p for p in self.possible.values() if p["zone"] == z.id]
                uids = {v.uid for v in inside if v.uid}
                out.append({"id": z.id, "name": z.name, "version": z.version, "enabled": z.enabled, "space": z.space,
                            "coverage": ("disabled" if not z.enabled or not self.enabled else
                                         "monitoring" if covered else "uncalibrated"),
                            "covered_by": covered, "inside_observations": len(inside),
                            "confirmed_people": len(uids), "candidates": len(cand), "possible_estimated": len(poss)})
            return out


_seq = itertools.count(1)
