"""Possible-sleeping-posture episodes (EXPERIMENTAL). Independent of the phone EpisodeManager - no shared state.

Identity: PostureKey(camera, session, epoch, tracker id, generation). `session` is a random id per process start,
`epoch` increments on every camera (re)connect (tracker ids restart with the stream), `generation` increments when a
tracker id reappears after `forget_s`. A candidate is NEVER transferred to another key; a new key starts from zero.

States: observing -> candidate -> possible_sleeping_posture -> recovering -> ended

Exact temporal semantics (all times are the MONOTONIC capture clock of the observations; docs/POSTURE.md §4):

  Supported evidence (qualification)
    * credit is earned only for the interval between two CONSECUTIVE FRESH POSITIVE observations of the same key,
      each interval capped at `max_credit_s`; an interval longer than `max_gap_s` earns nothing;
    * unknown observations (occluded, low visibility, phone in hand, motion not yet measurable, frozen/duplicate
      input) add ZERO time;
    * an unknown interruption (first unknown after a positive -> next positive) of at most `unknown_grace_s` keeps the
      accumulated credit (the interval across it still earns nothing); a longer one RESETS the candidate;
    * negative debounce: `neg_reset_n` negatives within `neg_window_s` with no positive between them reset the
      candidate; unknowns neither count as negatives nor extend the window (negatives older than the window are
      forgotten, so isolated negatives never accumulate through long unknown periods);
    * no positive for `reset_gap_s` (lost track / stalled worker) resets the candidate;
    * the threshold is crossed only by a fresh positive: supported_s >= threshold_s.
  Recovery (an active event)
    * negative time is credited exactly like positive time: only between consecutive negatives, capped, unknown adds
      zero; `recover_s` of supported negative evidence ends the event with reason `posture_changed`;
    * a positive during recovering discards the negative credit and returns to possible_sleeping_posture;
    * no SUPPORTED (positive or negative) observation for `end_gap_s` while observations still arrive ends it with
      `evidence_lost`; no observation of this person for `track_lost_s` ends it with `not_detected` when the camera
      was still being processed (the person was missing from detections - NOT proof that they left) or
      `processing_interrupted` when the camera itself was not processed (outage, backlog, no pose).
  Timeouts are evaluated BEFORE a newly received observation is credited (a stall then a fresh positive never
  bridges the stall). Ends never invent time: `ended_t` = the last supported observation, `discovered_t` = when the
  end was determined. Stale (older than `max_obs_age_s` on arrival), duplicate, out-of-order and old-session
  observations are rejected and counted.
External ends: `finalize_all(reason, now)` (disabled, configuration_changed, restart) and
`finalize_camera(camera, reason, now)` (camera_reconnected).
"""
from __future__ import annotations

import itertools
import uuid
from dataclasses import dataclass, field

from app.posture.features import NEG, POS, UNK, Observation

OBSERVING, CANDIDATE, POSTURE, RECOVERING, ENDED = ("observing", "candidate", "possible_sleeping_posture",
                                                    "recovering", "ended")
END_REASONS = ("posture_changed", "evidence_lost", "not_detected", "processing_interrupted", "disabled", "restart",
               "camera_reconnected", "configuration_changed")


def new_session() -> str:
    return uuid.uuid4().hex[:12]


@dataclass(frozen=True)
class PostureKey:
    camera: str
    session: str
    epoch: int
    tid: int
    gen: int


