"""Zone event worker: bounded, independent of the phone event worker (no head-of-line blocking of phone alerts).

Lifecycle per visit: qualified in the engine -> ADMITTED here (offer() returns True; only then does the engine mark
it emitted) -> persisted (idempotent by visit id, bounded retries on DB busy) -> optional snapshot (a failed image
never loses the metadata) -> delivery: 'dashboard' by default; Telegram only if the zone's notify policy is
'telegram' AND zones.telegram_enabled AND zones.notifications_approved (explicit approval). Ended visits close
their row with the end reason. Snapshots use the zone polygon / camera mapping captured AT EVENT TIME.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

log = logging.getLogger("phonewatch.zones")
TZ = ZoneInfo("Asia/Tashkent")


def snapshot(rgba_half, Hinv, polygon, box, space="world") -> bytes | None:
    import cv2
    img = cv2.cvtColor(rgba_half, cv2.COLOR_RGBA2BGR)
    if polygon and (Hinv is not None or space == "image"):
        from app.reid.geometry import project
        poly = ((np.asarray(polygon, float) * [img.shape[1], img.shape[0]]) if space == "image"
                else project(np.asarray(Hinv), polygon) / 2).astype(np.int32)
        over = img.copy()
        cv2.fillPoly(over, [poly], (0, 0, 255))
        img = cv2.addWeighted(over, 0.25, img, 0.75, 0)
        cv2.polylines(img, [poly], True, (0, 0, 255), 2)
    x1, y1, x2, y2 = (int(v / 2) for v in box)
    cv2.rectangle(img, (x1, y1), (x2, y2), (0, 0, 255), 3)
    ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return jpg.tobytes() if ok else None


def caption(e: dict) -> str:
    when = datetime.fromtimestamp(e["qualified_at"], TZ).strftime("%H:%M:%S")
    return (f"⚠️ <b>Danger zone (supplementary monitoring)</b>\nPerson detected inside <b>{escape(e['zone'])}</b> "
            f"({escape(e['camera'])}) at {when} Asia/Tashkent, {e['dwell_s']:.1f} s of supported evidence.")


class ZoneWorker:
    def __init__(self, store, get_cfg, tg=None, publish=None, maxsize: int = 32):
        self.store, self.get_cfg, self.tg, self.publish = store, get_cfg, tg, publish or (lambda m: None)
        self.q: queue.Queue = queue.Queue(maxsize=maxsize)
        self.stats = {"admitted": 0, "overflow": 0, "persisted": 0, "persist_retries": 0, "persist_failed": 0,
                      "image_failed": 0, "closed": 0, "queued_telegram": 0, "copy_ms_max": 0.0, "persist_ms_max": 0.0}
        self._stop = threading.Event()

    def offer(self, item) -> bool:
        """Video thread: non-blocking admission. False = full (the engine keeps the visit pending and retries)."""
        try:
            self.q.put_nowait(item)
        except queue.Full:
            self.stats["overflow"] += 1
            return False
        self.stats["admitted"] += 1
        return True

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="zones").start()
        return self

    def _loop(self):
        while not self._stop.is_set():
            try:
                item = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            self.handle(item)

    def handle(self, item):
        kind, e = item[0], item[1]
        t0 = time.perf_counter()
        for attempt in range(5):
            try:
                if kind == "qualified":
                    self._qualified(e, item[2])
                else:
                    if self.store.close_event(e["event_key"], e.get("ended_at"), e["reason"], e.get("last_supported_at")):
                        self.stats["closed"] += 1
                        self.publish({"type": "zone_event_end", "camera": e["camera"], "key": e["event_key"],
                                      "reason": e["reason"]})
                break
            except Exception as ex:                          # DB busy / disk hiccup: bounded retries
                self.stats["persist_retries"] += 1
                if attempt == 4:
                    self.stats["persist_failed"] += 1
                    log.error("zone event %s could not be persisted: %s", e.get("event_key"), type(ex).__name__)
                time.sleep(0.2 * 2 ** attempt)
        self.stats["persist_ms_max"] = max(self.stats["persist_ms_max"], round((time.perf_counter() - t0) * 1000, 1))

    def _qualified(self, e: dict, rgba_half):
        eid = self.store.upsert_qualified(e)
        self.stats["persisted"] += 1
        path = None
        if rgba_half is not None:
            try:
                jpg = snapshot(rgba_half, e.get("Hinv"), e["zone_polygon"], e["box"], e.get("space", "world"))
                if jpg:
                    d = Path(self.store.image_dir)
                    d.mkdir(parents=True, exist_ok=True)
                    path = str(d / f"zone_{eid}.jpg")
                    Path(path).write_bytes(jpg)
                    self.store.set_event(eid, image_path=path)
            except Exception as ex:
                self.stats["image_failed"] += 1
                self.store.set_event(eid, image_error=type(ex).__name__)
        cfg = self.get_cfg()
        state = "dashboard"
        if e.get("notify") == "telegram" and cfg.get("telegram_enabled") and cfg.get("notifications_approved") and self.tg:
            if self.store.alerts_since(time.time() - 3600) > int(cfg.get("max_alerts_per_hour", 30)):
                state = "suppressed"
            else:
                state = self.tg.enqueue_zone(eid, caption(e), path)
                self.stats["queued_telegram"] += state == "queued"
        self.store.set_event(eid, delivery=state)
        log.warning("DANGER ZONE %s: %s track %d qualified (%.1f s supported) -> event %d (%s)", e["zone"], e["camera"],
                    e["track_id"], e["dwell_s"], eid, state)
        self.publish({"type": "zone_event", "camera": e["camera"], "id": eid, "zone": e["zone"],
                      "t": e["qualified_at"], "delivery": state})

    def health(self) -> dict:
        return {"queue": self.q.qsize(), "queue_max": self.q.maxsize, **self.stats}


def event_from_visit(v, zone, cal, session_info: dict) -> dict:
    o = v.last_obs
    return {"event_key": v.id, "zone_id": zone.id, "zone": zone.name, "zone_version": zone.version,
            "zone_polygon": zone.polygon, "notify": zone.notify, "camera": o.camera, "session": o.session,
            "epoch": o.epoch, "track_id": o.tracker_id, "gen": o.gen, "global_uid": v.uid,
            "first_inside_at": v.first_in_wall, "qualified_at": v.qualified_wall, "last_supported_at": o.wall,
            "dwell_s": round(v.credit, 2), "floor": o.world if zone.space == "world" else None, "image_point": o.foot,
            "space": zone.space, "calibration": o.calibration if zone.space == "world" else "image_zone",
            "Hinv": None if cal is None or zone.space == "image" else cal.Hinv, "position_source": o.source, "sigma_m": o.sigma_m,
            "evidence_ts": o.wall, "box": o.box, **session_info}
