#!/usr/bin/env bash
# Roll back a release applied by apply_release.sh. RUN ONLY AFTER APPROVAL.
#   bash rollback.sh <backup_dir> [--go]
# Restores: code (files added by the release are removed first, then code.tgz is extracted), stale files,
# config.yaml, the LLM deploy directory (unit + model.env -> the previous model). Databases are NOT rolled back
# automatically (the release adds no schema change); their pre-release copies are in data/backups_release_<ts>/.
# Then prints the restart commands (not run).
set -euo pipefail
BK=$(cd "$1" && pwd); GO=${2:-}
PROJ=/media/egox/42/PHONEWATCH_DS; LLM=/media/egox/42/NUMENOR_LLM
[ -f "$BK/code.tgz" ] && [ -f "$BK/release_files.txt" ] || { echo "not a release backup: $BK"; exit 1; }
added=$(comm -13 <(tar -tzf "$BK/code.tgz" | sed 's#^\./##' | grep -v '/$' | sort) <(sort "$BK/release_files.txt"))
echo "files the release added (will be removed): ${added:-none}"
[ "$GO" = "--go" ] || { echo "DRY RUN - nothing changed."; exit 0; }
for f in $added; do rm -f "$PROJ/$f"; done
tar -C "$PROJ" -xzf "$BK/code.tgz"
[ -d "$BK/stale" ] && cp -a "$BK/stale/." "$PROJ/"
cp "$BK/config.yaml" "$PROJ/config.yaml"
rm -rf "$LLM/deploy.rolledback" && mv "$LLM/deploy" "$LLM/deploy.rolledback" && cp -a "$BK/llm_deploy" "$LLM/deploy"
echo "rolled back from $BK"
echo "NEXT (approval):  systemctl --user daemon-reload && systemctl --user restart numenor-llm && docker restart phonewatch-ds"