@dataclass
class PostureConfig:
    threshold_s: float = 10.0      # supported evidence needed
    max_credit_s: float = 1.0      # one interval credits at most this much
    max_gap_s: float = 2.0         # a longer interval between two positives (or two negatives) earns nothing
    unknown_grace_s: float = 1.0   # candidate: an unknown interruption up to this long keeps the credit
    reset_gap_s: float = 6.0       # candidate: no positive this long -> reset
    neg_reset_n: int = 2           # candidate: this many negatives within neg_window_s (no positive between) -> reset
    neg_window_s: float = 2.0      # negative debounce window; older negatives are forgotten
    recover_s: float = 4.0         # event: this much SUPPORTED negative evidence -> ended (posture_changed)
    end_gap_s: float = 8.0         # event: no supported observation this long -> ended (evidence_lost)
    track_lost_s: float = 4.0      # event: no observation of the person this long -> not_detected / processing_interrupted
    min_quality: float = 0.66      # positives below this quality count as unknown
    max_obs_age_s: float = 2.0     # processed later than this after capture -> rejected as stale
    forget_s: float = 10.0         # tracker id unseen this long -> next sighting is a new generation

    def check(self):
        if not (3 <= self.threshold_s <= 120):
            raise ValueError("threshold_s must be within 3..120")
        if not (0 < self.max_credit_s <= self.max_gap_s < self.reset_gap_s):
            raise ValueError("need 0 < max_credit_s <= max_gap_s < reset_gap_s")
        if not (0 <= self.unknown_grace_s < self.reset_gap_s):
            raise ValueError("need 0 <= unknown_grace_s < reset_gap_s")
        if not (0 < self.min_quality <= 1) or self.max_obs_age_s <= 0 or self.recover_s <= 0:
            raise ValueError("invalid quality / age / recovery values")
        if self.neg_reset_n < 1 or self.track_lost_s <= 0 or self.end_gap_s <= self.max_gap_s or self.neg_window_s <= 0:
            raise ValueError("need neg_reset_n >= 1, neg_window_s > 0, track_lost_s > 0, end_gap_s > max_gap_s")
        return self


@dataclass
class Episode:
    key: PostureKey
    id: str
    state: str = OBSERVING
    supported_s: float = 0.0
    neg_s: float = 0.0                 # supported negative evidence during recovering
    onset_t: float | None = None       # capture time of the first positive of this candidate
    qualified_t: float | None = None
    ended_t: float | None = None       # = last supported observation (never invented)
    discovered_t: float | None = None  # when the end was determined
    end_reason: str | None = None
    last_t: float = 0.0                # capture time of the last accepted observation (any polarity)
    last_sup_t: float | None = None    # capture time of the last supported (positive or negative) observation
    last_pos_t: float | None = None
    prev_pol: str | None = None        # polarity of the previous accepted observation
    unk_since: float | None = None     # first unknown after the last supported observation
    last_neg_t: float | None = None
    negs: int = 0
    neg_times: list = field(default_factory=list)
    category: str = ""
    reasons: list = field(default_factory=list)
    quality: float = 0.0
    counts: dict = field(default_factory=lambda: {POS: 0, NEG: 0, UNK: 0})
    box: tuple = ()
    db_id: int | None = None

    @property
    def active(self) -> bool:
        return self.state in (POSTURE, RECOVERING)


@dataclass
class Transition:
    kind: str                          # qualified | ended
    ep: Episode


