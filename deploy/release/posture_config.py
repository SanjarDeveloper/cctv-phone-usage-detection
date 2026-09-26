"""Add / update ONLY the top-level `sleep_posture:` block of a production config.yaml (EXPERIMENTAL prototype).

    python3 posture_config.py <config.yaml> --enabled true|false [--check]

Every other line is preserved byte for byte. The block is dashboard-only: telegram_enabled is always false.
"""
import re
import sys

BLOCK = """sleep_posture:                 # EXPERIMENTAL possible sleeping posture - dashboard only (docs/POSTURE.md)
  enabled: {enabled}                 # live switch in Settings; off = no posture analysis (tracking/phones unaffected)
  cameras: [office2]
  mode: shadow                   # dashboard only; any other value is refused
  telegram_enabled: false        # refused if true
  sample_interval_s: 0.4         # one observation per camera at most every 0.4 s (pose runs at 5/s)
  max_people: 12
  retention_days: 14             # events, reviews and evidence images
  store_image: true              # one downscaled person crop per qualified event (no face crop, no template)
  image_dir: data/posture
  episode:
    threshold_s: 10              # supported evidence needed (experimental)
    max_credit_s: 1.0
    max_gap_s: 2.0
    reset_gap_s: 6.0
    neg_reset_n: 2
    recover_s: 4.0
    end_gap_s: 8.0
    min_quality: 0.66
    max_obs_age_s: 2.0
"""


def patch(text: str, enabled: bool) -> str:
    val = "true" if enabled else "false"
    m = re.search(r"(?m)^sleep_posture:.*\n(?:(?:[ \t].*|[ \t]*)\n)*", text)
    if m:                                       # existing block: change only the enabled flag
        blk = re.sub(r"(?m)^(  enabled: )(true|false)", lambda x: x.group(1) + val, m.group(0), count=1)
        return text[:m.start()] + blk + text[m.end():]
    return text.rstrip("\n") + "\n\n" + BLOCK.format(enabled=val.ljust(5))


if __name__ == "__main__":
    path, enabled = sys.argv[1], sys.argv[sys.argv.index("--enabled") + 1]
    if enabled not in ("true", "false"):
        raise SystemExit("--enabled must be true or false")
    src = open(path, encoding="utf-8").read()
    new = patch(src, enabled == "true")
    import difflib
    diff = [x for x in difflib.unified_diff(src.splitlines(), new.splitlines(), lineterm="", n=0)
            if x[:1] in "+-" and not x.startswith(("+++", "---"))]
    if "--check" in sys.argv:
        print("\n".join(diff) or "sleep_posture: no change")
        sys.exit(0)
    open(path, "w", encoding="utf-8", newline="\n").write(new)
    print(f"sleep_posture: patched {len(diff)} line(s)")
