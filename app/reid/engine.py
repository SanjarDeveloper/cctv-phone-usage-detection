"""Same-day anonymous person re-identification - association engine (docs/REID.md §5). SHADOW ONLY.

Three independent concepts:
  local tracklet   (day, camera, pipeline session, tracker id, generation) - never rewritten
  daily identity   stable uuid + human label "P017" in ONE local day (Asia/Tashkent); never linked across days
  phone episode    unchanged (app/episodes.py) - this module never touches it

Every tracklet belongs to exactly one identity at a time. An ASSOCIATION EDGE records why a tracklet was attached
to an identity: founder | system (automatic) | human_confirmed; a POSSIBLE match is an edge that does NOT move the
tracklet (separate identities, evidence recorded). Rejected / split edges are kept (versioned, never deleted).
Only single tracklets are attached (never whole groups): A~B and B~C never make A=C without C itself passing
every check against the identity's accepted evidence.

Incorrect merges are worse than missed matches: every automatic decision needs sufficient evidence AND separation
from competitors AND no contradiction; otherwise it abstains ("possible" or nothing).

Thresholds here are NOT calibrated probabilities. Defaults are conservative placeholders until office data
calibrates them (docs/REID.md §9); reappearance is possible-only (`auto_reappear: false`) by default.
"""
from __future__ import annotations

import math
import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import numpy as np

STATES = ("founder", "system", "human_confirmed", "possible", "rejected", "split")
ACCEPTED = ("founder", "system", "human_confirmed")


@dataclass
class ReidConfig:
    tz_offset_h: float = 5.0                # Asia/Tashkent (no DST)
    stable_s: float = 1.0                   # a tracklet gets an identity only after this age (fragments never do)
    expire_s: float = 5.0                   # unseen this long -> tracklet closed
    max_frame_age_s: float = 2.0            # observation older than this on arrival -> stale, ignored
    camera_offset_s: dict = field(default_factory=dict)   # capture = arrival - offset (measured per camera)
    # overlap (simultaneous views)
    time_tol_s: float = 0.25
    floor_accept_m: float = 0.6
    floor_reject_m: float = 2.0
    confirm_obs: int = 8
    confirm_span_s: float = 1.5
    max_contra_ratio: float = 0.1
    appearance_reject: float = 0.30         # cosine below this contradicts a geometric match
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


def local_day(t: float, tz_h: float) -> str:
    return datetime.fromtimestamp(t, timezone(timedelta(hours=tz_h))).strftime("%Y-%m-%d")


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
    tid: str                    # "day|camera|session|tracker_id|gen"
    day: str
    camera: str
    first_t: float
    last_t: float
    box: tuple = (0, 0, 0, 0)
    identity: str | None = None
    closed: bool = False
    duplicate_of: str | None = None
    floor: deque = field(default_factory=lambda: deque(maxlen=64))     # (t, (x, y))
    gallery: list = field(default_factory=list)
    obs: int = 0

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
    kind: str                   # founder | overlap | reappear | manual
    state: str
    components: dict
    reasons: list
    t: float
    actor: str = "system"
    superseded: bool = False


