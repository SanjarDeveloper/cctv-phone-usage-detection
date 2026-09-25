#!/usr/bin/env bash
# Verify (or, if missing, download) the pinned Qwen3.5-2B Q8_0 text model for the CPU chat service.
# RUN ONLY AFTER APPROVAL. Starts nothing, enables nothing, changes no running service.
#
# Provenance (verified 2026-09-25 against the Hugging Face API):
#   quantised file  unsloth/Qwen3.5-2B-GGUF  revision f6d5376be1edb4d416d56da11e5397a961aca8ae  (Apache-2.0)
#                   Qwen3.5-2B-Q8_0.gguf  2,012,012,800 bytes  sha256 1b04acba824817554f4ce23639bc8495ff70453b8fcb047900c731521021f2c1
#                   GGUF architecture qwen35; card base_model: Qwen/Qwen3.5-2B
#   base model      Qwen/Qwen3.5-2B  revision 15852e8c16360a2fea060d615a32b45270f8a8fc  (Apache-2.0; image-text-to-text)
#   NOTE: Qwen publishes no official GGUF for this model; the file is a COMMUNITY quantisation (unsloth).
#   Text only: the vision projector (mmproj-*.gguf) is NOT downloaded and never passed to llama-server.
#   runtime         llama.cpp b11160 commit 70c4e1582e37e4fd94104eb09301711a0f2675bc (CPU build, MIT) - already installed
set -euo pipefail
ROOT="${NUMENOR_LLM_ROOT:-/media/egox/42/NUMENOR_LLM}"
REPO="unsloth/Qwen3.5-2B-GGUF"; REV="f6d5376be1edb4d416d56da11e5397a961aca8ae"
FILE="Qwen3.5-2B-Q8_0.gguf"; SHA="1b04acba824817554f4ce23639bc8495ff70453b8fcb047900c731521021f2c1"; SIZE=2012012800
cd "$ROOT"
if [ ! -f "models/$FILE" ]; then
  curl -fL --retry 3 -o "models/$FILE.part" "https://huggingface.co/$REPO/resolve/$REV/$FILE"
  [ "$(stat -c %s "models/$FILE.part")" = "$SIZE" ] || { echo "size mismatch"; exit 1; }
  echo "$SHA  models/$FILE.part" | sha256sum -c -
  mv "models/$FILE.part" "models/$FILE"
fi
[ "$(stat -c %s "models/$FILE")" = "$SIZE" ] || { echo "size mismatch"; exit 1; }
echo "$SHA  models/$FILE" | sha256sum -c -
ls models/ | grep -qi mmproj && { echo "a vision projector is present in models/ - remove it; the assistant is text only"; exit 1; }
cat > "$ROOT/PROVENANCE_qwen35-2b.txt" <<EOF
model      $REPO revision $REV file $FILE sha256 $SHA size $SIZE (Apache-2.0, community quantisation)
base       Qwen/Qwen3.5-2B revision 15852e8c16360a2fea060d615a32b45270f8a8fc (Apache-2.0)
runtime    llama.cpp b11160 commit 70c4e1582e37e4fd94104eb09301711a0f2675bc (CPU, MIT)
template   GGUF-embedded chat template, sha256 7f0e529032c25183bcd66c7f238da2d377f43be754a94e2725a58c4e16d2ed67
           (thinking only when enable_thinking is true; the service runs --reasoning off --reasoning-budget 0)
verified   $(date -Is) on $(hostname)
EOF
echo "verified $FILE (service NOT changed)"
