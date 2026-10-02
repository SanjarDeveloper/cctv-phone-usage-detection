import os
import shutil
import sqlite3
import subprocess
import sys
import time

proj = "/media/egox/42/PHONEWATCH_DS"
ts = time.strftime("%Y%m%d_%H%M%S")
bk = f"{proj}/data/backups_stage1_{ts}"
dbs = f"{bk}/dbs"
os.makedirs(dbs, exist_ok=True)
print(f"Starting backup at {bk}...")

tar_cmd = ["tar", "-C", proj, "--exclude=./data", "--exclude=__pycache__", "-czf", f"{bk}/code_stage1.tgz", "."]
subprocess.check_call(tar_cmd)
shutil.copy2(f"{proj}/config.yaml", f"{bk}/config.yaml")
if os.path.exists(f"{proj}/data/settings.json"):
    shutil.copy2(f"{proj}/data/settings.json", f"{bk}/settings.json")

for n in ("phonewatch_ds.db", "assistant.db", "auth.db", "reid.db"):
    p = f"{proj}/data/{n}"
    if os.path.exists(p):
        s = sqlite3.connect(p)
        t = sqlite3.connect(f"{dbs}/{n}")
        s.backup(t)
        t.close()
        s.close()
        print(f"Backed up {n} -> {dbs}/{n}")

with open(f"{proj}/data/STAGE1_ROLLBACK_TARGET", "w") as f:
    f.write(bk + "\n")
print(f"Stage 1 backup complete at {bk}")