class PostureManager:
    def __init__(self, cfg: PostureConfig | None = None, session: str | None = None):
        self.cfg = (cfg or PostureConfig()).check()
        self.session = session or new_session()
        self._gen: dict[tuple, int] = {}
        self._seen: dict[tuple, float] = {}
        self._epoch: dict[str, int] = {}
        self._cam_seen: dict[str, float] = {}
        self._eps: dict[PostureKey, Episode] = {}
        self._n = itertools.count(1)
        self.stats = {"accepted": 0, "late": 0, "stale": 0, "old_session": 0, "low_quality": 0, "resets": 0}

    # ---------------------------------------------------------------- identity
    def epoch(self, camera: str) -> int:
        return self._epoch.get(camera, 0)

    def key(self, camera: str, tid: int, t: float) -> PostureKey:
        ep = self.epoch(camera)
        ck = (camera, ep, tid)
        last = self._seen.get(ck)
        if last is None or t - last > self.cfg.forget_s:
            self._gen[ck] = self._gen.get(ck, 0) + 1
        self._seen[ck] = max(t, last or t)
        return PostureKey(camera, self.session, ep, tid, self._gen[ck])

    def current_key(self, camera: str, tid: int) -> PostureKey | None:
        ep = self.epoch(camera)
        g = self._gen.get((camera, ep, tid))
        return None if g is None else PostureKey(camera, self.session, ep, tid, g)

    def episode(self, key: PostureKey) -> Episode | None:
        return self._eps.get(key)

    def episodes(self) -> list[Episode]:
        return list(self._eps.values())

    # ---------------------------------------------------------------- evidence
    def observe(self, key: PostureKey, obs: Observation, now: float | None = None) -> list[Transition]:
        """now = processing time on the same monotonic clock as obs.t (defaults to obs.t)."""
        cfg, now = self.cfg, obs.t if now is None else now
        if key.session != self.session or key.epoch != self.epoch(key.camera):
            self.stats["old_session"] += 1
            return []
        ep = self._eps.get(key)
        if ep is not None and obs.t <= ep.last_t:
            self.stats["late"] += 1                        # out of order / duplicate capture time
            return []
        if now - obs.t > cfg.max_obs_age_s:
            self.stats["stale"] += 1
            return []
        pol = obs.polarity
        if pol == POS and obs.quality < cfg.min_quality:
            pol = UNK
            self.stats["low_quality"] += 1
        self.stats["accepted"] += 1
        out: list[Transition] = []
        if ep is not None:
            out += self._expire(ep, obs.t)                 # timeouts BEFORE crediting this observation
        if ep is None or ep.state in (OBSERVING, ENDED):
            if pol != POS:
                if ep is not None:
                    ep.last_t, ep.prev_pol = obs.t, pol
                return out                                 # nothing to track until a first positive
            if ep is None:
                ep = self._eps[key] = Episode(key, self._new_id())
            elif ep.state == ENDED or ep.db_id is not None:
                self._renew(ep)                            # a new candidate is a new event, never the old row
            self._start_candidate(ep, obs.t)
        ep.counts[pol] += 1
        ep.quality, ep.category, ep.reasons = obs.quality, obs.category, list(obs.reasons)
        if pol == POS:
            out += self._positive(ep, obs.t)
        elif pol == NEG:
            out += self._negative(ep, obs.t)
        else:
            if ep.unk_since is None:
                ep.unk_since = obs.t
            ep.prev_pol = UNK
        ep.last_t = obs.t
        return out

    def _positive(self, ep: Episode, t: float) -> list[Transition]:
        cfg = self.cfg
        if ep.state == CANDIDATE:
            if ep.prev_pol == UNK and ep.unk_since is not None and t - ep.unk_since > cfg.unknown_grace_s:
                self._reset(ep, t)                         # long unknown interruption: start again from here
            elif ep.prev_pol == POS and ep.last_pos_t is not None and t - ep.last_pos_t <= cfg.max_gap_s:
                ep.supported_s += min(t - ep.last_pos_t, cfg.max_credit_s)
        elif ep.state == RECOVERING:
            ep.state, ep.neg_s, ep.last_neg_t = POSTURE, 0.0, None
        elif ep.state == POSTURE and ep.prev_pol == POS and ep.last_pos_t is not None and t - ep.last_pos_t <= cfg.max_gap_s:
            ep.supported_s += min(t - ep.last_pos_t, cfg.max_credit_s)
        ep.last_pos_t = ep.last_sup_t = t
        ep.prev_pol, ep.unk_since, ep.negs, ep.neg_times = POS, None, 0, []
        if ep.state == CANDIDATE and ep.supported_s >= cfg.threshold_s:
            ep.state, ep.qualified_t = POSTURE, t          # crossed on THIS fresh positive
            return [Transition("qualified", ep)]
        return []

    def _negative(self, ep: Episode, t: float) -> list[Transition]:
        cfg = self.cfg
        out = []
        ep.neg_times = [x for x in ep.neg_times if t - x <= cfg.neg_window_s] + [t]
        ep.negs = len(ep.neg_times)
        if ep.state == CANDIDATE:
            if ep.negs >= cfg.neg_reset_n:
                self._reset(ep, None)
                self.stats["resets"] += 1
        else:
            if ep.state == POSTURE:
                ep.state, ep.neg_s = RECOVERING, 0.0
            elif ep.prev_pol == NEG and ep.last_neg_t is not None and t - ep.last_neg_t <= cfg.max_gap_s:
                ep.neg_s += min(t - ep.last_neg_t, cfg.max_credit_s)
            ep.last_neg_t = t
            if ep.neg_s >= cfg.recover_s:
                out.append(self._end(ep, "posture_changed", t, t))
        ep.last_sup_t = t
        ep.prev_pol, ep.unk_since = NEG, None
        return out

    def camera_seen(self, camera: str, t: float):
        """The service processed a frame of this camera at t (context for honest end reasons)."""
        self._cam_seen[camera] = max(t, self._cam_seen.get(camera, 0.0))

    def _expire(self, ep: Episode, now: float) -> list[Transition]:
        cfg = self.cfg
        if ep.state == CANDIDATE:
            ref = ep.last_pos_t if ep.last_pos_t is not None else ep.last_t
            if now - ref > cfg.reset_gap_s:
                self._reset(ep, None)
                self.stats["resets"] += 1
        elif ep.active:
            if now - ep.last_t > cfg.track_lost_s:
                processed = self._cam_seen.get(ep.key.camera, 0.0) > ep.last_t + 1.0
                return [self._end(ep, "not_detected" if processed else "processing_interrupted",
                                  ep.last_sup_t or ep.last_t, now)]
            if now - (ep.last_sup_t or ep.last_t) > cfg.end_gap_s:
                return [self._end(ep, "evidence_lost", ep.last_sup_t or ep.last_t, now)]
        return []

    def tick(self, now: float) -> list[Transition]:
        """Time-based resets/ends (no observations: lost track, occlusion, stalled stream, dropped work)."""
        out = []
        for key, ep in list(self._eps.items()):
            out += self._expire(ep, now)
            if ep.state in (OBSERVING, ENDED) and now - ep.last_t > self.cfg.forget_s:
                del self._eps[key]
        for ck, t in list(self._seen.items()):
            if now - t > 10 * self.cfg.forget_s:
                del self._seen[ck]
                if ck[1] != self.epoch(ck[0]):
                    self._gen.pop(ck, None)                # generations of a finished stream epoch
        return out

    # ---------------------------------------------------------------- external lifecycle
    def finalize_all(self, reason: str, now: float) -> list[Transition]:
        out = [self._end(ep, reason, ep.last_sup_t or ep.last_t, now) for ep in self._eps.values() if ep.active]
        self._eps.clear()
        return out

    def finalize_camera(self, camera: str, reason: str, now: float) -> list[Transition]:
        """Camera reconnected: every key of the old epoch ends; tracker ids of the new stream start fresh."""
        out = []
        for key, ep in list(self._eps.items()):
            if key.camera == camera:
                if ep.active:
                    out.append(self._end(ep, reason, ep.last_sup_t or ep.last_t, now))
                del self._eps[key]
        self._epoch[camera] = self.epoch(camera) + 1
        return out

    # ---------------------------------------------------------------- helpers
    def _new_id(self) -> str:
        return f"{self.session}-{next(self._n)}"

    def _renew(self, ep: Episode):
        ep.id, ep.db_id = self._new_id(), None
        ep.qualified_t = ep.ended_t = ep.discovered_t = ep.end_reason = None
        ep.counts = {POS: 0, NEG: 0, UNK: 0}

    def _start_candidate(self, ep: Episode, t: float):
        ep.state, ep.onset_t, ep.supported_s, ep.neg_s = CANDIDATE, t, 0.0, 0.0
        ep.last_pos_t = ep.last_neg_t = ep.unk_since = None
        ep.prev_pol, ep.negs, ep.neg_times = None, 0, []

    def _reset(self, ep: Episode, t: float | None):
        """Candidate accumulation back to zero; with `t` (a positive at t) the new candidate starts there."""
        if t is None:
            ep.state, ep.onset_t = OBSERVING, None
        else:
            ep.onset_t = t
        ep.supported_s, ep.neg_s, ep.negs, ep.neg_times = 0.0, 0.0, 0, []
        ep.last_pos_t = ep.last_neg_t = ep.unk_since = None
        ep.prev_pol = None

    def _end(self, ep: Episode, reason: str, ended_t: float, discovered_t: float) -> Transition:
        ep.state, ep.ended_t, ep.discovered_t, ep.end_reason = ENDED, ended_t, discovered_t, reason
        tr = Transition("ended", Episode(**{**ep.__dict__, "counts": dict(ep.counts), "reasons": list(ep.reasons)}))
        self._reset(ep, None)
        ep.state = ENDED
        return tr
