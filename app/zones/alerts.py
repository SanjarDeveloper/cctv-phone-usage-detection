"""Danger-zone alert handling (event-worker thread, never the video thread): record, snapshot, Telegram."""
from __future__ import annotations

import logging
import time
from html import escape
from pathlib import Path

import numpy as np

from app.reid.geometry import project

log = logging.getLogger("phonewatch.zones")


def snapshot(rgba_half: np.ndarray, twin, camera: str, zone_id: str, box) -> bytes | None:
    """Half-size frame with the zone (projected through the camera alignment) and the person box drawn in red."""
    import cv2
    img = cv2.cvtColor(rgba_half, cv2.COLOR_RGBA2BGR)
    al = twin.alignments.get(camera)
    z = next((z for z in twin.zones if z.id == zone_id), None)
    if al is not None and al.Hinv is not None and z is not None:
        poly = (project(np.asarray(al.Hinv), z.polygon) / 2).astype(np.int32)
        over = img.copy()
        cv2.fillPoly(over, [poly], (0, 0, 255))
        img = cv2.addWeighted(over, 0.25, img, 0.75, 0)
        cv2.polylines(img, [poly], True, (0, 0, 255), 2)
    x1, y1, x2, y2 = (int(v / 2) for v in box)
    cv2.rectangle(img, (x1, y1), (x2, y2), (0, 0, 255), 3)
    ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return jpg.tobytes() if ok else None


def caption(f: dict, camera: str) -> str:
    when = time.strftime("%H:%M:%S", time.localtime(f["wall"]))
    return (f"⚠️ <b>Danger zone</b>\nSomeone entered <b>{escape(f['zone'])}</b> ({escape(camera)}) at {when}, "
            f"inside for {f['dwell_s']:.0f} s." + ("\n<i>Position estimated from the box (feet not visible).</i>"
                                                    if f["approx"] else ""))


def handle(fire: list, camera: str, rgba_half, *, store, twin, tg, cfg: dict, telegram_on: bool, publish=None) -> list:
    """-> [(event id, delivery state)]. Duplicates (same entry already alerted by the other camera) are recorded only."""
    out = []
    for f in fire:
        eid = store.add_event(f)
        if f["duplicate"]:
            store.set_event(eid, delivery="duplicate")
            log.info("DANGER ZONE %s: %s track %d - same entry already alerted by another camera (event %d)",
                     f["zone"], camera, f["track_id"], eid)
            out.append((eid, "duplicate"))
            continue
        path = None
        jpg = snapshot(rgba_half, twin, camera, f["zone_id"], f["box"]) if rgba_half is not None else None
        if jpg:
            d = Path(store.image_dir)
            d.mkdir(parents=True, exist_ok=True)
            path = str(d / f"zone_{eid}.jpg")
            Path(path).write_bytes(jpg)
            store.set_event(eid, image_path=path)
        state = "off"
        if cfg.get("telegram_enabled", True) and telegram_on:
            if store.alerts_since(time.time() - 3600) > int(cfg.get("max_alerts_per_hour", 30)):
                state = "suppressed"
            else:
                state = tg.enqueue_zone(eid, caption(f, camera), path)
        store.set_event(eid, delivery=state)
        log.warning("DANGER ZONE %s: %s track %d inside %.1f s -> event %d (%s)", f["zone"], camera, f["track_id"],
                    f["dwell_s"], eid, state)
        if publish:
            publish({"type": "zone_event", "camera": camera, "id": eid, "zone": f["zone"], "t": f["wall"],
                     "delivery": state})
        out.append((eid, state))
    return out
