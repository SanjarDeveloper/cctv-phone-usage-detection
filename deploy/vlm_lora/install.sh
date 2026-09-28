#!/usr/bin/env bash
# Install the LoRA verifier NEXT TO the running kestrel service (nothing running is touched).
#   bash install.sh <dir with vlm_service_lora.py, vlm-lora.service, adapter/>
set -euo pipefail
SRC=$(cd "$1" && pwd); D=/media/egox/42/VLM_LORA
export UV_CACHE_DIR=/media/egox/42/uv_cache HF_HOME=$D/hf_home         # /home is full: caches on the data disk
mkdir -p "$D/adapter" "$HF_HOME"
cp "$SRC/vlm_service_lora.py" "$SRC/vlm-lora.service" "$D/"
cp "$SRC/adapter/adapter_model.safetensors" "$SRC/adapter/adapter_config.json" "$D/adapter/"
cp /media/egox/42/VLM_TEST/warmup.jpg "$D/"
PY=$(ls -d /home/egox/.local/share/uv/python/cpython-3.12*/bin/python3.12 | head -1)
[ -x "$D/.venv/bin/python" ] || ~/.local/bin/uv venv --python "$PY" "$D/.venv"
~/.local/bin/uv pip install --python "$D/.venv/bin/python" --index-url https://download.pytorch.org/whl/cu128 \
    torch==2.11.0 torchvision==0.26.0
~/.local/bin/uv pip install --python "$D/.venv/bin/python" transformers==4.44.2 peft==0.21.0 einops==0.8.2 \
    pillow==12.3.0 aiohttp==3.14.3 accelerate
"$D/.venv/bin/python" - <<'PY'
from huggingface_hub import hf_hub_download, snapshot_download
snapshot_download("vikhyatk/moondream2", revision="92d3d73b6fd61ab84d9fe093a9c7fd8c04bf2c0d")
PY
sha256sum "$HF_HOME"/hub/models--vikhyatk--moondream2/snapshots/92d3d73b6fd61ab84d9fe093a9c7fd8c04bf2c0d/model.safetensors \
          "$D/adapter/adapter_model.safetensors"
echo "installed in $D (not started)"
