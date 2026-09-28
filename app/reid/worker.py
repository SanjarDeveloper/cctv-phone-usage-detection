"""Sparse embedding extraction off the video thread (docs/REID.md §3).

The DeepStream probe only asks `wants(...)` (cheap) and, when yes, copies ONE crop into an owned numpy array (the
same pattern as the verifier). Everything else - resize, quality, the model call - runs here:

  sampling  ~1 embedding/s per eligible person while a tracklet is new (first `new_window_s`) or ambiguous (no
            accepted cross-tracklet link yet, or a possible match), then every `established_s`; posture changes and
            clearly better crops are taken early (view diversity). Rate-based, so distant people are never starved
            by a "largest N" rule.
  queue     bounded; ONE pending crop per tracklet (newer/better work REPLACES stale pending work); round-robin
            across cameras (fairness); global budget `max_per_s` (token bucket); jobs older than `max_job_age_s`
            are dropped at take time and counted (stale results never reach the engine)
  failure   the embedder is a separate local process; errors open a circuit breaker; detection and Telegram never
            wait for or depend on identity. Overload = fewer embeddings (abstain), never a longer queue.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger("phonewatch.reid")


@dataclass
class CropJob:
    tracklet: str
    camera: str
    t: float                    # aligned capture time of the frame
    rgb: np.ndarray             # OWNED copy (H x W x 3/4 uint8)
    quality: float
    posture: str
    queued: float = field(default=0.0)


class Sampler:
    """Decides, per tracklet, whether a new crop is worth embedding (called from the video thread: O(1))."""

    def __init__(self, first_after_s=1.0, new_rate_s=1.0, established_s=4.0, new_window_s=10.0, better_by=0.15):
        self.first_after_s, self.new_rate_s, self.established_s = first_after_s, new_rate_s, established_s
        self.new_window_s, self.better_by = new_window_s, better_by
        self.state: dict[str, list] = {}          # tracklet -> [last_t, best_q, postures(set), n]

    def wants(self, tracklet: str, t: float, first_t: float, quality: float, posture: str, settled: bool = False) -> bool:
        if t - first_t < self.first_after_s or quality <= 0:
            return False
        s = self.state.get(tracklet)
        if s is None:
            self.state[tracklet] = [t, quality, {posture}, 1]
            return True
        last, best, postures, n = s
        young = t - first_t < self.new_window_s or not settled
        interval = self.new_rate_s if young else self.established_s
        take = (t - last >= interval and quality >= 0.6 * best) \
            or (posture not in postures and quality > 0.2 and t - last >= 0.5) \
            or (quality >= best + self.better_by and t - last >= 0.5)
        if take:
            s[0], s[1], s[3] = t, max(best, quality), n + 1
            postures.add(posture)
        return take

    def forget(self, tracklets) -> None:
        for k in tracklets:
            self.state.pop(k, None)


class EmbedQueue:
    def __init__(self, max_pending=16, max_per_s=8.0, max_job_age_s=3.0, clock=time.monotonic):
        self.max_pending, self.rate, self.max_age, self.clock = max_pending, max_per_s, max_job_age_s, clock
        self._pending: "OrderedDict[str, CropJob]" = OrderedDict()
        self._order: deque = deque()             # camera round-robin
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._tokens, self._tok_t = max_per_s, clock()
        self.stats = {"offered": 0, "replaced": 0, "dropped_full": 0, "dropped_stale": 0, "dropped_reset": 0,
                      "done": 0, "failed": 0, "queue_age_ms_max": 0, "busy_skips": 0}
        self.ages_ms: deque = deque(maxlen=200)

    def offer(self, job: CropJob) -> None:
        """Video thread. Never blocks: if the lock is busy the crop is simply not queued (counted)."""
        if not self._lock.acquire(blocking=False):
            self.stats["busy_skips"] += 1
            return
        try:
            self.stats["offered"] += 1
            if job.tracklet in self._pending:
                self.stats["replaced"] += 1
            elif len(self._pending) >= self.max_pending:
                self.stats["dropped_full"] += 1
                return
            job.queued = self.clock()
            self._pending[job.tracklet] = job
            self._pending.move_to_end(job.tracklet)
            self._cv.notify()
        finally:
            self._lock.release()

    def drop_camera(self, camera: str) -> int:
        with self._cv:
            ks = [k for k, j in self._pending.items() if j.camera == camera]
            for k in ks:
                del self._pending[k]
            self.stats["dropped_reset"] += len(ks)
            return len(ks)

    def take(self, n: int, timeout: float = 0.5) -> list[CropJob]:
        with self._cv:
            if not self._pending:
                self._cv.wait(timeout)
            now = self.clock()
            for k in [k for k, j in self._pending.items() if now - j.queued > self.max_age]:
                del self._pending[k]
                self.stats["dropped_stale"] += 1
            self._tokens = min(self.rate, self._tokens + (now - self._tok_t) * self.rate)
            self._tok_t = now
            k = min(n, int(self._tokens), len(self._pending))
            if k <= 0:
                return []
            out, cams = [], {}
            for tid, job in self._pending.items():                  # fairness: one per camera per round
                cams.setdefault(job.camera, []).append(tid)
            while len(out) < k and any(cams.values()):
                for cam in sorted(cams, key=lambda c: self._order.index(c) if c in self._order else -1):
                    if cams[cam] and len(out) < k:
                        out.append(self._pending.pop(cams[cam].pop(0)))
                        if cam in self._order:
                            self._order.remove(cam)
                        self._order.append(cam)
            self._tokens -= len(out)
            for j in out:
                age = int((now - j.queued) * 1000)
                self.ages_ms.append(age)
                self.stats["queue_age_ms_max"] = max(self.stats["queue_age_ms_max"], age)
            return out

    def __len__(self):
        with self._lock:
            return len(self._pending)


def preprocess(rgb: np.ndarray, size=(128, 256)) -> np.ndarray:
    """Crop (RGB/RGBA, uint8) -> 3 x 256 x 128 float32 RGB, /255, ImageNet mean/std (the OSNet training
    preprocessing). DeepStream surfaces are RGBA, i.e. already RGB order: no channel swap."""
    import cv2
    img = cv2.resize(np.ascontiguousarray(rgb[..., :3]), size, interpolation=cv2.INTER_LINEAR).astype(np.float32) / 255.0
    img = (img - np.array([0.485, 0.456, 0.406], np.float32)) / np.array([0.229, 0.224, 0.225], np.float32)
    return img.transpose(2, 0, 1)


class Worker:
    """Takes jobs, calls `embed(batch: N x 3 x 256 x 128) -> N x D`, hands results to the engine."""

    def __init__(self, queue: EmbedQueue, embed, engine, batch=4, breaker_after=5, breaker_open_s=30.0, evaluator=None):
        self.q, self.embed, self.engine, self.batch = queue, embed, engine, batch
        self.breaker_after, self.breaker_open_s = breaker_after, breaker_open_s
        self.fail_run, self.open_until = 0, 0.0
        self.opened = 0
        self.last_error = ""
        self.on_done = None                          # optional per-job callback (review thumbnails)
        self.evaluator = evaluator
        self.lat_ms: deque = deque(maxlen=200)
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="reid-embed", daemon=True)

    @property
    def healthy(self) -> bool:
        return time.monotonic() >= self.open_until

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()

    def run_once(self) -> int:
        if not self.healthy:
            return 0
        jobs = self.q.take(self.batch)
        if not jobs:
            return 0
        t0 = time.perf_counter()
        try:
            vecs = self.embed(np.stack([preprocess(j.rgb) for j in jobs]))
            if len(vecs) != len(jobs):
                raise ValueError("embedder returned a different batch size")
        except Exception as e:                      # never propagates to detection
            self.fail_run += 1
            self.q.stats["failed"] += len(jobs)
            self.last_error = type(e).__name__
            if self.fail_run >= self.breaker_after:
                self.open_until = time.monotonic() + self.breaker_open_s
                self.opened += 1
                log.warning("identity embedder failing (%s) - paused %.0f s", type(e).__name__, self.breaker_open_s)
            return 0
        self.fail_run = 0
        self.lat_ms.append((time.perf_counter() - t0) * 1000 / len(jobs))
        sec = getattr(self.embed, "last_secondary", None)
        for i, (j, v) in enumerate(zip(jobs, vecs)):
            if self.engine.add_embedding(j.tracklet, v, j.quality, j.posture, j.t):
                if self.evaluator is not None:
                    self.evaluator.add(j.tracklet, j.camera, j.t, v, None if sec is None else sec[i])
                if self.on_done:
                    try:
                        self.on_done(j)
                    except Exception:
                        pass
        self.q.stats["done"] += len(jobs)
        return len(jobs)

    def _loop(self):
        while not self._stop.is_set():
            try:
                if not self.run_once():
                    time.sleep(0.05)
            except Exception:
                log.exception("identity worker iteration failed")
                time.sleep(0.5)


class ModelEval:
    """Label-free, same-camera verification PROXY for comparing two encoders on IDENTICAL live crops (no images kept):
      positive pair = two embeddings of the SAME tracklet >= `pos_gap_s` apart (tracker continuity; an id switch
                      makes a few positives wrong, equally for both models)
      negative pair = embeddings of two tracklets of the SAME camera that were visible at the same time (two
                      distinct people - duplicates excluded by the engine)
    It is NOT a cross-camera accuracy measurement and not identity precision; it ranks encoders fairly."""

    def __init__(self, engine, per_tracklet=8, max_tracklets=600, pos_gap_s=2.0):
        self.engine, self.per, self.max_n, self.gap = engine, per_tracklet, max_tracklets, pos_gap_s
        self.data: "OrderedDict[str, list]" = OrderedDict()
        self.lock = threading.Lock()

    def add(self, tid, camera, t, primary, secondary):
        if secondary is None:
            return
        a = np.asarray(primary, np.float32)
        b = np.asarray(secondary, np.float32)
        with self.lock:
            lst = self.data.setdefault(tid, [])
            lst.append((t, a / (np.linalg.norm(a) + 1e-9), b / (np.linalg.norm(b) + 1e-9)))
            del lst[:-self.per]
            self.data.move_to_end(tid)
            while len(self.data) > self.max_n:
                self.data.popitem(last=False)

    def report(self) -> dict:
        with self.lock:
            data = {k: list(v) for k, v in self.data.items()}
        with self.engine.lock:
            span = {k: (tr.first_t, tr.last_t, tr.camera, tr.duplicate_of) for k, tr in self.engine.tracklets.items()
                    if k in data}
        pos = [[], []]
        neg = [[], []]
        keys = [k for k in data if k in span and span[k][3] is None]
        for k in keys:
            v = data[k]
            for i in range(len(v)):
                for j in range(i + 1, len(v)):
                    if abs(v[j][0] - v[i][0]) >= self.gap:
                        for m in (0, 1):
                            pos[m].append(float(v[i][1 + m] @ v[j][1 + m]))
        for i, a in enumerate(keys):
            fa, la, ca, _ = span[a]
            for b in keys[i + 1:]:
                fb, lb, cb, _ = span[b]
                if ca == cb and min(la, lb) - max(fa, fb) > 1.0:
                    for x in data[a][:3]:
                        for y in data[b][:3]:
                            for m in (0, 1):
                                neg[m].append(float(x[1 + m] @ y[1 + m]))
        out = {"what": "same-camera verification proxy on identical live crops (not identity accuracy)",
               "tracklets": len(keys), "positive_pairs": len(pos[0]), "negative_pairs": len(neg[0])}
        for m, name in ((0, "primary"), (1, "secondary")):
            out[name] = _separation(pos[m], neg[m])
        return out


def _separation(pos: list, neg: list) -> dict:
    if len(pos) < 20 or len(neg) < 20:
        return {"enough_data": False}
    p, n = np.asarray(pos), np.asarray(neg)
    allv = np.concatenate([p, n])
    ranks = allv.argsort().argsort() + 1.0
    auc = (ranks[:len(p)].sum() - len(p) * (len(p) + 1) / 2) / (len(p) * len(n))
    thr = float(np.quantile(n, 0.99))                 # FAR 1 % on negatives
    tar = float((p > thr).mean())
    return {"enough_data": True, "auc": round(float(auc), 4), "tar_at_far1": round(tar, 4),
            "thr_far1": round(thr, 3), "pos_median": round(float(np.median(p)), 3),
            "neg_median": round(float(np.median(n)), 3), "n_pos": len(p), "n_neg": len(n)}
