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
| 🧠 **A VLM is the judge** | moondream2 (via Moondream's Photon/kestrel engine) looks at each person and answers *yes / no / unknown*. YOLO only finds people, fast |
| 🎯 **Context, not a phone box** | Crops include 50% margin around the person, so phones on the desk, at the ear or in the lap are judged in context |
| ⏱️ **Sustained use only** | "yes" in ≥50% of answers over 3 s → alert; one "no" in between does not reset the clock; one alert per episode |
| 🛟 **Safe fallback** | A YOLO phone-near-wrist rule runs as a logged *shadow* judge and takes over automatically if the VLM service is down |
| 🖥️ **Live dashboard** | Raw go2rtc video with boxes drawn on a canvas, live VLM answer per person, incident history with judge labels |
| ⚙️ **Configurator + test bench** | Change any setting live; label real snapshots; run prompt / margin / resolution variants and compare accuracy, false alarms, misses and latency; apply the winner in one click |
| 📲 **Telegram with feedback** | Annotated photo, ✅ Correct / ❌ False alarm buttons, "resolved" message with the total duration |

## 🏗️ Architecture

```mermaid
flowchart LR
    CAM["📷 Xiaomi C302<br/>office2 · 2K HEVC 20 fps"] -->|Xiaomi P2P| G2R["go2rtc<br/>RTSP :8554 · WebRTC/MSE :1984"]

    subgraph DS["🟩 phonewatch-ds container (DeepStream 9.1)"]
        direction TB
        SRC["nvurisrcbin · NVDEC<br/>keeps every 10th frame → 2 fps"]
        DET["nvinfer · YOLO26s @960<br/>person only"]
        TRK["nvtracker · NvDCF<br/>stable person IDs"]
        HINT["YOLO26s @640 on person crops (phone)<br/>+ YOLO26s-pose → wrist rule<br/><i>hint + shadow / fallback judge</i>"]
        PROBE["🐍 probe<br/>scheduler → crop (+50%, 756 px)"]
        TIMER["3 s timer on VLM answers"]
        SRC --> DET --> TRK --> HINT --> PROBE
    end

    subgraph VLM["vlm-service (systemd, own venv)"]
        MD["moondream2 · kestrel/Photon<br/>POST /check → yes / no / unknown"]
    end

    G2R -->|RTSP| SRC
    PROBE -->|"1 crop at a time<br/>HTTP 127.0.0.1:8765"| MD
    MD -->|verdict| TIMER
    TIMER -->|alert| TG["📲 Telegram"]
    TIMER --> DB[("SQLite + event JPEGs")]
    PROBE -->|boxes + state · WebSocket| UI["🖥️ Dashboard :8020<br/>+ ⚙️ Configurator /settings"]
    G2R -->|raw video| UI
```

### How one person becomes an alert

1. **Find people** (2 fps). YOLO26s @960 detects persons; NvDCF gives each one a stable ID.
2. **Schedule.** Every person is due a VLM check every `cold_s` (1 s). People with a YOLO phone hint or a recent *yes/unknown* go first. Only **one** request is in flight, so answers never wait in line or mix people.
3. **Crop.** Person box + 50% margin, cut from the full 2K frame, scaled to 756 px (small far people are enlarged).
4. **Ask.** moondream2: *"Is this person using a mobile phone right now? Answer with one word: yes, no, or unknown."*
5. **Decide over time.** `yes` / `no` feed a per-person timer; `unknown` counts as neither and triggers a sooner re-check.

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> IN_HAND: VLM says yes (≥50% of answers in 2 s)
    IN_HAND --> IDLE: no yes for 2.5 s
    IN_HAND --> USAGE: 3 s continuous → 🚨 Telegram alert
    USAGE --> USAGE: gaps under 6 s are bridged (no re-alert)
    USAGE --> IDLE: no yes for 6 s → ✅ "resolved" message
```

## ⚙️ Configurator & test bench (`/settings`)

- **Live settings:** judge (vlm / yolo), prompt, max tokens, crop margin, crop size, check intervals, requests in flight, timer rules, Telegram on/off, pipeline fps. Saved to `data/settings.json` (overrides `config.yaml`), applied without a restart; pipeline-level settings offer a one-click restart.
- **Test bench:** 📸 snapshot the people currently on camera, label each *Phone / No phone*, run any variant (prompt × margin × size × tokens) over all items and compare **accuracy, precision, recall, false alarms, misses, unknowns and median latency** against your labels. **Apply live** copies the winning variant into production. Live VLM checks pause during a run so timings are clean.

## 🏷️ Training data (collected automatically)

- Every VLM check can store **the exact crop the VLM judged** + its answer, prompt, margin and size
  (`data/samples/<day>/`, table `samples`). Kept: all *yes* / *unknown*, 8% of *no*, max one crop per person per 10 s
  unless the answer changed. Only unlabelled crops are ever purged (60 days / 20 GB).
- **✅ / ❌ feedback** (Telegram or the dashboard incident dialog) labels that incident's crops: ✅ → its *yes/unknown*
  crops = phone, ❌ → all its crops = no phone. Hand labels are never overwritten.
- **Label queue** (Configurator → *Label queue*): most informative first, keys **Y / N / U**, live agreement between the
  VLM and your labels, **⬇ Export** → `tar.gz` with `yes/`, `no/` and `manifest.csv` (includes `day`: split train/test by day).
- File names end in the **VLM's** verdict, not the label; labels live only in the database (and the export folders).

## 📊 Measured (RTX 5060 8 GB, office2 only)

| | |
|---|---|
| DeepStream pipeline | 2.0 fps by design (decoder drops 9 of 10 frames); container CPU ~19% |
| YOLO26s @960, batch 2, FP16 | 4.3 ms |
| YOLO26s phone on person crops @640 | 3.9 ms for 4 crops |
| YOLO26s-pose @640, batch 2 | 2.1 ms |
| moondream2 check, 378 px crop (one tile) | **~130 ms** (clean, bench) |
| moondream2 check, 756 px crop (several tiles) | ~480 ms → ~2 checks/s in total |
| VRAM | ~2 GB DeepStream + ~4.7 GB vlm-service |

Findings that shaped the design (all measured on this office): full-frame YOLO misses phones on people < 250 px tall (0/11), person crops fix it; YOLO26m is *worse* than YOLO26s here; crop margin changes the VLM's answers far more than resolution; moondream2 answers are fully repeatable (40/40 at temperature 0).

## 📁 Project layout

```
PHONEWATCH_DS/
├── app/
│   ├── main.py        # DeepStream pipeline, probe, scheduler hook-up, snapshots, events, watchdog
│   ├── vlm.py         # Scheduler (who to check next) + VlmClient (non-blocking HTTP to vlm-service)
│   ├── logic.py       # pose decode, phone-in-hand, phone ownership, 3 s state machine, ID hand-over
│   ├── settings.py    # Configurator schema, validation, overrides in data/settings.json
│   ├── bench.py       # test bench: labelled items, variant runs, metrics
│   ├── samples.py     # training-data capture, feedback label propagation, label queue, export
│   ├── server.py      # FastAPI: dashboard, Configurator, REST, WebSocket hub, /api/trace
│   ├── telegram.py    # Bot API sender + feedback/command poller
│   └── store.py       # SQLite event log (judge column: vlm / yolo shadow)
├── vlm/
│   ├── vlm_service.py      # moondream2 on kestrel/Photon, POST /check
│   └── vlm-service.service # systemd user unit
├── models/            # nvinfer configs: person det, phone-on-crop, pose
├── ui/index.html      # live dashboard      ui/settings.html  # Configurator + test bench
├── docker/Dockerfile  # DeepStream 9.1 + pyds + web deps
├── scripts/           # model export, engine build, run
├── tests/             # 32 unit tests
└── config.yaml        # baseline settings (UI overrides live in data/settings.json)
```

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

Dashboard `http://<host>:8020` · Configurator `/settings` · Health `/health` · Trace one frame `/api/trace`

## 🧪 Tests

```bash
pip install numpy pytest httpx pyyaml opencv-python-headless && python -m pytest -q tests
```

32 tests: coordinate mapping, pose NMS, phone-in-hand geometry, one-phone-one-owner, tracker ID hand-over, the 3 s
timer (threshold, bridging, flicker, one alert per episode, regressions), the VLM scheduler (priority, in-flight,
unknown), settings validation/persistence, bench metrics, and the sample keep policy / feedback propagation / export.

## 🔒 Privacy & security

- Only incident frames and bench snapshots are stored; no continuous recording. Event images: 30-day retention.
- `.env`, `data/` (database, images, bench, settings), engines and weights are git-ignored.
- HTTP request logging is disabled and `/health` scrubs the Telegram token.
- go2rtc, the dashboard and the Configurator have **no authentication**: keep them on the LAN / VPN, or put them behind an authenticating reverse proxy. Employee monitoring is regulated in many countries; inform staff as local law requires.

## 🗺️ Roadmap

- [ ] Pick the prompt / margin / size from the labelled test bench (in progress)
- [ ] Swap the phone hint to a YOLO26s fine-tuned on FPI-Det (surveillance-view phones) if it wins on office2 crops
- [ ] A trigger that does not depend on YOLO (e.g. head down toward hands/desk) so the VLM also sees missed cases
- [ ] Re-enable more cameras once office2 is accurate; authentication on the dashboard
