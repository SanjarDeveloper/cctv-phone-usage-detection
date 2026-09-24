#!/bin/bash
# Isolated test instance next to production: own code copy, own DB, port 8021, mock Telegram.
#   scripts/test_container.sh up <tarball>   unpack code into $T, start mock Telegram + container
#   scripts/test_container.sh down           stop and remove the test container + mock
# Production (phonewatch-ds, port 8020, real Telegram) is not touched. Shares the GPU and vlm-service.
set -e
T=/media/egox/42/PHONEWATCH_DS_TEST
P=/media/egox/42/PHONEWATCH_DS
case "$1" in
up)
  mkdir -p $T/data
  rm -rf $T/app $T/ui $T/scripts 2>/dev/null || true    # root-owned __pycache__ may remain; tar overwrites sources
  tar xzf "$2" -C $T
  python3 - <<'EOF'
import yaml
T = "/media/egox/42/PHONEWATCH_DS_TEST"
c = yaml.safe_load(open(f"{T}/config.yaml"))
c["api"]["port"] = 8021
c["storage"].update(db="/app/data/test.db", events_dir="/app/data/events")
c["samples"]["enabled"] = False
yaml.safe_dump(c, open(f"{T}/config_test.yaml", "w"), sort_keys=False, allow_unicode=True)
EOF
  pkill -f "mock_telegram.py 8099" 2>/dev/null || true
  (cd $T/data && MOCK_LOG=$T/data/mock_telegram.jsonl MOCK_FAIL="${MOCK_FAIL:-}" \
     nohup python3 $T/scripts/mock_telegram.py 8099 > $T/data/mock.out 2>&1 &)
  docker rm -f phonewatch-ds-test >/dev/null 2>&1 || true
  docker run -d --name phonewatch-ds-test --gpus all --network host --shm-size 64m \
    -v $T:/app -v $P/models:/app/models:ro -w /app \
    -e TELEGRAM_BOT_TOKEN=TEST -e TELEGRAM_CHAT_ID=1 -e TELEGRAM_EXTRA_CHAT_IDS=2 \
    -e TELEGRAM_API_BASE=http://127.0.0.1:8099 \
    -e PW_CONFIG=/app/config_test.yaml -e PW_SETTINGS=/app/data/settings.json \
    phonewatch-ds:1 python3 -m app.main >/dev/null
  echo "test container up on :8021"
  ;;
down)
  docker rm -f phonewatch-ds-test >/dev/null 2>&1 || true
  pkill -f "mock_telegram.py 8099" 2>/dev/null || true
  echo "test container removed"
  ;;
esac
