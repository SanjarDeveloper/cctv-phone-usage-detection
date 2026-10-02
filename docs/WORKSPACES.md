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
- Each person gives their visible **torso keypoints** from the existing YOLO pose model (left/right shoulder,
  left/right hip, confidence >= `pose.kp_conf`, inside that person's detector box). A desk is a candidate when
  **at least one** of those points is inside its outline; each person is given to **one** desk only - the candidate
  with most of their points, ties to the desk under their hips (the camera looks down at an angle, so a farther desk
  covers the shoulders of someone at the nearer one). Tracker-only (shadow) boxes are ignored. Only when pose found **no** torso point for that person,
  one point 80 % down the detector box is used instead. Desk state is updated **only on frames where pose ran**
  (`pose_interval`, ~5 fps), so a frame without pose is never mistaken for "no torso". No detector, pose, tracker or
  pipeline setting was changed for this - it reuses the phone-detection configuration as is.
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
- When pose finds no torso point (small / hidden far-away people) the box point is used, and a person standing
  *behind* a desk can then count for it. The page shows which: filled dots = pose, hollow dot = box fallback.
- Monitoring employees has legal / consent implications; this is dashboard-only by design.
