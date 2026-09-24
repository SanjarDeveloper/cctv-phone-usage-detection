"""Telegram outbox: all delivery is MOCKED (Telegram._call is replaced); nothing is sent."""
import sqlite3

import pytest

from app.store import Store
from app.telegram import Alert, Telegram


@pytest.fixture
def tg(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "TEST")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111")
    monkeypatch.setenv("TELEGRAM_EXTRA_CHAT_IDS", "222")
    st = Store(str(tmp_path / "t.db"))
    t = Telegram(st, max_per_hour=3, max_attempts=3)
    (tmp_path / "e.jpg").write_bytes(b"\xff\xd8jpeg")
    t._img = str(tmp_path / "e.jpg")
    return t


def mk_alert(tg, eid=None):
    eid = eid or tg.store.open_event("office2", 5, 100.0, tg._img)
    return Alert(eid, "office2", 5, 100.0, 3.0, tg._img)


def drain(tg, now=None):
    """Send every row that is due at `now` (default: real time, so backoff is respected)."""
    import time
    out = []
    while True:
        row = tg.store.outbox_next(now or time.time())
        if row is None:
            return out
        out.append((row["chat_id"], row["kind"], tg.send_row(row)))


def test_per_recipient_state_one_success_does_not_mark_all(tg, monkeypatch):
    calls = []

    def fake(method, data, files=None):
        calls.append(data["chat_id"])
        if data["chat_id"] == "222":
            return False, None, 502, None, "Bad Gateway", False
        return True, {"message_id": 1}, 200, None, "", False
    monkeypatch.setattr(tg, "_call", fake)
    a = mk_alert(tg)
    tg.enqueue_alert(a)
    drain(tg)
    d = tg.store.outbox_delivery(a.event_id)
    assert d == {"111": "sent", "222": "pending"}
    assert tg.store.get(a.event_id)["delivered"] == "1/2"


def test_retry_after_is_honoured(tg, monkeypatch):
    monkeypatch.setattr(tg, "_call", lambda *a, **k: (False, None, 429, 17, "Too Many Requests", False))
    tg.enqueue_alert(mk_alert(tg))
    row = tg.store.outbox_next(9e12)
    import time
    t0 = time.time()
    assert tg.send_row(row) == "retry"
    r = tg.store.db.execute("SELECT next_at FROM outbox WHERE id=?", (row["id"],)).fetchone()
    assert 16 <= r[0] - t0 <= 18


def test_bounded_retries_then_failed(tg, monkeypatch):
    monkeypatch.setattr(tg, "_call", lambda *a, **k: (False, None, 500, None, "boom", False))
    a = mk_alert(tg)
    tg.enqueue_alert(a)
    for _ in range(5):
        drain(tg, now=9e12)                        # jump past every backoff
    assert set(tg.store.outbox_delivery(a.event_id).values()) == {"failed"}


def test_permanent_error_fails_immediately(tg, monkeypatch):
    monkeypatch.setattr(tg, "_call", lambda *a, **k: (False, None, 403, None, "bot was blocked", False))
    a = mk_alert(tg)
    tg.enqueue_alert(a)
    drain(tg)
    assert set(tg.store.outbox_delivery(a.event_id).values()) == {"failed"}


def test_ambiguous_timeout_is_retried_and_flagged_possible_duplicate(tg, monkeypatch):
    res = iter([(False, None, None, None, "ReadTimeout", True), (True, {"message_id": 2}, 200, None, "", False)])
    monkeypatch.setattr(tg, "_call", lambda *a, **k: next(res))
    tg.chat_ids = ["111"]
    a = mk_alert(tg)
    tg.enqueue_alert(a)
    drain(tg, now=9e12); drain(tg, now=9e12)
    r = tg.store.db.execute("SELECT state, maybe_duplicate FROM outbox WHERE event_id=?", (a.event_id,)).fetchone()
    assert tuple(r) == ("sent", 1)


def test_alerts_go_before_resolved_messages(tg, monkeypatch):
    sent = []
    monkeypatch.setattr(tg, "_call", lambda m, d, files=None: (sent.append(("photo" if files else "text", d["chat_id"])) or
                                                              (True, {"message_id": 1}, 200, None, "", False)))
    tg.chat_ids = ["111"]
    a1 = mk_alert(tg)
    tg.enqueue_alert(a1)
    drain(tg)
    tg.enqueue_end(a1.event_id, "office2", 5, 100, 110, 7.0)
    tg.enqueue_alert(mk_alert(tg))                 # a newer alert jumps ahead of the older end message
    drain(tg)
    assert [k for k, _ in sent] == ["photo", "photo", "text"]


def test_restart_recovers_in_flight_rows(tg, tmp_path):
    a = mk_alert(tg)
    tg.enqueue_alert(a)
    tg.store.outbox_next(9e12)                     # taken by the sender, then the process died
    st2 = Store(str(tmp_path / "t.db"))
    assert st2.outbox_recover() == 1
    assert st2.outbox_next(9e12)["maybe_duplicate"] == 1


def test_overload_is_explicit_not_silent(tg, monkeypatch):
    monkeypatch.setattr(tg, "_call", lambda *a, **k: (True, {"message_id": 1}, 200, None, "", False))
    outcomes = [tg.enqueue_alert(mk_alert(tg)) for _ in range(5)]
    assert outcomes == ["queued"] * 3 + ["suppressed"] * 2
    st = tg.stats()
    assert st["suppressed"] == 2 and st["outbox"]["by_kind"]["alert"]["suppressed"] == 4   # 2 events x 2 chats
    notices = tg.store.db.execute("SELECT COUNT(*) FROM outbox WHERE kind='notice'").fetchone()[0]
    assert notices == 2                             # one per chat, not one per suppressed alert


