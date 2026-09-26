"""Possible-sleeping-posture episodes (EXPERIMENTAL). Independent of the phone EpisodeManager - no shared state.

Identity: PostureKey(camera, session, tracker id, generation). `session` is new on every process start, `generation`
increments when a tracker id reappears after `forget_s` (DeepStream reuses ids). A candidate is NEVER transferred to
another tracker id; a new key starts from zero.

States: observing -> candidate -> possible_sleeping_posture -> recovering -> ended
Evidence time (the 10 s rule):
  * time is counted on observation CAPTURE timestamps, only between two CONSECUTIVE positive observations of the same
    key, each interval capped at `max_credit_s` (one observation can never stand for a long stretch);
  * an interval longer than `max_gap_s` earns nothing (stream stall, lost detection, dropped work);
  * unknown observations (occlusion, low visibility, phone in hand, frozen frame, motion not yet measurable) add NO
    time and break the chain: the next positive only starts a new interval;
  * a candidate resets after `reset_gap_s` without a positive, or on `neg_reset_n` negatives in a row;
  * the threshold is crossed only by a fresh positive observation (credit changes only on positives);
  * onset (first positive), qualification time, end time and accumulated supported time are kept separately.
Recovery hysteresis: in possible_sleeping_posture, negatives move it to `recovering`; it ends only after
`recover_s` of negative evidence with no positive (one noisy observation cannot flicker the UI); a positive during
recovering returns to possible_sleeping_posture. No positive for `end_gap_s` (lost track, stall) also ends it.
Late / out-of-order observations (capture time not after the last one) and stale ones (older than `max_obs_age_s`
when processed) are rejected and counted.
"""
from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field

from app.posture.features import NEG, POS, UNK, Observation

OBSERVING, CANDIDATE, POSTURE, RECOVERING, ENDED = ("observing", "candidate", "possible_sleeping_posture",
                                                    "recovering", "ended")


@dataclass(frozen=True)
class PostureKey:
    camera: str
    session: str
    tid: int
    gen: int


@dataclass
class PostureConfig:
    threshold_s: float = 10.0      # supported evidence needed
    max_credit_s: float = 1.0      # one positive observation credits at most this interval
    max_gap_s: float = 2.0         # a longer interval between positives earns nothing
    reset_gap_s: float = 6.0       # candidate: no positive this long -> reset
    neg_reset_n: int = 2           # candidate: this many negatives in a row -> reset
    recover_s: float = 4.0         # posture: sustained negative evidence this long -> ended
    end_gap_s: float = 8.0         # posture/recovering: no positive this long (lost/occluded/stalled) -> ended
    min_quality: float = 0.66      # observations below this quality count as unknown
    max_obs_age_s: float = 2.0     # processed later than this after capture -> rejected as stale
    forget_s: float = 10.0         # tracker id unseen this long -> next sighting is a new generation


@dataclass
class Episode:
    key: PostureKey
    id: str
    state: str = OBSERVING
    supported_s: float = 0.0
    onset_t: float | None = None       # capture time of the first positive of this candidate
    qualified_t: float | None = None
    ended_t: float | None = None
    last_t: float = 0.0                # capture time of the last accepted observation
    last_pos_t: float | None = None    # capture time of the last positive (chain anchor)
    chain_ok: bool = False             # the last accepted observation was positive (an interval may be credited)
    negs: int = 0
    neg_since: float | None = None
    category: str = ""
    reasons: list = field(default_factory=list)
    quality: float = 0.0
    counts: dict = field(default_factory=lambda: {POS: 0, NEG: 0, UNK: 0})
    db_id: int | None = None

    @property
    def progress(self) -> float:
        return min(self.supported_s, 1e9)


@dataclass
class Transition:
    kind: str                          # qualified | ended
    ep: Episode


