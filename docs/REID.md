# Same-day anonymous global identity (EXPERIMENTAL)

## 0. Current state (2026-09-28)

**Deployed on egox in SHADOW mode** (`reid.enabled: true`, `reid.dashboard: false`): identities are computed and
visible to administrators (Live page panel + `/identities` review page); no overlay labels for viewers. Phone
detection, verification, episodes, alerts and analytics are unchanged and never read identity data.

**Architecture (additive, asynchronous):** DeepStream probe -> `ReidRuntime.frame()` (dict updates, O(people)) ->
bounded per-tracklet-replacing queue (fair across cameras, 8 crops/s budget, 3 s max job age, never blocks the
probe) -> worker thread -> `reid-service` (separate systemd process, onnxruntime CPU, 1 thread, CPUQuota 100 %,
Nice 15, 1 GB cap, 127.0.0.1 + key) -> `ReidEngine` (tracklets / identities / versioned edges) -> `data/reid.db`
(separate SQLite file) + dashboard. Local track key = `day|camera|session|stream epoch|tracker id|generation`; the
stream epoch advances on every camera reconnect. Day scope = Asia/Tashkent (zoneinfo), labels `P-0042`.

**Evidence paths in force:** appearance-only (no calibration, no measured time alignment). Cross-camera
simultaneous matches and re-entries become **possible matches** only (`appearance_auto_confirm: false`,
`auto_reappear: false`); geometry matching is off (`sync_measured: false`). Confirmed shared IDs therefore appear
only after an administrator confirms a possible match. This is deliberate: no threshold has been calibrated on
labelled office data, and a wrong merge is worse than a missed one.

**Encoders (measured):** person-ReID checkpoints from `huggingface.co/kaiyangzhou/osnet` @ `a5c5cc03` (MIT code;
the weights were trained on MSMT17, whose terms restrict use to research - **legal review needed before commercial
use**). Both have a 4101-identity classifier (MSMT17 combineall), i.e. not ImageNet-only weights. Input RGB 256x128,
/255, ImageNet mean/std; output 512-d, L2-normalised by the service. ONNX export parity vs PyTorch: max |diff| of
normalised embeddings 1.5e-6 (x0.25), 7.1e-6 (x0.5).

| model | weights sha256 | onnx sha256 | egox 1 thread, batch 1 | batch 4 per crop |
|---|---|---|---|---|
| osnet_x0_25_msmt17 (primary) | cf55163d78fc44c6... | c973bbe02fb808ed... | 1.87 ms | 1.55 ms |
| osnet_x0_5_msmt17 (comparison) | e96cbd20ee9cc3c6... | 416433f98ecdf23d... | 5.10 ms | 4.76 ms |

Both run on the same crops in shadow (`compare_encoders: true`); `identity.eval` log lines every 10 min report a
same-camera verification proxy (AUC, TAR at FAR 1 %) for each. The primary will be switched only if the comparison
shows a clear advantage - the smaller model is not chosen just because it is faster.

**Shadow measurements (office, ~6-12 people visible, 5 min):** 4.4 embeddings/s, 0 dropped, queue age p95 ~10 ms,
embedder CPU 3.9 % of one core, RSS 129 MB, probe crop copy p99 ~3 ms; phone pipeline ~10 fps per camera, verifier
round trip p50 178-186 ms (post-posture baseline 173 ms, same load band). **Fragmentation is high:** 77 identities
from ~12 people in 5 min, because tracker ids restart often (occlusion by desks/monitors); re-entries become
possible matches, never automatic merges.

**Calibration / time:** NOT done - needs physical measurements (§11). Tooling: `scripts/reid_calibrate.py`
(snapshot, fit with held-out validation, movement signature) and `scripts/reid_time_offset.py` (flash test).

**NVIDIA MV3DT (DeepStream 9.1) preflight:** the tracker library in the deployed image contains the multi-view 3D
code and a `mosquitto` broker binary exists, but the reference app is not in the image. MV3DT needs a 3x4
world-to-pixel projection matrix per camera in one world frame, synchronized streams, and MQTT between trackers; it
propagates global ids between SIMULTANEOUS views. It does not document a same-day re-entry gallery, and it
documents no behaviour for seated / heavily occluded people. It could replace the simultaneous-overlap path once
calibration exists; the same-day gallery, re-entry, review/corrections and permission layers would still be
needed. Integration cost: replace the nvtracker config (detection path change, needs its own approval) and move
tracking-id semantics into the 3D tracker. **No comparison was run** (no calibration, no synchronized clips); no
winner is claimed.

