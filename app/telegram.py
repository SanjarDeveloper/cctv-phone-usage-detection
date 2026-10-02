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
from datetime import datetime, timezone, timedelta
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    TZ_TASHKENT = ZoneInfo("Asia/Tashkent")
    datetime.now(TZ_TASHKENT)
except Exception:
    TZ_TASHKENT = timezone(timedelta(hours=5))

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


# ---------------------------------------------------------------- message design
TEXT = {
    "en": {"title": "Phone use detected", "unverified": "Possible phone use (not verified)",
           "note_unverified": "The verifier was offline: detector-only result.",
           "camera": "Camera", "person": "Person", "track": "track #{id}", "time": "Time",
           "confirmed": "Confirmed use", "sec": "s", "open": "Open in Numenor",
           "correct": "Correct", "false": "False alarm", "done_ok": "Confirmed as phone use", "done_bad": "Marked as false alarm",
           "footer": "Temporary tracking number, not an identity.",
           "months": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]},
    "ru": {"title": "Обнаружено использование телефона", "unverified": "Возможное использование телефона (без проверки)",
           "note_unverified": "Проверка была недоступна: результат только детектора.",
           "camera": "Камера", "person": "Человек", "track": "трек №{id}", "time": "Время",
           "confirmed": "Подтверждено", "sec": "с", "open": "Открыть в Numenor",
           "correct": "Верно", "false": "Ложная тревога", "done_ok": "Подтверждено", "done_bad": "Отмечено как ложная тревога",
           "footer": "Временный номер трека, а не личность.",
           "months": ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]},
    "uz": {"title": "Telefon ishlatilishi aniqlandi", "unverified": "Telefon ishlatilishi ehtimoli (tasdiqlanmagan)",
           "note_unverified": "Tekshiruv ishlamayotgan edi: faqat detektor natijasi.",
           "camera": "Kamera", "person": "Shaxs", "track": "trek №{id}", "time": "Vaqt",
           "confirmed": "Tasdiqlangan", "sec": "s", "open": "Numenorda ochish",
           "correct": "To'g'ri", "false": "Noto'g'ri signal", "done_ok": "Tasdiqlandi", "done_bad": "Noto'g'ri signal deb belgilandi",
           "footer": "Vaqtinchalik trek raqami, shaxs emas.",
           "months": ["yan", "fev", "mar", "apr", "may", "iyun", "iyul", "avg", "sen", "okt", "noy", "dek"]},
}


def _L(lang: str) -> dict:
    return TEXT.get(lang or "en", TEXT["en"])


def format_alert(a: Alert, lang: str = "en") -> str:
    L = _L(lang)
    t = datetime.fromtimestamp(a.started_at, tz=TZ_TASHKENT)
    head = f"🔴 <b>{L['title']}</b>" if a.verified else f"🟠 <b>{L['unverified']}</b>\n<i>{L['note_unverified']}</i>"
    lines = [head, "",
             f"📍 <b>{L['camera']}:</b> {html.escape(a.camera)}",
             f"👤 <b>{L['person']}:</b> {L['track'].format(id=a.track_id)}",
             f"🕒 <b>{L['time']}:</b> {t:%H:%M:%S} · {t.day} {L['months'][t.month - 1]} {t.year} (GMT+5)",
             f"⏱ <b>{L['confirmed']}:</b> {a.duration:.1f} {L['sec']}",
             "", f"<i>{L['footer']}</i>"]
    return "\n".join(lines)


def format_end(camera, track_id, started_at, ended_at, active_use_s) -> str:     # kept for old outbox rows
    return (f"✅ <b>[RESOLVED] Phone Usage Ended</b>\n\n📍 <b>Camera:</b> {html.escape(camera)}\n"
            f"👤 <b>Person:</b> track #{track_id}\n⏳ <b>Confirmed use:</b> {_fmt_dur(active_use_s)}")


def _open_button(public_url: str, event_id: int | None, lang: str) -> dict | None:
    """Telegram Mini App button (web_app needs an HTTPS URL; private chats only)."""
    if not public_url or not public_url.startswith("https://"):
        return None
    url = public_url.rstrip("/") + (f"/#/incidents/{event_id}" if event_id else "/")
    return {"text": "Open", "web_app": {"url": url}}


def _keyboard(event_id: int, public_url: str = "", lang: str = "en") -> str:
    L = _L(lang)
    rows = [[{"text": f"✅ {L['correct']}", "callback_data": f"fb:correct:{event_id}"},
             {"text": f"❌ {L['false']}", "callback_data": f"fb:false_alarm:{event_id}"}]]
    b = _open_button(public_url, event_id, lang)
    if b:
        rows.append([b])
    return json.dumps({"inline_keyboard": rows})


