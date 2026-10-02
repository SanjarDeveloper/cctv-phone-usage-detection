"""Start scripts/dev_server.py with the generated test credentials from scripts/.dev_credentials.env (gitignored)."""
import os
import runpy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.chdir(HERE.parent)          # data/ (snapshots) stays inside the repo
for line in (HERE / ".dev_credentials.env").read_text().splitlines():
    if "=" in line:
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())
sys.argv = [str(HERE / "dev_server.py"), *sys.argv[1:]]
runpy.run_path(sys.argv[0], run_name="__main__")
