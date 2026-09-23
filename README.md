<div align="center">

# 📵 PhoneWatch-DS

**Real-time phone-usage detection on office CCTV, built on NVIDIA DeepStream.**

Detects a person using a phone for more than **3 seconds**, sends a **Telegram alert** with a photo and shows
the result on a **live web dashboard**. All processing stays on one GPU.

![DeepStream](https://img.shields.io/badge/NVIDIA-DeepStream%209.1-76B900?logo=nvidia&logoColor=white)
![TensorRT](https://img.shields.io/badge/TensorRT-FP16-76B900?logo=nvidia&logoColor=white)
![YOLO11](https://img.shields.io/badge/Ultralytics-YOLO11s%20%2B%20Pose-111F68)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-WebSocket-009688?logo=fastapi&logoColor=white)
![go2rtc](https://img.shields.io/badge/go2rtc-RTSP%20%2F%20WebRTC-2F80ED)

</div>

---

## ✨ Highlights

| | |
|---|---|
| ⚡ **Real time** | 20 fps per 2K camera (the camera maximum), about 3 s from phone pick-up to Telegram alert |
| 🎯 **Phone *in hand*, not phone *in view*** | A phone must be within 1.2 shoulder-widths of a detected wrist, so phones lying on desks are ignored |
| ⏱️ **Sustained use only** | Alerts after 3 s of continuous use; brief occlusions are bridged; one alert per episode |
| 📲 **Telegram with feedback** | Annotated photo, ✅ Correct / ❌ False alarm buttons, "resolved" message with total duration |
| 🖥️ **Live dashboard** | Boxes drawn into the video (never out of sync), live "Right now" panel, incident history |
| 📈 **Scales on one GPU** | NVDEC decode, cameras batched into one TensorRT pass. 2 cameras use 27% of an RTX 5060 |

## 🏗️ Architecture

```mermaid
flowchart LR
    subgraph CAMS["📷 Cameras"]
        C1["Xiaomi C302<br/>office2 · 2K HEVC"]
        C2["Xiaomi C302<br/>office1 · 2K HEVC"]
    end

    subgraph G2R["go2rtc (gateway)"]
        IN["cam2_2k / c302_2k<br/>RTSP :8554"]
        OUT["*_detect streams<br/>H.264 720p"]
        WEB["WebRTC / MSE<br/>:1984"]
    end

    subgraph DS["🟩 DeepStream container · one GPU"]
        direction TB
        SRC["nvurisrcbin ×N<br/>NVDEC hardware decode"]
        MUX["nvstreammux<br/>batch N · 2304×1296"]
        DET["nvinfer · YOLO11s @1280<br/>person + cell phone"]
        TRK["nvtracker · NvDCF<br/>stable person IDs"]
        POSE["nvinfer · YOLO11s-pose @640<br/>raw keypoint tensor"]
        PROBE["🐍 Python probe<br/>phone near wrist → 3 s rule"]
        OSD["nvstreamdemux → nvdsosd<br/>→ NVENC H.264"]
        SRC --> MUX --> DET --> TRK --> POSE --> PROBE --> OSD
    end

    subgraph APP["Services (same process)"]
        API["FastAPI :8020<br/>REST + WebSocket"]
        TG["Telegram sender<br/>+ feedback poller"]
        DB[("SQLite<br/>events + images")]
    end

    C1 & C2 -->|Xiaomi P2P| IN
    IN -->|RTSP| SRC
    OSD -->|rtspclientsink| OUT --> WEB
    PROBE -->|events| DB
    PROBE -->|alert| TG -->|📲| USER(("Telegram"))
    PROBE -->|live state 5 Hz| API
    WEB -->|video| UI["🖥️ Web dashboard"]
    API -->|WS + REST| UI
```

### How a detection becomes an alert

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> IN_HAND: phone within 1.2 shoulder-widths of a wrist<br/>(≥50% of frames in 1 s)
    IN_HAND --> IDLE: evidence lost for more than 1.5 s
    IN_HAND --> USAGE: 3 s continuous → 🚨 Telegram alert
    USAGE --> USAGE: gaps under 6 s are bridged (no re-alert)
    USAGE --> IDLE: no phone for 6 s → ✅ "resolved" message
```

1. **Detect.** YOLO11s at 1280 px finds `person` and `cell phone`. The other 78 COCO classes are dropped in the nvinfer config. 1280 px matters because phones are small in a 2K ceiling view.
2. **Track.** NvDCF gives each person a stable ID, so the 3-second timer belongs to one person.
3. **Pose.** YOLO11s-pose runs on the full frame. Its raw tensor is decoded and non-max suppressed in Python, then matched to tracked people by IoU.
4. **Phone in hand?** The distance from each wrist to the phone box, divided by shoulder width, must be ≤ 1.2. If no wrist is visible, the answer is **no**: guessing is how phones on desks become false alarms.
5. **Over time.** A per-track state machine (`IDLE → IN_HAND → USAGE`) applies the 3 s rule, as shown above.
6. **Act.** The probe grabs the frame from GPU memory, draws the boxes, saves the JPEG, writes an SQLite row and queues the Telegram alert. The network calls happen in their own threads, so the video pipeline never waits on them.

## 📊 Measured performance

RTX 5060 (8 GB), 2 cameras at 2304×1296, 20 fps, H.265:

| Stage | Cost |
|---|---|
| NVDEC decode, 2 × 2K HEVC | 2% of the decoder |
| YOLO11s @1280, batch 2, FP16 | 7.9 ms |
| YOLO11s-pose @640, batch 2, FP16 | 1.9 ms |
| Whole pipeline | **19.9 fps per camera · GPU 27% · 2.1 GB VRAM** |

For comparison, the earlier PyTorch + VLM version reached 8.5 fps per camera with 5.2 GB of VRAM.

## 📁 Project layout

```
PHONEWATCH_DS/
├── app/
│   ├── main.py        # DeepStream pipeline, probe, snapshots, event handling
│   ├── logic.py       # pure logic: pose decode, phone-in-hand, 3 s state machine (unit-tested)
│   ├── server.py      # FastAPI: dashboard, REST, WebSocket hub
│   ├── telegram.py    # Bot API sender + feedback/command poller
│   └── store.py       # SQLite event log
├── models/
│   ├── config_det.txt # nvinfer: YOLO11s @1280, person + phone only
│   └── config_pose.txt# nvinfer: YOLO11s-pose @640, raw tensor output
├── ui/index.html      # single-file dashboard (dark, responsive)
├── docker/Dockerfile  # DeepStream 9.1 + pyds + web deps
├── scripts/           # model export, engine build, run
├── tests/             # 14 unit tests for the logic
└── config.yaml        # cameras, rules, alerting
```

## 🚀 Deployment

**Requirements:** an NVIDIA GPU with driver ≥ 595, Docker with the NVIDIA Container Toolkit, and go2rtc serving the cameras.

```bash
# 1. image
docker build -t phonewatch-ds:1 docker/

# 2. models: export ONNX (Ultralytics), fetch the YOLO parser, build TensorRT engines
bash scripts/export_models.sh          # yolo11s.onnx, yolo11s-pose.onnx
bash scripts/build_engines.sh          # runs trtexec + builds libnvdsinfer_custom_impl_Yolo.so inside the image

# 3. secrets
cp .env.example .env                   # TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

# 4. go2rtc: declare the annotated output streams so DeepStream can push into them
#    streams:
#      cam2_2k_detect: ""
#      c302_2k_detect: ""

# 5. run
bash scripts/run.sh                    # docker run --restart unless-stopped --gpus all --network host ...
```

Dashboard: `http://<host>:8020` · Health: `/health` · API: `/api/events`, `/api/stats`, `/ws`

## ⚙️ Configuration

The main settings in `config.yaml`:

```yaml
cameras:
  - { name: office2, stream: cam2_2k, out_stream: cam2_2k_detect, alerts: true }
  - { name: office1, stream: c302_2k, out_stream: c302_2k_detect, alerts: false }  # view only
rules:
  max_wrist_dist_sw: 1.2   # phone ↔ wrist distance, in shoulder widths
  usage_seconds: 3.0       # continuous use before an alert
  gap_s: 1.5               # occlusion tolerance while the 3 s builds up
  end_s: 6.0               # silence that ends an episode (next one alerts again)
```

**Adding a camera:** add a go2rtc stream plus an empty `<name>_detect` stream, add an entry under `cameras:`, rebuild the engines with batch = number of cameras, and restart the container.

## 🧪 Tests

```bash
pip install numpy pytest && python -m pytest -q tests
```

The tests cover letterbox → frame coordinate mapping, pose non-max suppression, phone-in-hand geometry (a phone on a desk, no wrist visible), the 3 s threshold, one alert per episode, occlusion bridging, flicker rejection, and the regression where a gap during use produced repeat alerts.

## 🔒 Privacy & security

- Only incident frames are stored (30-day retention). No continuous recording.
- `.env`, the database, event images and model weights are git-ignored.
- The HTTP client's request logging is disabled, and errors shown on `/health` have the Telegram token removed.
- go2rtc and the dashboard have **no authentication**. Keep them on the LAN or VPN, or put them behind a reverse proxy with authentication.

## 🗺️ Roadmap

- [ ] A phone-use classifier trained on the ✅/❌ feedback crops, as a second-stage model
- [ ] Exclusion-zone editor in the dashboard (`nvdsanalytics`)
- [ ] Authentication on the dashboard
- [ ] Multi-GPU / multi-host sharding for 10+ cameras