**Flags / rollback:** `python3 deploy/release/reid_config.py config.yaml --stage installed|shadow|dashboard` then
`docker restart phonewatch-ds`. Service: `systemctl --user disable --now reid-service`. Code rollback:
`bash deploy/release/rollback.sh <backup_release_dir> --go` + restart (schema changes are additive).

## 0a. Iteration 2 findings (2026-09-28, verified on egox)

**Office1 stall - root cause (verified):** the app's watchdog restarted a stalled source IN PLACE (NULL -> PLAYING).
nvurisrcbin then fails to re-add its ghost pad ("Padname vsrc_0 is not unique"), so the source never links to the
muxer again: office1 got 13 restarts from 08:03 without a frame while go2rtc was decoding it at ~20 fps. An isolated
test on the same image and stream: in-place restart 0 frames / 15 s, source rebuild 300 frames / 15 s (twice).
The watchdog now rebuilds the source (release mux pad, remove bin, fresh nvurisrcbin). The trigger at 08:03 was on
the camera side (go2rtc: Xiaomi P2P "pop buffer is full" / EOF). Health now reports measured fps over 5 s (0 when
frames stop), last-frame age and a state (starting / healthy / degraded / reconnecting / stalled); the old stats
line kept printing 9.8 fps for office1 while it had no frames.

