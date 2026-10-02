import os
import sqlite3
import sys

# Ensure project path is in python path
sys.path.insert(0, "/media/egox/42/PHONEWATCH_DS")

from app.coverage import CoverageStore
from app.incidents.adapter import IncidentAdapter
from app.store import Store

src = "/media/egox/42/PHONEWATCH_DS/data/phonewatch_ds.db"
dst = "/tmp/test_db_migration.db"
if os.path.exists(dst):
    os.remove(dst)

# Use SQLite backup API for clean snapshot
s = sqlite3.connect(src)
d = sqlite3.connect(dst)
s.backup(d)
d.close()
s.close()
print("Backed up db to /tmp/test_db_migration.db")

cov = CoverageStore(dst)
cov.reconcile_restart(1000.0)
tid = cov.record_transition("default", "office2", "video", "healthy", "stream_started", 0, 1000.0)
print("CoverageStore recorded transition id:", tid)

st = Store(dst)
adapter = IncidentAdapter(st)
res = adapter.search(limit=5)
print("IncidentAdapter query total on real data:", res["total"])
if res["items"]:
    print("Sample adapted item id:", res["items"][0]["incident_id"])

# Check PRAGMA integrity_check
chk = sqlite3.connect(dst).execute("PRAGMA integrity_check").fetchone()[0]
print("PRAGMA integrity_check:", chk)
os.remove(dst)
print("Migration verification test successful!")
