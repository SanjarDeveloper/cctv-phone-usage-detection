# Danger zones and the digital twin

**Where:** Digital twin page (`#/twin`). Superadmins edit; other users view.

## Set up (once)
1. Enter the room size (metres).
2. **Align each camera** (Align camera): click a point on the camera still, then the same place on the floor plan;
   repeat for at least 4 points spread over the floor (room corners, wall/floor edges, desk legs on the floor).
   Save. The page shows the alignment error. Without measured points the mapping is approximate.
3. **Draw zones** (Draw zone): drag a rectangle on the floor plan, name it, Save. Zones are live immediately.

## What triggers an alert
- A person's floor position = visible ankles, otherwise the bottom of the person box ("position approximate").
- Inside an enabled zone for `zones.dwell_s` (default 2 s; short detection gaps tolerated) -> ONE Telegram message
  with a snapshot (zone and person drawn in red). No "left the zone" message.
- The same entry seen by both cameras within 20 s and 1.5 m is one alert (the second is recorded as a duplicate).
- Own message kind in the Telegram outbox and its own hourly limit (`zones.max_alerts_per_hour`); phone incidents,
  statistics and the phone alert limit are not affected.

## Settings (Danger zones)
`zones.enabled`, `zones.dwell_s`, `zones.telegram_enabled`, `zones.max_alerts_per_hour` - all live.

## Live page
The **Danger zone** overlay layer draws each zone on the camera views and a red box around anyone inside.

## Limits
Accuracy depends on the alignment clicks; people behind desks are placed by their box bottom (approximate). A
tape-measured calibration (docs/CALIBRATION.md) makes positions reliable.
