"""Glue between the DeepStream probe and the global-identity layer (docs/REID.md §1). SHADOW / dashboard only.

Video thread (App._frame) calls ONLY:
  frame(...)         -> ({tracker_id: label dict}, [crops wanted])   dict updates, O(people), no blocking lock
  offer(...)         -> enqueue ONE owned crop copy (made by the caller exactly like verifier crops)
  camera_reset(cam)  -> the stream restarted: that camera's tracklets close, its pending work is dropped
Everything else (embedding, association steps, persistence, movement checks) runs on background threads.
Any exception here is caught by the caller and counted; detection, verification, episodes and Telegram never
depend on this module. Disabled unless `reid.enabled: true`; labels reach the dashboard only with `reid.dashboard`.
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
from app.reid.worker import CropJob, EmbedQueue, ModelEval, Sampler, Worker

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
        self.cfg = r
        self.W, self.H = frame_w, frame_h
        ecfg = ReidConfig(**{k: v for k, v in (r.get("engine") or {}).items() if k in ReidConfig.__dataclass_fields__})
        self.dashboard = bool(r.get("dashboard", False))
        self.cals = {c: cal.check_transform(frame_w, frame_h) for c, cal in load_calibrations(r.get("calibration_file")).items()}
        refs = {}
        for cam in self.cals:
            ref = Path(str(r.get("calibration_file"))).with_name(f"reid_ref_{cam}.npy")
            refs[cam] = np.load(ref) if ref.exists() else None
        self.health_by_cam = {cam: G.CalibrationHealth(cal, refs.get(cam)) for cam, cal in self.cals.items()}
        self.engine = ReidEngine(ecfg, geometry_ok=self.geometry_ok, store=store)
        self.store = store
        self.restored = None
        if store is not None:
            try:
                self.restored = store.restore(self.engine, local_day(time.time()))
            except Exception:
                log.exception("identity restore failed - starting empty")
        s = r.get("sampling") or {}
        self.sampler = Sampler(**{k: float(v) for k, v in s.items() if k in ("first_after_s", "new_rate_s",
                                                                            "established_s", "new_window_s", "better_by")})
        self.queue = EmbedQueue(int(r.get("max_pending", 16)), float(r.get("max_embeds_per_s", 8.0)),
                                float(r.get("max_job_age_s", 3.0)))
        self.evaluator = ModelEval(self.engine) if r.get("compare_encoders") else None
        self.worker = Worker(self.queue, embed, self.engine, batch=int(r.get("batch", 4)),
                             evaluator=self.evaluator) if embed else None
        self.errors = 0
        self.thumbs: "OrderedDict[str, bytes]" = OrderedDict()     # review thumbnails: MEMORY ONLY, bounded
        self._thumb_q: dict[str, float] = {}
        self.max_thumbs = int(r.get("max_thumbs", 2000))
        if self.worker is not None:
            self.worker.on_done = self._keep_thumb
        self._stop = threading.Event()
        self._last_move_check: dict[str, float] = {}
        self._last_step = 0.0
        self.spatial = None          # set by the app: the ONE authoritative calibration layer (app/spatial)

    def geometry_ok(self, cam: str) -> bool:
        if self.spatial is not None:
            c = (self.spatial.cals.get(cam) or {}).get("validated")
            return bool(c and c.monitoring_ok and not self.spatial.store.state.get(cam))
        h = self.health_by_cam.get(cam)
        return bool(h and h.geometry_ok)

    def _floor(self, camera, box, kps, kp_conf):
        """Floor position for identity geometry: validated calibration + ground-contact evidence only."""
        if self.spatial is not None:
            if not self.geometry_ok(camera):
                return None
            from app.spatial.frames import apply_h
            from app.spatial.observation import ground_estimate
            c = self.spatial.cals[camera]["validated"]
            ge = ground_estimate(box, kps, kps is not None, self.H)
            if ge.source != "ground_contact":
                return None
            xy = apply_h(c.H, ge.px)
            return xy if c.in_region(xy) else None
        cal = self.cals.get(camera)
        if cal is None or not self.geometry_ok(camera):
            return None
        gp = G.ground_point(box, kps, kp_conf, self.H)        # visible ankles only, never a box bottom
        return cal.to_floor(gp) if gp else None

    # ---------------------------------------------------------------- video thread
    def frame(self, camera: str, session: str, epoch: int, t_arrival: float, wall: float, people: list,
              kp_conf: float = 0.4):
        """people: [(tracker_id, generation, box, keypoints or None)] of ONE frame of ONE camera."""
        labels, want = {}, []
        boxes = [p[2] for p in people]
        eng = self.engine
        for tid, gen, box, kps in people:
            floor = self._floor(camera, box, kps, kp_conf)
            key = eng.observe(camera, session, epoch, tid, gen, t_arrival, box, floor, now_wall=wall)
            if key is None:
                continue
            lab = eng.labels.get(key)
            if lab is not None:
                labels[tid] = {**lab, "gen": gen, "epoch": epoch}
            tr = eng.tracklets.get(key)
            if tr is None or tr.duplicate_of is not None:
                continue
            q = assess(box, self.W, self.H, kps, kp_conf, None, [b for b in boxes if b is not box],
                       track_age_s=tr.last_t - tr.first_t)
            settled = bool(lab and lab.get("state") in ("confirmed", "manually_corrected"))
            if self.worker and self.worker.healthy and q.crowd > 0.3 and \
                    self.sampler.wants(key, tr.last_t, tr.first_t, q.score, q.posture, settled):
                want.append((tid, key, q))
        return labels, want

    def offer(self, key: str, camera: str, t: float, rgb: np.ndarray, quality) -> None:
        self.queue.offer(CropJob(key, camera, t, rgb, quality.score, quality.posture))

    def camera_reset(self, camera: str) -> None:
        n = self.engine.camera_reset(camera)
        if self.engine.cfg.sync_measured:
            # a reconnect changes buffering: the measured inter-camera offset is no longer trustworthy
            self.engine.cfg.sync_measured = False
            log.warning("identity: %s reconnected - time alignment must be re-measured; geometry matching off", camera)
        self.queue.drop_camera(camera)
        log.info("identity: %s stream restarted - %d tracklet(s) closed", camera, n)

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
                log.warning("identity: %s appears to have MOVED - geometry matching disabled until recalibration", camera)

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
        last_eval = time.time()
        while not self._stop.wait(0.5):
            now = time.time()
            try:
                self.engine.step(now)
                self._last_step = time.monotonic()
                closed = [k for k, t in self.engine.tracklets.items() if t.closed]
                self.sampler.forget(closed)
                if self.store and now - last_sync > 10:
                    self.store.sync(self.engine)
                    last_sync = now
                if self.evaluator is not None and now - last_eval > 600:
                    last_eval = now                      # statistics only: no ids, no images, no embeddings
                    log.info("identity.eval %s", json.dumps({**self.evaluator.report(), **{k: self.engine.stats[k]
                             for k in ("possible", "appearance_links", "duplicates", "camera_resets")},
                             "identities": len(self.engine.identities), "tracklets": len(self.engine.tracklets)}))
                if now - last_purge > 3600:
                    self.engine.purge_before(local_day(now))
                    if self.store:
                        self.store.purge(now)
                    last_purge = now
            except Exception:
                self.errors += 1
                log.exception("identity step failed")

    def identities(self, cameras=None) -> list:
        return self.engine.active_identities(time.time(), cameras)

    def health(self) -> dict:
        w, q = self.worker, self.queue
        ages = sorted(q.ages_ms)
        offered = max(1, q.stats["offered"])
        dropped = q.stats["dropped_full"] + q.stats["dropped_stale"]
        stalled = bool(self._last_step) and time.monotonic() - self._last_step > 5
        state = ("absent" if w is None else "degraded" if (not w.healthy or stalled or self.errors
                                                           or dropped / offered > 0.2) else "ok")
        return {"enabled": True, "mode": "dashboard" if self.dashboard else "shadow", "state": state,
                **self.engine.health(), "queue": len(q), **q.stats,
                "queue_age_ms_p50": ages[len(ages) // 2] if ages else None,
                "queue_age_ms_p95": ages[int(len(ages) * 0.95)] if ages else None,
                "drop_rate": round(dropped / offered, 3),
                "embedder": "ok" if w and w.healthy else "paused" if w else "absent",
                "breaker_opened": w.opened if w else 0, "last_error": w.last_error if w else "",
                "embed_ms_p50": round(float(np.median(w.lat_ms)), 1) if w and w.lat_ms else None,
                "calibration": {c: {"state": h.state, "similarity": h.last_similarity,
                                    "holdout_error_m": h.cal.holdout_error_m if h.cal else None}
                                for c, h in self.health_by_cam.items()} or "none (appearance-only)",
                "time_alignment": "measured" if self.engine.cfg.sync_measured else "not measured",
                "encoder_comparison": self.evaluator is not None, "errors": self.errors,
                "restored": self.restored}
