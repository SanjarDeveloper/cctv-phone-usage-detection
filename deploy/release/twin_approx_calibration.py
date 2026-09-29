"""Store an APPROXIMATE floor calibration for both cameras (tier 'approximate': shown as 'estimated' in the twin, never
used by danger-zone monitoring or identity geometry).

Method (2026-09-29, by eye): landmarks were picked on a still of each camera (pixels in the 2304x1296 processed frame,
listed below in a 2000-px-wide display frame) and paired with the position of the same object in the 3D layout
(revision 10). The layout itself is approximate, so this registers the picture onto THE LAYOUT, not onto tape-measured
floor. Checked by overlaying the layout on each still and by mapping the people seated in the pictures (after the third
pass the confirmed seated people land about 0.1 m from their chairs). Expected error 0.5 to 1 m. Replace it with measured points (tier 'validated')
through the Digital twin > Calibrate wizard when the floor has been measured.

  python deploy/release/twin_approx_calibration.py [--db path] [--dry] [--camera office2]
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
        (530, 520, 2.40, 4.5),                  # far end, desk row 2
        (940, 410, 4.05, 4.5),                  # far end, desk row 3
        (1135, 358, 5.80, 4.5),                 # far end, desk row 4
        (850, 352, 3.65, 5.05),                 # mobile whiteboard stand base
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


# People seated at their desks (2026-09-29 12:20-12:50): the foot pixel the system itself uses for them (box bottom, RAW
# processed-frame pixels, from the pipeline log) paired with the layout chair they sit on. CONFIRMED by the operator:
# the man at C3 (desk D1) and the man at C12 (desk D4), both facing the same way as their chair (west). Three samples
# each; weighted x6 so seated people, the common case, land on their chairs. Two shaky landmarks (the far end of the
# leftmost desk and the extrapolated bottom-left point) were dropped: with them the fit was 0.5 m worse. Independent
# check, not used in the fit: the man in green earlier at C6 lands 0.16 m from it.
PEOPLE = {
    "office2": [(252, 904, 1.20, 3.50), (244, 899, 1.20, 3.50), (257, 881, 1.20, 3.50),
                (1488, 472, 6.45, 3.35), (1526, 487, 6.45, 3.35), (1505, 485, 6.45, 3.35)],
}
PEOPLE_WEIGHT = 6


def build(camera: str) -> CameraCalibration:
    pts = ANCHORS[camera]
    img = [[x * K, y * K] for x, y, _, _ in pts]
    world = [[X, Y] for _, _, X, Y in pts]
    for px, py, X, Y in PEOPLE.get(camera, []):                  # distinct points: the library rejects duplicates
        img.append([px, py])
        world.append([X, Y])
    cal = CameraCalibration(camera, "approximate", 0, FrameTransform(W, H, W, H).as_dict(), img, world).fit()
    if cal.status == "approximate" and camera in PEOPLE:          # weighted refit: the people count PEOPLE_WEIGHT times
        import cv2
        import numpy as np
        a = np.array(img + (img[-len(PEOPLE[camera]):]) * (PEOPLE_WEIGHT - 1), np.float64)
        b = np.array(world + (world[-len(PEOPLE[camera]):]) * (PEOPLE_WEIGHT - 1), np.float64)
        Hm, _ = cv2.findHomography(a, b, 0)                          # image px -> world m
        cal.H, cal.Hinv = Hm.tolist(), np.linalg.inv(Hm).tolist()
        proj = cv2.perspectiveTransform(np.array(img, np.float64)[None], Hm)[0]
        cal.fit_error_m = round(float(np.linalg.norm(proj - np.array(world), axis=1).mean()), 3)
    return cal


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--camera", default=None, help="only this camera")
    a = ap.parse_args()
    cfg = yaml.safe_load(open("config.yaml"))
    db = a.db or cfg["storage"]["db"]
    store = CalibrationStore(db, "data/calib")
    for cam in ([a.camera] if a.camera else ANCHORS):
        cal = build(cam)
        print(f"{cam}: status={cal.status} mean fit error={cal.fit_error_m} m over {len(cal.fit_img)} landmarks")
        if cal.status != "approximate":
            sys.exit(f"{cam}: not stored ({cal.status})")
        if not a.dry:
            cal = store.save(cal, "claude: approximate registration (hand-picked landmarks, 2026-09-29)")
            print(f"  stored as version {cal.version}")


if __name__ == "__main__":
    main()
