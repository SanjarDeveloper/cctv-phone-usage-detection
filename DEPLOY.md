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

## Numenor Assistant + analytics (branch `assistant`) — deploy / rollback

Nothing here needs a new image: Python/JS only (pydantic, httpx, zoneinfo+tzdata already in `phonewatch-ds:1`).

**Before deploying**
1. `cd /media/egox/42/PHONEWATCH_DS && tar czf backup_pre_assistant_$(date +%Y%m%d_%H%M).tgz app ui config.yaml scripts`
2. Consistent DB backup (safe while running):
   `python3 -c "import sqlite3;s=sqlite3.connect('file:data/phonewatch_ds.db?mode=ro',uri=True);d=sqlite3.connect('data/phonewatch_ds.pre_assistant.db');s.backup(d)"`

**Deploy**: extract the release over the project dir (keeps `.env`, `data/`, `data/settings.json`), then
`docker restart phonewatch-ds`. On start the schema migration is additive (new tables + two nullable
columns `events.use_status`, `events.session`), measured 34 ms on a copy of the production DB; incidents
left open by earlier restarts are marked `interrupted`. New file: `data/assistant.db` (conversations/audit).

**Verify**: `curl -s 127.0.0.1:8020/healthz`; `docker logs phonewatch-ds | grep -i analytics` (no errors);
after 1 min `sqlite3 data/phonewatch_ds.db "select camera,kind,state,count(*) from coverage group by 1,2,3"`.

**Rollback**: restore the code tarball and `docker restart phonewatch-ds`. The old code ignores the new
tables/columns, so the DB does not need restoring and **analytics collected so far are preserved**
(they resume if the Assistant is redeployed). Only restore `phonewatch_ds.pre_assistant.db` if the DB
itself is suspected (that discards incidents recorded after the backup).
To disable only the chat: `assistant.enabled: false` in `config.yaml` + restart (analytics keep collecting).

**Enabling a language model (needs an approved external-data policy first)**
```yaml
assistant:
  provider:
    name: openai_compatible
    base_url: "https://<endpoint>/v1"      # any /chat/completions API
    model: "<model>"
    api_key_env: NUMENOR_ASSISTANT_API_KEY # put the key in .env, never in config.yaml
    approved: true                         # false/absent = the provider is never called
```
Until then the Assistant uses the local rules matcher and is labelled "Basic question matching (no AI model)".

**Dev / review server (synthetic data only, 127.0.0.1)**: `python scripts/dev_assistant.py --port 8031`,
then open `http://127.0.0.1:8031/dev/login/root` (superadmin) or `/dev/login/ops` (admin).
Benchmarks: `python scripts/bench_analytics.py`, `python scripts/bench_gil.py [--proc]`.


### Assistant review fixes (branch `assistant-fixes`) — migration notes
* `assistant.db`: new nullable column `messages.scope` (added automatically at start). Answers saved by
  the previous version have `scope = NULL` and are shown as "withheld (saved before access checks)"
  until asked again - deliberately conservative. Assistant `messages.text` is no longer written.
* Main DB: new index `ix_events_ended` on `events(ended_at)` (created at start, additive; a few seconds on
  the current DB size).
* Config (optional, defaults shown): `assistant.report_timeout_s: 30`; provider `max_waiting: 4`.
* Rollback compatibility: the previous code ignores `messages.scope` and the new index, so restoring the
  code tarball is enough; answers saved by the new code render in the old UI unchanged.
* Deploy = the same procedure as above (backup code + `pre_*` DB copy, extract, `docker restart phonewatch-ds`).
