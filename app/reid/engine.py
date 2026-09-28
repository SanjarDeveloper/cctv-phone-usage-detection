"""Same-day anonymous global identity - association engine (docs/REID.md §5). SHADOW / dashboard only.

Three independent concepts:
  local tracklet   (day, camera, process session, stream epoch, tracker id, generation) - never rewritten
  daily identity   stable uuid + display label "P-0042" valid for ONE local day (Asia/Tashkent); never cross-day
  phone episode    unchanged (app/episodes.py) - this module never touches it, and nothing here merges phone timers,
                   suppresses alerts or rewrites analytics
Every tracklet belongs to exactly one identity at a time. An ASSOCIATION EDGE records why a tracklet was attached to
an identity: founder | system (automatic) | human_confirmed; a POSSIBLE match is an edge that does NOT move the
tracklet (separate identities, evidence recorded). Rejected / split edges are kept (versioned, never deleted).
Only single tracklets are attached (never whole groups): A~B and B~C never make A=C without C itself passing every
check against the identity's accepted evidence.

Evidence paths (all need REPEATED evidence over time, never a single frame):
  geometry overlap    simultaneous views agree on the floor position (only when BOTH cameras have a validated
                      calibration AND a measured time alignment; otherwise disabled - never assumed)
  appearance overlap  simultaneous views, mutual best appearance match with a margin over every competitor, held
                      over `app_steps` independent embedding updates; POSSIBLE only unless `appearance_auto_confirm`
  reappearance        same-day re-entry (same or other camera) against inactive identities; POSSIBLE only unless
                      `auto_reappear`
Incorrect merges are worse than missed matches: every automatic decision needs sufficient evidence AND separation
from competitors AND no contradiction; otherwise it abstains ("possible" or nothing). Scores are cosine similarities
and floor distances - NOT calibrated probabilities. Thresholds are placeholders until tuning clips calibrate them.
"""
from __future__ import annotations

import math
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from collections import deque

import numpy as np

STATES = ("founder", "system", "human_confirmed", "possible", "rejected", "split")
ACCEPTED = ("founder", "system", "human_confirmed")
DISPLAY = ("provisional", "confirmed", "possible_match", "expired", "manually_corrected")

try:
    from zoneinfo import ZoneInfo
    _TZ = ZoneInfo("Asia/Tashkent")
except Exception:                                   # no tzdata in the image: Tashkent is UTC+5 without DST
    _TZ = timezone(timedelta(hours=5), "Asia/Tashkent")


def local_day(t: float, tz=None) -> str:
    """Daily scope in Asia/Tashkent, explicitly (never the host timezone). `tz` kept for callers passing hours."""
    z = _TZ if tz is None or isinstance(tz, (int, float)) else tz
    return datetime.fromtimestamp(t, z).strftime("%Y-%m-%d")


@dataclass
class ReidConfig:
    stable_s: float = 1.0                   # a tracklet gets an identity only after this age (fragments never do)
    expire_s: float = 5.0                   # unseen this long -> tracklet closed
    max_frame_age_s: float = 2.0            # observation older than this on arrival -> stale, ignored
    camera_offset_s: dict = field(default_factory=dict)   # capture = arrival - offset (MEASURED per camera)
    time_uncertainty_s: dict = field(default_factory=dict)  # measured inter-stream jitter per camera
    sync_measured: bool = False             # geometry simultaneity needs a measured alignment (docs/REID.md §4)
    # geometry overlap (simultaneous views)
    time_tol_s: float = 0.25
    floor_accept_m: float = 0.6
    floor_reject_m: float = 2.0
    confirm_obs: int = 8
    confirm_span_s: float = 1.5
    max_contra_ratio: float = 0.1
    appearance_reject: float = 0.30         # cosine below this contradicts a geometric match
    # appearance overlap (simultaneous views, no geometry)
    app_min_gallery: int = 3
    app_possible: float = 0.55
    app_confirm: float = 0.75
    app_margin: float = 0.08
    app_steps: int = 6                      # independent gallery updates with the same mutual best partner
    appearance_auto_confirm: bool = False   # off until tuning clips calibrate the thresholds
    # reappearance (same day)
    auto_reappear: bool = False
    reappear_base: float = 0.72
    reappear_per_hour: float = 0.04
    reappear_max: float = 0.88
    reappear_margin: float = 0.08
    possible_min: float = 0.60
    min_gallery: int = 3
    max_speed_mps: float = 3.0
    # gallery
    gallery_max: int = 12
    min_quality: float = 0.25
    dup_iou: float = 0.85
    identity_expire_s: float = 1800.0       # an identity unseen this long shows as expired (same day)
    # short-gap same-camera reassociation (tracker fragmentation: occlusion behind a monitor, a missed detection)
    short_gap_s: float = 3.0                # the new track must start within this after the old one ended
    short_gap_max_disp_h: float = 0.6       # centre displacement allowed, in box heights (plus speed allowance)
    short_gap_size_ratio: float = 1.6       # box height ratio allowed
    short_gap_min_sim: float = 0.70         # multi-view appearance support required (cosine, NOT a probability)
    short_gap_margin: float = 0.10          # separation from every other spatially plausible candidate
    short_gap_min_gallery: int = 2          # quality-controlled embeddings needed on EACH side
    short_gap_auto: bool = False            # False: record possible edges + 'would link' counts only (evaluation)


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


