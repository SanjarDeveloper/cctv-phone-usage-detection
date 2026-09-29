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

## Drawing zones on a camera picture (Digital twin > Zones > "Draw zones on a camera picture")
Superadmins draw on a live still of one camera: rectangles, polygons (click the corners, double-click or Enter to finish) and
freehand outlines (simplified to at most 32 points); points can be dragged, added and deleted, and every change can be undone.
The result is a **camera-image zone**: points 0..1 across the picture, exactly one camera, no calibration needed
(`space: image`). The editor uses the server's own polygon rules (3..32 points, no crossing edges, minimum area;
tests/test_zone_geom.py runs the editor's geometry against `app/zones/model.py`).
- **Who counts** (`rule`): `standing` (default) needs a standing pose with feet and knees seen, which keeps false alarms low;
  `anyone` also counts seated people or hidden feet by their foot point (more false alarms).
- Alert time (`confirm_s`, default 2 s = a dwell TEST value), exit time, notify (dashboard by default; Telegram needs the
  usual approval and uses the hourly limit) and on/off are per zone. Changing any of them creates a new zone version and
  ends active visits as "configuration changed".
- A zone belongs to the picture: if the camera is moved it no longer matches the floor and must be redrawn.
- The 3D view shows a picture zone as an ESTIMATED floor patch when the camera has a calibration (an approximate one is
  enough for a picture). The estimate does not decide alerts; the picture does.
