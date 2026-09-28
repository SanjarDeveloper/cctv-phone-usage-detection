"""Possible-sleeping-posture analysis service (EXPERIMENTAL, dashboard only).

Isolation contract:
  * the video probe calls `offer()` / `crop_wanted()` / `give_crop()` / `camera_reset()` only - O(people) dict/array
    copies, no inference, no JPEG, no disk, no network, no blocking lock (one pending slot per camera: newest
    replaces stale; hand-offs are bounded and every drop is counted);
  * the episode manager, feature extraction, database writes, JPEG encoding and UI publishing run on this service's
    own thread only;
  * any exception here is caught, counted and reported as `degraded` - phone detection never waits for it;
  * no reference to the Telegram sender or the outbox exists in this package; `telegram_enabled: true` is refused;
  * disabled (`enabled: false`, live switch) = `offer()` returns immediately; work queued before the switch is
    discarded by configuration generation, and active events end with reason `disabled`.
Missing processing time is never counted as posture: dropped or late work simply produces no observation, and the
episode rules (gaps, resets) treat the gap as missing evidence.

Input freshness (frame identity, not pixels or keypoints): every batch carries (stream epoch, frame number, buffer
PTS). A batch whose frame number does not advance is a repeated inference result -> rejected. A stream whose PTS
stops advancing while frames keep arriving is a frozen-video SUSPECT -> its observations become unknown (no credit,
no reset); a still person is never "frozen".
Evidence images: a request names the exact episode (camera, session, epoch, tracker id, generation, episode id), the
frame it may start from and an expiry; a crop is attached only when all of that still matches.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from app.posture.episodes import CANDIDATE, ENDED, POSTURE, RECOVERING, PostureConfig, PostureKey, PostureManager
from app.posture.features import (FROZEN, INSUFFICIENT, POS, REASON_TEXT, TARGET, UNAVAILABLE, UNK, FeatureConfig,
                                  Observation, extract)

log = logging.getLogger("phonewatch.posture")
FEATURE_VERSION = "pose-v2"
LABEL = "Possible sleeping posture · Experimental"

DEFAULTS = {
    "enabled": False, "cameras": ["office2"], "mode": "shadow", "telegram_enabled": False,
    "sample_interval_s": 0.4,      # one observation per camera at most this often (pose runs at 5/s; 2.5/s used)
    "max_people": 12,              # work budget per observation (fair rotation, see offer())
    "retention_days": 14, "store_image": True, "image_max_px": 320,
    "crop_expiry_s": 10.0,         # an evidence-image request expires after this (and on end/reconnect/disable)
    "freeze_after_s": 2.0,         # PTS unchanged this long while frames arrive -> frozen-video suspect
    "heartbeat_s": 5.0,            # last-supported time of an open event is persisted this often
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
    c["crop_expiry_s"] = min(60.0, max(1.0, float(c["crop_expiry_s"])))
    try:
        _pick(PostureConfig, c["episode"]).check()
    except ValueError as e:
        raise ValueError(f"sleep_posture.episode: {e}") from None
    return c


@dataclass(frozen=True)
class FrameRef:
    """Identity of the video frame an observation comes from (probe metadata, no pixels)."""
    number: int                    # NvDsFrameMeta.frame_num (per source, restarts with the stream)
    pts: int                       # buffer PTS (ns)
    mono: float                    # probe monotonic time (= frame ARRIVAL, see docs/POSTURE.md §4)


@dataclass
class CropRequest:
    key: PostureKey
    episode: str
    row: int
    after_frame: int               # the crop must come from this frame or later
    expires: float                 # monotonic
    box: tuple                     # the person's box when requested (sanity overlap check)


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


class PostureService:
    MAX_OPS = 500                                         # pending persistence operations (bounded)

    def __init__(self, cfg: dict, store, publish=None, clock=time.monotonic, wall=time.time, start_thread=True):
        self.cfg = validate(cfg)
        self.store, self.publish = store, publish or (lambda msg: None)
        self.clock, self.wall = clock, wall
        self.mgr = PostureManager(_pick(PostureConfig, self.cfg["episode"]))
        self.fcfg = _pick(FeatureConfig, self.cfg["features"])
        self._gen = 0                                     # configuration generation (stale work is discarded)
        self._pending: dict[str, tuple] = {}              # camera -> newest observation batch (replaces stale)
        self._control: deque = deque(maxlen=64)           # (kind, camera) lifecycle events from the video thread
        self._last_offer: dict[str, float] = {}
        self._rot: dict[str, int] = {}                    # fair rotation over people beyond max_people
        self._frames: dict[str, list] = {}                # camera -> [last frame number, last pts, pts_since_mono]
        self._prev: dict = {}                             # PostureKey -> last Observation (motion)
        self._crop_req: dict[tuple, CropRequest] = {}     # (camera, tid) -> request (worker-owned)
        self._crops_wanted: dict[str, frozenset] = {}     # camera -> tids (a snapshot the video thread reads)
        self._crops: deque = deque(maxlen=4)              # (camera, tid, rgba, box, frame_number, mono) bounded
        self._ops: deque = deque()                        # persistence operations, FIFO, retried
        self._op_fail = 0
        self._op_next = 0.0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = False
        self.counts = {"offered": 0, "replaced": 0, "stale_dropped": 0, "processed": 0, "errors": 0,
                       "qualified": 0, "ended": 0, "frozen": 0, "insufficient": 0, "people": 0,
                       "duplicate_frames": 0, "stale_generation": 0, "control_dropped": 0,
                       "crops_attached": 0, "crops_rejected": 0, "crops_dropped": 0, "store_errors": 0,
                       "store_retries": 0, "ops_dropped": 0, "interrupted_reconciled": 0}
        self.end_reasons: dict[str, int] = {}
        self._proc_ms: deque = deque(maxlen=200)
        self._crop_copy_ms: deque = deque(maxlen=200)
        self._last_processed = 0.0
        self._last_error = ""
        self._err_times: deque = deque(maxlen=50)
        self._view: dict[str, dict] = {}
        self._ep_rows: dict[str, int] = {}                # episode id -> db row (after a successful create)
        self._last_hb: dict[str, float] = {}
        self._last_purge = 0.0
        self._retention: dict = {}
        try:
            n = self.store.reconcile_interrupted(self.mgr.session, self.wall())
            self.counts["interrupted_reconciled"] = n
            if n:
                log.info("posture: %d event(s) left open by an earlier process marked interrupted (restart)", n)
        except Exception:
            self.counts["store_errors"] += 1
            log.exception("posture: could not reconcile interrupted events")
        if start_thread:
            threading.Thread(target=self._loop, daemon=True, name="posture").start()

    # ---------------------------------------------------------------- live configuration
    def configure(self, cfg: dict):
        """Called from the settings path. Any change of rules or the on/off switch ends active state
        deterministically (on the worker thread) and discards work queued under the old configuration."""
        c = validate(cfg)
        with self._lock:
            was = self.cfg
            rules_changed = (c["episode"] != was["episode"] or c["features"] != was["features"]
                             or c["cameras"] != was["cameras"])
            self.cfg = c
            if c["enabled"] != was["enabled"] or rules_changed:
                self._gen += 1
                self._pending.clear()
                self._crops_wanted = {}
                reason = "disabled" if not c["enabled"] else "configuration_changed"
                self._control.append(("finalize", None, reason, _pick(PostureConfig, c["episode"]),
                                      _pick(FeatureConfig, c["features"])))
        self._wake.set()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg["enabled"])

    # ---------------------------------------------------------------- video-thread API (cheap, non-blocking)
    def offer(self, camera: str, frame: FrameRef, people: dict, kps: dict, phone_near: set, pose_ran: bool):
        """people: tid -> box (px); kps: tid -> 17x3 array or None. Called on the video thread."""
        c = self.cfg
        if not c["enabled"] or camera not in c["cameras"] or not pose_ran:
            return
        if frame.mono - self._last_offer.get(camera, -1e9) < c["sample_interval_s"]:
            return
        self._last_offer[camera] = frame.mono
        try:                                              # never raises into the video thread
            items = sorted(people.items())
            n = c["max_people"]
            if len(items) > n:                            # fair rotation: nobody is permanently starved
                r = self._rot.get(camera, 0) % len(items)
                self._rot[camera] = r + n
                items = (items[r:] + items[:r])[:n]
            batch = (self._gen, frame, [(tid, tuple(box), None if kps.get(tid) is None else np.array(kps[tid], copy=True),
                                         tid in phone_near) for tid, box in items])
        except Exception:
            self.counts["errors"] += 1
            self._err_times.append(frame.mono)
            return
        if self._lock.acquire(blocking=False):            # never blocks the video thread
            try:
                if camera in self._pending:
                    self.counts["replaced"] += 1          # newest useful observation replaces stale pending work
                self._pending[camera] = batch
                self.counts["offered"] += 1
            finally:
                self._lock.release()
            self._wake.set()
        else:
            self.counts["stale_dropped"] += 1

    def camera_reset(self, camera: str):
        """Video thread: the camera's stream (re)connected - tracker ids and frame numbers restart."""
        if len(self._control) >= self._control.maxlen:
            self.counts["control_dropped"] += 1
        self._control.append(("camera", camera, "camera_reconnected", None, None))
        self._wake.set()

    def crop_wanted(self, camera: str) -> frozenset:
        return self._crops_wanted.get(camera) or frozenset()

    def give_crop(self, camera: str, tid: int, rgba, box, frame_number: int, mono: float, copy_ms: float = 0.0):
        if len(self._crops) >= self._crops.maxlen:
            self.counts["crops_dropped"] += 1             # bounded deque: the oldest is dropped
        self._crops.append((camera, tid, rgba, tuple(box), frame_number, mono))
        self._crop_copy_ms.append(copy_ms)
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
        now = self.clock()
        while self._control:
            kind, camera, reason, pcfg, fcfg = self._control.popleft()
            if kind == "finalize":
                for tr in self.mgr.finalize_all(reason, now):
                    self._transition(tr)
                self.mgr.cfg, self.fcfg = pcfg, fcfg
                self._prev.clear()
                self._drop_crop_requests(lambda r: True)
            else:
                for tr in self.mgr.finalize_camera(camera, reason, now):
                    self._transition(tr)
                self._frames.pop(camera, None)
                self._prev = {k: v for k, v in self._prev.items() if k.camera != camera}
                self._drop_crop_requests(lambda r, c=camera: r.key.camera == c)
        with self._lock:
            pending, self._pending = self._pending, {}
            gen, enabled = self._gen, self.cfg["enabled"]
        for camera, (bgen, frame, people) in pending.items():
            if bgen != gen or not enabled:
                self.counts["stale_generation"] += 1      # queued before a disable / configuration change
                continue
            self._process(camera, frame, people)
        while self._crops:
            self._save_crop(*self._crops.popleft())
        now = self.clock()
        for tr in self.mgr.tick(now):
            self._transition(tr)
        self._expire_crop_requests(now)
        self._heartbeats(now)
        self._run_ops(now)
        if self.wall() - self._last_purge > 3600:
            self._last_purge = self.wall()
            try:
                self.store.purge(self.cfg["retention_days"])
                self._retention = {**self.store.retention_status(), "last_run": round(self.wall())}
            except Exception:
                self.counts["store_errors"] += 1
                self._retention = {**self._retention, "last_error": "purge_failed"}
                log.exception("posture purge failed")

    def _frame_state(self, camera: str, frame: FrameRef) -> str:
        """'dup' (repeated frame number), 'frozen' (PTS stuck while frames arrive) or 'ok'."""
        st = self._frames.get(camera)
        if st is None:
            self._frames[camera] = [frame.number, frame.pts, frame.mono]
            return "ok"
        last_n, last_pts, pts_since = st
        if frame.number <= last_n:
            return "dup"
        st[0] = frame.number
        if frame.pts != last_pts:
            st[1], st[2] = frame.pts, frame.mono
            return "ok"
        return "frozen" if frame.mono - pts_since >= self.cfg["freeze_after_s"] else "ok"

    def _process(self, camera: str, frame: FrameRef, people: list):
        t0 = time.perf_counter()
        now = self.clock()
        t = frame.mono
        if now - t > self.mgr.cfg.max_obs_age_s:
            self.counts["stale_dropped"] += 1             # never counted as posture time: simply no observation
            return
        fs = self._frame_state(camera, frame)
        if fs == "dup":
            self.counts["duplicate_frames"] += 1
            return
        view = []
        self.mgr.camera_seen(camera, t)
        for tid, box, k, phone in people:
            key = self.mgr.key(camera, tid, t)
            if fs == "frozen":
                obs = Observation(t, FROZEN, UNK, 0.0, ["stream_pts_not_advancing"])
                self.counts["frozen"] += 1
            else:
                obs = extract(k, box, t, self._prev.get(key), self.fcfg, phone_in_hand=phone)
                if obs.category == INSUFFICIENT:
                    self.counts["insufficient"] += 1
                if obs.anchor is not None:
                    self._prev[key] = obs
            for tr in self.mgr.observe(key, obs, now):
                self._transition(tr, box=box, frame=frame)
            ep = self.mgr.episode(key)
            if ep is not None:
                ep.box = box
            view.append(self._track_view(tid, box, obs, ep))
        self.counts["processed"] += 1
        self.counts["people"] += len(people)
        self._last_processed = now
        self._proc_ms.append((time.perf_counter() - t0) * 1000)
        if len(self._prev) > 400:                         # bounded: forget keys not in the manager any more
            live = {e.key for e in self.mgr.episodes()}
            self._prev = {k: v for k, v in self._prev.items() if k in live or t - v.t < 30}
        msg = {"type": "posture", "camera": camera, "t": self.wall() - (now - t), "frame": frame.number,
               "epoch": self.mgr.epoch(camera), "threshold_s": self.mgr.cfg.threshold_s, "label": LABEL,
               "health": self.health()["state"], "tracks": view}
        self._view[camera] = msg
        self.publish(msg)

    def _track_view(self, tid, box, obs: Observation, ep) -> dict:
        state = ep.state if ep and ep.state != ENDED else "observing"
        return {"id": tid, "gen": ep.key.gen if ep else None, "state": state, "category": obs.category,
                "evidence": obs.polarity, "quality": obs.quality,
                "supported_s": round(ep.supported_s, 1) if ep and state != "observing" else 0.0,
                "reason": REASON_TEXT.get(ep.category if ep and state != "observing" else obs.category, ""),
                "last_evidence_age_s": None if not ep or ep.last_sup_t is None else round(self.clock() - ep.last_sup_t, 1),
                "event_s": round(self.clock() - ep.qualified_t, 0) if ep and ep.qualified_t and state in (POSTURE, RECOVERING) else None}

    def _to_wall(self, t: float | None) -> float | None:
        return None if t is None else self.wall() - (self.clock() - t)

    # ---------------------------------------------------------------- transitions -> persistence operations
    def _transition(self, tr, box=None, frame: FrameRef | None = None):
        ep = tr.ep
        if tr.kind == "qualified":
            self.counts["qualified"] += 1
            self._op(("create", ep.id, dict(camera=ep.key.camera, session=ep.key.session, epoch=ep.key.epoch,
                                             track_id=ep.key.tid, gen=ep.key.gen, episode=ep.id,
                                             onset_at=self._to_wall(ep.onset_t), qualified_at=self._to_wall(ep.qualified_t),
                                             supported_s=round(ep.supported_s, 1), category=ep.category,
                                             reasons=ep.reasons, quality=ep.quality, config=self.config_snapshot())))
            if self.cfg["store_image"] and frame is not None:
                self._crop_req[(ep.key.camera, ep.key.tid)] = CropRequest(
                    ep.key, ep.id, -1, frame.number, self.clock() + self.cfg["crop_expiry_s"], tuple(box or ()))
                self._publish_crop_wants()
            log.info("possible sleeping posture: %s person %s (%s, %.1f s supported)", ep.key.camera, ep.key.tid,
                     ep.category, ep.supported_s)
        elif tr.kind == "ended":
            self.counts["ended"] += 1
            self.end_reasons[ep.end_reason] = self.end_reasons.get(ep.end_reason, 0) + 1
            self._drop_crop_requests(lambda r: r.episode == ep.id)
            if ep.qualified_t is not None:
                ended = ep.ended_t
                self._op(("end", ep.id, dict(ended_at=self._to_wall(ended), supported_s=round(ep.supported_s, 1),
                                             span_s=None if ended is None else round(ended - ep.onset_t, 1),
                                             reason=ep.end_reason, discovered_at=self._to_wall(ep.discovered_t))))

    def _op(self, op):
        if len(self._ops) >= self.MAX_OPS:
            self.counts["ops_dropped"] += 1
            log.error("posture persistence backlog full - dropping %s", op[0])
            return
        self._ops.append(op)

    def _run_ops(self, now: float):
        """FIFO, idempotent, bounded retries with backoff. An operation leaves the queue only after it succeeded, so
        an end is never lost because its pending state was removed first."""
        if now < self._op_next:
            return
        while self._ops:
            kind, eid, args = self._ops[0]
            try:
                if kind == "create":
                    self._ep_rows[eid] = self.store.create(**args)
                elif kind in ("end", "heartbeat", "image"):
                    row = self._ep_rows.get(eid)
                    if row is None:
                        if any(o[0] == "create" and o[1] == eid for o in self._ops):
                            raise RuntimeError("create pending")
                        self._ops.popleft()                  # the create was dropped: nothing to update
                        continue
                    if kind == "end":
                        self.store.end(row, **args)
                        self._ep_rows.pop(eid, None)
                        self._last_hb.pop(eid, None)
                    elif kind == "heartbeat":
                        self.store.heartbeat(row, **args)
                    else:
                        self._write_image(row, *args)
            except Exception as e:
                self._op_fail += 1
                self.counts["store_retries"] += 1
                self._last_error = f"store:{type(e).__name__}"
                self._err_times.append(now)
                if self._op_fail >= 20:
                    self.counts["ops_dropped"] += 1
                    self.counts["store_errors"] += 1
                    log.error("posture: giving up on %s for %s after %d attempts", kind, eid, self._op_fail)
                    self._ops.popleft()
                    self._op_fail = 0
                else:
                    self._op_next = now + min(30.0, 0.5 * 2 ** self._op_fail)
                return
            self._ops.popleft()
            self._op_fail = 0

    def _heartbeats(self, now: float):
        for ep in self.mgr.episodes():
            if ep.state in (POSTURE, RECOVERING) and ep.last_sup_t is not None:
                if now - self._last_hb.get(ep.id, 0.0) >= self.cfg["heartbeat_s"]:
                    self._last_hb[ep.id] = now
                    self._op(("heartbeat", ep.id, dict(last_supported_at=self._to_wall(ep.last_sup_t),
                                                       supported_s=round(ep.supported_s, 1))))

    # ---------------------------------------------------------------- evidence images
    def _publish_crop_wants(self):
        w: dict[str, set] = {}
        for (cam, tid) in self._crop_req:
            w.setdefault(cam, set()).add(tid)
        self._crops_wanted = {c: frozenset(s) for c, s in w.items()}   # one atomic replace

    def _drop_crop_requests(self, pred):
        n = len(self._crop_req)
        self._crop_req = {k: r for k, r in self._crop_req.items() if not pred(r)}
        if len(self._crop_req) != n:
            self._publish_crop_wants()

    def _expire_crop_requests(self, now: float):
        self._drop_crop_requests(lambda r: now > r.expires)

    def _save_crop(self, camera, tid, rgba, box, frame_number, mono):
        req = self._crop_req.get((camera, tid))
        ep = self.mgr.episode(req.key) if req else None
        ok = (req is not None and self.cfg["enabled"] and mono <= req.expires and frame_number >= req.after_frame
              and self.mgr.current_key(camera, tid) == req.key and self.mgr.epoch(camera) == req.key.epoch
              and ep is not None and ep.id == req.episode and ep.state in (POSTURE, RECOVERING)
              and (not req.box or _iou(req.box, box) >= 0.3))
        if not ok:
            self.counts["crops_rejected"] += 1
            return
        self._drop_crop_requests(lambda r: r is req)
        self._op(("image", req.episode, (rgba,)))

    def _write_image(self, row: int, rgba):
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
            self.counts["crops_attached"] += 1

    # ---------------------------------------------------------------- status
    def config_snapshot(self) -> dict:
        return {"feature_version": FEATURE_VERSION, "episode": self.mgr.cfg.__dict__, "features": self.fcfg.__dict__,
                "sample_interval_s": self.cfg["sample_interval_s"], "cameras": self.cfg["cameras"]}

    def health(self) -> dict:
        now = self.clock()
        if not self.cfg["enabled"]:
            state = "disabled"
        elif any(now - x < 60 for x in self._err_times) or self._op_fail:
            state = "degraded"
        elif self._last_processed and now - self._last_processed > 5:
            state = "degraded"                           # enabled but nothing processed recently (stall / no pose)
        elif not self._last_processed:
            state = "starting"
        else:
            state = "ok"
        ms = sorted(self._proc_ms)
        cm = sorted(self._crop_copy_ms)
        c = self.counts
        drop_rate = c["stale_dropped"] / max(1, c["offered"])
        if state in ("ok", "starting") and c["offered"] >= 5 and drop_rate > 0.2:
            state = "degraded"
        return {"state": state, "enabled": self.cfg["enabled"], "cameras": self.cfg["cameras"], "mode": self.cfg["mode"],
                "label": LABEL, "telegram": False, "feature_version": FEATURE_VERSION, "session": self.mgr.session,
                "unavailable_categories": list(UNAVAILABLE), "target_categories": list(TARGET),
                "threshold_s": self.mgr.cfg.threshold_s, "counts": dict(c), "end_reasons": dict(self.end_reasons),
                "stale_drop_rate": round(drop_rate, 3), "pending_store_ops": len(self._ops),
                "retention": dict(self._retention),
                "process_ms_p50": round(ms[len(ms) // 2], 2) if ms else None,
                "process_ms_max": round(ms[-1], 2) if ms else None,
                "crop_copy_ms_max": round(cm[-1], 2) if cm else None,
                "last_processed_age_s": round(now - self._last_processed, 1) if self._last_processed else None,
                "last_error": self._last_error, "active": sum(1 for e in self.mgr.episodes()
                                                               if e.state in (CANDIDATE, POSTURE, RECOVERING))}

    def view(self) -> list:
        return list(self._view.values())
