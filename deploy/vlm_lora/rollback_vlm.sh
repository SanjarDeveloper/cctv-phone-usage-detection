#!/usr/bin/env bash
# Return the phone verifier to the kestrel moondream2 service (the previous production model).
set -uo pipefail
systemctl --user disable --now vlm-lora 2>/dev/null     # also off at boot
systemctl --user enable vlm-service 2>/dev/null        # kestrel starts again after a reboot
systemctl --user start vlm-service
for i in $(seq 1 60); do curl -s -m2 http://127.0.0.1:8765/health | grep -q '"ok": true' && break; sleep 5; done
curl -s -m5 http://127.0.0.1:8765/health | head -c 250; echo