@dataclass
class GalleryItem:
    emb: np.ndarray
    q: float
    posture: str
    t: float


@dataclass
class Tracklet:
    tid: str                    # "day|camera|session|epoch|tracker_id|gen"
    day: str
    camera: str
    first_t: float
    last_t: float
    box: tuple = (0, 0, 0, 0)
    identity: str | None = None
    closed: bool = False
    first_box: tuple = (0, 0, 0, 0)
    close_reason: str = ""
    duplicate_of: str | None = None
    floor: deque = field(default_factory=lambda: deque(maxlen=64))     # (t, (x, y))
    gallery: list = field(default_factory=list)
    obs: int = 0
    updates: int = 0            # accepted embeddings (independent evidence counter)

    @property
    def local(self) -> dict:
        p = self.tid.split("|")
        return {"camera": p[1], "session": p[2], "epoch": int(p[3]), "tracker_id": int(p[4]), "gen": int(p[5])} \
            if len(p) == 6 else {"camera": self.camera}

    def floor_at(self, t: float, tol: float):
        best = None
        for ft, xy in reversed(self.floor):
            if abs(ft - t) <= tol and (best is None or abs(ft - t) < abs(best[0] - t)):
                best = (ft, xy)
            if ft < t - tol:
                break
        return best[1] if best else None


@dataclass
class Identity:
    uid: str
    day: str
    label: str
    created_t: float
    tracklets: set = field(default_factory=set)
    last_t: float = 0.0


@dataclass
class Edge:
    id: int
    day: str
    tracklet: str
    identity: str
    kind: str                   # founder | overlap | appearance | reappear | manual
    state: str
    components: dict
    reasons: list
    t: float
    actor: str = "system"
    superseded: bool = False
    alternatives: list = field(default_factory=list)   # [(label, score)] competitors at decision time
    revision: int = 1


@dataclass
class _PairEv:
    n_close: int = 0
    n_far: int = 0
    dsum: float = 0.0
    first_t: float = 0.0
    last_t: float = 0.0


@dataclass
class _AppEv:
    streak: int = 0
    last_sig: tuple = ()
    sims: list = field(default_factory=list)
    decided: bool = False


