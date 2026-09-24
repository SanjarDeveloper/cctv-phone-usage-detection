"""One authoritative phone-use episode manager.

Identity
--------
A tracked person is a TrackKey (camera index, session, tracker id, generation). `session` is new
on every process start and `generation` increments when DeepStream reuses a tracker id after
the old track was forgotten, so a verifier answer for an expired or reused track can never be
applied to a different person (`is_live`). Tracker ids are temporary; they are NOT employees.

Time
----
All elapsed-time logic uses monotonic seconds (`time.monotonic()`), taken at CAPTURE time for
evidence (when the crop left the frame) - never at answer arrival. Wall-clock timestamps are kept
alongside only for the database / UI / latency reports.

Evidence semantics (the 3-second rule)
--------------------------------------
Observations are POS (verified phone use), NEG (verified not using) or UNK (uncertain / malformed).
  * SUPPORTED use = the sum of the gaps between CONSECUTIVE positive answers of that person, each
    gap capped at `pos_ttl_s`. An interval that ends in an uncertain or negative answer is never
    credited (we do not know when the use stopped), a single "yes" credits nothing on its own and
    can never authorise indefinite use, and an unobserved gap counts at most pos_ttl_s. Every
    interval between two answers is visited exactly once, so nothing is double-counted.
  * UNK (uncertain / occluded / malformed) PAUSES: no credit, no reset, and it is never counted
    as negative evidence.
  * NEG is explicit counter-evidence, never treated like an occlusion. Continuity rule:
      - the time after a NEG is never credited;
      - negative debounce: at most `neg_debounce_n` isolated NEG answers are tolerated within any
        `neg_window_s` window of a candidate (a single misread frame does not restart the clock);
      - sustained negative evidence resets the candidate: `neg_reset_n` NEGs in a row, or more
        than `neg_debounce_n` NEGs inside `neg_window_s` (so yes/no/yes/no alternation resets).
  * No POS for longer than `pause_max_s` (unknowns, negatives or no observations at all)
    resets a candidate.
  * Reported durations: `credit` / `active_use_s` = SUPPORTED use (only credited intervals);
    span = first to last positive (ELAPSED). They differ whenever evidence was paused.
  * ALERT when accumulated credit >= `usage_s`, evaluated only when a POS arrives, so the
    confirmation is always fresh. Evidence therefore spans >= usage_s by construction.
  * An alerted (ACTIVE) episode keeps counting `active_use_s` with the same rule and ends after
    `end_s` without a POS. `end_s` is also the de-duplication window: a pause shorter than end_s
    stays in the same episode (one alert); `active_use_s` still only counts credited time, so
    interruptions are not reported as continuous use.

Track replacement (conservative handover)
----------------------------------------
When a track holding a candidate/active episode disappears, its episode may move to a NEW track
only if: the new track was first seen AFTER the old one was last seen (never co-visible), within
`handover_s`, it overlaps the old last box (IoU >= `handover_iou`), it is the only such new track,
and it is not claimed by another lost episode. Anything ambiguous: no transfer (the episode
ends; a new one starts from zero if the person keeps using the phone).
"""
from __future__ import annotations

import itertools
import threading
import time
from dataclasses import dataclass, field

POS, NEG, UNK = "pos", "neg", "unk"
IDLE, CANDIDATE, ACTIVE = "idle", "candidate", "active"


@dataclass(frozen=True)
class TrackKey:
    cam: int
    session: str
    tid: int
    gen: int


@dataclass
class EpisodeConfig:
    usage_s: float = 3.0
    pos_ttl_s: float = 1.2
    pause_max_s: float = 2.5
    neg_reset_n: int = 2             # consecutive NEG answers that reset a candidate
    neg_debounce_n: int = 1          # isolated NEG answers tolerated per window
    neg_window_s: float = 3.0
    end_s: float = 6.0
    track_lost_s: float = 1.0        # not seen for this long -> lost (handover / end)
    handover_s: float = 2.0
    handover_iou: float = 0.3
    forget_s: float = 10.0           # tracker id unseen this long -> next sighting is a new generation


