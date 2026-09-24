"""Telegram alerts through a persistent SQLite outbox.

* Every alert / resolved message is one outbox row PER RECIPIENT, so delivery is tracked per chat:
  one recipient succeeding never marks the others delivered.
* One sender thread sends due rows, initial alerts (priority 0) before resolved messages (1),
  at most one message per chat per `per_chat_gap_s`.
* Failures retry with exponential backoff; HTTP 429 honours Telegram's `retry_after`;
  permanent errors (400/401/403/404) fail immediately; after `max_attempts` a row is `failed`.
* A request that timed out AFTER it may have reached Telegram is retried and flagged
  `maybe_duplicate`: delivery is at-least-once, NOT exactly-once.
* After a restart, rows left in `sending` go back to `pending` (flagged maybe_duplicate).
* Overload: beyond `max_alerts_per_hour` new alerts are NOT sent: they are stored as `suppressed`
  (persistent, shown on the dashboard as "overload: not sent" and in /health, never as delivered)
  and each chat gets ONE notice per hour saying so.
* A resolved message is only sent to a chat after that chat's initial alert was delivered; if the
  alert failed / expired there, the resolved message is skipped. Pending alerts older
  than `alert_expire_s` become `expired` instead of arriving uselessly late. Nothing is dropped
  silently.
A long-poll thread handles the ✅/❌ feedback buttons, /start and /stats.
"""
from __future__ import annotations

import html
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

from app.store import OUTBOX_ALERT, OUTBOX_END, OUTBOX_NOTICE

log = logging.getLogger("telegram")
# httpx logs full request URLs at INFO, and the URL contains the bot token
logging.getLogger("httpx").setLevel(logging.WARNING)


@dataclass
class Alert:
    event_id: int
    camera: str
    track_id: int
    started_at: float
    duration: float
    image_path: str
    verified: bool = True
    span_s: float = 0.0          # elapsed first -> last positive (duration = supported use)


def _fmt_dur(seconds: float) -> str:
    s = int(round(seconds))
    if s < 60:
        return f"{s} seconds"
    m, sec = divmod(s, 60)
    return f"{m}m {sec}s"


def format_alert(a: Alert) -> str:
    t = datetime.fromtimestamp(a.started_at)
    head = ("🚨 <b>[ALERT] Unauthorized Phone Usage Detected!</b>" if a.verified else
            "⚠️ <b>[UNVERIFIED] Possible phone usage</b>\n<i>Verifier offline - detector-only result, "
            "higher false-alarm rate</i>")
    return "\n".join([
        head, "",
        f"📍 <b>Camera:</b> {html.escape(a.camera)}",
        f"👤 <b>Person:</b> track #{a.track_id} <i>(temporary tracking id)</i>",
        f"🕒 <b>Detected At:</b> {t:%H:%M:%S} ({t:%d %b %Y})",
        f"⚠️ <b>Status:</b> ACTIVE USAGE — {a.duration:.1f}s supported use over {a.span_s:.1f}s",
        "<i>Pilot: screen use only — phone calls are not detected.</i>",
    ])


def format_end(camera, track_id, started_at, ended_at, active_use_s) -> str:
    return "\n".join([
        "✅ <b>[RESOLVED] Phone Usage Ended</b>", "",
        f"📍 <b>Camera:</b> {html.escape(camera)}",
        f"👤 <b>Person:</b> track #{track_id} <i>(temporary tracking id)</i>",
        f"⏳ <b>Confirmed use:</b> <b>{_fmt_dur(active_use_s)}</b> within "
        f"{datetime.fromtimestamp(started_at):%H:%M:%S} — {datetime.fromtimestamp(ended_at):%H:%M:%S}",
        "📊 <b>Status:</b> Session logged to database",
    ])


def _keyboard(event_id: int) -> str:
    return json.dumps({"inline_keyboard": [[
        {"text": "✅ Correct", "callback_data": f"fb:correct:{event_id}"},
        {"text": "❌ False alarm", "callback_data": f"fb:false_alarm:{event_id}"},
    ]]})