class ReidEngine:
    def __init__(self, cfg: ReidConfig | None = None, geometry_ok=None, store=None):
        self.cfg = cfg or ReidConfig()
        self.geometry_ok = geometry_ok or (lambda cam: False)
        self.store = store
        self.lock = threading.RLock()
        self.tracklets: dict[str, Tracklet] = {}
        self.identities: dict[str, Identity] = {}
        self.edges: list[Edge] = []
        self.pairs: dict[tuple, _PairEv] = {}
        self.app: dict[tuple, _AppEv] = {}
        self._decided: set = set()
        self.labels: dict[str, dict] = {}       # active tracklet -> label (rebuilt every step)
        self.audit: list[dict] = []
        self._label_n: dict[str, int] = {}
        self._last_cam_t: dict[str, float] = {}
        self.stats = {"stale_obs": 0, "stale_embeddings": 0, "clock_jumps": 0, "duplicates": 0,
                      "overlap_links": 0, "appearance_links": 0, "reappear_links": 0, "possible": 0,
                      "contradictions": 0, "camera_resets": 0, "births": 0, "closed_expired": 0,
                      "closed_reset": 0, "short_gap_candidates": 0, "short_gap_would_link": 0,
                      "short_gap_links": 0, "short_gap_abstain": 0, "labels_allocated": 0}

    # ------------------------------------------------------------ geometry is usable only with measured time too
    def _geo(self, cam: str) -> bool:
        return bool(self.cfg.sync_measured) and self.geometry_ok(cam)

    # ------------------------------------------------------------ observations (cheap; video-thread safe)
    def observe(self, camera: str, session: str, epoch: int, tracker_id: int, gen: int, t_arrival: float, box,
                floor_xy=None, now_wall: float | None = None) -> str | None:
        """One sighting of a local track. Returns the internal tracklet id (or None when stale)."""
        c = self.cfg
        now_wall = t_arrival if now_wall is None else now_wall
        if now_wall - t_arrival > c.max_frame_age_s:
            self.stats["stale_obs"] += 1
            return None
        t = t_arrival - c.camera_offset_s.get(camera, 0.0)
        with self.lock:
            prev = self._last_cam_t.get(camera)
            if prev is not None and (t < prev - 0.5 or t > prev + 30):
                self.stats["clock_jumps"] += 1          # clock discontinuity: pairing evidence across it is unsafe
                self._drop_pairs(camera)
            self._last_cam_t[camera] = t
            day = local_day(t)
            tid = f"{day}|{camera}|{session}|{epoch}|{tracker_id}|{gen}"
            tr = self.tracklets.get(tid)
            if tr is None:
                tr = self.tracklets[tid] = Tracklet(tid, day, camera, t, t, tuple(box), first_box=tuple(box))
                self.stats["births"] += 1
            if tr.closed or t < tr.last_t:              # closed (reset/expired) or out of order: never reopened
                return tid if not tr.closed else None
            tr.last_t, tr.box, tr.obs = t, tuple(box), tr.obs + 1
            if floor_xy is not None and self._geo(camera):
                tr.floor.append((t, (float(floor_xy[0]), float(floor_xy[1]))))
                self._pair_evidence(tr, t)
            return tid

    def camera_reset(self, camera: str) -> int:
        """The camera's stream restarted: its tracklets close NOW (tracker ids restart) and pair evidence is dropped."""
        with self.lock:
            n = 0
            for tr in self.tracklets.values():
                if tr.camera == camera and not tr.closed:
                    tr.closed, tr.close_reason = True, "stream_reset"
                    n += 1
            self.stats["closed_reset"] += n
            self._drop_pairs(camera)
            self._last_cam_t.pop(camera, None)
            self.stats["camera_resets"] += 1
            return n

    def add_embedding(self, tid: str, emb, quality: float, posture: str, t: float) -> bool:
        """An embedding computed off-thread. Rejected when the tracklet expired/closed or the result is stale: a
        delayed result can never reach a new generation / epoch (its key names the old one)."""
        with self.lock:
            tr = self.tracklets.get(tid)
            if tr is None or tr.closed or t < tr.first_t - 1 or quality < self.cfg.min_quality:
                self.stats["stale_embeddings"] += 1
                return False
            v = np.asarray(emb, np.float32)
            v = v / (np.linalg.norm(v) + 1e-9)
            g = tr.gallery
            if len(g) < self.cfg.gallery_max:
                g.append(GalleryItem(v, quality, posture, t))
            else:
                sims = [float(v @ x.emb) for x in g]    # keep diversity: replace the most redundant if better
                j = int(np.argmax(sims))
                if quality > g[j].q:
                    g[j] = GalleryItem(v, quality, posture, t)
            tr.updates += 1
            return True

    # ------------------------------------------------------------ periodic step (background thread)
    def step(self, now: float) -> None:
        c = self.cfg
        with self.lock:
            for tr in [t for t in self.tracklets.values() if not t.closed]:
                if now - tr.last_t > c.expire_s:
                    tr.closed, tr.close_reason = True, "unseen"
                    self.stats["closed_expired"] += 1
                    continue
                if tr.identity is None and tr.duplicate_of is None and tr.last_t - tr.first_t >= c.stable_s:
                    dup = self._duplicate(tr)
                    if dup:
                        tr.duplicate_of = dup
                        self.stats["duplicates"] += 1
                        continue
                    self._found(tr)
            self._short_gap_decisions(now)
            self._overlap_decisions(now)
            self._appearance_decisions(now)
            self._reappearance_decisions(now)
            self.labels = {t.tid: self.label_of(t.tid) for t in self.tracklets.values() if not t.closed and t.identity}

    # ------------------------------------------------------------ identities
    def _new_identity(self, day: str, t: float) -> Identity:
        """A new identity starts WITHOUT a daily P-number: one local track is not evidence of a distinct person
        (fragments, re-entries). The P-number is allocated when the identity gains a second accepted tracklet or a
        human review (`_ensure_label`)."""
        ident = Identity(str(uuid.uuid4()), day, "", t)
        self.identities[ident.uid] = ident
        return ident

    def _ensure_label(self, ident: Identity) -> str:
        if not ident.label:
            n = self._label_n.get(ident.day, 0) + 1
            self._label_n[ident.day] = n
            ident.label = f"P-{n:04d}"
            self.stats["labels_allocated"] += 1
        return ident.label

    def display_label(self, ident: Identity, tid: str | None = None) -> str:
        """P-number when allocated, otherwise the LOCAL fallback (camera#tracker id) - never implies a person."""
        if ident.label:
            return ident.label
        tr = self.tracklets.get(tid) if tid else None
        if tr is None:
            tr = next((self.tracklets[t] for t in ident.tracklets if t in self.tracklets), None)
        return f"{tr.camera}#{tr.local.get('tracker_id', '?')}" if tr else "local"


    def _found(self, tr: Tracklet):
        ident = self._new_identity(tr.day, tr.first_t)
        self._attach(tr, ident, "founder", "founder", {}, ["new stable tracklet"], "system")

    def _attach(self, tr, ident, kind, state, comp, reasons, actor, alternatives=()):
        if tr.identity and tr.identity in self.identities:
            self.identities[tr.identity].tracklets.discard(tr.tid)
        tr.identity = ident.uid
        ident.tracklets.add(tr.tid)
        ident.last_t = max(ident.last_t, tr.last_t)
        if state == "human_confirmed" or (state in ACCEPTED and len(ident.tracklets) > 1):
            self._ensure_label(ident)
        return self._edge(tr, ident, kind, state, comp, reasons, actor, alternatives)

    def _edge(self, tr, ident, kind, state, comp, reasons, actor, alternatives=()) -> Edge:
        rev = 1 + sum(1 for e in self.edges if e.tracklet == tr.tid)
        e = Edge(len(self.edges) + 1, tr.day, tr.tid, ident.uid, kind, state, comp, reasons, tr.last_t, actor,
                 alternatives=list(alternatives), revision=rev)
        self.edges.append(e)
        if self.store:
            self.store.edge(e)
        return e

    def accepted_members(self, ident: Identity) -> list[Tracklet]:
        """Tracklets whose CURRENT edge to this identity is accepted (founder/system/human) - gallery sources."""
        out = []
        for tid in ident.tracklets:
            e = self._current_edge(tid)
            if e and e.identity == ident.uid and e.state in ACCEPTED:
                out.append(self.tracklets[tid])
        return out

    def _current_edge(self, tid: str) -> Edge | None:
        for e in reversed(self.edges):
            if e.tracklet == tid and not e.superseded and e.state in ACCEPTED:
                return e
        return None

    # ------------------------------------------------------------ appearance
    @staticmethod
    def _gsim(a: list, b: list) -> float | None:
        """Quality-weighted mean of the top-3 pairwise cosines (multi-view, not one average), same posture preferred."""
        if not a or not b:
            return None
        pairs = []
        for x in a:
            for y in b:
                w = min(x.q, y.q) * (1.0 if x.posture == y.posture else 0.7)
                pairs.append((float(x.emb @ y.emb), w))
        pairs.sort(key=lambda p: p[0], reverse=True)
        top = pairs[:3]
        ws = sum(w for _, w in top) or 1e-9
        return sum(s * w for s, w in top) / ws

    def identity_gallery(self, ident: Identity) -> list:
        return [g for tr in self.accepted_members(ident) for g in tr.gallery]

    # ------------------------------------------------------------ contradictions (hard constraints)
    def contradiction(self, tr: Tracklet, ident: Identity) -> str | None:
        c = self.cfg
        if tr.day != ident.day:
            return "different_day"
        for m in self.accepted_members(ident):
            if m.tid == tr.tid:
                continue
            overlap = min(m.last_t, tr.last_t) - max(m.first_t, tr.first_t)
            if m.camera == tr.camera and overlap > 0.2:
                return "simultaneous_same_camera"     # two distinct people visible at once can never share an id
            if overlap > 0.2 and m.camera != tr.camera and self._geo(m.camera) and self._geo(tr.camera):
                for t, xy in list(tr.floor)[-20:]:
                    o = m.floor_at(t, c.time_tol_s)
                    if o is not None and math.dist(o, xy) > c.floor_reject_m:
                        return "impossible_simultaneous_location"
            if overlap <= 0 and m.floor and tr.floor:
                a, b = (m, tr) if m.last_t <= tr.first_t else (tr, m)
                gap = max(0.01, b.floor[0][0] - a.floor[-1][0])
                if math.dist(a.floor[-1][1], b.floor[0][1]) / gap > c.max_speed_mps:
                    return "implausible_travel"
        return None

    # ------------------------------------------------------------ 0. short-gap same-camera reassociation
    def _short_gap_decisions(self, now: float):
        """A new local track that starts right after another track of the SAME camera ended, at a compatible place
        and size, with multi-view appearance support and a clear margin over every other plausible predecessor.
        Separately configurable; with `short_gap_auto: false` it only records possible edges and counts what it
        WOULD link (evaluation). Never merges on a cosine alone; abstains on competition or missing evidence."""
        c = self.cfg
        for t in [x for x in self.tracklets.values() if x.identity and not x.closed and x.duplicate_of is None
                  and len(x.gallery) >= c.short_gap_min_gallery]:
            cur = self._current_edge(t.tid)
            if not cur or cur.state != "founder" or len(self.identities[t.identity].tracklets) > 1:
                continue
            if any(e.tracklet == t.tid and e.kind == "short_gap" for e in self.edges):
                continue                                   # decided once
            cands = []
            for s_ in self.tracklets.values():
                if s_.camera != t.camera or s_.tid == t.tid or s_.identity is None or s_.duplicate_of:
                    continue
                gap = t.first_t - s_.last_t
                if not (0 <= gap <= c.short_gap_s):
                    continue                               # overlapping in time = two people; too old = not short gap
                h = max(1.0, (s_.box[3] - s_.box[1] + t.first_box[3] - t.first_box[1]) / 2)
                ca = ((s_.box[0] + s_.box[2]) / 2, (s_.box[1] + s_.box[3]) / 2)
                cb = ((t.first_box[0] + t.first_box[2]) / 2, (t.first_box[1] + t.first_box[3]) / 2)
                disp = math.dist(ca, cb) / h
                ratio = max(s_.box[3] - s_.box[1], 1) / max(t.first_box[3] - t.first_box[1], 1)
                ratio = max(ratio, 1 / ratio)
                if disp > c.short_gap_max_disp_h + 0.5 * gap or ratio > c.short_gap_size_ratio:
                    continue                               # impossible motion / different size
                cands.append((s_, gap, disp))
            if not cands:
                continue
            self.stats["short_gap_candidates"] += 1
            scored = []
            for s_, gap, disp in cands:
                sim = self._gsim(s_.gallery, t.gallery) if len(s_.gallery) >= c.short_gap_min_gallery else None
                scored.append((-1.0 if sim is None else sim, s_, gap, disp))
            scored.sort(key=lambda x: x[0], reverse=True)
            sim, best, gap, disp = scored[0]
            second = scored[1][0] if len(scored) > 1 else None
            comp = {"gap_s": round(gap, 2), "displacement_h": round(disp, 2), "appearance": round(sim, 3) if sim >= 0 else None,
                    "second_best": None if second is None else round(second, 3), "candidates": len(scored)}
            alts = [(self.display_label(self.identities[x[1].identity], x[1].tid), round(x[0], 3)) for x in scored[1:3]]
            target = self.identities.get(best.identity)
            why = None if target is None else self.contradiction(t, target)
            separated = second is None or sim - second >= c.short_gap_margin
            if sim >= c.short_gap_min_sim and separated and not why and target is not None \
                    and not self._rejected(t.tid, target.uid):
                self.stats["short_gap_would_link"] += 1
                if c.short_gap_auto:
                    self._supersede(t.tid)
                    self._attach(t, target, "short_gap", "system", comp, ["same camera, short gap, compatible place/size, "
                                                                          "appearance separated from competitors"], "system", alts)
                    self.stats["short_gap_links"] += 1
                    continue
                reasons = ["short-gap reassociation is recorded only (automatic linking disabled until evaluated)"]
            else:
                self.stats["short_gap_abstain"] += 1
                reasons = [why or ("competing predecessor" if not separated else
                                   "not enough appearance evidence" if sim < 0 else "appearance below the required level")]
            if target is not None and not why:
                self._edge(t, target, "short_gap", "possible", comp, reasons, "system", alts)
                self.stats["possible"] += 1
            else:
                self._edge(t, target or self.identities[t.identity], "short_gap", "rejected", comp, reasons, "system", alts)

    # ------------------------------------------------------------ A. simultaneous overlap: geometry
    def _pair_evidence(self, tr: Tracklet, t: float):
        c = self.cfg
        xy = tr.floor[-1][1]
        tol = c.time_tol_s + max(c.time_uncertainty_s.values(), default=0.0)
        for o in self.tracklets.values():
            if o.closed or o.camera == tr.camera or o.day != tr.day or not self._geo(o.camera):
                continue
            oxy = o.floor_at(t, tol)
            if oxy is None:
                continue
            key = tuple(sorted((tr.tid, o.tid)))
            ev = self.pairs.setdefault(key, _PairEv(first_t=t))
            d = math.dist(xy, oxy)
            if d <= c.floor_accept_m:
                ev.n_close += 1
                ev.dsum += d
            elif d > c.floor_reject_m:
                ev.n_far += 1
            ev.last_t = t

    def _drop_pairs(self, camera: str):
        for k in [k for k in self.pairs if any(f"|{camera}|" in x for x in k)]:
            del self.pairs[k]
        for k in [k for k in self.app if any(f"|{camera}|" in x for x in k)]:
            del self.app[k]

    def _overlap_decisions(self, now: float):
        c = self.cfg
        valid = {}
        for key, ev in self.pairs.items():
            if ev.n_close >= c.confirm_obs and ev.last_t - ev.first_t >= c.confirm_span_s \
                    and ev.n_far <= c.max_contra_ratio * ev.n_close:
                valid[key] = ev
        partners: dict[str, list] = {}
        for (a, b) in valid:
            partners.setdefault(a, []).append(b)
            partners.setdefault(b, []).append(a)
        weak: dict[str, int] = {}
        for (a, b), ev in self.pairs.items():
            if ev.n_close >= c.confirm_obs // 2:
                weak[a] = weak.get(a, 0) + 1
                weak[b] = weak.get(b, 0) + 1
        for (a, b), ev in list(valid.items()):
            ta, tb = self.tracklets.get(a), self.tracklets.get(b)
            if not ta or not tb or ta.identity is None or tb.identity is None or ta.identity == tb.identity:
                continue
            comp = {"floor_mean_m": round(ev.dsum / ev.n_close, 3), "n_close": ev.n_close, "n_far": ev.n_far,
                    "span_s": round(ev.last_t - ev.first_t, 2)}
            if len(partners.get(a, [])) != 1 or len(partners.get(b, [])) != 1 or weak.get(a, 0) > 1 or weak.get(b, 0) > 1:
                for x, y in ((ta, tb), (tb, ta)):
                    self._possible(x, y, "overlap", comp, ["competing candidate in the shared area"])
                continue
            sim = self._gsim(ta.gallery, tb.gallery)
            comp["appearance"] = None if sim is None else round(sim, 3)
            if sim is not None and sim < c.appearance_reject:
                if (a, b) not in self._decided:
                    self._decided.add((a, b))
                    self.stats["contradictions"] += 1
                    for x, y in ((ta, tb), (tb, ta)):
                        self._possible(x, y, "overlap", comp, ["positions agree but appearance contradicts"])
                continue
            if self._link(ta, tb, "overlap", comp, [f"same floor position within {c.floor_accept_m} m for "
                                                    f"{comp['n_close']} aligned observations"]):
                self.stats["overlap_links"] += 1
                del self.pairs[(a, b)]

    def _link(self, ta: Tracklet, tb: Tracklet, kind: str, comp: dict, reasons: list, alternatives=()) -> bool:
        """The younger identity's ONE tracklet joins the older identity, after every constraint is re-validated."""
        old, young = (ta, tb) if self.identities[ta.identity].created_t <= self.identities[tb.identity].created_t else (tb, ta)
        target = self.identities[old.identity]
        why = self.contradiction(young, target)
        if why:
            self.stats["contradictions"] += 1
            self._possible(young, old, kind, comp, [why], alternatives)
            return False
        if self._rejected(young.tid, target.uid):
            return False
        self._supersede(young.tid)
        self._attach(young, target, kind, "system", comp, reasons, "system", alternatives)
        return True

    # ------------------------------------------------------------ B. simultaneous overlap: appearance only
    def _appearance_decisions(self, now: float):
        """Mutual-best cross-camera appearance match between tracklets visible at the same time, separated from every
        competitor on BOTH sides, repeated over independent embedding updates. POSSIBLE unless auto-confirm is on."""
        c = self.cfg
        live = [t for t in self.tracklets.values() if not t.closed and t.identity and t.duplicate_of is None
                and len(t.gallery) >= c.app_min_gallery and now - t.last_t <= 1.5]
        cams = {t.camera for t in live}
        if len(cams) < 2:
            return
        sims: dict[tuple, float] = {}
        for i, a in enumerate(live):
            for b in live[i + 1:]:
                if a.camera != b.camera and a.identity != b.identity:
                    s = self._gsim(a.gallery, b.gallery)
                    if s is not None:
                        sims[(a.tid, b.tid)] = sims[(b.tid, a.tid)] = s
        by = {t.tid: t for t in live}
        best: dict[str, list] = {}
        for (x, y), s in sims.items():
            best.setdefault(x, []).append((s, y))
        for v in best.values():
            v.sort(reverse=True)
        seen = set()
        for x, cands in best.items():
            s, y = cands[0]
            key = tuple(sorted((x, y)))
            if key in seen:
                continue
            seen.add(key)
            ev = self.app.setdefault(key, _AppEv())
            if ev.decided:
                continue
            other = best.get(y, [])
            mutual = bool(other) and other[0][1] == x
            second = max([c2[0] for c2 in cands[1:2]] + [c2[0] for c2 in other[1:2]], default=None)
            margin = None if second is None else s - second
            ok = mutual and s >= c.app_possible and (margin is None or margin >= c.app_margin)
            if not ok:
                ev.streak, ev.sims = 0, []                   # hysteresis: evidence must be consistent to accrue
                continue
            sig = (by[x].updates, by[y].updates)
            if sig == ev.last_sig:
                continue                                     # no new independent evidence since the last count
            ev.last_sig = sig
            ev.streak += 1
            ev.sims.append(s)
            if ev.streak < c.app_steps:
                continue
            ev.decided = True
            ta, tb = by[x], by[y]
            alts = [(self.display_label(self.identities[by[z].identity], z), round(v, 3)) for v, z in (cands[1:3] + other[1:3])
                    if z in by and by[z].identity in self.identities]
            comp = {"appearance_mean": round(float(np.mean(ev.sims)), 3), "appearance_min": round(min(ev.sims), 3),
                    "margin": None if margin is None else round(margin, 3), "updates": ev.streak,
                    "geometry": "unavailable" if not (self._geo(ta.camera) and self._geo(tb.camera)) else "not used"}
            if c.appearance_auto_confirm and min(ev.sims) >= c.app_confirm:
                if self._link(ta, tb, "appearance", comp, ["mutual best appearance match across cameras, separated "
                                                           "from all competitors, repeated"], alts):
                    self.stats["appearance_links"] += 1
            else:
                reasons = ["appearance-only evidence (no validated geometry/time alignment)"]
                if not c.appearance_auto_confirm:
                    reasons.append("automatic appearance confirmation is disabled until evaluated")
                elif min(ev.sims) < c.app_confirm:
                    reasons.append("below the confirmation level")
                for p, q in ((ta, tb), (tb, ta)):
                    self._possible(p, q, "appearance", comp, reasons, alts)

    # ------------------------------------------------------------ C. same-day reappearance
    def _reappearance_decisions(self, now: float):
        c = self.cfg
        for tr in [t for t in self.tracklets.values() if not t.closed and t.identity and len(t.gallery) >= c.min_gallery]:
            cur = self._current_edge(tr.tid)
            if not cur or cur.state != "founder" or len(self.identities[tr.identity].tracklets) > 1:
                continue
            if any(e.tracklet == tr.tid and e.kind == "reappear" and not e.superseded for e in self.edges):
                continue
            cands = []
            for ident in self.identities.values():
                if ident.uid == tr.identity or ident.day != tr.day:
                    continue
                members = self.accepted_members(ident)
                if not members or any(not m.closed for m in members) or max(m.last_t for m in members) > tr.first_t:
                    continue                               # only INACTIVE identities, last seen before this tracklet
                sim = self._gsim(tr.gallery, self.identity_gallery(ident))
                if sim is not None:
                    gap_h = (tr.first_t - max(m.last_t for m in members)) / 3600
                    cands.append((sim, gap_h, ident))
            if not cands:
                continue
            cands.sort(key=lambda x: x[0], reverse=True)
            sim, gap_h, best = cands[0]
            second = cands[1][0] if len(cands) > 1 else None
            thr = min(c.reappear_max, c.reappear_base + c.reappear_per_hour * gap_h)
            comp = {"appearance": round(sim, 3), "second_best": None if second is None else round(second, 3),
                    "threshold": round(thr, 3), "absence_h": round(gap_h, 3), "gallery": len(tr.gallery)}
            alts = [(self.display_label(i), round(s, 3)) for s, _, i in cands[1:3]]
            separated = second is None or sim - second >= c.reappear_margin
            why = self.contradiction(tr, best)
            if sim >= thr and separated and not why and c.auto_reappear and not self._rejected(tr.tid, best.uid):
                self._supersede(tr.tid)
                self._attach(tr, best, "reappear", "system", comp, ["appearance above the absence-scaled threshold, "
                                                                    "separated from the next candidate"], "system", alts)
                self.stats["reappear_links"] += 1
            elif sim >= c.possible_min and not why:
                reasons = [] if c.auto_reappear else ["automatic reappearance is disabled until calibrated"]
                if not separated:
                    reasons.append("ambiguous: second candidate too close")
                if sim < thr:
                    reasons.append("below the absence-scaled threshold")
                self._edge(tr, best, "reappear", "possible", comp, reasons, "system", alts)
                self.stats["possible"] += 1
            else:
                self._edge(tr, best, "reappear", "rejected", comp, [why or "below possible-match level"], "system", alts)

    def _possible(self, tr, other, kind, comp, reasons, alternatives=()):
        target = self.identities[other.identity]
        if any(e.tracklet == tr.tid and e.identity == target.uid and e.state == "possible" and not e.superseded
               for e in self.edges):
            return
        self._edge(tr, target, kind, "possible", comp, reasons, "system", alternatives)
        self.stats["possible"] += 1

    def _supersede(self, tid: str):
        for e in self.edges:
            if e.tracklet == tid and e.state in ACCEPTED and not e.superseded:
                e.superseded = True

    def _rejected(self, tid: str, uid: str) -> bool:
        return any(e.tracklet == tid and e.identity == uid and e.state in ("rejected", "split") and e.actor != "system"
                   for e in self.edges)

    def _duplicate(self, tr: Tracklet) -> str | None:
        """Two detections of ONE person (same camera, same time, near-identical box) - not two people."""
        for o in self.tracklets.values():
            if o.tid != tr.tid and not o.closed and o.camera == tr.camera and o.first_t < tr.first_t \
                    and abs(o.last_t - tr.last_t) < 0.3 and _iou(o.box, tr.box) >= self.cfg.dup_iou:
                return o.tid
        return None

    # ------------------------------------------------------------ manual review (authorised by the caller)
    def _log(self, actor, action, **kw):
        rec = {"actor": actor, "action": action, **kw}
        self.audit.append(rec)
        if self.store:
            self.store.audit(rec)

    def confirm(self, edge_id: int, actor: str) -> Edge:
        with self.lock:
            e = self.edges[edge_id - 1]
            tr, ident = self.tracklets[e.tracklet], self.identities[e.identity]
            why = self.contradiction(tr, ident)
            if why:
                raise ValueError(why)
            self._supersede(tr.tid)
            e.superseded = True
            if self.store:
                self.store.edge(e)
            new = self._attach(tr, ident, "manual", "human_confirmed", e.components, [f"confirmed edge {edge_id}"], actor)
            self._log(actor, "confirm", edge=edge_id, new_edge=new.id)
            return new

    def reject(self, edge_id: int, actor: str) -> Edge:
        with self.lock:
            e = self.edges[edge_id - 1]
            tr, ident = self.tracklets[e.tracklet], self.identities[e.identity]
            if tr.identity == ident.uid and e.state in ACCEPTED:
                return self.split(tr.tid, actor, reason=f"rejected edge {edge_id}")
            e.superseded = True
            new = self._edge(tr, ident, "manual", "rejected", e.components, [f"rejected edge {edge_id}"], actor)
            self._log(actor, "reject", edge=edge_id, new_edge=new.id)
            return new

    def split(self, tid: str, actor: str, reason: str = "split") -> Edge:
        """Detach ONE tracklet into a new identity; the old association stays as a rejected, superseded edge."""
        with self.lock:
            tr = self.tracklets[tid]
            old = self.identities[tr.identity]
            self._supersede(tid)
            self._edge(tr, old, "manual", "split", {}, [reason], actor)
            ident = self._new_identity(tr.day, tr.first_t)
            new = self._attach(tr, ident, "manual", "human_confirmed", {}, [f"split from {self.display_label(old)}"], actor)
            self._log(actor, "split", tracklet=tid, from_label=self.display_label(old), to_label=ident.label)
            return new

    def merge(self, keep_uid: str, other_uid: str, actor: str) -> list[Edge]:
        """Manual merge: every accepted tracklet of `other` joins `keep` (each re-checked; reversible by split).
        Never touches phone incidents or employee assignments."""
        with self.lock:
            keep, other = self.identities[keep_uid], self.identities[other_uid]
            if keep.day != other.day:
                raise ValueError("different_day")
            out = []
            for tr in self.accepted_members(other):
                why = self.contradiction(tr, keep)
                if why:
                    raise ValueError(f"{why}: {tr.tid}")
            for tr in self.accepted_members(other):
                self._supersede(tr.tid)
                out.append(self._attach(tr, keep, "manual", "human_confirmed", {},
                                        [f"merged {self.display_label(other)} into {self.display_label(keep)}"], actor))
            self._log(actor, "merge", keep=self.display_label(keep), other=self.display_label(other), edges=[e.id for e in out])
            return out

    # ------------------------------------------------------------ views
    def display_state(self, tid: str) -> str:
        tr = self.tracklets.get(tid)
        if tr is None or tr.identity is None:
            return "provisional"
        e = self._current_edge(tid)
        ident = self.identities[tr.identity]
        members = self.accepted_members(ident)
        if e and e.actor != "system":
            return "manually_corrected"
        if len(members) > 1 and e and e.state in ("system", "human_confirmed", "founder"):
            return "confirmed"
        if any(x.tracklet == tid and x.state == "possible" and not x.superseded for x in self.edges):
            return "possible_match"
        return "provisional"

    def label_of(self, tid: str | None) -> dict | None:
        with self.lock:
            tr = self.tracklets.get(tid) if tid else None
            if tr is None or tr.identity is None:
                return None
            ident = self.identities[tr.identity]
            possible = sorted({self.display_label(self.identities[x.identity]) for x in self.edges
                               if x.tracklet == tid and x.state == "possible" and not x.superseded
                               and x.identity in self.identities and x.identity != tr.identity})
            return {"pid": self.display_label(ident, tid), "numbered": bool(ident.label), "uid": ident.uid,
                    "day": ident.day, "state": self.display_state(tid), "possible": possible,
                    "shared": len(self.accepted_members(ident)) > 1}

    def active_identities(self, now: float, cameras=None) -> list[dict]:
        """Dashboard list (no embeddings, no paths). `cameras`: the cameras the viewer may see - an identity is
        listed only through tracklets on those cameras, and other cameras are never named."""
        with self.lock:
            out = []
            for ident in self.identities.values():
                members = [self.tracklets[t] for t in ident.tracklets if t in self.tracklets]
                vis = [m for m in members if cameras is None or m.camera in cameras]
                if not vis:
                    continue
                last = max(m.last_t for m in vis)
                active = [m for m in vis if not m.closed]
                if not active and now - last > self.cfg.identity_expire_s:
                    continue
                states = [self.display_state(m.tid) for m in vis]
                state = ("expired" if not active else "manually_corrected" if "manually_corrected" in states else
                         "confirmed" if "confirmed" in states else "possible_match" if "possible_match" in states
                         else "provisional")
                poss = sorted({self.display_label(self.identities[x.identity]) for x in self.edges if x.state == "possible"
                               and not x.superseded and x.tracklet in ident.tracklets and x.identity in self.identities
                               and x.identity != ident.uid})
                edge = next((e for e in reversed(self.edges) if e.identity == ident.uid and not e.superseded
                             and e.kind != "founder"), None)
                out.append({"pid": self.display_label(ident), "numbered": bool(ident.label), "day": ident.day,
                            "tracklets": len(members), "state": state,
                            "cameras_now": sorted({m.camera for m in active}),
                            "last_seen": last, "possible": poss,
                            "evidence": None if edge is None else {"kind": edge.kind, "state": edge.state,
                                                                   "reasons": edge.reasons[:3]},
                            "local": [{**m.local, "active": not m.closed} for m in vis][-6:]})
            out.sort(key=lambda d: -d["last_seen"])
            return out

    def lifecycle(self, since: float = 0.0) -> dict:
        """Fragmentation breakdown (no ids): births, lifetimes, close reasons, identity composition."""
        with self.lock:
            trs = [t for t in self.tracklets.values() if t.first_t >= since]
            life = sorted(t.last_t - t.first_t for t in trs)
            q = (lambda p: round(life[min(len(life) - 1, int(p * len(life)))], 1) if life else None)
            ids = [i for i in self.identities.values() if any(self.tracklets.get(x) and self.tracklets[x].first_t >= since
                                                              for x in i.tracklets)]
            per_cam = {}
            for t in trs:
                d = per_cam.setdefault(t.camera, {"births": 0, "under_1s": 0, "no_identity": 0})
                d["births"] += 1
                d["under_1s"] += (t.last_t - t.first_t) < 1.0
                d["no_identity"] += t.identity is None
            return {"tracklets": len(trs), "lifetime_s": {"p10": q(.1), "p50": q(.5), "p90": q(.9)}, "cameras": per_cam,
                    "closed": {"unseen": sum(t.close_reason == "unseen" for t in trs),
                               "stream_reset": sum(t.close_reason == "stream_reset" for t in trs)},
                    "identities": {"provisional_single_track": sum(1 for i in ids if len(i.tracklets) == 1 and not i.label),
                                   "numbered": sum(1 for i in ids if i.label),
                                   "multi_tracklet": sum(1 for i in ids if len(i.tracklets) > 1)},
                    "gallery_median": (sorted(len(t.gallery) for t in trs)[len(trs) // 2] if trs else None),
                    **{k: self.stats[k] for k in ("short_gap_candidates", "short_gap_would_link", "short_gap_abstain",
                                                  "short_gap_links", "possible", "camera_resets")}}

    def health(self) -> dict:
        with self.lock:
            return {**self.stats, "tracklets_active": sum(1 for t in self.tracklets.values() if not t.closed),
                    "identities": len(self.identities), "edges": len(self.edges), "pairs": len(self.pairs),
                    "appearance_pairs": len(self.app), "geometry": "on" if self.cfg.sync_measured else
                    "off (time alignment not measured)"}

    def purge_before(self, day: str) -> int:
        """Drop in-memory state of days before `day` (the store keeps references per retention policy)."""
        with self.lock:
            old = [k for k, t in self.tracklets.items() if t.day < day]
            for k in old:
                del self.tracklets[k]
            for u in [u for u, i in self.identities.items() if i.day < day]:
                del self.identities[u]
            self.pairs = {k: v for k, v in self.pairs.items() if all(x.split("|")[0] >= day for x in k)}
            self.app = {k: v for k, v in self.app.items() if all(x.split("|")[0] >= day for x in k)}
            return len(old)