@dataclass
class Episode:
    id: str                          # stable, independent of tracker ids: "<session>-<n>"
    camera: int
    key: TrackKey                    # current holder
    keys: list = field(default_factory=list)
    state: str = CANDIDATE
    first_pos: float = 0.0           # monotonic, first POS of the candidate
    first_pos_wall: float = 0.0
    last_pos: float = 0.0
    last_obs: float = 0.0
    last_kind: str = POS
    credit: float = 0.0              # credited seconds of the build-up (the 3 s clock)
    active_use_s: float = 0.0        # credited seconds over the whole episode
    negs: int = 0                    # consecutive NEG answers
    neg_times: list = field(default_factory=list)   # capture times of recent NEGs (candidate)
    alert_mono: float | None = None
    alert_wall: float | None = None
    threshold_mono: float | None = None   # capture time of the POS that crossed usage_s
    db_id: int | None = None
    box: tuple | None = None
    # analytics: credited intervals not yet handed to the recorder (bounded; see drain_evidence)
    segs: list = field(default_factory=list)
    seg_seq: int = 0

    def wall(self, t: float) -> float:
        """Monotonic capture time -> wall clock, anchored at the first positive (same mapping as the
        incident's started/ended timestamps, so segments and incident rows always agree)."""
        return self.first_pos_wall + (t - self.first_pos)

    @property
    def span_s(self) -> float:
        """Elapsed time from the first to the last positive (supported use is `credit` / `active_use_s`)."""
        return max(0.0, self.last_pos - self.first_pos)

    def view(self, now: float) -> dict:
        return {"episode": self.id, "state": self.state, "credit": round(self.credit, 2),
                "active_use_s": round(self.active_use_s, 2),
                "span_s": round(max(0.0, self.last_pos - self.first_pos), 2),
                "pos_age_s": round(now - self.last_pos, 2)}


@dataclass
class Transition:
    kind: str                        # "alert" | "end" | "handover" | "reset"
    episode: Episode
    old_key: TrackKey | None = None
    reason: str = ""


@dataclass
class _Track:
    key: TrackKey
    first_seen: float
    last_seen: float
    box: tuple | None = None
    last_obs_capture: float = -1e18  # capture time of the last applied observation


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


