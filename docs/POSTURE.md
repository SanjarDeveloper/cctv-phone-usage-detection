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

## The 10-second rule (pose-v2 semantics, 2026-09-28)

The dashboard label is **"Possible sleeping posture · Experimental"**. It means *10 s of supported pose evidence
with short, bounded interruptions* - not uninterrupted observation and not physiological sleep.

| Parameter | Default | Meaning |
|---|---|---|
| `threshold_s` | 10 | supported evidence needed |
| `max_credit_s` | 1.0 | one interval credits at most this long |
| `max_gap_s` | 2.0 | a longer interval between two positives (or two negatives) earns nothing |
| `unknown_grace_s` | 1.0 | a candidate survives an unknown interruption up to this long (the interruption itself earns nothing); longer resets it |
| `reset_gap_s` | 6.0 | a candidate resets without a positive for this long |
| `neg_reset_n` / `neg_window_s` | 2 / 2.0 s | a candidate resets after 2 negatives within 2 s with no positive between them; unknowns neither count nor extend the window; older negatives are forgotten |
| `recover_s` | 4.0 | an event ends after this much **supported negative** evidence (`posture_changed`) |
| `end_gap_s` | 8.0 | an event ends when no supported (positive or negative) observation arrives this long (`evidence_lost`) |
| `track_lost_s` | 4.0 | an event ends when the person is not observed this long: `not_detected` if the camera was still processed (absent from detections - NOT proof of leaving), `processing_interrupted` if the camera itself was not processed |
| `min_quality` | 0.66 | positives below this visibility count as unknown |
| `max_obs_age_s` | 2.0 | work older than this on arrival is dropped (never counted) |

**How time is counted (monotonic clock):**
- Positive credit accrues only between two **consecutive fresh positive** observations of the same key, capped.
- Unknown observations (low visibility, phone in hand, frozen video, no motion reference yet) add **zero** time.
- Recovery counts negative time the same way: only between consecutive negatives; unknown time is never negative.
- Timeouts are evaluated **before** a newly received observation is credited, so a worker stall followed by a fresh
  positive never bridges the stall.
- The threshold is crossed only by a fresh positive.
- Stale, duplicate, out-of-order, old-session and old-stream-epoch observations are rejected and counted.
- Ends never invent time: `ended_at` = the last supported observation, `discovered_at` = when the end was determined.

**End reasons:** `posture_changed`, `evidence_lost`, `not_detected`, `processing_interrupted`, `disabled`, `configuration_changed`,
`camera_reconnected`, `restart` (an event left open by a previous process: `ended_at` stays NULL, `last_supported_at`
is the last heartbeat, `discovered_at` is the restart).

**Identity:**
- Each person is tracked as camera + process session (random 48-bit) + stream epoch + tracker id + generation.
- The stream epoch advances on every camera (re)connect (watchdog restart, frame number going backwards, or a gap of
  more than 5 s), so a tracker id reused by a new stream starts from zero.
- A configuration change or the off switch ends active events deterministically; work queued before it is discarded.

**Frozen video (replaces the keypoint test):** identical keypoints are what a genuinely still person produces, so
they are no longer treated as a frozen picture. The worker now uses frame metadata: a repeated frame number is a
duplicate inference result (dropped); a buffer PTS that stops advancing for 2 s while frames keep arriving makes
observations unknown. No image work was added to the probe.

**Evidence image:** a request names the exact episode (camera, session, epoch, tracker id, generation, episode id),
the frame it may start from and a 10 s expiry. It is cancelled on end, reconnect, disable and configuration change,
and a crop is attached only if the key and the episode still match and the box overlaps the requested person.

Capture time is the frame's arrival time in the probe (monotonic clock); the pipeline has no camera capture clock.
All thresholds are experimental heuristics. **No score is a probability.** Passing synthetic tests does not show
that the posture detector is accurate.

## Isolation and failure

- The probe hook copies arrays only. It never runs inference, JPEG, disk or network work, and a failure there is
  counted (`posture_hook_errors`) and ignored.
- The worker has one pending slot per camera: the newest observation replaces a stale one. The probe never waits
  for the worker's lock (a busy lock drops the observation and counts it).
- When more people are visible than `max_people`, the batch rotates through them so nobody is permanently skipped.
- Database writes are a FIFO of idempotent operations (create, heartbeat, end, image) retried with backoff; an
  operation leaves the queue only after it succeeded. Failures show as `degraded` with `pending_store_ops`.
- Posture and phone events share the SQLite file (two writers); each posture write is one short statement.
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
- **Retention:** `retention_days` (14) deletes events, reviews and images. If an image cannot be deleted, its row is
  kept (with `image_error`) and the next purge retries.
- **Schema changes are additive** (new nullable columns `end_reason`, `last_supported_at`, `discovered_at`, `epoch`,
  `image_error` and an index), so rolling back the code needs no database rollback.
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
