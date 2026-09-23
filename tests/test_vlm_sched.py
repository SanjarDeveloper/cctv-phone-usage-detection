import sqlite3

from app.store import Store
from app.vlm import Scheduler


def test_everyone_checked_cold_then_not_again_too_soon():
    s = Scheduler(cold_s=2.0, hot_s=0.6)
    c = [(("a", 1), False), (("a", 2), False)]
    assert set(s.pick(c, 0.0 + 2.0, 5)) == {("a", 1), ("a", 2)}
    for k in (("a", 1), ("a", 2)):
        s.sent(k, 2.0); s.result(k, "no", 2.1)
    assert s.pick(c, 3.0, 5) == []            # 1 s later: not due yet
    assert len(s.pick(c, 4.1, 5)) == 2        # after cold_s


def test_hint_goes_first_and_hot():
    s = Scheduler(cold_s=2.0, hot_s=0.6)
    c = [(("a", 1), False), (("a", 2), True)]
    assert s.pick(c, 10.0, 1) == [("a", 2)]   # only one slot: the phone hint wins
    s.sent(("a", 2), 10.0); s.result(("a", 2), "no", 10.1)
    assert ("a", 2) in s.pick(c, 10.7, 5)     # hot interval 0.6 s


def test_recent_yes_keeps_person_hot_without_hint():
    s = Scheduler(cold_s=2.0, hot_s=0.6, hot_hold_s=5.0)
    k = ("a", 1)
    s.sent(k, 0.0); s.result(k, "yes", 0.1)
    assert s.pick([(k, False)], 0.7, 5) == [k]
    s.sent(k, 0.7); s.result(k, "no", 0.8)
    assert s.pick([(k, False)], 6.0, 5) == [k]      # still due (cold 2 s passed)
    s.sent(k, 6.0); s.result(k, "no", 6.1)
    assert s.pick([(k, False)], 6.7, 5) == []       # yes was >5 s ago -> cold again


def test_inflight_is_never_sent_twice_and_slots_respected():
    s = Scheduler()
    c = [(("a", i), False) for i in range(5)]
    got = s.pick(c, 100.0, 2)
    assert len(got) == 2
    for k in got:
        s.sent(k, 100.0)
    assert not set(got) & set(s.pick(c, 200.0, 5))


def test_store_migrates_old_db_and_filters_by_judge(tmp_path):
    p = tmp_path / "old.db"
    db = sqlite3.connect(p)
    db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, camera TEXT NOT NULL, track_id INTEGER "
               "NOT NULL, started_at REAL NOT NULL, alert_at REAL NOT NULL, ended_at REAL, duration REAL, alerted "
               "INTEGER DEFAULT 0, image_path TEXT, feedback TEXT, feedback_by TEXT)")
    db.execute("INSERT INTO events(camera, track_id, started_at, alert_at) VALUES ('office2', 1, 10, 10)")
    db.commit(); db.close()
    st = Store(str(p))
    st.open_event("office2", 2, 20, None, "vlm")
    assert st.stats(0)["events"] == 2
    assert st.stats(0, "vlm")["events"] == 1 and st.stats(0, "yolo")["events"] == 1
    assert [e["judge"] for e in st.recent(10)] == ["vlm", "yolo"]


def test_unknown_keeps_person_hot():
    s = Scheduler(cold_s=2.0, hot_s=0.6)
    k = ("a", 1)
    s.sent(k, 0.0); s.result(k, "unknown", 0.1)
    assert s.pick([(k, False)], 0.7, 1) == [k]
