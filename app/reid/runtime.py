"""Glue between the DeepStream probe and the re-identification layer (docs/REID.md §1). SHADOW ONLY.

Video thread (App._frame) calls ONLY:
  frame(...)  -> ({tracker_id: label dict}, [tracker ids whose crop is wanted])   dict updates, O(people)
  offer(...)  -> enqueue ONE owned crop copy (made by the caller exactly like verifier crops)
Everything else (embedding, association steps, persistence, movement checks) runs on background threads.
Any exception here is caught by the caller and counted; detection, verification, episodes and Telegram never
depend on this module. Disabled unless `reid.enabled: true`.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict
from pathlib import Path

import numpy as np

from app.reid import geometry as G
from app.reid.engine import ReidConfig, ReidEngine, local_day
from app.reid.quality import assess
from app.reid.worker import CropJob, EmbedQueue, Sampler, Worker

log = logging.getLogger("phonewatch.reid")


def load_calibrations(path: str | None) -> dict:
    """{camera: Calibration} from a JSON file written by the calibration tool; missing file -> {}."""
    if not path or not Path(path).exists():
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out = {}
    for cam, body in data.get("cameras", {}).items():
        body = {k: v for k, v in body.items() if k in G.Calibration.__dataclass_fields__}
        out[cam] = G.Calibration(**body).fit()
    return out


class ReidRuntime:
    def __init__(self, cfg: dict, frame_w: int, frame_h: int, embed=None, store=None):
        r = cfg
        self.W, self.H = frame_w, frame_h
        ecfg = ReidConfig(**{k: v for k, v in (r.get("engine") or {}).items() if k in ReidConfig.__dataclass_fields__})
        self.cals = load_calibrations(r.get("calibration_file"))
        refs = {}
        for cam, cal in self.cals.items():
            ref = Path(str(r.get("calibration_file"))).with_name(f"reid_ref_{cam}.npy")
            refs[cam] = np.load(ref) if ref.exists() else None
        self.health_by_cam = {cam: G.CalibrationHealth(cal, refs.get(cam)) for cam, cal in self.cals.items()}
        self.engine = ReidEngine(ecfg, geometry_ok=self.geometry_ok, store=store)
        self.store = store
        if store is not None:
            try:
                self.restored = store.restore(self.engine, local_day(time.time(), ecfg.tz_offset_h))
            except Exception:
                log.exception("reid restore failed - starting empty")
                self.restored = None
        self.sampler = Sampler()
        self.queue = EmbedQueue(int(r.get("max_pending", 16)), float(r.get("max_embeds_per_s", 4.0)))
        self.worker = Worker(self.queue, embed, self.engine, batch=int(r.get("batch", 4))) if embed else None
        self.errors = 0
        self.thumbs: "OrderedDict[str, bytes]" = OrderedDict()     # review thumbnails: MEMORY ONLY, bounded
        self._thumb_q: dict[str, float] = {}
        self.max_thumbs = int(r.get("max_thumbs", 300))
        if self.worker is not None:
            self.worker.on_done = self._keep_thumb
        self._stop = threading.Event()
        self._last_move_check: dict[str, float] = {}

    def geometry_ok(self, cam: str) -> bool:
        h = self.health_by_cam.get(cam)
        return bool(h and h.geometry_ok)

    # ---------------------------------------------------------------- video thread
    def frame(self, camera: str, session: str, t_arrival: float, wall: float, people: list, kp_conf: float = 0.4):
        """people: [(tracker_id, generation, box, keypoints or None)] of ONE frame of ONE camera."""
        labels, want = {}, []
        cal = self.cals.get(camera)
        boxes = [p[2] for p in people]
        for tid, gen, box, kps in people:
            floor = None
            if cal is not None and self.geometry_ok(camera):
                gp = G.ground_point(box, kps, kp_conf, self.H)
                floor = cal.to_floor(gp) if gp else None
            key = self.engine.observe(camera, session, tid, gen, t_arrival, box, floor, now_wall=wall)
            if key is None:
                continue
            labels[tid] = self.engine.labels.get(key)
            tr = self.engine.tracklets.get(key)
            q = assess(box, self.W, self.H, kps, kp_conf, None, [b for b in boxes if b is not box],
                       track_age_s=(tr.last_t - tr.first_t) if tr else 0.0)
            if self.worker and self.worker.healthy and self.sampler.wants(key, tr.last_t, tr.first_t, q.score, q.posture):
                want.append((tid, key, q))
        return labels, want

    def offer(self, key: str, camera: str, t: float, rgb: np.ndarray, quality) -> None:
        self.queue.offer(CropJob(key, camera, t, rgb, quality.score, quality.posture))

    def _keep_thumb(self, job) -> None:
        """Worker thread: keep the best-quality 64 x 128 JPEG per tracklet for the review page (never on disk)."""
        if job.quality <= self._thumb_q.get(job.tracklet, -1):
            return
        import cv2
        small = cv2.resize(np.ascontiguousarray(job.rgb[..., :3][..., ::-1]), (64, 128))
        ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if ok:
            self.thumbs[job.tracklet] = buf.tobytes()
            self._thumb_q[job.tracklet] = job.quality
            self.thumbs.move_to_end(job.tracklet)
            while len(self.thumbs) > self.max_thumbs:
                old, _ = self.thumbs.popitem(last=False)
                self._thumb_q.pop(old, None)

    def check_movement(self, camera: str, gray_small: np.ndarray) -> None:
        h = self.health_by_cam.get(camera)
        if h is not None:
            before = h.state
            if h.check(gray_small) == "moved" and before != "moved":
                log.warning("reid: %s appears to have MOVED - geometry matching disabled until recalibration", camera)

    def wants_movement_check(self, camera: str, now: float, every_s: float = 60.0) -> bool:
        if camera not in self.health_by_cam or now - self._last_move_check.get(camera, 0) < every_s:
            return False
        self._last_move_check[camera] = now
        return True

    # ---------------------------------------------------------------- background
    def start(self):
        if self.worker:
            self.worker.start()
        threading.Thread(target=self._loop, name="reid-step", daemon=True).start()
        return self

    def stop(self):
        self._stop.set()
        if self.worker:
            self.worker.stop()

    def _loop(self):
        last_sync = last_purge = 0.0
        while not self._stop.wait(0.5):
            now = time.time()
            try:
                self.engine.step(now)
                closed = [k for k, t in self.engine.tracklets.items() if t.closed]
                self.sampler.forget(closed)
                if self.store and now - last_sync > 10:
                    self.store.sync(self.engine)
                    last_sync = now
                if now - last_purge > 3600:
                    today = local_day(now, self.engine.cfg.tz_offset_h)
                    self.engine.purge_before(today)
                    if self.store:
                        self.store.purge(now)
                    last_purge = now
            except Exception:
                self.errors += 1
                log.exception("reid step failed")

    def health(self) -> dict:
        w = self.worker
        return {"enabled": True, "mode": "shadow", **self.engine.health(), "queue": len(self.queue), **self.queue.stats,
                "embedder": "ok" if w and w.healthy else "paused" if w else "absent",
                "embed_ms_p50": round(float(np.median(w.lat_ms)), 1) if w and w.lat_ms else None,
                "calibration": {c: {"state": h.state, "similarity": h.last_similarity,
                                    "holdout_error_m": h.cal.holdout_error_m if h.cal else None}
                                for c, h in self.health_by_cam.items()},
                "errors": self.errors}