PERMANENT = {400, 401, 403, 404}


class Telegram:
    def __init__(self, store, max_per_hour: int = 60, max_attempts: int = 8, per_chat_gap_s: float = 1.1,
                 alert_expire_s: float = 900.0, public_url: str = "", lang: str = "en"):
        self.public_url, self.lang = public_url, lang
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
        threading.Thread(target=self._menu_button, daemon=True, name="tg-menu").start()
        threading.Thread(target=self._sender, daemon=True, name="tg-send").start()
        threading.Thread(target=self._poller, daemon=True, name="tg-poll").start()
        log.info("Telegram enabled for %d chat(s)", len(self.chat_ids))

    # ---------------------------------------------------------------- enqueue (any thread)
    def enqueue_alert(self, a: Alert) -> str:
        """-> 'queued' | 'suppressed' | 'off'"""
        if not self.configured:
            return "off"
        payload = {"caption": format_alert(a, self.lang), "photo": a.image_path,
                   "keyboard": _keyboard(a.event_id, self.public_url, self.lang)}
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

    def enqueue_zone(self, zone_event_id: int, caption: str, image_path: str | None) -> str:
        """Danger-zone alert: its own outbox kind ('zone') - never counted as a phone incident / phone alert limit."""
        if not self.configured:
            return "off"
        payload = {"caption": caption, "photo": image_path or ""}
        if self.public_url and self.public_url.startswith("https://"):
            url = self.public_url.rstrip("/") + "/#/zones"
            payload["keyboard"] = json.dumps({"inline_keyboard": [[{"text": "Open", "web_app": {"url": url}}]]})
        self.store.outbox_add(zone_event_id, self.chat_ids, "zone", OUTBOX_ALERT, payload)
        self._wake.set()
        return "queued"

    def enqueue_sleep(self, posture_event_id: int, caption: str, image_path: str | None) -> str:
        """Possible-sleeping-posture alert (experimental): its own outbox kind ('sleep') - never counted as a phone
        incident / phone alert limit. The Open button leads to the Sleep tab of the Incidents page."""
        if not self.configured:
            return "off"
        payload = {"caption": caption, "photo": image_path or ""}
        if self.public_url and self.public_url.startswith("https://"):
            url = self.public_url.rstrip("/") + f"/#/incidents/sleep/{posture_event_id}"
            payload["keyboard"] = json.dumps({"inline_keyboard": [[{"text": "Open", "web_app": {"url": url}}]]})
        self.store.outbox_add(posture_event_id, self.chat_ids, "sleep", OUTBOX_ALERT, payload)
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
        if row["kind"] in ("alert", "zone", "sleep"):
            try:
                photo = Path(p["photo"]).read_bytes() if p.get("photo") else None
            except OSError:
                photo = None
            kb = {"reply_markup": p["keyboard"]} if p.get("keyboard") else {}
            if photo:
                res = self._call("sendPhoto", {"chat_id": row["chat_id"], "caption": p["caption"],
                                               "parse_mode": "HTML", **kb},
                                 files={"photo": ("event.jpg", photo, "image/jpeg")})
            else:
                res = self._call("sendMessage", {"chat_id": row["chat_id"], "text": p["caption"],
                                                 "parse_mode": "HTML", **kb})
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
                self.store.outbox_expire("zone", time.time() - self.alert_expire_s)
                self.store.outbox_expire("sleep", time.time() - self.alert_expire_s)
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

    def _menu_button(self):
        """The bot's menu button opens Numenor as a Mini App (for every chat of this bot)."""
        b = _open_button(self.public_url, None, self.lang)
        if b:
            ok = self._post("setChatMenuButton", data={"menu_button": json.dumps(
                {"type": "web_app", "text": "Open", "web_app": b["web_app"]})})
            log.info("Telegram menu button -> Mini App %s", "set" if ok is not None else "NOT set")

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
                L = _L(self.lang)
                mark = f"✅ {L['done_ok']}" if kind == "correct" else f"❌ {L['done_bad']}"
                self._post("answerCallbackQuery", data={"callback_query_id": cq["id"], "text": mark})
                msg = cq.get("message") or {}
                if msg:
                    rows = [[{"text": mark, "callback_data": "none"}]]
                    b = _open_button(self.public_url, eid, self.lang)
                    if b:
                        rows.append([b])
                    self._post("editMessageReplyMarkup", data={
                        "chat_id": msg["chat"]["id"], "message_id": msg["message_id"],
                        "reply_markup": json.dumps({"inline_keyboard": rows})})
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
