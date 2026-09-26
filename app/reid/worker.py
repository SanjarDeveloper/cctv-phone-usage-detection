"""Sparse embedding extraction off the video thread (docs/REID.md §3).

The DeepStream probe only asks `wants(...)` (cheap) and, when yes, copies ONE crop into an owned numpy array (the
same pattern as the verifier). Everything else - resize, quality, the model call - runs here:

  queue    bounded; ONE pending crop per tracklet (a newer/better crop REPLACES the pending one: stale work never
           piles up); round-robin across cameras (fairness); total budget `max_per_s` (token bucket)
  when     new stable tracklet, clearly better quality than the best embedded so far, posture change, and a slow
           refresh while the tracklet lives - never every frame
  failure  the embedder is a separate local process; errors open a circuit breaker; detection and Telegram never
           wait for or depend on re-identification
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass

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


class Sampler:
    """Decides, per tracklet, whether a new crop is worth embedding (called from the video thread: O(1))."""

    def __init__(self, first_after_s=1.0, refresh_s=4.0, better_by=0.15, max_per_tracklet=24):
        self.first_after_s, self.refresh_s, self.better_by, self.max_n = first_after_s, refresh_s, better_by, max_per_tracklet
        self.state: dict[str, list] = {}          # tracklet -> [first_t, last_t, best_q, postures(set), n]

    def wants(self, tracklet: str, t: float, first_t: float, quality: float, posture: str) -> bool:
        s = self.state.get(tracklet)
        if t - first_t < self.first_after_s or quality <= 0:
            return False
        if s is None:
            self.state[tracklet] = [t, t, quality, {posture}, 1]
            return True
        _, last, best, postures, n = s
        if n >= self.max_n:
            return False
        take = (posture not in postures and quality > 0.2) or quality >= best + self.better_by \
            or (t - last >= self.refresh_s and quality >= 0.8 * best)
        if take:
            s[1], s[2], s[4] = t, max(best, quality), n + 1
            postures.add(posture)
        return take

    def forget(self, tracklets) -> None:
        for k in tracklets:
            self.state.pop(k, None)


class EmbedQueue:
    def __init__(self, max_pending=16, max_per_s=4.0):
        self.max_pending, self.rate = max_pending, max_per_s
        self._pending: "OrderedDict[str, CropJob]" = OrderedDict()
        self._order: deque = deque()             # camera round-robin
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._tokens, self._tok_t = max_per_s, time.monotonic()
        self.stats = {"offered": 0, "replaced": 0, "dropped_full": 0, "done": 0, "failed": 0, "queue_age_ms_max": 0}

    def offer(self, job: CropJob) -> None:
        with self._cv:
            self.stats["offered"] += 1
            if job.tracklet in self._pending:
                self.stats["replaced"] += 1
            elif len(self._pending) >= self.max_pending:
                self.stats["dropped_full"] += 1
                return
            self._pending[job.tracklet] = job
            job._queued = time.monotonic()
            self._cv.notify()

    def take(self, n: int, timeout: float = 0.5) -> list[CropJob]:
        with self._cv:
            if not self._pending:
                self._cv.wait(timeout)
            now = time.monotonic()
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
                self.stats["queue_age_ms_max"] = max(self.stats["queue_age_ms_max"], int((now - j._queued) * 1000))
            return out

    def __len__(self):
        with self._lock:
            return len(self._pending)


def preprocess(rgb: np.ndarray, size=(128, 256)) -> np.ndarray:
    """Crop -> 3 x 256 x 128 float32, ImageNet mean/std (the OSNet training preprocessing)."""
    import cv2
    img = cv2.resize(np.ascontiguousarray(rgb[..., :3]), size, interpolation=cv2.INTER_LINEAR).astype(np.float32) / 255.0
    img = (img - np.array([0.485, 0.456, 0.406], np.float32)) / np.array([0.229, 0.224, 0.225], np.float32)
    return img.transpose(2, 0, 1)


class Worker:
    """Takes jobs, calls `embed(batch: np.ndarray N x 3 x 256 x 128) -> N x D`, hands results to the engine."""

    def __init__(self, queue: EmbedQueue, embed, engine, batch=4, breaker_after=5, breaker_open_s=30.0):
        self.q, self.embed, self.engine, self.batch = queue, embed, engine, batch
        self.breaker_after, self.breaker_open_s = breaker_after, breaker_open_s
        self.fail_run, self.open_until = 0, 0.0
        self.on_done = None                          # optional per-job callback (review thumbnails)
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
        except Exception as e:                      # never propagates to detection
            self.fail_run += 1
            self.q.stats["failed"] += len(jobs)
            if self.fail_run >= self.breaker_after:
                self.open_until = time.monotonic() + self.breaker_open_s
                log.warning("reid embedder failing (%s) - paused %.0f s", type(e).__name__, self.breaker_open_s)
            return 0
        self.fail_run = 0
        self.lat_ms.append((time.perf_counter() - t0) * 1000 / len(jobs))
        for j, v in zip(jobs, vecs):
            if self.engine.add_embedding(j.tracklet, v, j.quality, j.posture, j.t) and self.on_done:
                try:
                    self.on_done(j)
                except Exception:
                    pass
        self.q.stats["done"] += len(jobs)
        return len(jobs)

    def _loop(self):
        while not self._stop.is_set():
            if not self.run_once():
                time.sleep(0.05)
