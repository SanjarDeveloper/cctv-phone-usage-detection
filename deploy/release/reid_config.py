"""Set the `reid:` (global identity) block of config.yaml - the ONLY config change of an identity stage.

    python3 reid_config.py config.yaml --stage installed|shadow|dashboard [--check]

  installed  enabled: false (code + service present, nothing runs in the pipeline)
  shadow     enabled: true, dashboard: false (processing; ids visible to administrators only, no overlay labels)
  dashboard  enabled: true, dashboard: true (experimental overlay labels + 'People today' panel for viewers)
Every other line of config.yaml is kept byte-identical; --check prints the diff and changes nothing.
"""
import argparse
import difflib
import re
import sys
from pathlib import Path

BLOCK = """reid:                           # EXPERIMENTAL anonymous same-day global identity (docs/REID.md) - dashboard only
  enabled: {enabled}
  dashboard: {dashboard}
  db: data/reid.db
  url: http://127.0.0.1:8768/embed
  key_file: /app/data/reid_api_key
  model: osnet_x0_25_msmt17
  model_sha256: c973bbe02fb808ed1e2624e58c40ddaa6cbe1b608339a78030625e4e9fd83d8b
  compare_encoders: false         # the continuous x0.25/x0.5 comparison ended 2026-09-28 (docs/REID.md §0a)
  max_embeds_per_s: 8
  max_pending: 16
  max_job_age_s: 3.0
  batch: 4
  gallery_grace_h: 2
  keep_days: 30
  engine:
    sync_measured: false          # no measured inter-camera time alignment yet -> geometry matching off
    appearance_auto_confirm: false  # possible matches only until tuning clips calibrate the thresholds
    auto_reappear: false
    short_gap_auto: false         # short-gap same-camera reassociation: recorded + counted only
"""
STAGES = {"installed": (False, False), "shadow": (True, False), "dashboard": (True, True)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("config")
    ap.add_argument("--stage", required=True, choices=STAGES)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    p = Path(a.config)
    old = p.read_text(encoding="utf-8")
    en, dash = STAGES[a.stage]
    block = BLOCK.format(enabled=str(en).lower(), dashboard=str(dash).lower())
    m = re.search(r"^reid:.*?(?=^\S|\Z)", old, re.S | re.M)
    new = old[:m.start()] + block + old[m.end():] if m else old.rstrip("\n") + "\n\n" + block
    import yaml
    cfg = yaml.safe_load(new)
    if cfg["reid"]["enabled"] != en or cfg["reid"]["dashboard"] != dash:
        sys.exit("reid block did not parse as intended")
    diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0))
    print("\n".join(diff) if diff else "no change")
    if not a.check and new != old:
        p.write_text(new, encoding="utf-8")


if __name__ == "__main__":
    main()
