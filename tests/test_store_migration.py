"""Ported from the retired tests/test_vlm_sched.py (deleted in a0244be when the per-track Scheduler was
replaced by the verifier's global priority scheduler, whose behaviour tests/test_verifier.py covers).
The store-migration case had no other coverage, so it is kept here against the current Store API."""
import sqlite3

from app.store import Store


def test_store_migrates_old_db_and_filters_by_judge(tmp_path):
    p = tmp_path / "old.db"
    db = sqlite3.connect(p)
    db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, camera TEXT NOT NULL, track_id INTEGER "
               "NOT NULL, started_at REAL NOT NULL, alert_at REAL NOT NULL, ended_at REAL, duration REAL, alerted "
               "INTEGER DEFAULT 0, image_path TEXT, feedback TEXT, feedback_by TEXT)")
    db.execute("INSERT INTO events(camera, track_id, started_at, alert_at) VALUES ('office2', 1, 10, 10)")
    db.commit()
    db.close()
    st = Store(str(p))
    st.open_event("office2", 2, 20, None, "vlm")
    assert st.stats(0)["events"] == 2
    assert st.stats(0, "vlm")["events"] == 1 and st.stats(0, "yolo")["events"] == 1   # pre-VLM rows were YOLO
    assert [e["judge"] for e in st.recent(10)] == ["vlm", "yolo"]
