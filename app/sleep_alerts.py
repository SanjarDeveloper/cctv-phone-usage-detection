"""Telegram alerts for possible-sleeping-posture events (EXPERIMENTAL).

Lives OUTSIDE app/posture on purpose: the posture package never imports Telegram or the outbox (a test enforces it).
This notifier only READS new rows from the posture store and enqueues them on the shared Telegram outbox as their own
kind ('sleep'), so posture alerts never count against the phone-incident alert limit and vice versa.

  * every new event gets exactly one delivery state: queued | suppressed | dashboard | historical
      queued       enqueued for Telegram
      suppressed   over the hourly limit, or inside the per-camera minimum gap (still visible on the Incidents page)
      dashboard    alerts switched off, Telegram not configured, or the event was too old to be worth a message
      historical   existed before delivery tracking was introduced (never sent)
  * the evidence image is attached a moment after the event is created; the notifier waits for it (bounded)
  * wording stays "possible sleeping posture" - a heuristic from body pose, never "asleep"
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

log = logging.getLogger("phonewatch.sleepalerts")
TZ = ZoneInfo("Asia/Tashkent")
WAIT_IMAGE_S = 12.0        # wait this long for the evidence crop before sending without it
STALE_S = 600.0            # an event older than this is not worth a message (e.g. after a long outage)
DEFAULTS = {"telegram_enabled": True, "max_alerts_per_hour": 20, "min_gap_s": 300.0}


def caption(row: dict) -> str:
    when = datetime.fromtimestamp(row["qualified_at"], TZ).strftime("%H:%M:%S")
    return (f"🛌 <b>Possible sleeping posture · Experimental</b>\n{escape(str(row['camera']))} at {when} Asia/Tashkent, "
            f"{float(row.get('supported_s') or 0):.0f} s of supported evidence.\n"
            "<i>Heuristic from body pose only. It does not show that anyone is asleep.</i>")


class SleepNotifier:
    def __init__(self, store, get_cfg, tg=None, publish=None, clock=time.time):
        self.store, self.get_cfg, self.tg = store, get_cfg, tg
        self.publish, self.clock = publish or (lambda m: None), clock
        self.stats = {"queued": 0, "suppressed": 0, "dashboard": 0, "errors": 0}
        self._stop = threading.Event()

    def cfg(self) -> dict:
        return {**DEFAULTS, **(self.get_cfg() or {})}

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="sleep-alerts").start()
        return self

    def _loop(self):
        while not self._stop.wait(2.0):
            try:
                self.tick()
            except Exception as e:                       # never touches detection; retried on the next tick
                self.stats["errors"] += 1
                if self.stats["errors"] in (1, 10, 100):
                    log.error("sleep alerts: %s", type(e).__name__)

    def tick(self, now: float | None = None) -> int:
        now = now or self.clock()
        cfg = self.cfg()
        done = 0
        for row in self.store.pending_notify(20):
            age = now - row["qualified_at"]
            if not cfg["telegram_enabled"] or self.tg is None or not getattr(self.tg, "configured", False) or age > STALE_S:
                state = "dashboard"
            elif not row["image_path"] and age < WAIT_IMAGE_S:
                continue                                  # evidence crop still on its way
            elif self.store.alerts_since(now - 3600) >= int(cfg["max_alerts_per_hour"]) or \
                    self.store.last_alert_at(row["camera"], now - float(cfg["min_gap_s"])):
                state = "suppressed"
            else:
                state = self.tg.enqueue_sleep(row["id"], caption(row), row["image_path"])
                if state == "queued":
                    log.warning("POSSIBLE SLEEPING POSTURE %s track %s -> event %d (queued)", row["camera"],
                                row["track_id"], row["id"])
            self.store.set_delivery(row["id"], state, now if state == "queued" else None)
            self.stats[state if state in self.stats else "dashboard"] += 1
            self.publish({"type": "sleep_alert", "camera": row["camera"], "id": row["id"], "delivery": state})
            done += 1
        return done

    def health(self) -> dict:
        return {**self.stats, "telegram_enabled": bool(self.cfg()["telegram_enabled"])}
