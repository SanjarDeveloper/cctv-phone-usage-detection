# Possible sleeping posture (EXPERIMENTAL, dashboard only)

A prototype that shows **"Possible sleeping posture"** on the live dashboard when a person on **office2** shows a
sustained target posture with little movement for **10 s of supported evidence**.

**What it is not:** it does not show that anyone is asleep, unconscious, unproductive or breaking a rule. A lowered
head, closed eyes, inactivity or lying down are not proof of sleep. It sends **no Telegram messages**, is
separate from phone-use detection, and never affects phone alerts.

## Integration map

```
video probe (existing, office2 only)
  person boxes + tracker ids + COCO-17 pose (5/s) + phone-in-hand flag
      | offer(): dict/array copies only, newest replaces pending, never blocks/raises (app/main.py _posture_offer)
      v
posture worker thread (app/posture/service.py)      <- own thread, own errors, degraded health on trouble
  features.extract()  -> one Observation per person   (app/posture/features.py)
  PostureManager      -> 10 s episode rule            (app/posture/episodes.py, NOT the phone EpisodeManager)
  PostureStore        -> posture_events / posture_reviews tables + one evidence image (app/posture/store.py)
  hub.publish({"type": "posture"})  -> live dashboard overlay + panel (ui/static/js/live.js)
```

- **Reused:** person boxes, tracker ids and pose keypoints that the pipeline already computes. No new model and no
  second video decode.
- **Not reused:** the phone EpisodeManager, the phone verifier (Moondream), its queue and budget, the chat LLM, the
  Telegram outbox.
- **Deploying it** changes `app/main.py`, `app/server.py` and `app/settings.py` and restarts the container (~50 s
  without detection).

## Observable signals

| Category | Status | How |
|---|---|---|
| `head_down` | implemented | head points at or below the shoulder line, relative to shoulder width |
| `head_resting_candidate` | implemented | head clearly below the shoulders AND a wrist next to the head |
| `reclined_or_lying_candidate` | implemented | torso (hips → shoulders) ≥ 55° from vertical; needs visible hips. The box shape is NOT used |
| `low_motion` | implemented | head / shoulder movement ≤ 0.12 shoulder widths per second between observations |
| `insufficient_visibility` | implemented | shoulders or head not visible, person too small, no pose → **unknown**, never negative |
| phone in hand | confounder | a target posture with a phone in hand is **unknown**: it pauses the clock, it does not cancel |
| `eyes_closed_observed` | **unavailable** | COCO eye points are positions, not eyelids; a face/eye-landmark model is needed (not installed) |

**Known limits of pose-only analysis:**
- It cannot tell sleep from reading, writing or a laptop screen when the head is down and still.
- It cannot see eyes.
- It fails when the head or shoulders are hidden by chairs, desks or other people, or when a person is small in
  the image.
- Lounge areas outside office2's view are not covered.

**Eye closure (proposal, not done):** a local face/eye-landmark model (e.g. a MediaPipe face landmarker, Apache-2.0)
could measure eyelid openness only when a face is large and frontal enough. It needs:
- provenance and licence checks
- a separate benchmark
- **approval** before downloading it or adding it to egox

The GPU is currently saturated (99–100%), so it would have to run on the CPU.

## The 10-second rule

| Parameter | Default | Meaning |
|---|---|---|
| `threshold_s` | 10 | supported evidence needed |
| `max_credit_s` | 1.0 | one observation credits at most this long |
| `max_gap_s` | 2.0 | a longer gap between positives earns nothing |
| `reset_gap_s` | 6.0 | candidate resets without a positive for this long |
| `neg_reset_n` | 2 | candidate resets after this many negatives in a row |
| `recover_s` | 4.0 | an event ends only after this long of negative evidence (hysteresis) |
| `end_gap_s` | 8.0 | an event ends when nothing positive is seen this long (lost track, stalled stream) |
| `min_quality` | 0.66 | positives below this visibility count as unknown |
| `max_obs_age_s` | 2.0 | work older than this is dropped (never counted) |

**How time is counted:**
- Time counts on capture timestamps, and only between two **consecutive** positive observations of the same track.
- Unknown observations (low visibility, phone in hand, frozen picture, no motion reference yet) add no time.
- Late or out-of-order observations are rejected.
- The threshold is crossed only by a fresh positive.
- Onset, qualification, end and supported time are stored separately.

