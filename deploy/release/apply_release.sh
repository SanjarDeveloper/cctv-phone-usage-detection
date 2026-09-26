#!/usr/bin/env bash
# Apply a built release to production on egox. RUN ONLY AFTER DEPLOYMENT APPROVAL.
#   bash apply_release.sh <release_dir> [--go]          (without --go: dry run, prints the plan only)
#
# 1. verify CHECKSUMS + MANIFEST; refuse if any DETECTION file in the release differs from the host copy
# 2. back up: code (tar), config.yaml, LLM unit + model.env, databases (online sqlite backup inside the container)
# 3. stale files: files under app/ tests/ scripts/ deploy/ on the host that are NOT in the manifest are MOVED to
#    <backup>/stale/ (recoverable), never deleted; ui/*.html and models/ are outside the managed scope
# 4. extract release.tar over the project; patch config.yaml (assistant section only, narrate false)
# 5. LLM: model.env -> $MODEL (older model files stay for rollback); unit symlink -> the release's unit
# 6. print the two restart commands (LLM service, container) - they are NOT run by this script
set -euo pipefail
R=$(cd "$1" && pwd); GO=${2:-}
MODEL=${MODEL:-qwen35-2b}; MODE=${MODE:-}      # e.g. MODEL=qwen35-4b MODE=agent
NARRATE=${NARRATE:-model}; GENERAL=${GENERAL:-}   # e.g. NARRATE=template GENERAL=false
PROJ=/media/egox/42/PHONEWATCH_DS; LLM=/media/egox/42/NUMENOR_LLM
TS=$(date +%Y%m%d_%H%M%S); BK=/media/egox/42/DS_TEST/backup_release_$TS
DETECTION="app/main.py app/episodes.py app/vlm.py app/logic.py app/association.py app/samples.py app/store.py
app/telegram.py app/analytics/recorder.py app/server.py app/settings.py app/auth.py"

cd "$R"; sha256sum -c CHECKSUMS >/dev/null && echo "checksums ok"
T=$(mktemp -d); tar -C "$T" -xf release.tar; ( cd "$T" && sha256sum -c --quiet "$R/MANIFEST.sha256" ) && echo "manifest ok"
# A release that changes detection files needs an EXPLICIT, separately approved list of exactly those files:
#   ALLOW_DETECTION_CHANGE="app/main.py app/server.py" bash apply_release.sh <dir> [--go]
changed=""; for f in $DETECTION; do cmp -s "$T/$f" "$PROJ/$f" || changed="$changed $f"; done
changed=$(echo $changed)
if [ -n "$changed" ]; then
  if [ "$changed" != "$(echo ${ALLOW_DETECTION_CHANGE:-})" ]; then
    echo "ABORT: detection files differ: $changed (allowed: ${ALLOW_DETECTION_CHANGE:-none})"; exit 1
  fi
  echo "DETECTION FILES CHANGED (explicitly allowed): $changed"
  for f in $changed; do { diff -u "$PROJ/$f" "$T/$f" || true; } > "$T/$(basename $f).diff"; echo "  $f: $(grep -cE '^[+-][^+-]' "$T/$(basename $f).diff" || true) changed lines"; done
else
  echo "detection files identical to production"
fi
stale=$(cd "$PROJ" && for d in app tests scripts deploy; do [ -d $d ] && find $d -type f ! -path '*/__pycache__/*'; done | sort | \
        comm -23 - <(cut -c67- "$R/MANIFEST.sha256" | sort))
echo "stale files (moved to backup): ${stale:-none}"
python3 "$R/config_patch.py" "$PROJ/config.yaml" --model $MODEL ${MODE:+--mode $MODE} --narrate $NARRATE ${GENERAL:+--general $GENERAL} --check
[ "$GO" = "--go" ] || { echo "DRY RUN - nothing changed. Re-run with --go after approval."; rm -rf "$T"; exit 0; }

mkdir -p "$BK/stale"
tar -C "$PROJ" --exclude=./data --exclude='__pycache__' -czf "$BK/code.tgz" .
cp "$PROJ/config.yaml" "$BK/config.yaml"
cp -a "$LLM/deploy" "$BK/llm_deploy"
readlink ~/.config/systemd/user/numenor-llm.service > "$BK/llm_unit_link" || true
docker exec -i phonewatch-ds python3 - "$TS" <<'PY'
import os, sqlite3, sys
d = f"/app/data/backups_release_{sys.argv[1]}"; os.makedirs(d, exist_ok=True)
for n in ("phonewatch_ds.db", "assistant.db", "auth.db"):
    s = sqlite3.connect(f"/app/data/{n}"); t = sqlite3.connect(f"{d}/{n}"); s.backup(t); t.close(); s.close(); print("db backup", n)
PY
for f in $stale; do mkdir -p "$BK/stale/$(dirname $f)"; mv "$PROJ/$f" "$BK/stale/$f"; done
cut -c67- "$R/MANIFEST.sha256" > "$BK/release_files.txt"
tar -C "$PROJ" -xf "$R/release.tar"
python3 "$R/config_patch.py" "$PROJ/config.yaml" --model $MODEL ${MODE:+--mode $MODE} --narrate $NARRATE ${GENERAL:+--general $GENERAL}
mkdir -p "$LLM/deploy/rel_$TS" && cp "$T/deploy/llm/numenor-llm.service" "$T/deploy/llm/model.env."* "$LLM/deploy/rel_$TS/"
cp "$LLM/deploy/rel_$TS/model.env.$MODEL" "$LLM/deploy/model.env"
cp "$LLM/deploy/rel_$TS/numenor-llm.service" "$LLM/deploy/numenor-llm.service"
for f in $DETECTION; do cmp -s "$T/$f" "$PROJ/$f" || { case " $changed " in *" $f "*) ;; *) echo "!! detection file changed: $f"; exit 1;; esac; }; done
echo "$BK" > "$BK/ROLLBACK_FROM_HERE"; rm -rf "$T"
echo "applied. backup: $BK"
echo "NEXT (each needs approval):  systemctl --user daemon-reload && systemctl --user restart numenor-llm"
echo "                             docker restart phonewatch-ds"
