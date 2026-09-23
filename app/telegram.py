"""Telegram alerts (same message format and feedback buttons as PhoneWatch).

Plain Bot API over httpx in two daemon threads: a sender fed by a queue so the
video pipeline never blocks on the network, and a long-poll loop for the
✅/❌ feedback buttons and /start, /stats.
"""
from __future__ import annotations

import html
import json
import logging
import os
import queue
import threading
import time
from dataclasses import dataclass
from datetime import datetime

import httpx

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
    jpeg: bytes


def _fmt_dur(seconds: float) -> str:
    s = int(round(seconds))
    if s < 60:
        return f"{s} seconds"
    m, sec = divmod(s, 60)
    return f"{m}m {sec}s"


def format_alert(a: Alert) -> str:
    t = datetime.fromtimestamp(a.started_at)
    return "\n".join([
        "🚨 <b>[ALERT] Unauthorized Phone Usage Detected!</b>",
        "",
        f"📍 <b>Camera:</b> {html.escape(a.camera)}",
        f"👤 <b>Employee:</b> #{a.track_id}",
        f"🕒 <b>Detected At:</b> {t:%H:%M:%S} ({t:%d %b %Y})",
        f"⚠️ <b>Status:</b> ACTIVE USAGE (&gt; {a.duration:.0f}s)",
    ])


def format_end(camera, track_id, started_at, ended_at, duration) -> str:
    return "\n".join([
        "✅ <b>[RESOLVED] Phone Usage Ended</b>",
        "",
        f"📍 <b>Camera:</b> {html.escape(camera)}",
        f"👤 <b>Employee:</b> #{track_id}",
        f"⏳ <b>Total Session Duration:</b> <b>{_fmt_dur(duration)}</b>",
        f"🕒 <b>Active Period:</b> {datetime.fromtimestamp(started_at):%H:%M:%S} — "
        f"{datetime.fromtimestamp(ended_at):%H:%M:%S}",
        "📊 <b>Status:</b> Session logged to database",
    ])


def _keyboard(event_id: int) -> str:
    return json.dumps({"inline_keyboard": [[
        {"text": "✅ Correct", "callback_data": f"fb:correct:{event_id}"},
        {"text": "❌ False alarm", "callback_data": f"fb:false_alarm:{event_id}"},
    ]]})


class Telegram:
    def __init__(self, store, max_per_hour: int = 60):
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        ids = [os.environ.get("TELEGRAM_CHAT_ID", "").strip()]
        ids += [p.strip() for p in os.environ.get("TELEGRAM_EXTRA_CHAT_IDS", "").split(",")]
        self.chat_ids = list(dict.fromkeys(i for i in ids if i))
        self.store = store
        self.max_per_hour = max_per_hour
        self._sent: list[float] = []
        self._q: queue.Queue = queue.Queue(maxsize=100)
        self.api = f"https://api.telegram.org/bot{self.token}"
        # separate clients: a shared one made alerts wait behind the 30 s long-poll (measured 16 s delay)
        self.client = httpx.Client(timeout=httpx.Timeout(15.0))
        self.poll_client = httpx.Client(timeout=httpx.Timeout(15.0, read=40.0))
        self.polling_alive = False
        self.last_error = ""
        self.sent_count = 0
        self.on_feedback = None      # set by the app: (event_id, kind, who) -> labels the episode's crops

    def _scrub(self, text: str) -> str:
        """Errors may echo the request URL, which carries the token; /health is public."""
        return text.replace(self.token, "<token>") if self.token else text

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_ids)

    def start(self):
        if not self.configured:
            log.warning("Telegram not configured - alerts are logged only")
            return
        threading.Thread(target=self._sender, daemon=True, name="tg-send").start()
        threading.Thread(target=self._poller, daemon=True, name="tg-poll").start()
        log.info("Telegram enabled for %d chat(s)", len(self.chat_ids))

    # ---------------------------------------------------------------- sending
    def send_alert(self, a: Alert):
        try:
            self._q.put_nowait(("alert", a))
        except queue.Full:
            log.error("telegram queue full, dropping alert %s", a.event_id)

    def send_end(self, *args):
        try:
            self._q.put_nowait(("end", args))
        except queue.Full:
            pass

    def _rate_ok(self) -> bool:
        now = time.time()
        self._sent = [t for t in self._sent if now - t < 3600]
        return len(self._sent) < self.max_per_hour

    def _sender(self):
        while True:
            kind, payload = self._q.get()
            try:
                if kind == "alert":
                    if not self._rate_ok():
                        log.warning("hourly alert cap reached, not sending event %s", payload.event_id)
                        continue
                    ok = False
                    for cid in self.chat_ids:
                        ok |= self._send_photo(cid, payload)
                    if ok:
                        self._sent.append(time.time())
                        self.sent_count += 1
                        self.store.mark_alerted(payload.event_id)
                else:
                    text = format_end(*payload)
                    for cid in self.chat_ids:
                        self._post("sendMessage", data={"chat_id": cid, "text": text, "parse_mode": "HTML"})
            except Exception as e:                      # never let the sender thread die
                self.last_error = self._scrub(repr(e))
                log.exception("telegram send failed")

    def _send_photo(self, chat_id, a: Alert) -> bool:
        for attempt in range(3):
            r = self._post("sendPhoto",
                           data={"chat_id": chat_id, "caption": format_alert(a), "parse_mode": "HTML",
                                 "reply_markup": _keyboard(a.event_id)},
                           files={"photo": (f"event_{a.event_id}.jpg", a.jpeg, "image/jpeg")})
            if r is not None:
                log.info("alert %s sent to %s", a.event_id, chat_id)
                return True
            time.sleep(1.5 * (attempt + 1))
        return False

    def _post(self, method, **kw):
        try:
            r = self.client.post(f"{self.api}/{method}", **kw)
            j = r.json()
            if not j.get("ok"):
                self.last_error = str(j.get("description"))
                log.error("telegram %s: %s", method, self.last_error)
                return None
            return j.get("result")
        except Exception as e:
            self.last_error = self._scrub(repr(e))
            log.error("telegram %s error: %r", method, e)
            return None

    # ---------------------------------------------------------------- polling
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
                       "👋 <b>PhoneWatch Bot Active</b>\nReal-time employee smartphone detection "
                       "(DeepStream edition).\n\nCommands:\n/stats — 24h detection summary"})
        elif text.startswith("/stats"):
            s = self.store.stats(time.time() - 86400, os.environ.get('PW_JUDGE') or None)
            self._post("sendMessage", data={"chat_id": chat, "parse_mode": "HTML", "text":
                       f"📊 <b>24-Hour Statistics</b>\n\nTotal Incidents: {s['events']}\n"
                       f"Alerts sent: {s['alerts']}\nAverage Duration: {_fmt_dur(s['avg_duration'])}\n"
                       f"Feedback: ✅ {s['feedback']['correct']}  ❌ {s['feedback']['false_alarm']}"})