@dataclass
class _PairEv:
    n_close: int = 0
    n_far: int = 0
    dsum: float = 0.0
    first_t: float = 0.0
    last_t: float = 0.0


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
        self._decided: set = set()             # overlap pairs already recorded as contradictory
        self.labels: dict[str, dict] = {}       # active tracklet -> label (rebuilt every step)
        self.audit: list[dict] = []
        self._label_n: dict[str, int] = {}
        self._last_cam_t: dict[str, float] = {}
        self.stats = {"stale_obs": 0, "stale_embeddings": 0, "clock_jumps": 0, "duplicates": 0,
                      "overlap_links": 0, "reappear_links": 0, "possible": 0, "contradictions": 0}

    # ------------------------------------------------------------ observations (cheap; video-thread safe)
    def observe(self, camera: str, session: str, tracker_id: int, gen: int, t_arrival: float, box,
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
                # a clock discontinuity / reconnect: pairing evidence across it is unsafe -> drop it
                self.stats["clock_jumps"] += 1
                self._drop_pairs(camera)
            self._last_cam_t[camera] = t
            day = local_day(t, c.tz_offset_h)
            tid = f"{day}|{camera}|{session}|{tracker_id}|{gen}"
            tr = self.tracklets.get(tid)
            if tr is None:
                tr = self.tracklets[tid] = Tracklet(tid, day, camera, t, t, tuple(box))
            if t < tr.last_t:                              # out of order
                return tid
            tr.last_t, tr.box, tr.obs = t, tuple(box), tr.obs + 1
            if floor_xy is not None:
                tr.floor.append((t, (float(floor_xy[0]), float(floor_xy[1]))))
                self._pair_evidence(tr, t)
            return tid

    def add_embedding(self, tid: str, emb, quality: float, posture: str, t: float) -> bool:
        """An embedding computed off-thread. Rejected when the tracklet expired/closed or the result is stale."""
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
                # keep diversity: replace the most redundant item if the new one is better
                sims = [float(v @ x.emb) for x in g]
                j = int(np.argmax(sims))
                if quality > g[j].q:
                    g[j] = GalleryItem(v, quality, posture, t)
            return True

    # ------------------------------------------------------------ periodic step (background thread)
    def step(self, now: float) -> None:
        c = self.cfg
        with self.lock:
            active = [tr for tr in self.tracklets.values() if not tr.closed]
            for tr in active:
                if now - tr.last_t > c.expire_s:
                    tr.closed = True
                    continue
                if tr.identity is None and tr.last_t - tr.first_t >= c.stable_s:
                    dup = self._duplicate(tr)
                    if dup:
                        tr.duplicate_of = dup
                        self.stats["duplicates"] += 1
                        continue
                    self._found(tr)
            self._overlap_decisions(now)
            self._reappearance_decisions(now)
            # labels for the video thread: a plain dict lookup there, never an edge scan
            self.labels = {t.tid: self.label_of(t.tid) for t in self.tracklets.values() if not t.closed and t.identity}

    # ------------------------------------------------------------ identities
    def _new_identity(self, day: str, t: float) -> Identity:
        n = self._label_n.get(day, 0) + 1
        self._label_n[day] = n
        ident = Identity(str(uuid.uuid4()), day, f"P{n:03d}", t)
        self.identities[ident.uid] = ident
        return ident

    def _found(self, tr: Tracklet):
        ident = self._new_identity(tr.day, tr.first_t)
        self._attach(tr, ident, "founder", "founder", {}, ["new stable tracklet"], "system")

    def _attach(self, tr, ident, kind, state, comp, reasons, actor):
        if tr.identity and tr.identity in self.identities:
            self.identities[tr.identity].tracklets.discard(tr.tid)
        tr.identity = ident.uid
        ident.tracklets.add(tr.tid)
        ident.last_t = max(ident.last_t, tr.last_t)
        return self._edge(tr, ident, kind, state, comp, reasons, actor)

    def _edge(self, tr, ident, kind, state, comp, reasons, actor) -> Edge:
        e = Edge(len(self.edges) + 1, tr.day, tr.tid, ident.uid, kind, state, comp, reasons, tr.last_t, actor)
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
        """Quality-weighted mean of the top-3 pairwise cosines, same-posture pairs preferred."""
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

    # ------------------------------------------------------------ contradictions
    def contradiction(self, tr: Tracklet, ident: Identity) -> str | None:
        c = self.cfg
        if tr.day != ident.day:
            return "different_day"
        for m in self.accepted_members(ident):
            if m.tid == tr.tid:
                continue
            overlap = min(m.last_t, tr.last_t) - max(m.first_t, tr.first_t)
            if m.camera == tr.camera and overlap > 0.2:
                return "simultaneous_same_camera"
            if overlap > 0.2 and m.camera != tr.camera:
                # simultaneous views: positions must agree wherever both have floor points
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

    # ------------------------------------------------------------ A. simultaneous overlap
    def _pair_evidence(self, tr: Tracklet, t: float):
        if not self.geometry_ok(tr.camera):
            return
        c = self.cfg
        xy = tr.floor[-1][1]
        for o in self.tracklets.values():
            if o.closed or o.camera == tr.camera or o.day != tr.day or not self.geometry_ok(o.camera):
                continue
            oxy = o.floor_at(t, c.time_tol_s)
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
        done = set()
        for (a, b), ev in valid.items():
            if (a, b) in done:
                continue
            ta, tb = self.tracklets.get(a), self.tracklets.get(b)
            if not ta or not tb or ta.identity is None or tb.identity is None or ta.identity == tb.identity:
                continue
            comp = {"floor_mean_m": round(ev.dsum / ev.n_close, 3), "n_close": ev.n_close, "n_far": ev.n_far,
                    "span_s": round(ev.last_t - ev.first_t, 2)}
            # one-to-one: mutual unique partner, and no other half-supported candidate competing
            if len(partners.get(a, [])) != 1 or len(partners.get(b, [])) != 1 or weak.get(a, 0) > 1 or weak.get(b, 0) > 1:
                for x, y in ((ta, tb), (tb, ta)):        # visible from BOTH tracklets, neither moves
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
            # the younger tracklet joins the older identity; only that ONE tracklet moves
            old, young = (ta, tb) if self.identities[ta.identity].created_t <= self.identities[tb.identity].created_t else (tb, ta)
            target = self.identities[old.identity]
            why = self.contradiction(young, target)
            if why:
                self.stats["contradictions"] += 1
                self._possible(young, old, "overlap", comp, [why])
                continue
            if self._rejected(young.tid, target.uid):
                continue
            self._supersede(young.tid)
            self._attach(young, target, "overlap", "system", comp,
                         [f"same floor position within {c.floor_accept_m} m for {comp['n_close']} aligned observations"],
                         "system")
            self.stats["overlap_links"] += 1
            done.add((a, b))
            del self.pairs[(a, b)]

    # ------------------------------------------------------------ B. same-day reappearance
    def _reappearance_decisions(self, now: float):
        c = self.cfg
        for tr in [t for t in self.tracklets.values() if not t.closed and t.identity and len(t.gallery) >= c.min_gallery]:
            cur = self._current_edge(tr.tid)
            if not cur or cur.state != "founder" or len(self.identities[tr.identity].tracklets) > 1:
                continue                                   # already linked, or its identity has other members
            if any(e.tracklet == tr.tid and e.kind == "reappear" and not e.superseded for e in self.edges):
                continue                                   # decided once for this tracklet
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
            separated = second is None or sim - second >= c.reappear_margin
            why = self.contradiction(tr, best)
            if sim >= thr and separated and not why and c.auto_reappear and not self._rejected(tr.tid, best.uid):
                self._supersede(tr.tid)
                self._attach(tr, best, "reappear", "system", comp, ["appearance above the absence-scaled threshold, "
                                                                    "separated from the next candidate"], "system")
                self.stats["reappear_links"] += 1
            elif sim >= c.possible_min and not why:
                reasons = [] if c.auto_reappear else ["automatic reappearance is disabled until calibrated"]
                if not separated:
                    reasons.append("ambiguous: second candidate too close")
                if sim < thr:
                    reasons.append("below the absence-scaled threshold")
                self._edge(tr, best, "reappear", "possible", comp, reasons, "system")
                self.stats["possible"] += 1
            else:
                self._edge(tr, best, "reappear", "rejected", comp, [why or "below possible-match level"], "system")

    def _possible(self, tr, other, kind, comp, reasons):
        target = self.identities[other.identity]
        if any(e.tracklet == tr.tid and e.identity == target.uid and e.state == "possible" and not e.superseded
               for e in self.edges):
            return
        self._edge(tr, target, kind, "possible", comp, reasons, "system")
        self.stats["possible"] += 1

    def _supersede(self, tid: str):
        for e in self.edges:
            if e.tracklet == tid and e.state in ACCEPTED and not e.superseded:
                e.superseded = True

    def _rejected(self, tid: str, uid: str) -> bool:
        return any(e.tracklet == tid and e.identity == uid and e.state in ("rejected", "split") and e.actor != "system"
                   for e in self.edges)

    def _duplicate(self, tr: Tracklet) -> str | None:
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
            e.superseded = True                            # the reviewed possible match is resolved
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
        """Detach ONE tracklet into a new identity; the old association is kept as a rejected, superseded edge."""
        with self.lock:
            tr = self.tracklets[tid]
            old = self.identities[tr.identity]
            self._supersede(tid)
            self._edge(tr, old, "manual", "split", {}, [reason], actor)
            ident = self._new_identity(tr.day, tr.first_t)
            new = self._attach(tr, ident, "manual", "human_confirmed", {}, [f"split from {old.label}"], actor)
            self._log(actor, "split", tracklet=tid, from_label=old.label, to_label=ident.label)
            return new

    def merge(self, keep_uid: str, other_uid: str, actor: str) -> list[Edge]:
        """Manual merge: every accepted tracklet of `other` joins `keep` (each checked; reversible by split)."""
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
                out.append(self._attach(tr, keep, "manual", "human_confirmed", {}, [f"merged {other.label} into {keep.label}"], actor))
            self._log(actor, "merge", keep=keep.label, other=other.label, edges=[e.id for e in out])
            return out

    # ------------------------------------------------------------ views
    def label_of(self, tid: str | None) -> dict | None:
        with self.lock:
            tr = self.tracklets.get(tid) if tid else None
            if tr is None or tr.identity is None:
                return None
            ident = self.identities[tr.identity]
            e = self._current_edge(tid)
            possible = sorted({self.identities[x.identity].label for x in self.edges
                               if x.tracklet == tid and x.state == "possible" and not x.superseded})
            return {"pid": ident.label, "uid": ident.uid, "day": ident.day,
                    "state": e.state if e else "unlinked", "possible": possible,
                    "shared": len(self.accepted_members(ident)) > 1}

    def health(self) -> dict:
        with self.lock:
            return {**self.stats, "tracklets_active": sum(1 for t in self.tracklets.values() if not t.closed),
                    "identities": len(self.identities), "edges": len(self.edges), "pairs": len(self.pairs)}

    def purge_before(self, day: str) -> int:
        """Drop in-memory state of days before `day` (the store keeps references per retention policy)."""
        with self.lock:
            old = [k for k, t in self.tracklets.items() if t.day < day]
            for k in old:
                del self.tracklets[k]
            for u in [u for u, i in self.identities.items() if i.day < day]:
                del self.identities[u]
            self.pairs = {k: v for k, v in self.pairs.items() if all(x.split("|")[0] >= day for x in k)}
            return len(old)
