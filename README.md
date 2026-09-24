<div align="center">

# 📵 PhoneWatch-DS

**Real-time phone-usage detection on office CCTV: DeepStream finds the people, a vision-language model decides.**

Detects a person using a phone for more than **3 seconds**, sends a **Telegram alert** with a photo and shows
it on a **live web dashboard**. A built-in **Configurator + test bench** lets you tune the prompt, crop and
timing against your own labelled examples. Everything runs locally on one GPU.

![DeepStream](https://img.shields.io/badge/NVIDIA-DeepStream%209.1-76B900?logo=nvidia&logoColor=white)
![TensorRT](https://img.shields.io/badge/TensorRT-FP16-76B900?logo=nvidia&logoColor=white)
![YOLO26](https://img.shields.io/badge/Ultralytics-YOLO26s%20%2B%20Pose-111F68)
![Moondream](https://img.shields.io/badge/VLM-moondream2%20on%20Photon-8A2BE2)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-WebSocket-009688?logo=fastapi&logoColor=white)
![go2rtc](https://img.shields.io/badge/go2rtc-RTSP%20%2F%20WebRTC-2F80ED)

</div>

---

## ✨ Highlights

| | |
|---|---|
| 🎯 **Right person, right phone** | Every phone detection keeps its DeepStream *parent* (the person crop it came from). Duplicates from overlapping crops are merged; each phone goes to at most one person; unclear ownership = nobody is credited. Wrists are supporting evidence; no pose = *uncertain*, never "not using" |
| 🧠 **A VLM verifies** | moondream2 (Photon/kestrel) answers a strict *yes / no* about the target person. Anything else is *uncertain* |
| ⏱️ **3 s of supported use** | One authoritative episode manager: only gaps between consecutive *yes* answers count (each ≤ 1.2 s); *uncertain* pauses; one isolated *no* per 3 s is debounced (never credited); sustained *no* resets. Supported use and elapsed span are reported separately |
| 📵 **Pilot coverage** | **Screen use only. Phone calls are not detected** (shown on the dashboard and in every alert) |
| 🪪 **No wrong-person carry-over** | Tracks are (camera, session, tracker id, generation); late answers for expired / reused ids are rejected; a timer moves to a new tracker id only if the two were never visible together and the match is unique |
| 🚦 **Fair, bounded verification** | One scheduler for all cameras: candidates close to confirmation first, a reserved share for new candidates and periodic discovery; newest crop replaces older ones; stale work dropped; circuit breaker on failures |
| 📨 **Reliable Telegram** | SQLite outbox, delivery state per recipient, alerts before "resolved", backoff + `retry_after`, survives restarts, overload is explicit (never silently dropped). At-least-once, not exactly-once |
| 🖥️ **Live dashboard** | Raw go2rtc video + boxes at the tracking rate (~10/s), stale boxes expire, separate health for video / detection / verification / episodes / Telegram |

## 🏗️ Architecture

```mermaid
flowchart LR
    CAM["📷 Xiaomi C302 x2<br/>2K HEVC 20 fps"] -->|Xiaomi P2P| G2R["go2rtc<br/>RTSP :8554 · WebRTC/MSE :1984"]
    subgraph DS["🟩 phonewatch-ds (DeepStream 9.1)"]
        direction TB
        SRC["nvurisrcbin · NVDEC<br/>every 2nd frame → 10 fps"]
        DET["YOLO26s @960 person"] --> TRK["NvDCF tracker"]
        TRK --> PH["FPI YOLO26s @640 on each person crop<br/>(phone, parent = person)"]
        PH --> POSE["YOLO26s-pose @640 (every 2nd frame)"]
        POSE --> PROBE["🐍 probe (video thread, ~0.1 ms)<br/>association · sightings · crop copy · overlay"]
        SRC --> DET
    end
    PROBE -->|"crop pixels<br/>bounded pending"| VER["Verifier threads<br/>JPEG + POST /check<br/>circuit breaker"]
    VER -->|"yes / no / uncertain"| MD["vlm-service<br/>moondream2 :8765"]
    VER -->|answers| EPM["EpisodeManager<br/>(one authority)"]
    PROBE -->|"detector rule<br/>(shadow)"| FPI["EpisodeManager<br/>detector shadow"]
    EPM -->|alert / end| EV["events worker<br/>SQLite · JPEG"]
    EV --> OB[("outbox<br/>per recipient")] --> TG["📲 Telegram"]
    PROBE -->|"boxes + state, every frame"| UI["🖥️ :8020"]
    G2R -->|raw video| UI
```

### From a person to an alert

1. **Track** (10 fps). YOLO26s finds people, NvDCF keeps a temporary id (not an employee identity).
2. **Associate.** Phones found on a person's crop belong to that person (`app/association.py`).
3. **Schedule** (`app/vlm.py`). *confirm* (open episode, every 0.4 s) › *new* (phone attributed: immediately) ›
   *far* (phone far from visible wrists, every 1.5 s) › *discovery* (no phone seen, every 6 s). Every 3rd request
   goes to the oldest non-confirm job. One request in flight (the service is sequential; more only queues).
4. **Verify.** Person box + 50 % margin from the 2K frame, 756 px, prompt
   *"Is the person holding a mobile phone in their hand AND looking at its screen? Answer yes or no."*
5. **Decide** (`app/episodes.py`, exact semantics in its docstring). Alert when ≥ 3 s of *supported* use has
   accrued, decided on the fresh *yes* that crossed the threshold. This is accumulated supported evidence with a
   continuity rule (pauses for *uncertain*, a one-answer negative debounce), not proof of uninterrupted use:
   alerts and incidents report both supported use and the elapsed span. `python scripts/episode_scenarios.py`
   prints timestamped traces for continuous use, alternating yes/no, occlusion, a misread *no*, sustained *no*,
   missing evidence and a late answer.

```mermaid
stateDiagram-v2
    [*] --> CANDIDATE: first yes
    CANDIDATE --> CANDIDATE: yes after yes → support += min(gap, 1.2 s)<br/>uncertain → pause · 1 isolated no → debounced
    CANDIDATE --> [*]: 2 no in a row, 2 no within 3 s, or no yes for 2.5 s
    CANDIDATE --> ACTIVE: credit ≥ 3 s → 🚨 alert
    ACTIVE --> ACTIVE: pauses < 6 s = same episode (active use counts credited time only)
    ACTIVE --> [*]: no yes for 6 s → ✅ resolved (confirmed use X s within the window)
```

**Verifier down:** `judge.outage_policy: hold` (pilot setting) → no alerts, the dashboard shows a red banner;
`unverified` → the detector rule may alert, every message labelled **UNVERIFIED**. Never a silent fallback.

**Overload:** beyond `alerting.max_alerts_per_hour` (60) alerts **are still not sent** to Telegram. They are stored
as *suppressed* (persistent, shown as "overload: not sent", never counted as delivered) and each chat gets one
notice per hour.

**Restart:** episode state is in memory. Someone still using a phone across a restart starts a new 3 s window and
can receive **one** new alert (accepted for the pilot).

## 📊 Measured (RTX 5060 8 GB; 2026-09-24, isolated test container running NEXT TO the old production pipeline)

All figures below come from a GPU shared with the old production pipeline and vlm-service; they describe that
combined workload, not the new pipeline alone.

| | |
|---|---|
| Tracking / overlay rate | 10 fps per camera (2 cameras), frame age mux→probe p50 81 ms, p90 112 ms |
| Probe cost | p50 0.1 ms, p99 ~5 ms per frame (no JPEG / HTTP / disk on the video thread) |
| Verifier round trip (756 px) | p50 343 ms, p90 644 ms (365 requests) |
| Threshold crossing → alert decision | **two observations: 300 ms and 724 ms** (too few for any percentile or target claim) |
| Decision → DB row / → outbox | 28 ms / 30 ms; mock Telegram ack +6 ms (real Telegram not measured) |
| 5 / 10 cameras | **shared-GPU stress tests only**: 5 cams → GPU 99 %, 8.5–10.5 fps, verifier RTT 1.1 s; 10 cams → tracker out of GPU memory. Capacity of the new pipeline alone is **not measured** |
| Person / pose engines | static batch 2 (N cameras → ⌈N/2⌉ inferences per batch); phone engine dynamic 1–16 |

**VLM crop evaluation.** Labels are manual reviews, never model output. Crop precision is NOT alert (episode)
precision; episode accuracy is unmeasured.

*Development set* (used to CHOOSE the prompt, so not an independent validation): 374 crops, 187 phone / 187 not,
378 px, day 09-23:

| Prompt / crop | False yes | Missed | Precision | Recall |
|---|---|---|---|---|
| **yes/no "hand + looking at its screen", 50 % margin (used)** | **45** | **9** | **0.80** | **0.95** |
| same, 30 % / 20 % margin | 52 / 51 | 11 / 17 | 0.77 | 0.94 / 0.91 |
| same + red box around the target | 71 | 5 | 0.72 | 0.97 |
| yes/no "screen **or at the ear**" | 58 | 53 | 0.70 | 0.72 |
| 4 labels screen_use / phone_call / not_using / uncertain | 147–184 | 0–3 | 0.50–0.56 | 0.97 |

moondream2 does not follow the 4-label format (it answers *phone_call* for most people), so the strict yes/no
equivalent is used. Its `query` API takes one image; multi-image is not exposed and not used.

*Deployed configuration* (yes/no screen prompt, 50 % margin, **756 px**) on 154 reviewed crops captured at exactly
that setting (09-24, not used for prompt selection; 16 phone / 12 no-phone tracks): **TP 112, FP 33, FN 0, TN 9,
uncertain 0**. The crops were kept by the sampler (all VLM *yes*, 8 % of *no*), so the negatives are mostly hard
cases the VLM already got wrong: specificity cannot be estimated from it, and on those hard negatives the verifier
alone says *yes* to most. The 3 s rule is the only extra protection and its effect is unmeasured.

## ⚙️ Configurator (`/settings`)

Live settings (verifier, episode rule, alerts, training data), the test bench and the label queue. **Viewing is
open; changing settings, restarting, bench runs, labelling and export need the admin token** (`PW_ADMIN_TOKEN`, or
generated once into `data/admin_token`; the page asks for it and keeps it in that browser). Bench runs share the
verifier at the lowest priority and never pause production.

## 🏷️ Training data (collected automatically)

Every kept verifier crop is stored with its answer (`data/samples/<day>/`, table `samples`); ✅/❌ feedback labels an
incident's crops; the Label queue and the export (`yes/`, `no/`, `manifest.csv` with `day` for by-day splits) are
unchanged.

## 📁 Project layout

```
app/
  main.py         pipeline, probe, results thread, events worker, health, per-camera watchdog
  association.py  phone -> person (parent metadata, clustering, wrists as support)
  episodes.py     EpisodeManager: identities, evidence, 3 s rule, handover, alert policy
  vlm.py          Verifier: global scheduler, bounded pending, dispatcher, breaker, strict parser
  telegram.py     outbox sender (per recipient), feedback poller
  store.py        SQLite events + outbox
  logic.py        pose decoding, pose<->person matching
  settings.py · bench.py · samples.py · server.py
ui/index.html · ui/settings.html
scripts/test_container.sh   isolated test instance (port 8021, mock Telegram)
scripts/mock_telegram.py    local Bot API stand-in with fault injection
tests/                      89 unit tests
```

## 🧪 Tests

```bash
pip install numpy pytest httpx pyyaml opencv-python-headless && python -m pytest -q tests
```

89 tests, including regressions for: wrong-person phone assignment, duplicate detections from overlapping crops,
missing pose, co-visible and ambiguous handovers, intermittent yes/no evidence, a single stale *yes*, stale-generation
and out-of-order answers, verifier failure / circuit breaker, verifier outage policy, bounded pending work and stale
crops, bench never pre-empting production, Telegram per-recipient state, `retry_after`, bounded retries, permanent
errors, ambiguous timeouts, restart recovery and explicit overload. Telegram is always mocked in tests.

## 🔒 Privacy & security

- Only incident frames, verifier crops (training data) and bench snapshots are stored; no continuous recording.
- `.env`, `data/` (database, images, admin token, settings) and engines are git-ignored; `/health` scrubs the bot token.
- Viewing endpoints and go2rtc have no authentication: keep them on the LAN / VPN. Tracker ids are temporary and are
  not employee identities. Employee monitoring is regulated in many countries; inform staff as local law requires.

## 🚀 Deployment

**Requirements:** NVIDIA GPU with driver ≥ 595, Docker + NVIDIA Container Toolkit, go2rtc serving the cameras,
Python 3.12 + `uv` for the VLM service.

```bash
# 1. DeepStream image
docker build -t phonewatch-ds:1 docker/

# 2. models: ONNX export (Ultralytics), YOLO parser, TensorRT engines
bash scripts/export_models.sh          # yolo26s.onnx, yolo26s-pose.onnx
bash scripts/build_engines.sh          # parser .so + person@960, phone-crop@640 (b1-16), pose@640

# 3. VLM service (host, own venv; CUDA 12.8 torch for Blackwell)
uv venv .venv-vlm --python 3.12
uv pip install --python .venv-vlm/bin/python torch --index-url https://download.pytorch.org/whl/cu128
uv pip install --python .venv-vlm/bin/python kestrel aiohttp httpx opencv-python-headless
#    edit paths in vlm/vlm-service.service, then:
ln -s "$PWD/vlm/vlm-service.service" ~/.config/systemd/user/ && systemctl --user enable --now vlm-service

# 4. secrets
cp .env.example .env                   # TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

# 5. run
bash scripts/run.sh
```

Dashboard `http://<host>:8020` · Configurator `/settings` · Health `/health` (per-stage status + latency percentiles)

Upgrading a running installation: see [DEPLOY.md](DEPLOY.md) (backup, deploy, verify, rollback).

## 🗺️ Roadmap

- [ ] Episode-level ground truth: label complete clips (calls, screen use, desk phones, typing, face touching,
      occlusion, several users) on more days; report episode precision/recall and false alerts per camera-hour
- [ ] Phone-call coverage: the yes/no screen prompt is not evaluated on calls (almost no labelled calls)
- [ ] Controlled capacity test of the new pipeline ALONE (production stopped, recorded input) before any
      camera is added; rebuild person/pose engines with batch = cameras
