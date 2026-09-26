"""Possible-sleeping-posture analysis service (EXPERIMENTAL, dashboard only).

Isolation contract:
  * the video probe calls `offer()` / `crop_wanted()` / `give_crop()` only - O(people) dict/array copies, no
    inference, no JPEG, no disk, no network, never blocks (one pending slot per camera: newest replaces stale);
  * all analysis, episode logic, database writes, JPEG encoding and UI publishing run on this service's own thread;
  * any exception here is caught, counted and reported as `degraded` - phone detection never waits for it;
  * no reference to the Telegram sender or the outbox exists in this package; `telegram_enabled: true` is refused;
  * disabled (`enabled: false`, live switch) = `offer()` returns immediately: no feature extraction at all.
Missing processing time is never counted as posture: dropped or late work simply produces no observation, and the
episode rules (gaps, resets) treat the gap as missing evidence.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

from app.posture.episodes import CANDIDATE, ENDED, POSTURE, RECOVERING, PostureConfig, PostureManager
from app.posture.features import (INSUFFICIENT, POS, REASON_TEXT, TARGET, UNAVAILABLE, FeatureConfig, Observation,
                                  extract)

log = logging.getLogger("phonewatch.posture")
FEATURE_VERSION = "pose-v1"

DEFAULTS = {
    "enabled": False, "cameras": ["office2"], "mode": "shadow", "telegram_enabled": False,
    "sample_interval_s": 0.4,      # one observation per camera at most this often (pose runs at 5/s; 2.5/s used)
    "max_people": 12,              # work budget per observation (largest people first)
    "retention_days": 14, "store_image": True, "image_max_px": 320,
    "optional_backend": "none",    # eye/face backend: none (eyes_closed_observed unavailable)
    "episode": {}, "features": {},
}


def _pick(dc, d: dict):
    fields = dc.__dataclass_fields__
    return dc(**{k: v for k, v in (d or {}).items() if k in fields})


def validate(cfg: dict) -> dict:
    """Merged, validated block. Refuses Telegram activation for this prototype."""
    c = {**DEFAULTS, **(cfg or {})}
    if c.get("telegram_enabled"):
        raise ValueError("sleep_posture.telegram_enabled must stay false: this prototype is dashboard-only")
    if c.get("mode") != "shadow":
        raise ValueError("sleep_posture.mode must be 'shadow' (dashboard only)")
    if c.get("optional_backend", "none") != "none":
        raise ValueError("no optional posture backend is installed/approved")
    c["cameras"] = [str(x) for x in c.get("cameras") or []]
    c["sample_interval_s"] = min(5.0, max(0.2, float(c["sample_interval_s"])))
    c["max_people"] = min(40, max(1, int(c["max_people"])))
    c["retention_days"] = min(90.0, max(1.0, float(c["retention_days"])))
    pc = _pick(PostureConfig, c["episode"])
    if not (3 <= pc.threshold_s <= 120) or not (0 < pc.max_credit_s <= pc.max_gap_s < pc.reset_gap_s):
        raise ValueError("sleep_posture.episode: need 3 <= threshold_s <= 120 and 0 < max_credit_s <= max_gap_s < reset_gap_s")
    if not (0 < pc.min_quality <= 1) or pc.max_obs_age_s <= 0 or pc.recover_s <= 0:
        raise ValueError("sleep_posture.episode: invalid quality / age / recovery values")
    return c


class PostureService:
    def __init__(self, cfg: dict, store, publish=None, clock=time.monotonic, wall=time.time, start_thread=True):
        self.cfg = validate(cfg)
        self.store, self.publish = store, publish or (lambda msg: None)
        self.clock, self.wall = clock, wall
        self.mgr = PostureManager(_pick(PostureConfig, self.cfg["episode"]))
        self.fcfg = _pick(FeatureConfig, self.cfg["features"])
        self._pending: dict[str, tuple] = {}              # camera -> newest observation batch (replaces stale)
        self._last_offer: dict[str, float] = {}
        self._prev: dict = {}                             # PostureKey -> last Observation (motion, frozen check)
        self._crops_wanted: dict[str, set] = {}           # camera -> tids needing an evidence image
        self._crops: deque = deque(maxlen=4)              # (camera, tid, rgba, box) - bounded, owned by this service
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = False
        self.counts = {"offered": 0, "replaced": 0, "stale_dropped": 0, "processed": 0, "errors": 0,
                       "qualified": 0, "ended": 0, "frozen": 0, "insufficient": 0, "people": 0}
        self._proc_ms: deque = deque(maxlen=200)
        self._last_processed = 0.0
        self._last_error = ""
        self._err_times: deque = deque(maxlen=50)
        self._view: dict[str, dict] = {}
        self._ep_rows: dict[str, int] = {}                # episode id -> db row
        self._crop_rows: dict[tuple, int] = {}            # (camera, tid) -> db row waiting for its evidence image
        self._last_purge = 0.0
        if start_thread:
            threading.Thread(target=self._loop, daemon=True, name="posture").start()

    # ---------------------------------------------------------------- live configuration
    def configure(self, cfg: dict):
        c = validate(cfg)
        with self._lock:
            self.cfg = c
            self.mgr.cfg = _pick(PostureConfig, c["episode"])
            self.fcfg = _pick(FeatureConfig, c["features"])
            if not c["enabled"]:
                self._pending.clear()
                self._crops_wanted.clear()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg["enabled"])

    # ---------------------------------------------------------------- video-thread API (cheap, non-blocking)
    def offer(self, camera: str, mono: float, people: dict, kps: dict, phone_near: set, pose_ran: bool):
        """people: tid -> box (px); kps: tid -> 17x3 array or None. Called on the video thread."""
        c = self.cfg
        if not c["enabled"] or camera not in c["cameras"] or not pose_ran:
            return
        if mono - self._last_offer.get(camera, -1e9) < c["sample_interval_s"]:
            return
        self._last_offer[camera] = mono
        try:                                              # never raises into the video thread
            top = sorted(people.items(), key=lambda kv: -(kv[1][2] - kv[1][0]) * (kv[1][3] - kv[1][1]))[:c["max_people"]]
            batch = (mono, [(tid, tuple(box), None if kps.get(tid) is None else np.array(kps[tid], copy=True),
                             tid in phone_near) for tid, box in top])
        except Exception:
            self.counts["errors"] += 1
            self._err_times.append(mono)
            return
        with self._lock:
            if camera in self._pending:
                self.counts["replaced"] += 1              # newest useful observation replaces stale pending work
            self._pending[camera] = batch
            self.counts["offered"] += 1
        self._wake.set()

    def crop_wanted(self, camera: str) -> set:
        return self._crops_wanted.get(camera) or set()

    def give_crop(self, camera: str, tid: int, rgba, box):
        self._crops_wanted.get(camera, set()).discard(tid)
        self._crops.append((camera, tid, rgba, box))      # bounded deque: oldest dropped
        self._wake.set()

    # ---------------------------------------------------------------- worker thread
    def _loop(self):
        while not self._stop:
            self._wake.wait(0.5)
            self._wake.clear()
            self.iterate()

    def iterate(self):
        """One contained worker iteration: an error is counted and reported (degraded), never propagated."""
        try:
            self.step()
        except Exception as e:
            self.counts["errors"] += 1
            self._err_times.append(self.clock())
            self._last_error = type(e).__name__
            log.exception("posture worker error")

    def step(self):
        """One worker iteration (also called directly by tests)."""
        with self._lock:
            pending, self._pending = self._pending, {}
        for camera, (t, people) in pending.items():
            self._process(camera, t, people)
        while self._crops:
            self._save_crop(*self._crops.popleft())
        now = self.clock()
        for tr in self.mgr.tick(now):
            self._transition(tr)
        if self.wall() - self._last_purge > 3600:
            self._last_purge = self.wall()
            try:
                self.store.purge(self.cfg["retention_days"])
            except Exception:
                log.exception("posture purge failed")

    def _process(self, camera: str, t: float, people: list):
        t0 = time.perf_counter()
        now = self.clock()
        if now - t > self.mgr.cfg.max_obs_age_s:
            self.counts["stale_dropped"] += 1             # never counted as posture time: simply no observation
            return
        view = []
        for tid, box, k, phone in people:
            key = self.mgr.key(camera, tid, t)
            obs = extract(k, box, t, self._prev.get(key), self.fcfg, phone_in_hand=phone)
            if obs.category == "frozen_frame":
                self.counts["frozen"] += 1
            elif obs.category == INSUFFICIENT:
                self.counts["insufficient"] += 1
            if obs.anchor is not None or obs.sig is not None:
                self._prev[key] = obs
            for tr in self.mgr.observe(key, obs, now):
                self._transition(tr)
            ep = self.mgr.episode(key)
            view.append(self._track_view(tid, box, obs, ep))
        self.counts["processed"] += 1
        self.counts["people"] += len(people)
        self._last_processed = now
        self._proc_ms.append((time.perf_counter() - t0) * 1000)
        if len(self._prev) > 400:                         # bounded: forget keys not in the manager any more
            live = {e.key for e in self.mgr.episodes()}
            self._prev = {k: v for k, v in self._prev.items() if k in live or t - v.t < 30}
        msg = {"type": "posture", "camera": camera, "t": self.wall() - (now - t), "threshold_s": self.mgr.cfg.threshold_s,
               "health": self.health()["state"], "tracks": view}
        self._view[camera] = msg
        self.publish(msg)

    def _track_view(self, tid, box, obs: Observation, ep) -> dict:
        state = ep.state if ep and ep.state != ENDED else "observing"
        return {"id": tid, "state": state, "category": obs.category, "evidence": obs.polarity,
                "quality": obs.quality, "supported_s": round(ep.supported_s, 1) if ep else 0.0,
                "reason": REASON_TEXT.get(ep.category if ep and state != "observing" else obs.category, ""),
                "last_evidence_age_s": None if not ep or ep.last_pos_t is None else round(self.clock() - ep.last_pos_t, 1),
                "event_s": round(self.clock() - ep.qualified_t, 0) if ep and ep.qualified_t and state in (POSTURE, RECOVERING) else None}

    def _to_wall(self, t: float) -> float:
        return self.wall() - (self.clock() - t)

    def _transition(self, tr):
        ep = tr.ep
        if tr.kind == "qualified":
            self.counts["qualified"] += 1
            row = self.store.create(camera=ep.key.camera, session=ep.key.session, track_id=ep.key.tid, gen=ep.key.gen,
                                    episode=ep.id, onset_at=self._to_wall(ep.onset_t), qualified_at=self._to_wall(ep.qualified_t),
                                    supported_s=round(ep.supported_s, 1), category=ep.category, reasons=ep.reasons,
                                    quality=ep.quality, config=self.config_snapshot())
            ep.db_id = row
            self._ep_rows[ep.id] = row
            if self.cfg["store_image"]:
                self._crops_wanted.setdefault(ep.key.camera, set()).add(ep.key.tid)
                self._crop_rows[(ep.key.camera, ep.key.tid)] = row
            log.info("possible sleeping posture: %s person %s (%s, %.1f s supported)", ep.key.camera, ep.key.tid,
                     ep.category, ep.supported_s)
        elif tr.kind == "ended":
            self.counts["ended"] += 1
            row = self._ep_rows.pop(ep.id, None)
            if row is not None and ep.qualified_t is not None:
                self.store.end(row, self._to_wall(ep.ended_t), round(ep.supported_s, 1),
                               round(ep.ended_t - ep.onset_t, 1))

    def _save_crop(self, camera, tid, rgba, box):
        row = self._crop_rows.pop((camera, tid), None)
        if row is None:
            return
        import cv2
        h, w = rgba.shape[:2]
        s = min(1.0, self.cfg["image_max_px"] / max(h, w))
        img = cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)
        if s < 1:
            img = cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
        d = Path(self.store.image_dir)
        d.mkdir(parents=True, exist_ok=True)
        p = str(d / f"posture_{row}.jpg")
        ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if ok:
            with open(p, "wb") as f:
                f.write(jpg.tobytes())
            self.store.set_image(row, p)

    # ---------------------------------------------------------------- status
    def config_snapshot(self) -> dict:
        return {"feature_version": FEATURE_VERSION, "episode": self.mgr.cfg.__dict__, "features": self.fcfg.__dict__,
                "sample_interval_s": self.cfg["sample_interval_s"], "cameras": self.cfg["cameras"]}

    def health(self) -> dict:
        now = self.clock()
        if not self.cfg["enabled"]:
            state = "disabled"
        elif any(now - x < 60 for x in self._err_times):
            state = "degraded"
        elif self._last_processed and now - self._last_processed > 5:
            state = "degraded"                           # enabled but nothing processed recently (stall / no pose)
        elif not self._last_processed:
            state = "starting"
        else:
            state = "ok"
        ms = sorted(self._proc_ms)
        c = self.counts
        drop_rate = c["stale_dropped"] / max(1, c["offered"])
        if state in ("ok", "starting") and c["offered"] >= 5 and drop_rate > 0.2:
            state = "degraded"
        return {"state": state, "enabled": self.cfg["enabled"], "cameras": self.cfg["cameras"], "mode": self.cfg["mode"],
                "telegram": False, "feature_version": FEATURE_VERSION,
                "unavailable_categories": list(UNAVAILABLE), "target_categories": list(TARGET),
                "threshold_s": self.mgr.cfg.threshold_s, "counts": dict(c), "stale_drop_rate": round(drop_rate, 3),
                "process_ms_p50": round(ms[len(ms) // 2], 2) if ms else None,
                "process_ms_max": round(ms[-1], 2) if ms else None,
                "last_processed_age_s": round(now - self._last_processed, 1) if self._last_processed else None,
                "last_error": self._last_error, "active": sum(1 for e in self.mgr.episodes()
                                                               if e.state in (CANDIDATE, POSTURE, RECOVERING))}

    def view(self) -> list:
        return list(self._view.values())