**Fragmentation (office2, 44 min, from reid.db):** 230 local track births (5.2/min); lifetime p10 0.1 s, p50 4.5 s,
p90 115 s; 64 tracks < 1 s never got an identity; 103 births started within 3 s after another track of the same
camera ended (tracker fragmentation, not new people); 2 stream epochs; 342 identities, all single-tracklet
(founder) because automatic reappearance / short-gap linking were off, 183 possible edges, 0 automatic links.
So the identity count mostly counted TRACK FRAGMENTS. Changes: provisional identities no longer get a P-number
(local fallback label camera#tracker); P-numbers only for identities with > 1 accepted tracklet or a review;
short-gap same-camera reassociation implemented (`short_gap_auto: false` = records and counts only).

**Encoder comparison audit:** the x0.25 / x0.5 numbers were a TRACKER-DERIVED diagnostic, not identity accuracy.
Positives = two crops of the same local tracklet >= 2 s apart; negatives = crops of two tracklets of the same
camera visible at the same time. No manual labels; office1 had almost no frames, so effectively one camera and
no cross-camera pairs; one 10-minute window (one session); unknown number of distinct people; many pairs share
tracklets and nearby frames (correlated); the FAR-1% threshold was computed on the same samples it was reported
on. Fragmentation and ID switches contaminate both sides. It ranks encoders only loosely and must not set
production thresholds. The continuous comparison is stopped; x0.25 stays provisional. A reproducible evaluation
with manual labels, session splits and person-level bootstrap is `scripts/identity_trial.py` (docs/IDENTITY_TRIAL.md).

**Checkpoint provenance / licence (primary sources, no legal conclusion):**
- source: https://huggingface.co/kaiyangzhou/osnet at revision a5c5cc037c24235cda3b21085b93ad77c9616224; files
  `osnet_x0_25_msmt17_combineall_...pth` (sha256 cf55163d78fc44c6...) and `osnet_x0_5_msmt17_combineall_...pth`
  (sha256 e96cbd20ee9cc3c6...); ONNX exports c973bbe0... / 416433f9...
- model card metadata: `license: mit`; code (deep-person-reid, commit f8cd150): MIT.
- training data per file name: MSMT17 ("combineall" = all MSMT17 splits). MSMT17 release agreement
  (https://www.pkuvmc.com/agreement/RELEASE_AGREEMENT-MSMT17.pdf): the dataset is "available for the academic purpose
  only"; clause 3: used "for the purpose of scientific researches only" and not "for any commercial purpose in any
  form"; clause 2: no further distribution.
- UNRESOLVED: whether the agreement's restrictions extend to models trained on the data; whether the checkpoint
  publisher's MIT label can grant rights for such models; whether this internal office use is "commercial". Until
  answered by counsel, operational identity deployment is not expanded (it stays admin-only shadow).

## 1. Integration decision (Phase 1 findings)

| Question | Finding on the deployed code (release 7d5a646) |
|---|---|
| Person detections / tracker metadata | `App._frame` (probe after `nvinfer pose` → `nvvideoconvert` RGBA): `NvDsObjectMeta` of the detector (person) + `object_id` of NvDCF |
| Both cameras tracked? | **Yes.** One pipeline, one `nvstreammux` batch, one NvDCF tracker for office1 (c302_2k) and office2 (cam2_2k). office1 is `vlm=false, alerts=false` (verification only is off; tracking runs) |
| Local track key | `EpisodeManager.sighting` → `TrackKey(camera, session, tracker_id, gen)`: `session` is new per process, `gen` increments when a tracker id is reused after `forget_s` |
| Crops | the probe copies ONLY scheduled crops with `np.array(surface[...], copy=True)` (owned by the receiver); the surface is valid only during the probe |
| Timestamps | `frame_meta.ntp_timestamp` with `attach_sys_ts=1` = **arrival** time at the muxer, not capture time; Xiaomi P2P + go2rtc + jitter buffer add unknown, per-camera delay |
| Reconnects | `nvurisrcbin` reconnect + per-camera watchdog source restart; tracker ids may restart → covered by `gen` and `session` |
| Overlay / storage | `server.hub.publish({"type": "tracks", ...})` per frame; events in SQLite `phonewatch_ds.db` |
| Tracker Re-ID features | The deployed `config_tracker_NvDCF_perf.yml` has **no ReID section** (only ColorNames correlation features). **Option A is not available** without switching the tracker config to a GPU ReID model (TAO ReIdentificationNet) = a tracker change + new GPU load, both outside this phase. MV3DT (multi-view 3D tracking) needs its own calibrated 3D setup and replaces the tracking path; not adopted |

**Chosen: option B**, a separate lightweight **CPU** body-embedding worker, in a separate local process
(`reid-service`), plus an in-app association engine. Local tracking is unchanged and keeps working when re-ID is
disabled, fails or is overloaded.

```mermaid
flowchart LR
    P["probe (video thread)"] -->|"dict updates only"| RT["ReidRuntime.frame"]
    P -->|"owned crop copy, only when sampled"| Q["EmbedQueue<br/>bounded · 1 per tracklet · fair · N/s"]
    Q --> W["Worker thread"] -->|"HTTP 127.0.0.1:8768"| S["reid-service<br/>OSNet x0.25 ONNX · 1 CPU thread"]
    W --> E["ReidEngine<br/>tracklets · identities · edges"]
    ST["step thread (2/s)"] --> E
    E --> DB[("data/reid.db")]
    E -->|"labels"| O["overlay: P017 / ≈ P020?"]
    E --> R["/identities review (superadmin)"]
```

## 2. Identity model

| Concept | Key | Notes |
|---|---|---|
| Local tracklet | `day|camera|session|tracker_id|gen` | never rewritten; a tracklet crossing midnight continues as a NEW tracklet of the new day |
| Daily identity | uuid + label `P017` + local day (Asia/Tashkent) | `P017` on two dates is never the same person; there is no cross-day association |
| Phone episode | unchanged (`app/episodes.py`) | re-ID never touches episodes, timers, alerts or Telegram |

- **Association edges** (immutable, versioned; only `superseded` changes). States: `founder`, `system` (automatic),
  `human_confirmed`, `possible` (recorded, the tracklet does **not** move), `rejected`, `split`. "Unlinked" = a
  tracklet younger than `stable_s` or a duplicate detection.
- **One tracklet at a time:** every tracklet belongs to exactly one identity, and only single tracklets are
  attached, never whole groups. A≈B and B≈C does not make A=C: C must pass every check against the identity's
  **accepted** evidence.
- **Scores are components, not probabilities:** floor distance, aligned-observation count, time span,
  appearance cosine, second-best candidate, threshold and absence. Each edge stores its components and reasons.

## 3. Embeddings (model, provenance, benchmark)

| | |
|---|---|
| Model | OSNet x0.25, trained on MSMT17 (Re-ID), 0.71 M parameters, 512-d |
| Source | Hugging Face `kaiyangzhou/osnet` (the torchreid author), revision `a5c5cc037c24235cda3b21085b93ad77c9616224`, file `osnet_x0_25_msmt17_combineall_256x128_amsgrad_ep150_stp60_lr0.0015_b64_fb10_softmax_labelsmooth_flip_jitter.pth`, sha256 `cf55163d78fc44c62c82f85ab62d39f10438679b5abe8c698ae08cfa84aa6e18` |
| Code | torchreid `KaiyangZhou/deep-person-reid` @ `f8cd150f`, MIT |
| Licence | weights card: MIT. **Caveat:** MSMT17 was released for non-commercial research use; check the dataset terms before commercial production use |
| Export | `scripts/reid_bench.py`: ONNX opset 17, input N×3×256×128 RGB, ImageNet mean/std; ONNX vs PyTorch max \|Δ\| of L2-normalised embeddings = 1.7e-6. ONNX sha256 `c973bbe02fb808ed1e2624e58c40ddaa6cbe1b608339a78030625e4e9fd83d8b` |
| Runtime | onnxruntime 1.30.0 CPU (laptop: torch 2.14.0+cpu for export, Python 3.12.13) |
| Normalisation | L2 in the service. OSNet features are non-negative (ReLU + pooling), so unrelated people typically still score cosine ~0.3–0.6. **All thresholds need office calibration** |

**Benchmark** (median per crop):

| Machine | Model | 1 thread | 2 threads | 4 threads, batch 4 |
|---|---|---|---|---|
| laptop | OSNet x0.25 | 9.9 ms | 5.8 ms | 2.8 ms |
| laptop | OSNet-AIN x1.0 (alternative) | 140 ms | 84 ms | 40 ms |
| **egox** (Ryzen 5 7500F, production running, `nice 19`) | **OSNet x0.25** | **1.9 ms** (batch 4: 1.8 ms) | – | – |

At the default budget of `max_embeds_per_s: 4` the service uses under 1 % of one core on egox. OSNet-AIN
(designed for cross-domain generalisation) is 14× slower and remains an option only if office data shows x0.25
cannot handle the opposing viewpoints.

**Crop quality** (`app/reid/quality.py`) is the product of size, sharpness, truncation, visible-body fraction
(pose), crowding and track stability. `posture` is `full` / `upper` / `unknown`: a seated partial crop is never
equivalent to a walking crop (cross-posture pairs are down-weighted).

**Sampling** (`Sampler`): the first crop after 1 s of a stable track, then only when quality is clearly better,
the posture or view changes, or a slow 4 s refresh passes; at most 24 per tracklet.

**Gallery:** bounded to 12 items per tracklet, diversity-preserving. An identity's gallery comes only from
tracklets with an **accepted** edge; possible matches never contribute.

**Queue:** bounded, ONE pending crop per tracklet (newer or better crops replace it), round-robin across
cameras, token bucket `max_embeds_per_s`. On failure a circuit breaker pauses the worker. The probe never waits.

## 4. Geometry and time

- **Calibration** (`scripts/reid_calibrate.py`): a planar homography from ≥ 4 **measured** floor points, validated
  on ≥ 2 **held-out** points. A held-out error above 0.35 m makes the camera `invalid_fit`, so geometry is not
  used. Overlap and exclusion polygons and entry/exit zones are drawn in floor coordinates, and calibrations are
  versioned. The hand-drawn office map is **not** used as a calibration. Lens distortion: the held-out error
  decides whether the plain homography is enough; if not, undistortion is added before fitting.
- **Ground contact:** only **visible ankles** (pose keypoints ≥ confidence) not truncated by the frame edge. A
  seated person's box bottom (a desk or chair edge on office2) is never projected, so seated people get no floor
  position, and overlap matching abstains for them.
- **Camera movement:** a structure signature of the static scene is taken at calibration and compared every 60 s
  on a downscaled frame copy. Below 0.80 the camera is marked `moved`; this state is **sticky** until it is
  recalibrated and disables geometry-based automatic matches. The state is shown on the review page and in
  `/health`.
- **Time:**
  - `capture = arrival − camera_offset_s[camera]`, with the offset measured using `scripts/reid_time_offset.py`
    (a torch flash seen by both cameras; only brightness numbers are kept).
  - Observations older than `max_frame_age_s` on arrival are dropped as stale.
  - A backward jump of more than 0.5 s or a forward jump of more than 30 s is treated as a discontinuity, and that
    camera's pairing evidence is dropped.
  - Out-of-order observations are ignored.

## 5. Association rules

**A. Simultaneous overlap** (needs **valid geometry on both cameras**). Pair evidence is accumulated when two
tracklets on different cameras have aligned observations (±`time_tol_s`) with floor positions within
`floor_accept_m`; a distance above `floor_reject_m` counts as a contradiction.

Accept only when **all** hold:
- ≥ `confirm_obs` close observations over ≥ `confirm_span_s`, and contradictions ≤ 10 %
- **mutual** one-to-one partner, and no second half-supported candidate for either tracklet
- no appearance contradiction (cosine ≥ `appearance_reject` when both galleries exist)
- the younger tracklet passes the identity contradiction checks

Otherwise the pair becomes a `possible` edge, recorded on both tracklets, or nothing.

**B. Same-day reappearance.** A new tracklet with ≥ `min_gallery` quality embeddings is compared only with
**inactive** identities of the same day that were last seen before it started. It must reach
`threshold = min(max, base + per_hour × absence_h)`, beat the next candidate by `reappear_margin`, and pass the
contradiction checks. **`auto_reappear: false` by default**, so until office data calibrates the thresholds,
reappearance produces possible matches only.

**Contradictions** (checked before every attach, including manual confirm and merge):
- two simultaneous tracklets on the same camera
- simultaneous views more than `floor_reject_m` apart
- travel faster than `max_speed_mps`
- a different day

A stale embedding for an expired or closed tracklet is rejected. Duplicate detections (IoU ≥ 0.85, same camera,
same time) are resolved separately and never create an identity.

**Manual review** (superadmin, CSRF, audited): confirm, reject, split (one tracklet into a new identity) and
merge (every accepted tracklet is checked). Everything is reversible and old edges are kept. A human rejection
blocks automatic re-linking of that pair.

## 6. Phone-use integration: SHADOW ONLY

Labels are attached to the overlay and are available for incident references (`incident_ref` table). In this
phase nothing else changes:
- Episode ids, timing and the 3 s timer are unchanged and are never transferred across cameras.
- There is no alert suppression or deduplication; Telegram semantics are unchanged.
- There is no analytics change.
- office1 verification and alerts stay off.

The later identity-aware metric (estimated unique-person supported time, which deduplicates overlapping verified
intervals only for accepted associations) needs a separate approval.

## 7. UI

**Live overlay:** the daily label is drawn under the box, separate from the "Person <tracker id>" label and from
phone state.
- A shared colour appears only for an **accepted** shared identity.
- A possible match shows as `≈ P020?`, and the identities are never drawn as merged.

**Review page** (`/identities`, superadmin): the day selector and daily-scope notice, side-by-side thumbnails,
cameras and times, reasons and score components, confirm / reject / split, and the audit trail. It also shows
embedder health, backlog and calibration state.

Embeddings and file paths are never sent to the browser.

## 8. Storage, retention, authorisation

| Data | Where | Retention |
|---|---|---|
| identities, tracklets, edges, audit, calibration, incident refs | `data/reid.db` (separate file) | `keep_days` (30) |
| gallery embeddings (float16) | `data/reid.db` | end of the local day + `gallery_grace_h` (2 h), then deleted; no cross-day search exists |
| review thumbnails (64×128 JPEG, best crop per tracklet) | **memory only**, ≤ `max_thumbs` (300) | until restart |
| person crops | never persisted by default | – |

- **Access:** the health endpoint is for viewers; review, thumbnails and actions are superadmin only.
- **Restart the same day:** today's identities, accepted tracklets (closed) and galleries are restored. A new
  pipeline session has new tracklet keys, so there's no collision, and labels continue (P018 …).
- **Midnight:** a new namespace starting at P001 with no links to the previous day. Ongoing phone episodes are
  unaffected.

## 9. Tests and evaluation

`tests/test_reid.py` + `tests/test_reid_runtime.py` (35 tests, synthetic embeddings and trajectories) cover:
- same person across cameras; two people in the overlap; close crossings (abstain); appearance contradiction
- similar clothing; seated partial views and ground contact; front and back views (posture-weighted)
- short and long absences; implausible travel; tracker-id reuse; pipeline restart and same-day restore
- out-of-order and stale results; clock offsets and jumps; camera movement; ambiguous top candidates
- gallery contamination; confirm, reject and split; merge refusing contradictions; midnight
- worker failure and circuit breaker; queue bounds and fairness; the review API's admin restriction and
  no-embedding guarantee; the evaluation scorer

**Office evaluation protocol** (needs consent and approval before recording, §11):
1. **People:** ≥ 3 consenting volunteers, including two in similar clothing, over ≥ 30 min.
2. **Scenarios:**
   - walking through the shared area (both directions)
   - desk ↔ corridor transitions and seated work (office2)
   - several people crossing
   - occlusion by shelves and columns
   - absences of < 1 min, 1–10 min and 10–60 min
3. **Recording:** clips from both cameras, with the measured time offset.
4. **Scoring:**
   - Run the engine in shadow mode on egox during the session.
   - An administrator exports `/api/reid/review`.
   - A reviewer labels every tracklet with the volunteer and the posture.
   - Run `python scripts/reid_eval.py --review review.json --truth truth.json`.
5. **Report separately:**
   - false merges (the primary metric), precision, and missed matches (abstained vs silent)
   - reappearance success by absence
   - fragmentation and time to association
   - walking-only vs seated pairs
6. **Gate:** any false merge in the walking-overlap case keeps automatic links off, so everything stays
   possible-only.

**Resource measurement** during shadow operation, against the same period with re-ID disabled:
- detection fps and frame age, and the probe p50/p99
- verifier p50/p90
- CPU and RSS of `phonewatch-ds` and `reid-service`
- embeddings per second, queue age, and drop and replace counts

Two cameras say nothing about 10+ cameras. The per-crop cost scales linearly; the budget is `max_embeds_per_s`.

## 10. Deployment (after approval) and rollback

The release changes two **detection** files (`app/main.py`: a guarded hook, 51 lines; `app/server.py`: routes and
page). `apply_release.sh` refuses this unless `ALLOW_DETECTION_CHANGE="app/main.py app/server.py"` is set; it then
lists the diffs. With `reid` absent from `config.yaml` the feature is off, and the code change alone does not alter
behaviour.

Steps (each needs approval):
1. Apply the release (feature off).
2. Install `reid-service`: venv on `/media/egox/42/REID`, the ONNX model, `run/api_key` (0600), the user unit
   `reid/reid-service.service`.
3. Calibrate (§4) and measure the time offsets.
4. Enable shadow mode:

   ```yaml
   reid: {enabled: true, key_file: /media/egox/42/REID/run/api_key, calibration_file: data/reid_calibration.json,
          max_embeds_per_s: 4}
   ```

   Then restart the container.

**Rollback:**
- Remove the `reid` section (or set `enabled: false`) and restart the container, then stop the service:
  `systemctl --user stop reid-service`.
- Code rollback: `deploy/release/rollback.sh <backup> --go`.
- `data/reid.db` can simply be deleted.

## 11. Blocked on physical input (not done)

1. **Calibration:** 6–10 measured floor points visible in both cameras, with ≥ 2 held out.
2. **Time offset:** one flash session with `scripts/reid_time_offset.py`.
3. **Consent and approval** for the volunteer evaluation clips, which also calibrate `appearance_reject`, the
   reappearance thresholds, `floor_accept_m` and `confirm_obs` from real data.
4. **Resource measurement** on egox in shadow mode (needs deployment approval).
5. **Legal check** of the MSMT17-trained weights for commercial use.