def test_end_message_only_to_chats_that_got_or_will_get_the_alert(tg, monkeypatch):
    def fake(method, data, files=None):
        return (False, None, 403, None, "blocked", False) if data["chat_id"] == "222" else \
               (True, {"message_id": 1}, 200, None, "", False)
    monkeypatch.setattr(tg, "_call", fake)
    a = mk_alert(tg)
    tg.enqueue_alert(a)
    drain(tg)
    tg.enqueue_end(a.event_id, "office2", 5, 100, 110, 7.0)
    assert tg.store.outbox_delivery(a.event_id, "end") == {"111": "pending"}


def test_store_migrates_old_db(tmp_path):
    p = tmp_path / "old.db"
    db = sqlite3.connect(p)
    db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, camera TEXT NOT NULL, track_id INTEGER "
               "NOT NULL, started_at REAL NOT NULL, alert_at REAL NOT NULL, ended_at REAL, duration REAL, alerted "
               "INTEGER DEFAULT 0, image_path TEXT, feedback TEXT, feedback_by TEXT)")
    db.execute("INSERT INTO events(camera, track_id, started_at, alert_at) VALUES ('office2', 1, 10, 10)")
    db.commit(); db.close()
    st = Store(str(p))
    st.open_event("office2", 2, 20, None, "vlm", episode="s-1")
    assert st.stats(0)["events"] == 2
    assert st.stats(0, "vlm")["events"] == 1 and st.stats(0, "yolo")["events"] == 1
    assert st.recent(10)[0]["episode"] == "s-1"


def test_retry_of_one_recipient_does_not_block_ready_alerts_to_others(tg, monkeypatch):
    import time
    def fake(method, data, files=None):
        return (False, None, 429, 60, "slow down", False) if data["chat_id"] == "222" else \
               (True, {"message_id": 1}, 200, None, "", False)
    monkeypatch.setattr(tg, "_call", fake)
    a1 = mk_alert(tg); tg.enqueue_alert(a1); drain(tg)          # chat 222 now waits 60 s
    a2 = mk_alert(tg); tg.enqueue_alert(a2)
    out = drain(tg)
    assert ("111", "alert", "sent") in out                        # not blocked by 222's backoff
    assert tg.store.outbox_delivery(a2.event_id)["111"] == "sent"


def test_resolved_message_never_precedes_its_alert(tg, monkeypatch):
    sent = []
    state = {"fail": True}
    def fake(method, data, files=None):
        if data["chat_id"] == "222" and files and state["fail"]:
            return False, None, 502, None, "bad gateway", False
        sent.append((data["chat_id"], "photo" if files else "text"))
        return True, {"message_id": 1}, 200, None, "", False
    monkeypatch.setattr(tg, "_call", fake)
    a = mk_alert(tg); tg.enqueue_alert(a)
    drain(tg)                                                     # 111 gets the alert, 222 in backoff
    tg.enqueue_end(a.event_id, "office2", 5, 100, 110, 7.0)
    drain(tg, now=9e12)                                           # even when everything is due...
    assert ("222", "text") not in sent[:sent.index(("222", "photo"))] if ("222", "photo") in sent else \
        ("222", "text") not in sent                               # ...222's end never goes before its alert


def test_resolved_message_skipped_when_alert_failed_for_that_chat(tg, monkeypatch):
    monkeypatch.setattr(tg, "_call", lambda m, d, files=None: (False, None, 403, None, "blocked", False)
                        if d["chat_id"] == "222" and files else (True, {"message_id": 1}, 200, None, "", False))
    a = mk_alert(tg); tg.enqueue_alert(a); drain(tg)
    tg.store.outbox_add(a.event_id, ["222"], "end", 1, {"text": "x"})   # even if it were queued
    drain(tg)
    assert tg.store.outbox_delivery(a.event_id, "end")["222"] == "skipped"


def test_suppressed_is_persistent_and_distinct_from_delivery(tg, monkeypatch):
    monkeypatch.setattr(tg, "_call", lambda *a, **k: (True, {"message_id": 1}, 200, None, "", False))
    ids = [mk_alert(tg) for _ in range(4)]
    res = [tg.enqueue_alert(a) for a in ids]
    drain(tg)
    ev = tg.store.get(ids[3].event_id)
    assert res[3] == "suppressed" and ev["delivered"] == "suppressed" and ev["alerted"] == 0
    assert set(tg.store.outbox_delivery(ids[3].event_id).values()) == {"suppressed"}


def test_alert_design_languages_and_mini_app_button():
    import json
    from app.telegram import Alert, _keyboard, format_alert
    a = Alert(7, "office2", 30, 1790000000.0, 3.24, "", True)
    assert "Phone use detected" in format_alert(a, "en") and "track #30" in format_alert(a, "en")
    assert "Обнаружено использование телефона" in format_alert(a, "ru")
    assert "Telefon ishlatilishi aniqlandi" in format_alert(a, "uz")
    assert "3.2" in format_alert(a, "en")
    rows = json.loads(_keyboard(7, "https://egox.example.ts.net", "ru"))["inline_keyboard"]
    assert rows[1][0]["web_app"]["url"] == "https://egox.example.ts.net/#/incidents/7"
    assert len(json.loads(_keyboard(7, "http://192.168.1.2:8020"))["inline_keyboard"]) == 1   # no web_app over http
