# Camera geometry and time alignment (identity matcher)

Status: **not calibrated, not synchronized**. Geometry matching is OFF (`reid.engine.sync_measured: false`,
no `reid.calibration_file`). Nothing in this document has been measured yet.

## 1. What each kind of calibration is for

| | Floor-plane homography (this project) | NVIDIA MV3DT camera model |
|---|---|---|
| maps | image pixels of ONE camera -> office floor (x, y metres) | 3D world <-> image pixels (3x4 projection per camera) |
| needs | >= 4 floor points per camera (+ >= 2 held out) | intrinsics (focal, principal point, distortion) + extrinsics (pose) in one world frame, usually a calibration target / many 3D points |
| good for | "are these two people standing at the same floor spot" | full multi-view 3D tracking |
| tool | `scripts/reid_calibrate.py` | NVIDIA AutoMagicCalib or a manual camera calibration; NOT this tool |

A floor homography is **not** an MV3DT calibration and must not be presented as one.

## 2. Floor points - checklist for the person measuring

1. Pick ONE office coordinate system: origin = a fixed room corner on the floor, x along one wall, y along the
   other, metres. Write it down (a sketch with the origin marked).
2. For EACH camera separately, mark **6-10 floor points** that this camera sees clearly:
   - spread over the whole visible floor (near, far, left, right) - not clustered, not on one line;
   - on the floor itself (tile corners, tape crosses), never on desks or chair legs;
   - points do NOT need to be visible in both cameras; but every point is measured in the same (x, y) system.
3. Tape-measure each point's (x, y) from the origin, to about 2 cm. Two people, measured twice.
4. Label points P1, P2, ... and note which camera sees each.
5. Snapshot each camera (records the image size used for reading pixels):
   `python3 scripts/reid_calibrate.py snapshot --camera office1 --stream c302_2k --out data/calib/office1.jpg`
   (same for office2 / cam2_2k). Read each point's pixel position on that snapshot.
6. Put >= 4 points per camera under "fit" and >= 2 others under "holdout" in `points.json`, then run `fit`.
   A calibration is accepted only if held-out error <= 0.35 m and the points are well spread; otherwise it is
   stored as rejected and geometry stays off for that camera.

Annotated example (office2, schematic):

```
   image (2304 x 1296)                      floor (metres)
   +-----------------------------+          y
   |  P3 x           x P4        |          ^   P3 (1.2, 6.0)   P4 (4.8, 6.1)
   |                             |          |
   |        (desks: NOT used)    |          |   P5 (2.9, 4.0)  <- held out
   |   P1 x      P5 x      x P2  |          |   P1 (0.9, 2.1)   P2 (5.1, 2.0)
   |          x P6               |          |   P6 (2.0, 1.2)  <- held out
   +-----------------------------+          +------------------------> x   origin = door-side corner
```

## 3. Ground contact

Only VISIBLE ankle keypoints (confidence >= 0.5, box not truncated at the frame bottom) are projected. A box centre
or a box bottom is never used: a seated person behind a desk has no floor position (unknown, not rejected - the
person is still tracked and matched on appearance with weaker evidence).

## 4. Time alignment

Provenance: frames carry their ARRIVAL time in the pipeline (nvstreammux `attach_sys_ts`), after Xiaomi P2P,
go2rtc and the RTSP jitter buffer. Host NTP does not make camera captures simultaneous; sequential snapshots
cannot measure an offset.

Procedure (`scripts/reid_time_offset.py --a c302_2k --b cam2_2k --seconds 60 --out data/reid_time_offset.json`):
while it runs, flash a phone torch >= 6 times, 3-5 s apart, at a spot BOTH cameras see. The tool reports the
median offset, MAD, max deviation and a verdict. Usable = >= 5 matched events, MAD <= 0.10 s, max deviation
<= 0.25 s. Resolution is about one frame interval; auto-exposure and rolling shutter smear onsets by up to a frame.
Only a usable result may be copied into `reid.engine.camera_offset_s` with `sync_measured: true`. Any camera
reconnect switches `sync_measured` off again at runtime (buffering changes) until re-measured.

## 5. MV3DT (not planned without approval)

MV3DT would need a proper per-camera camera model (section 1), synchronized streams and MQTT between trackers, and
replaces the tracker configuration of the detection pipeline. It covers simultaneous views only; the same-day
gallery, re-entry, review and permission layers of this project would still be needed.
