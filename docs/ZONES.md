# Danger zones (supplementary monitoring prototype)

**Not a safety system.** Never connect it to machinery controls. It does not replace guards, light curtains,
emergency stops or safety-rated sensors. Factory thresholds need a hazard-specific assessment outside this project.

## Rule
**Ground-position occupancy**: an alert means a person's estimated floor-contact point was inside the floor polygon
with supported evidence for the zone's confirm time. The 3D colouring is a visual aid, not volumetric body-intrusion
detection; hands reaching into machinery are out of scope.

## Coverage
A zone is monitored only through cameras that are fresh (healthy stream) AND have a VALIDATED calibration covering
the position. Otherwise the twin shows "Uncalibrated - not monitoring this world-space zone". "No events recorded"
never means "nobody entered".

## State machine (`app/zones/engine.py`, per local track and zone)
`outside -> candidate_inside -> inside -> candidate_exit -> (ended)`, plus `interrupted` (camera lost,
reconnect, configuration or calibration change, restart) and `disabled`.
- Evidence counts only from authoritative observations (validated calibration, ground contact, fresh detector box,
  inside the validated region, uncertainty <= `max_sigma_m`). Inside = inside the polygon by more than the position
  uncertainty; outside = outside by `margin_m` + uncertainty (hysteresis); in between = unknown.
- Credit accrues only between consecutive supported inside observations <= `max_gap_s` apart. Supported outside
  evidence resets entry credit. Unknown adds nothing; an unknown stretch longer than `max_gap_s` + 0.5 s restarts
  the candidate. Timeouts are applied before new credit. Stale, duplicate and out-of-order observations are rejected.
- Confirm: credit >= `confirm_s` AND >= `min_obs` observations. `confirm_s = 2 s` is a DWELL TEST value for the
  office trial. Estimated positions inside a zone show only "possible entry (estimated)".
- Exit: `exit_s` of supported outside evidence. No evidence for `lost_s` = `not_observed` (never "left").
- Editing a zone creates a new version and interrupts its active visits; historical events keep the polygon and
  camera mapping they were recorded with.
- Cross-camera: each visit is per local track. Visits merge into one person only with the same CONFIRMED identity;
  otherwise the zone status counts observations, not people. Nothing is hidden as a duplicate by distance/time.

## Events and delivery (`app/zones/alerts.py`, `app/zones/store.py`)
Own bounded worker (not the phone event worker). A visit is marked emitted only after the worker accepted it (full
queue = retried next frame, counted as overflow). Rows are idempotent by visit id; bounded DB retries; metadata is
kept when the snapshot fails. Review: correct entry / false alarm / unclear (audited). Times shown in Asia/Tashkent.
Telegram only when the zone's notify policy is `telegram`, `zones.telegram_enabled` is on AND
`zones.notifications_approved: true` is set in config (explicit approval). Default: dashboard only.

## Staged lounge trial (not done - needs your approval)
Marked floor boundary around the lounge, consenting volunteers, short clips: enter, exit, short crossing, walking
along the boundary, sitting on a beanbag, occlusion behind the column, two people entering together. Annotate actual
crossings; tune on one set, evaluate on another; report precision/recall, missed entries, false alerts per hour,
entry-to-event latency, position error at checkpoints, unknown/coverage-unavailable rate.
