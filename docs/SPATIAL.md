# Spatial layer (one calibration per camera)

`app/spatial/` is the single source of camera-to-floor geometry for danger zones, identity geometry and the 3D
viewer. There is no other mapping (the old per-zone "alignments" were imported as approximate preview only).

## Coordinate frames (`app/spatial/frames.py`, `ui/static/js/spatial.js`, tested for equality)
- **World**: metres, right-handed. Origin = floor at the corner chosen during calibration; +X and +Y along the two
  reference walls; +Z up. Write the chosen corner and walls down with the measurements.
- **Processed image**: the frame the pipeline analyses (2304 x 1296), origin top-left. nvstreammux scales camera
  frames without padding; snapshots taken at another resolution are converted with an explicit `FrameTransform`
  (source size, crop, padding) before fitting.
- **Render (Three.js)**: Y-up, `render = (x, z, -y)`.

## Calibration tiers
| tier | made from | used for |
|---|---|---|
| A approximate | operator clicks without validation | twin/overlay preview only, labelled "approximate" |
| B validated | tape-measured world points: >= 4 well-spread fit points + >= 2 independent validation points, max validation error <= 0.35 m | danger zones, identity geometry - only inside the measured region (+0.5 m), never extrapolated |
| C camera model | intrinsics + extrinsics | not available; camera frustums are not drawn |
Each save is a new version (audited). Degenerate / collinear / duplicate / non-finite points are rejected. A
processed-frame size change marks the camera `transform_changed`; the reference structure image detects
movement (`moved`). Either stops monitoring for that camera until recalibrated. A camera reconnect ends active zone
visits (`camera_reconnected`) and switches measured time alignment off for identity geometry.

## Position observations (`app/spatial/observation.py`)
Built from the existing detector / tracker / pose outputs (no extra inference). Each observation carries camera,
session, stream epoch, tracker id + generation, frame number, time, detection-backed flag (tracker-only boxes have
negative confidence), ground source, world position, uncertainty (m), calibration tier/version, visibility, an
unvalidated posture hint, and an optional CONFIRMED global identity. Ground sources:
`ground_contact` (ankle + knee + hip in standing geometry at the box bottom) - authoritative candidate;
`ankle_uncertain`, `box_bottom` - estimated, large uncertainty, never authoritative; `unknown` - no position.
The box centre is never used. Positions flow to the twin whenever a camera has any tier, independent of
`zones.enabled`.

## Live people in the twin
Anonymous local tracks. Walking = measured motion of validated positions (>= 0.5 m/s over >= 1 s); standing =
validated, low motion, standing geometry; sitting / reclining only with `spatial.posture_states` (unvalidated body
geometry, off by default); otherwise `unknown`. Avatars interpolate toward the last measured position, never
extrapolate, fade after 2 s without evidence and disappear after 12 s. Out-of-order updates are dropped. People
from two cameras are NOT fused unless they share a confirmed identity; labels always show camera, track, state
confidence and observation age. This is visualization of estimated state, not motion capture.

## Measurements needed
See the Calibrate tab and `docs/CALIBRATION.md`: origin corner + walls, room width/depth/height, 6-10 floor marks
per camera with X/Y to ~2 cm (>= 2 kept for validation), and a few room photos for the layout.
