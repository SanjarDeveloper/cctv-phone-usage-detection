# Workspaces (per-desk occupancy)

Left-nav page **Workspaces** (`#/workspaces`): one camera's live video (default office2) with every employee's
workspace outlined and coloured by its current state, a table with today's totals, and a per-desk timeline.

## What a workspace is
A zone with `zone_type: "desk"`, drawn on the camera picture (image space, one camera) in the editor opened by
**Edit workspaces** (superadmin). Its name is a label ("Desk 3 – Aziz"): **nobody is identified**; the system
measures whoever sits there. Desk zones are stored in the same zone set as the danger zones (`PUT /api/zones`), but
the danger-zone engine skips them (`ENGINE_SKIP`), so they never create zone events, incidents or Telegram alerts,
and the Zones page / zone analytics / daily PDF ignore them. The older area-wide `workstation` zones are unchanged.

## How a desk's state is decided (`app/workspaces/tracker.py`)
- Each person gives one **anchor point**: the hip midpoint from pose (seated people's feet are hidden by desks),
  otherwise a point 80 % down the person box. Desk occupied = any anchor inside the outline (tracker ids do not
  matter, so track fragmentation has no effect).
- **At desk** after `present_s` (5 s) of occupancy; flicker shorter than `gap_s` (3 s) keeps the run going.
- **Away** after `away_s` (60 s) with nobody inside; back-dated to the last frame anyone was inside.
- **Phone** = an occupant has a *confirmed* phone-use episode; **Sleeping** = an occupant is in
  `possible_sleeping_posture` (both from the existing detectors).
- **No data** when the camera delivers no frames for `lost_s` (15 s), after a restart, or after an outline is
  moved; never counted as away. Renaming keeps a desk's history; moving its outline restarts it.

## Storage and totals (`app/workspaces/store.py`)
Closed segments go to table `desk_segments` (main SQLite db, written off the video thread, purged with the normal
retention). Open segments live in memory and are closed at shutdown. Day totals count only working hours from the
shift schedule (Shifts page) and exclude scheduled breaks; utilisation = present / (present + away).

API: `GET /api/workspaces?camera=office2&date=YYYY-MM-DD` (viewer) - desks, live state, totals, segments.

## Limits
- Accuracy depends on how the outline is drawn: include the chair and where the person sits; avoid overlapping
  neighbours. A colleague sitting at someone else's desk counts for that desk.
- The anchor falls back to the box when hips are not visible; a person standing *behind* a desk can then count.
- Monitoring employees has legal / consent implications; this is dashboard-only by design.
