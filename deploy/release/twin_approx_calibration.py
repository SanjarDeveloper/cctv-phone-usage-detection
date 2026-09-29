"""Store an APPROXIMATE floor calibration for both cameras (tier 'approximate': shown as 'estimated' in the twin, never
used by danger-zone monitoring or identity geometry).

Method (2026-09-29, by eye): landmarks were picked on a still of each camera (pixels in the 2304x1296 processed frame,
listed below in a 2000-px-wide display frame) and paired with the position of the same object in the 3D layout
(revision 10). The layout itself is approximate, so this registers the picture onto THE LAYOUT, not onto tape-measured
floor. Checked by overlaying the layout on each still and by mapping the people seated in the pictures (they land
0.1 to 1.2 m from the chairs they sit on). Expected error 0.5 to 1 m. Replace it with measured points (tier 'validated')
through the Digital twin > Calibrate wizard when the floor has been measured.

  python deploy/release/twin_approx_calibration.py [--db path] [--dry]
"""
import argparse
import sys

import yaml

sys.path.insert(0, ".")
from app.spatial.calibration import CalibrationStore, CameraCalibration  # noqa: E402
from app.spatial.frames import FrameTransform  # noqa: E402

W, H = 2304, 1296
K = W / 2000.0                                  # display px (2000 wide) -> processed px
# (display x, display y, world X m, world Y m)
ANCHORS = {
    "office2": [                                # desk area: far = +Y (toward the shelf), right = +X (toward the lounge)
        (30, 615, 0.45, 4.5),                   # far end, leftmost desk row
        (530, 520, 2.40, 4.5),                  # far end, desk row 2
        (940, 410, 4.05, 4.5),                  # far end, desk row 3
        (1135, 358, 5.80, 4.5),                 # far end, desk row 4
        (850, 352, 3.65, 5.05),                 # mobile whiteboard stand base
        (200, 1125, 0.45, 1.0),                 # leftmost row at the bottom of the picture
        (1200, 1125, 2.40, 1.0),                # row 2 at the bottom of the picture
        (2000, 1010, 6.50, 1.0),                # right edge of the picture
    ],
    "office1": [                                # lounge camera looking toward -X: far = -X (window wall), right = +Y
        (1230, 585, 5.85, 5.30),                # palm in the white pot
        (420, 700, 10.2, 2.30),                 # beanbag cluster
        (480, 435, 10.05, 1.10),                # dark cabinet under the TV
        (790, 125, -0.10, 0.95),                # far desk row, left end (tabletop, shifted 0.6 m for its height)
        (1240, 205, -0.10, 4.15),               # far desk row, right end
        (1000, 1120, 11.9, 4.00),               # bottom of the picture
        (1900, 1000, 11.5, 7.20),               # bottom right, at the big shelf
    ],
}


def build(camera: str) -> CameraCalibration:
    pts = ANCHORS[camera]
    img = [[x * K, y * K] for x, y, _, _ in pts]
    world = [[X, Y] for _, _, X, Y in pts]
    return CameraCalibration(camera, "approximate", 0, FrameTransform(W, H, W, H).as_dict(), img, world).fit()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    cfg = yaml.safe_load(open("config.yaml"))
    db = a.db or cfg["storage"]["db"]
    store = CalibrationStore(db, "data/calib")
    for cam in ANCHORS:
        cal = build(cam)
        print(f"{cam}: status={cal.status} mean fit error={cal.fit_error_m} m over {len(cal.fit_img)} landmarks")
        if cal.status != "approximate":
            sys.exit(f"{cam}: not stored ({cal.status})")
        if not a.dry:
            cal = store.save(cal, "claude: approximate registration (hand-picked landmarks, 2026-09-29)")
            print(f"  stored as version {cal.version}")


if __name__ == "__main__":
    main()
