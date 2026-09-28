#!/usr/bin/env bash
# Switch the phone verifier to the LoRA model, with automatic rollback to the kestrel service.
#   bash switch.sh            (the kestrel unit/script/venv/model are left in place; only the running service changes)
set -uo pipefail
BK=/media/egox/42/DS_TEST/backup_vlm_$(date +%Y%m%d_%H%M%S); mkdir -p "$BK"
cp /media/egox/42/VLM_TEST/vlm_service.py "$BK/"; systemctl --user cat vlm-service > "$BK/vlm-service.unit.txt"
readlink -f ~/.config/systemd/user/vlm-service.service > "$BK/unit_path" 2>/dev/null || true
curl -s -m5 http://127.0.0.1:8765/health > "$BK/kestrel_health_before.json"
echo "$BK" > /media/egox/42/DS_TEST/vlm_backup_latest
echo "backup: $BK"
rollback() {
  echo "ROLLBACK: $1"
  systemctl --user disable --now vlm-lora 2>/dev/null; systemctl --user enable vlm-service 2>/dev/null; systemctl --user start vlm-service
  for i in $(seq 1 60); do curl -s -m2 http://127.0.0.1:8765/health | grep -q '"ok": true' && break; sleep 5; done
  curl -s -m5 http://127.0.0.1:8765/health | head -c 200; echo; exit 1
}
ln -sf /media/egox/42/VLM_LORA/vlm-lora.service ~/.config/systemd/user/vlm-lora.service
systemctl --user daemon-reload
systemctl --user disable --now vlm-service 2>/dev/null  # frees ~4.7 GB of GPU memory; not started at boot
systemctl --user enable vlm-lora                        # survives a reboot (missed on 2026-09-26)
systemctl --user start vlm-lora
ok=0; for i in $(seq 1 60); do curl -s -m2 http://127.0.0.1:8765/health | grep -q '"ok": true' && { ok=1; break; }; sleep 5; done
[ $ok = 1 ] || rollback "vlm-lora did not become healthy in 5 min"
curl -s -m5 http://127.0.0.1:8765/health; echo
sleep 90                                               # live traffic from the detection pipeline
H=$(curl -s -m5 http://127.0.0.1:8765/health)
python3 - "$H" <<'PY' || rollback "health gate failed after 90 s of live traffic"
import json, sys
h = json.loads(sys.argv[1])
print("gate:", {k: h.get(k) for k in ("calls", "errors", "ms_median", "ms_p90", "yes_rate", "unknown_rate")})
bad = h["errors"] > max(2, 0.05 * max(1, h["calls"])) or (h["ms_p90"] or 0) > 1500 or (h.get("unknown_rate") or 0) > 0.2
sys.exit(1 if bad else 0)
PY
echo "SWITCHED to vlm-lora (kestrel stopped, not removed; bash rollback_vlm.sh to return)"
