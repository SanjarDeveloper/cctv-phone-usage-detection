#!/bin/bash
# Start (or replace) the production container. Code is mounted, so edits only need `docker restart phonewatch-ds`.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
docker rm -f phonewatch-ds 2>/dev/null
docker run -d --name phonewatch-ds --restart unless-stopped --gpus all --network host \
  --env-file "$ROOT/.env" -v "$ROOT":/app -w /app --log-opt max-size=20m --log-opt max-file=3 \
  phonewatch-ds:1 python3 -m app.main