class EpisodeManager:
    """Thread-safe: the video probe reports sightings, the verifier thread reports answers,
    a timer calls tick(). Every method returns the transitions it caused."""

    def __init__(self, cfg: EpisodeConfig | None = None, session: str | None = None, name: str = "vlm"):
        self.cfg = cfg or EpisodeConfig()
        self.session = session or format(int(time.time()) % 0xFFFFFF, "06x")
        self.name = name
        self._lock = threading.RLock()
        self._tracks: dict[tuple, _Track] = {}      # (cam, tid) -> current generation
        self._gen: dict[tuple, int] = {}
        self._eps: dict[TrackKey, Episode] = {}     # holder key -> episode
        self._seq = itertools.count(1)
        self._ended: list[Episode] = []              # alerted episodes whose evidence is not drained yet
        self.stats = {"stale_results": 0, "out_of_order": 0, "handovers": 0, "alerts": 0}

    # ------------------------------------------------------------------ tracks
    def sighting(self, cam: int, tid: int, box, now: float) -> TrackKey:
        """A person is visible in a frame. Returns the live key for (cam, tid)."""
        with self._lock:
            t = self._tracks.get((cam, tid))
            if t is None or now - t.last_seen > self.cfg.forget_s:
                g = self._gen.get((cam, tid), 0) + 1
                self._gen[(cam, tid)] = g
                t = _Track(TrackKey(cam, self.session, tid, g), now, now, tuple(box) if box else None)
                self._tracks[(cam, tid)] = t
            t.last_seen = now
            if box is not None:
                t.box = tuple(box)
                ep = self._eps.get(t.key)
                if ep:
                    ep.box = t.box
            return t.key

    def key_for(self, cam: int, tid: int) -> TrackKey | None:
        with self._lock:
            t = self._tracks.get((cam, tid))
            return t.key if t else None

    def is_live(self, key: TrackKey) -> bool:
        with self._lock:
            t = self._tracks.get((key.cam, key.tid))
            return t is not None and t.key == key

    def episode_of(self, key: TrackKey) -> Episode | None:
        with self._lock:
            return self._eps.get(key)

    def episodes(self) -> list[Episode]:
        with self._lock:
            return list(self._eps.values())

    # ------------------------------------------------------------------ evidence
    def observe(self, key: TrackKey, kind: str, t: float, wall: float | None = None) -> list[Transition]:
        """kind in POS/NEG/UNK, t = monotonic CAPTURE time of the evidence."""
        assert kind in (POS, NEG, UNK)
        with self._lock:
            tr = self._tracks.get((key.cam, key.tid))
            if tr is None or tr.key != key:
                self.stats["stale_results"] += 1
                return []
            if t <= tr.last_obs_capture:
                self.stats["out_of_order"] += 1
                return []
            tr.last_obs_capture = t
            ep = self._eps.get(key)
            out: list[Transition] = []
            if ep is None:
                if kind != POS:
                    return []
                ep = Episode(f"{self.session}-{next(self._seq)}", key.cam, key, [key],
                             first_pos=t, first_pos_wall=wall or time.time(), last_pos=t, last_obs=t,
                             box=tr.box)
                self._eps[key] = ep
                return self._check_alert(ep, t, wall)
            # credit the gap between two CONSECUTIVE positives (capped)
            if ep.last_kind == POS and kind == POS:
                c = min(t - ep.last_obs, self.cfg.pos_ttl_s)
                if c > 0:
                    phase = "buildup" if ep.state == CANDIDATE else "active"
                    ep.active_use_s += c
                    if ep.state == CANDIDATE:
                        ep.credit += c
                    self._record(ep, t, c, t - ep.last_obs, phase)
            ep.last_obs, ep.last_kind = t, kind
            if kind == POS:
                if ep.state == CANDIDATE and t - ep.last_pos > self.cfg.pause_max_s:
                    self._restart(ep, t, wall)            # too long without a positive: start over
                ep.last_pos, ep.negs = t, 0
                out += self._check_alert(ep, t, wall)
            elif kind == NEG:
                ep.negs += 1
                if ep.state == CANDIDATE:
                    ep.neg_times = [x for x in ep.neg_times if t - x < self.cfg.neg_window_s] + [t]
                    if ep.negs >= self.cfg.neg_reset_n:
                        out += self._drop(ep, "negative_sustained")
                    elif len(ep.neg_times) > self.cfg.neg_debounce_n:
                        out += self._drop(ep, "negative_repeated")
            return out

    def _restart(self, ep: Episode, t: float, wall):
        ep.first_pos, ep.first_pos_wall, ep.credit, ep.negs = t, wall or time.time(), 0.0, 0
        ep.active_use_s, ep.neg_times = 0.0, []
        ep.segs = []                              # the discarded build-up is not evidence of anything

    MAX_BUFFER = 256                              # pre-confirmation / between-drain buffer bound

    def _record(self, ep: Episode, t: float, credit: float, gap: float, phase: str):
        """Remember one credited interval (memory only; the recorder thread persists it). Allocation
        policy: the credited seconds end at the positive answer that closed the interval."""
        ep.seg_seq += 1
        end = ep.wall(t)
        ep.segs.append([ep.seg_seq, end - credit, end, credit, gap, phase])
        if len(ep.segs) > self.MAX_BUFFER:        # merge the two oldest: totals stay exact, timing coarser
            a, b = ep.segs[0], ep.segs[1]
            ep.segs[:2] = [[b[0], a[1], b[2], a[3] + b[3], a[4] + b[4], b[5]]]

    def drain_evidence(self) -> list[dict]:
        """Hand over credited intervals of alerted episodes (active + ended since the last call).
        Candidates keep theirs until they qualify (evidence from the episode start is retained) or are
        discarded. Memory-only and O(new segments): safe to call from the main-loop timer."""
        out = []
        with self._lock:
            done, self._ended = self._ended, []
            for ep, final in [(e, False) for e in self._eps.values() if e.state == ACTIVE] + [(e, True) for e in done]:
                segs, ep.segs = ep.segs, []
                out.append({"episode": ep.id, "cam": ep.camera, "segs": segs, "final": final,
                            "supported_s": ep.active_use_s, "span_s": ep.span_s,
                            "last_pos_wall": ep.wall(ep.last_pos)})
        return out

    def _check_alert(self, ep: Episode, t: float, wall) -> list[Transition]:
        if ep.state == CANDIDATE and ep.credit >= self.cfg.usage_s - 1e-6:
            ep.state = ACTIVE
            ep.threshold_mono = t
            ep.alert_mono, ep.alert_wall = time.monotonic(), time.time()
            self.stats["alerts"] += 1
            return [Transition("alert", ep)]
        return []

    def _drop(self, ep: Episode, reason: str) -> list[Transition]:
        self._eps.pop(ep.key, None)
        if ep.state == ACTIVE:
            ep.state = IDLE
            self._ended.append(ep)
            if len(self._ended) > 1000:              # recorder not running: never grow without bound
                self._ended.pop(0)
            return [Transition("end", ep, reason=reason)]
        ep.state = IDLE
        return [Transition("reset", ep, reason=reason)]

    # ------------------------------------------------------------------ time passes
    def tick(self, now: float) -> list[Transition]:
        out: list[Transition] = []
        with self._lock:
            for ep in list(self._eps.values()):
                limit = self.cfg.end_s if ep.state == ACTIVE else self.cfg.pause_max_s
                if now - ep.last_pos > limit:
                    out += self._drop(ep, "no_evidence")
            out += self._handovers(now)
            for k, tr in list(self._tracks.items()):
                if now - tr.last_seen > self.cfg.forget_s and tr.key not in self._eps:
                    del self._tracks[k]
        return out

    def _handovers(self, now: float) -> list[Transition]:
        out = []
        lost = [(ep, self._tracks.get((ep.key.cam, ep.key.tid))) for ep in self._eps.values()]
        lost = [(ep, tr) for ep, tr in lost
                if tr is not None and now - tr.last_seen > self.cfg.track_lost_s]
        claims: dict[TrackKey, list] = {}
        for ep, old in lost:
            if now - old.last_seen > self.cfg.handover_s:
                out += self._drop(ep, "track_lost")
                continue
            if old.box is None:
                continue
            news = [t for t in self._tracks.values()
                    if t.key.cam == old.key.cam and t.key != old.key
                    and t.first_seen > old.last_seen                    # never co-visible
                    and t.first_seen - old.last_seen <= self.cfg.handover_s
                    and t.key not in self._eps
                    and t.box is not None and _iou(t.box, old.box) >= self.cfg.handover_iou]
            if len(news) == 1:
                claims.setdefault(news[0].key, []).append(ep)
        for new_key, eps in claims.items():
            if len(eps) != 1:
                continue                      # two lost episodes want the same new track: ambiguous
            ep = eps[0]
            old_key = ep.key
            self._eps.pop(old_key, None)
            ep.key = new_key
            ep.keys.append(new_key)
            self._eps[new_key] = ep
            nt = self._tracks[(new_key.cam, new_key.tid)]
            nt.last_obs_capture = max(nt.last_obs_capture, ep.last_obs)
            self.stats["handovers"] += 1
            out.append(Transition("handover", ep, old_key=old_key))
        return out


def alert_policy(source: str, judge_mode: str, verifier_ok: bool, outage_policy: str = "hold") -> tuple[bool, bool]:
    """Who may send an alert. -> (authoritative, verified).

    source "vlm": verifier answers; "fpi": the detector rule.
      judge_mode "vlm":  the verifier is authoritative. While it is DOWN, the detector rule alerts
                         only with outage_policy "unverified", and those alerts are verified=False
                         (labelled UNVERIFIED everywhere). "hold" = nobody alerts.
      judge_mode "yolo": the detector rule is authoritative (verified=False: no verifier involved).
    """
    if source == "vlm":
        return judge_mode == "vlm", True
    if judge_mode == "yolo":
        return True, False
    return (not verifier_ok and outage_policy == "unverified"), False