**Identity:**
- Each person is tracked as camera + process session + tracker id + generation.
- A reused tracker id starts from zero, and nothing is transferred between ids or cameras.

Capture time is the frame's arrival time in the probe (monotonic clock); the pipeline has no camera capture clock.
All thresholds are experimental heuristics. **No score is a probability.**

## Isolation and failure

- The probe hook copies arrays only. It never runs inference, JPEG, disk or network work, and a failure there is
  counted (`posture_hook_errors`) and ignored.
- The worker has one pending slot per camera: the newest observation replaces a stale one.
- Health is reported under `/health` → `sleep_posture` and is never part of the overall status. It is `degraded`
  on worker errors, when more than 20% of work is dropped as stale, or when nothing was processed for 5 s.
- `enabled: false` (config or the live switch in Settings) means no feature extraction at all.
- `telegram_enabled: true` and any `mode` other than `shadow` are **refused**. The package has no import path to
  Telegram or the outbox (checked by `tests/test_posture.py`).

## Storage, access and retention

- **`posture_events`:** camera, session, track id, generation, episode, onset / qualified / end time, supported
  and span seconds, category, reason codes, quality, and the config and feature version in force.
- **`posture_reviews`:** the review audit trail (review, reviewer, time).
- **Evidence image:** one per qualified event, a downscaled person crop of at most 320 px. It is not a face crop
  and no template is stored. Images live in `data/posture/`.
- **Retention:** `retention_days` (14) deletes events, reviews and images.
- **Access:** reading the list, events and images needs a signed-in user; reviews need a writer. It is not
  available to machine keys.
- **Reviews:** "Looks like resting" / "Not resting" / "Unclear". They are human annotations, not proof of sleep.
- **Exclusion from other reports:** phone incidents, statistics, rankings, exports and the assistant never read
  these tables (checked by a test).

## Configuration (`config.yaml`)

```yaml
sleep_posture:
  enabled: true            # live switch in Settings
  cameras: [office2]
  mode: shadow             # dashboard only (refused otherwise)
  telegram_enabled: false  # refused if true
  sample_interval_s: 0.4
  max_people: 12
  retention_days: 14
  store_image: true
  image_dir: data/posture
  episode: {threshold_s: 10, max_credit_s: 1.0, max_gap_s: 2.0, reset_gap_s: 6.0, neg_reset_n: 2,
            recover_s: 4.0, end_gap_s: 8.0, min_quality: 0.66, max_obs_age_s: 2.0}
  # features: {kp_conf, head_down_ratio, head_rest_ratio, head_hand_sw, recline_deg, low_motion_sw_s}
```

## Evaluation protocol (not yet run - needs approval for staged recordings)

Record staged clips with consenting volunteers on office2. **Do not label ordinary footage of employees as
"asleep".**

- **Positive scenarios:** head resting on the desk, a sustained seated head droop, reclining or lying within
  office2's view, and eye closure only where a face is large enough.
- **Hard negatives:**
  - reading, phone use, writing, looking down at a laptop
  - tying shoes, stretching, a brief head rest, head supported while working
  - occlusion, walking out of frame, an empty chair, blinking
  - a stream freeze or reconnect

**Ground truth** is the observable posture with its start and end time, never "confirmed sleep".

**What to report:**
- per-category results
- event precision and recall for the target postures
- false events per monitored person-hour, with the exposure time
- trigger latency against the 10 s threshold
- abstention rate (insufficient visibility)
- where in the image and at what body sizes it fails
- staged and ordinary-work footage reported separately

The synthetic UI demo (`python scripts/dev_assistant.py --port 8033 --posture-demo`) exercises the software path
only. It is not an accuracy result.

## Deploy / rollback

```bash
bash deploy/release/build_release.sh HEAD out/
ALLOW_DETECTION_CHANGE="app/main.py app/server.py app/settings.py" POSTURE=true \
  MODEL=qwen35-4b MODE=agent NARRATE=template GENERAL=false bash apply_release.sh out/numenor_<commit>        # dry run
... same ... --go && docker restart phonewatch-ds
# switch off without a deploy: Settings -> "Possible sleeping posture" -> off (live), or
python3 deploy/release/posture_config.py config.yaml --enabled false && docker restart phonewatch-ds
# full rollback:
bash deploy/release/rollback.sh /media/egox/42/DS_TEST/backup_release_<ts> --go && docker restart phonewatch-ds
```
