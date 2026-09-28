#!/usr/bin/env bash
# Build a release artifact from ONE git commit (run on the development machine):
#   bash deploy/release/build_release.sh [commit] [outdir]
# Produces <outdir>/numenor_<commit>/ with:
#   release.tar         the managed files at that commit (see MANAGED; detection/verifier files are EXCLUDED)
#   MANIFEST.sha256     sha256 of every file in release.tar (paths relative to the project root)
#   RELEASE.json        commit, build time, managed dirs, excluded paths
#   config_patch.py     the only config change (assistant section), applied by apply_release.sh
# Excluded on purpose: vlm/ and models/ (Moondream2 verifier + detector configs stay byte-identical on the host),
# config.yaml (patched, never replaced), data/, .env.
set -euo pipefail
COMMIT=${1:-HEAD}; OUTDIR=${2:-release_out}
ROOT=$(git rev-parse --show-toplevel); cd "$ROOT"
C=$(git rev-parse --short "$COMMIT")
[ -z "$(git status --porcelain app scripts tests ui deploy)" ] || { echo "working tree not clean - commit first"; exit 1; }
D="$OUTDIR/numenor_$C"; rm -rf "$D"; mkdir -p "$D/x"
MANAGED="app scripts tests ui deploy reid docs REPORTING.md DEPLOY.md README.md requirements.txt Dockerfile"
paths=""; for p in $MANAGED; do git cat-file -e "$COMMIT:$p" 2>/dev/null && paths="$paths $p"; done
git archive --format=tar "$COMMIT" $paths | tar -x -C "$D/x"
( cd "$D/x" && find . -type f | sed 's#^\./##' | sort | xargs -d '\n' sha256sum ) > "$D/MANIFEST.sha256"
tar -C "$D/x" -cf "$D/release.tar" .
rm -rf "$D/x"
cp deploy/release/config_patch.py "$D/"
cat > "$D/RELEASE.json" <<EOF
{"commit": "$(git rev-parse "$COMMIT")", "short": "$C", "built": "$(date -Is)",
 "managed": "$MANAGED", "stale_scope": "app tests scripts deploy",
 "excluded": ["vlm/", "models/", "config.yaml", "data/", ".env"]}
EOF
( cd "$D" && sha256sum release.tar MANIFEST.sha256 RELEASE.json config_patch.py > CHECKSUMS )
echo "$D  ($(wc -l < "$D/MANIFEST.sha256") files)"