PERMANENT = {400, 401, 403, 404}


class Telegram:
    def __init__(self, store, max_per_hour: int = 60, max_attempts: int = 8, per_chat_gap_s: float = 1.1,
                 alert_expire_s: float = 900.0):
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        ids = [os.environ.get("TELEGRAM_CHAT_ID", "").strip()]
        ids += [p.strip() for p in os.environ.get("TELEGRAM_EXTRA_CHAT_IDS", "").split(",")]
        self.chat_ids = list(dict.fromkeys(i for i in ids if i))
        self.store = store
        self.max_per_hour, self.max_attempts = max_per_hour, max_attempts
        self.per_chat_gap_s, self.alert_expire_s = per_chat_gap_s, alert_expire_s
        # TELEGRAM_API_BASE: tests point this at a local mock server (never set in production)
        base = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")
        self.api = f"{base}/bot{self.token}"
        # separate clients: a shared one made alerts wait behind the 30 s long-poll (measured 16 s delay)
        self.client = httpx.Client(timeout=httpx.Timeout(15.0, connect=5.0))
        self.poll_client = httpx.Client(timeout=httpx.Timeout(15.0, read=40.0))
        self.polling_alive = False
        self.last_error = ""
        self.sent_count = 0
        self.suppressed = 0
        self.on_feedback = None      # set by the app: (event_id, kind, who) -> labels the episode's crops
        self.on_delivered = None     # (event_id, chat_id, t_ack) -> latency bookkeeping
        self._wake = threading.Event()
        self._last_chat: dict[str, float] = {}
        self._notice_at: float = 0.0
        self.running = False

    def _scrub(self, text: str) -> str:
        """Errors may echo the request URL, which carries the token; /health is public."""
        return text.replace(self.token, "<token>") if self.token else text

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_ids)

    def start(self):
        n = self.store.outbox_recover()
        if n:
            log.warning("outbox: %d message(s) were in flight at shutdown - re-sending (may duplicate)", n)
        if not self.configured:
            log.warning("Telegram not configured - alerts are logged only")
            return
        self.running = True
        threading.Thread(target=self._sender, daemon=True, name="tg-send").start()
        threading.Thread(target=self._poller, daemon=True, name="tg-poll").start()
        log.info("Telegram enabled for %d chat(s)", len(self.chat_ids))

    # ---------------------------------------------------------------- enqueue (any thread)
    def enqueue_alert(self, a: Alert) -> str:
        """-> 'queued' | 'suppressed' | 'off'"""
        if not self.configured:
            return "off"
        payload = {"caption": format_alert(a), "photo": a.image_path, "keyboard": _keyboard(a.event_id)}
        if self.store.alerts_enqueued_since(time.time() - 3600) >= self.max_per_hour:
            self.store.outbox_add(a.event_id, self.chat_ids, "alert", OUTBOX_ALERT, payload, state="suppressed")
            self.store.update_event(a.event_id, delivered="suppressed", alerted=0)
            self.suppressed += 1
            log.warning("OVERLOAD: more than %d alerts in the last hour - event %d stored as suppressed "
                        "(visible in the dashboard)", self.max_per_hour, a.event_id)
            if time.time() - self._notice_at > 3600:
                self._notice_at = time.time()
                self.store.outbox_add(None, self.chat_ids, "notice", OUTBOX_NOTICE, {"text":
                    f"⚠️ <b>Alert limit reached</b> ({self.max_per_hour}/hour). Further alerts this hour are "
                    "recorded on the dashboard but not sent here."})
            self._wake.set()
            return "suppressed"
        self.store.outbox_add(a.event_id, self.chat_ids, "alert", OUTBOX_ALERT, payload)
        self._wake.set()
        return "queued"

    def enqueue_end(self, event_id, camera, track_id, started_at, ended_at, active_use_s):
        if not self.configured:
            return
        got = self.store.outbox_delivery(event_id, "alert")
        chats = [c for c, st in got.items() if st in ("pending", "sending", "sent")]
        if chats:
            self.store.outbox_add(event_id, chats, "end", OUTBOX_END,
                                  {"text": format_end(camera, track_id, started_at, ended_at, active_use_s)})
            self._wake.set()

    # ---------------------------------------------------------------- sender
    def _call(self, method: str, data: dict, files=None) -> tuple:
        """-> (ok, result, http_status, retry_after, error, ambiguous)"""
        try:
            r = self.client.post(f"{self.api}/{method}", data=data, files=files)
        except (httpx.ReadTimeout, httpx.WriteTimeout, httpx.RemoteProtocolError) as e:
            return False, None, None, None, self._scrub(repr(e)), True     # may have been delivered
        except httpx.HTTPError as e:
            return False, None, None, None, self._scrub(repr(e)), False
        try:
            j = r.json()
        except ValueError:
            return False, None, r.status_code, None, f"HTTP {r.status_code}", False
        if j.get("ok"):
            return True, j.get("result"), r.status_code, None, "", False
        ra = (j.get("parameters") or {}).get("retry_after")
        return False, None, r.status_code, ra, str(j.get("description"))[:200], False

    def send_row(self, row: dict) -> str:
        """Deliver one outbox row. -> 'sent' | 'retry' | 'failed'"""
        p = row["payload"]
        if row["kind"] == "alert":
            try:
                photo = Path(p["photo"]).read_bytes()
            except OSError:
                photo = None
            if photo:
                res = self._call("sendPhoto", {"chat_id": row["chat_id"], "caption": p["caption"],
                                               "parse_mode": "HTML", "reply_markup": p["keyboard"]},
                                 files={"photo": ("event.jpg", photo, "image/jpeg")})
            else:
                res = self._call("sendMessage", {"chat_id": row["chat_id"], "text": p["caption"],
                                                 "parse_mode": "HTML", "reply_markup": p["keyboard"]})
        else:
            res = self._call("sendMessage", {"chat_id": row["chat_id"], "text": p["text"], "parse_mode": "HTML"})
        ok, result, status, retry_after, err, ambiguous = res
        now = time.time()
        if ok:
            self.store.outbox_done(row["id"], (result or {}).get("message_id"))
            if row["kind"] == "alert":
                self.sent_count += 1
                self._update_delivered(row["event_id"])
                if self.on_delivered:
                    self.on_delivered(row["event_id"], row["chat_id"], now)
            log.info("%s for event %s delivered to chat %s (attempt %d)", row["kind"], row["event_id"],
                     row["chat_id"], row["attempts"])
            return "sent"
        self.last_error = err
        if status in PERMANENT:
            self.store.outbox_set(row["id"], "failed", err)
            log.error("%s for event %s to chat %s failed permanently: %s", row["kind"], row["event_id"],
                      row["chat_id"], err)
            self._update_delivered(row["event_id"])
            return "failed"
        if row["attempts"] >= self.max_attempts:
            self.store.outbox_set(row["id"], "failed", err)
            log.error("%s for event %s to chat %s failed after %d attempts: %s", row["kind"], row["event_id"],
                      row["chat_id"], row["attempts"], err)
            self._update_delivered(row["event_id"])
            return "failed"
        delay = float(retry_after) if retry_after else min(60.0, 2.0 * 2 ** (row["attempts"] - 1))
        self.store.outbox_retry(row["id"], now + delay, err, ambiguous)
        log.warning("%s for event %s to chat %s: %s - retry in %.0f s%s", row["kind"], row["event_id"],
                    row["chat_id"], err, delay, " (may duplicate)" if ambiguous else "")
        return "retry"

    def _update_delivered(self, event_id):
        if event_id is None:
            return
        d = self.store.outbox_delivery(event_id, "alert")
        n_ok = sum(1 for s in d.values() if s == "sent")
        self.store.update_event(event_id, delivered=f"{n_ok}/{len(d)}", alerted=1 if n_ok else 0)

    def _sender(self):
        while True:
            try:
                self.store.outbox_expire("alert", time.time() - self.alert_expire_s)
                row = self.store.outbox_next(time.time())
                if row is None:
                    self._wake.wait(0.5)
                    self._wake.clear()
                    continue
                gap = self.per_chat_gap_s - (time.time() - self._last_chat.get(row["chat_id"], 0.0))
                if gap > 0:                              # Telegram: ~1 message/s per chat
                    self.store.outbox_defer(row["id"], time.time() + gap)
                    continue
                self._last_chat[row["chat_id"]] = time.time()
                self.send_row(row)
            except Exception as e:                      # never let the sender thread die
                self.last_error = self._scrub(repr(e))
                log.exception("telegram sender error")
                time.sleep(1.0)

    # ---------------------------------------------------------------- polling
    def _post(self, method, **kw):
        ok, result, _, _, err, _ = self._call(method, kw.get("data", {}))
        if not ok:
            self.last_error = err
        return result if ok else None

    def _poller(self):
        offset = 0
        while True:
            try:
                r = self.poll_client.get(f"{self.api}/getUpdates",
                                         params={"timeout": 30, "offset": offset,
                                                 "allowed_updates": json.dumps(["message", "callback_query"])})
                j = r.json()
                if not j.get("ok"):
                    self.polling_alive = False
                    self.last_error = str(j.get("description"))
                    time.sleep(10)
                    continue
                self.polling_alive = True
                for u in j["result"]:
                    offset = u["update_id"] + 1
                    try:
                        self._handle(u)
                    except Exception:
                        log.exception("update handling failed")
            except Exception as e:
                self.polling_alive = False
                self.last_error = self._scrub(repr(e))
                time.sleep(5)

    def _handle(self, u):
        cq = u.get("callback_query")
        if cq:
            data = cq.get("data", "")
            parts = data.split(":")
            if len(parts) == 3 and parts[0] == "fb":
                kind, eid = parts[1], int(parts[2])
                who = cq["from"].get("first_name", "") + f" ({cq['from']['id']})"
                self.store.set_feedback(eid, kind, who)
                if self.on_feedback:
                    try:
                        self.on_feedback(eid, kind, who)
                    except Exception:
                        log.exception("feedback propagation failed")
                mark = "✅ Confirmed Phone Usage" if kind == "correct" else "❌ Marked False Alarm"
                self._post("answerCallbackQuery", data={"callback_query_id": cq["id"], "text": "Saved, thanks"})
                msg = cq.get("message") or {}
                if msg:
                    self._post("editMessageReplyMarkup", data={
                        "chat_id": msg["chat"]["id"], "message_id": msg["message_id"],
                        "reply_markup": json.dumps({"inline_keyboard": [[{"text": mark, "callback_data": "none"}]]})})
            else:
                self._post("answerCallbackQuery", data={"callback_query_id": cq["id"]})
            return
        msg = u.get("message") or {}
        text = (msg.get("text") or "").strip()
        chat = msg.get("chat", {}).get("id")
        if not chat:
            return
        if text.startswith("/start"):
            self._post("sendMessage", data={"chat_id": chat, "parse_mode": "HTML", "text":
                       "👋 <b>PhoneWatch Bot Active</b>\nReal-time smartphone-use detection "
                       "(DeepStream edition).\n\nCommands:\n/stats — 24h detection summary"})
        elif text.startswith("/stats"):
            s = self.store.stats(time.time() - 86400, os.environ.get('PW_JUDGE') or None)
            self._post("sendMessage", data={"chat_id": chat, "parse_mode": "HTML", "text":
                       f"📊 <b>24-Hour Statistics</b>\n\nTotal Incidents: {s['events']}\n"
                       f"Alerts sent: {s['alerts']}\nAverage Duration: {_fmt_dur(s['avg_duration'])}\n"
                       f"Feedback: ✅ {s['feedback']['correct']}  ❌ {s['feedback']['false_alarm']}"})

    def stats(self) -> dict:
        return {"configured": self.configured, "chats": len(self.chat_ids), "polling_alive": self.polling_alive,
                "sent": self.sent_count, "suppressed": self.suppressed, "last_error": self.last_error,
                "outbox": self.store.outbox_stats()}
