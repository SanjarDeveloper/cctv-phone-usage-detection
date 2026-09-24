#!/usr/bin/env bash
# Numenor local chat model: CPU-only llama.cpp server + Qwen3-1.7B Q8_0 (official GGUF).
#
# RUN ONLY AFTER APPROVAL: it downloads ~1.85 GB onto the production host. It does not start the service.
#   bash deploy/llm/install_llm.sh            # install + verify checksums
#   systemctl --user daemon-reload && systemctl --user start numenor-llm   # (separate, approved step)
#
# Everything is pinned; any checksum mismatch aborts. No GPU build, no CUDA libraries.
set -euo pipefail

LLAMA_TAG="b11160"                                   # github.com/ggml-org/llama.cpp release, MIT
LLAMA_COMMIT="70c4e1582e37e4fd94104eb09301711a0f2675bc"
LLAMA_ASSET="llama-${LLAMA_TAG}-bin-ubuntu-x64.tar.gz"   # CPU-only Ubuntu build
LLAMA_SHA256="48ece24283876fc3401b737724008c03cbc4c7ba335b6c1aa2a7b6ce2d49e435"

MODEL_REPO="Qwen/Qwen3-1.7B-GGUF"                    # official Qwen repo, Apache-2.0
MODEL_REV="90862c4b9d2787eaed51d12237eafdfe7c5f6077"
MODEL_FILE="Qwen3-1.7B-Q8_0.gguf"
MODEL_SHA256="061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a"
MODEL_SIZE=1834426016

ROOT="${NUMENOR_LLM_ROOT:-/media/egox/42/NUMENOR_LLM}"
mkdir -p "$ROOT/bin" "$ROOT/models" "$ROOT/run"
cd "$ROOT"

echo "== llama.cpp ${LLAMA_TAG} (CPU)"
if [ ! -x "bin/${LLAMA_TAG}/llama-server" ] && [ ! -x "bin/${LLAMA_TAG}/build/bin/llama-server" ]; then
  curl -fL --retry 3 -o "run/${LLAMA_ASSET}" "https://github.com/ggml-org/llama.cpp/releases/download/${LLAMA_TAG}/${LLAMA_ASSET}"
  echo "${LLAMA_SHA256}  run/${LLAMA_ASSET}" | sha256sum -c -
  mkdir -p "bin/${LLAMA_TAG}" && tar xzf "run/${LLAMA_ASSET}" -C "bin/${LLAMA_TAG}"
  rm -f "run/${LLAMA_ASSET}"
fi
SERVER=$(find "bin/${LLAMA_TAG}" -name llama-server -type f | head -1)
[ -n "$SERVER" ] || { echo "llama-server not found in the release archive"; exit 1; }
ln -sfn "$(realpath "$SERVER")" "$ROOT/llama-server"
# the CPU build must not link any GPU runtime
if ldd "$ROOT/llama-server" | grep -Ei "cuda|cublas|vulkan|hip|sycl"; then echo "GPU runtime linked - abort"; exit 1; fi
"$ROOT/llama-server" --version 2>&1 | head -3

echo "== model ${MODEL_REPO}@${MODEL_REV:0:8} ${MODEL_FILE}"
if [ ! -f "models/${MODEL_FILE}" ]; then
  curl -fL --retry 3 -o "models/${MODEL_FILE}.part" \
    "https://huggingface.co/${MODEL_REPO}/resolve/${MODEL_REV}/${MODEL_FILE}"
  [ "$(stat -c %s "models/${MODEL_FILE}.part")" = "$MODEL_SIZE" ] || { echo "size mismatch"; exit 1; }
  echo "${MODEL_SHA256}  models/${MODEL_FILE}.part" | sha256sum -c -
  mv "models/${MODEL_FILE}.part" "models/${MODEL_FILE}"
fi
echo "${MODEL_SHA256}  models/${MODEL_FILE}" | sha256sum -c -

echo "== API key for the localhost endpoint (kept in a 0600 file; never logged, never sent to the browser)"
if [ ! -f run/api_key ]; then umask 077; head -c 32 /dev/urandom | base64 | tr -d '/+=' > run/api_key; fi
chmod 600 run/api_key

cat > "$ROOT/PROVENANCE.txt" <<EOF
llama.cpp  ${LLAMA_TAG} commit ${LLAMA_COMMIT} asset ${LLAMA_ASSET} sha256 ${LLAMA_SHA256} (MIT)
model      ${MODEL_REPO} revision ${MODEL_REV} file ${MODEL_FILE} sha256 ${MODEL_SHA256} (Apache-2.0, base Qwen/Qwen3-1.7B)
installed  $(date -Is) on $(hostname)
EOF
mkdir -p ~/.config/systemd/user
install -m 644 "$(dirname "$0")/numenor-llm.service" ~/.config/systemd/user/numenor-llm.service
echo "installed to $ROOT (service NOT started)"