class PostureManager:
    def __init__(self, cfg: PostureConfig | None = None, session: str | None = None):
        self.cfg = cfg or PostureConfig()
        self.session = session or format(int(time.time()) % 0xFFFFFF, "06x") + "p"
        self._gen: dict[tuple, int] = {}
        self._seen: dict[tuple, float] = {}
        self._eps: dict[PostureKey, Episode] = {}
        self._n = itertools.count(1)
        self.stats = {"accepted": 0, "late": 0, "stale": 0, "low_quality": 0}

    # ---------------------------------------------------------------- identity
    def key(self, camera: str, tid: int, t: float) -> PostureKey:
        ck = (camera, tid)
        last = self._seen.get(ck)
        if last is None or t - last > self.cfg.forget_s:
            self._gen[ck] = self._gen.get(ck, 0) + 1
        self._seen[ck] = max(t, last or t)
        return PostureKey(camera, self.session, tid, self._gen[ck])

    def episode(self, key: PostureKey) -> Episode | None:
        return self._eps.get(key)

    def episodes(self) -> list[Episode]:
        return list(self._eps.values())

    # ---------------------------------------------------------------- evidence
    def observe(self, key: PostureKey, obs: Observation, now: float | None = None) -> list[Transition]:
        """now = processing time on the same clock as obs.t (defaults to obs.t)."""
        cfg, now = self.cfg, obs.t if now is None else now
        if key.session != self.session:
            self.stats["late"] += 1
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
        if ep is None:
            if pol != POS:
                return []                                  # nothing to track until a first positive
            ep = self._eps[key] = Episode(key, f"{self.session}-{next(self._n)}")
        ep.counts[pol] += 1
        ep.quality, ep.category, ep.reasons = obs.quality, obs.category, list(obs.reasons)
        out: list[Transition] = []
        if pol == POS:
            if ep.state in (OBSERVING, ENDED):
                if ep.state == ENDED or ep.db_id is not None:      # a new candidate is a new event, never the old row
                    ep.id, ep.db_id, ep.qualified_t, ep.ended_t = f"{self.session}-{next(self._n)}", None, None, None
                ep.state, ep.onset_t, ep.supported_s = CANDIDATE, obs.t, 0.0
            elif ep.chain_ok and ep.last_pos_t is not None and obs.t - ep.last_pos_t <= cfg.max_gap_s:
                ep.supported_s += min(obs.t - ep.last_pos_t, cfg.max_credit_s)
            if ep.state == RECOVERING:
                ep.state = POSTURE
            ep.last_pos_t, ep.chain_ok, ep.negs, ep.neg_since = obs.t, True, 0, None
            if ep.state == CANDIDATE and ep.supported_s >= cfg.threshold_s:
                ep.state, ep.qualified_t = POSTURE, obs.t          # crossed on THIS fresh positive
                out.append(Transition("qualified", ep))
        elif pol == NEG:
            ep.chain_ok = False
            ep.negs += 1
            ep.neg_since = ep.neg_since or obs.t
            if ep.state == CANDIDATE and ep.negs >= cfg.neg_reset_n:
                self._reset(ep)
            elif ep.state == POSTURE:
                ep.state = RECOVERING
            elif ep.state == RECOVERING and obs.t - ep.neg_since >= cfg.recover_s:
                out.append(self._end(ep, obs.t))
        else:                                                   # unknown: no time, chain broken, state kept
            ep.chain_ok = False
        ep.last_t = obs.t
        return out

    def tick(self, now: float) -> list[Transition]:
        """Time-based resets/ends (no observations: lost track, occlusion, stalled stream, dropped work)."""
        out = []
        for key, ep in list(self._eps.items()):
            ref = ep.last_pos_t if ep.last_pos_t is not None else ep.last_t
            if ep.state == CANDIDATE and now - ref > self.cfg.reset_gap_s:
                self._reset(ep)
            elif ep.state in (POSTURE, RECOVERING) and now - ref > self.cfg.end_gap_s:
                out.append(self._end(ep, ref))
            if ep.state in (OBSERVING, ENDED) and now - ep.last_t > self.cfg.forget_s:
                del self._eps[key]
        for ck, t in list(self._seen.items()):
            if now - t > 10 * self.cfg.forget_s:
                del self._seen[ck]
        return out

    def _reset(self, ep: Episode):
        ep.state, ep.supported_s, ep.onset_t = OBSERVING, 0.0, None
        ep.last_pos_t, ep.chain_ok, ep.negs, ep.neg_since = None, False, 0, None

    def _end(self, ep: Episode, t: float) -> Transition:
        ep.state, ep.ended_t = ENDED, t
        tr = Transition("ended", Episode(**{**ep.__dict__}))
        self._reset(ep)
        ep.state = ENDED
        return tr
