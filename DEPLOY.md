# Deploying v10 (episode manager, verifier scheduler, Telegram outbox) on egox

Production: container `phonewatch-ds` (project mounted at `/app` from `/media/egox/42/PHONEWATCH_DS`), port 8020,
`vlm-service` (moondream2) unchanged. The package `pwds_v10.tgz` contains `app/ ui/ scripts/ config.yaml` only.

## What changes for the running system

| | before | after |
|---|---|---|
| Tracking / overlay | 2 fps, boxes every 4th frame | 10 fps, boxes every frame (timestamped, expire after 1 s) |
| Who alerts | VLM timer + YOLO timer (fallback alerts looked identical) | one episode manager; verifier down = alerts **held** + red banner |
| VLM prompt / parsing | yes/no, loose parsing ("phone" in any answer = yes) | same yes/no question, strict parsing |
| Coverage | — | **screen use only; phone calls not detected** (stated on the dashboard and in each alert) |
| 3 s rule | ratio window | supported use between consecutive yes answers, uncertain pauses, 1-answer negative debounce |
| Telegram | in-memory queue, "delivered" if any chat got it, silent hourly cap | SQLite outbox per chat, retries, `retry_after`; >60/hour still NOT sent but stored + shown as suppressed |
| Settings / restart / bench | open | need the admin token (`data/admin_token`) |
| Database | — | additive only: new `events` columns + `outbox` table (old code ignores them) |

Obsolete overrides in `data/settings.json` (`judge.cold_s`, `judge.gate`) are ignored by the new code.
`office1` stays view-only (`alerts: false`, `vlm: false`); no camera is added.

## Expected interruption

`docker restart phonewatch-ds`: detection and alerts pause for **~20–40 s** (pipeline + TensorRT engines load).
The dashboard video keeps playing (it comes straight from go2rtc). Episodes in progress are not persisted: a person
still using a phone after the restart starts a new 3 s window and can get **one** new alert.

## Deploy

```bash
D=/media/egox/42/PHONEWATCH_DS; cd $D
TS=$(date +%Y%m%d_%H%M)
# 1. backup: code, nvinfer configs, config, live overrides + a consistent DB copy
tar czf backup_v10_$TS.tgz --exclude=__pycache__ app ui models/*.txt config.yaml data/settings.json
docker exec phonewatch-ds python3 -c "import sqlite3; s=sqlite3.connect('/app/data/phonewatch_ds.db'); \
  d=sqlite3.connect('/app/data/phonewatch_ds.pre_v10.db'); s.backup(d); d.close()"
# 2. new code
tar xzf /media/egox/42/DS_TEST/pwds_v10.tgz -C $D
docker restart phonewatch-ds
# 3. verify (after ~40 s)
curl -s 127.0.0.1:8020/health | python3 -m json.tool | head -40   # status ok, 10 fps, verification ok
docker logs --since 2m phonewatch-ds 2>&1 | grep -E "first frame|PLAYING|Traceback|ERROR" | grep -v GStreamer
docker exec phonewatch-ds cat /app/data/admin_token                # token for the Configurator
```

## Rollback

```bash
D=/media/egox/42/PHONEWATCH_DS; cd $D
docker stop phonewatch-ds
tar xzf backup_v10_<TS>.tgz            # overwrites app/ ui/ models/*.txt config.yaml data/settings.json
docker start phonewatch-ds             # (new-only modules left in app/ are not imported by v9)
```

The database does not need restoring: tested on a consistent copy of the production DB, migrated by the new code,
then exercised with the v9 store / samples code (every call the old app makes) with integrity_check ok.
Alerts still pending in the new outbox at rollback time are NOT sent by the old code. A full DB
rollback, if ever wanted: stop the container, copy `data/phonewatch_ds.pre_v10.db` over `data/phonewatch_ds.db`
(and remove its `-wal` / `-shm` files), start it.

## Isolated testing (does not touch production)

```bash
bash scripts/test_container.sh up <package.tgz>   # port 8021, own DB, mock Telegram on 127.0.0.1:8099
bash scripts/test_container.sh down
```

## Public access: Cloudflare quick tunnel (primary) + Tailscale Funnel (backup)
- `numenor-tunnel.service` (system unit, runs `scripts/cf_tunnel.sh` as egox) opens a free trycloudflare.com
  tunnel to 127.0.0.1:8020. Its URL changes whenever cloudflared restarts (reboot/crash); the script writes it to
  `data/tunnel_url` and restarts phonewatch-ds, which then uses it as `public_url` (Telegram Open/menu button).
  Current URL: `cat data/tunnel_url`. ~80-120 Mbit/s vs ~3 Mbit/s over Funnel.
- The configured Funnel URL (`public_url` in config.yaml) keeps working as `public_url_alt`.
- Remove: `sudo systemctl disable --now numenor-tunnel && rm data/tunnel_url && docker restart phonewatch-ds`.
