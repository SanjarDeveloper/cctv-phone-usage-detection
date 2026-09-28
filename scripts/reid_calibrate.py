"""Camera calibration for re-identification (docs/REID.md §4). Runs on egox; changes nothing in production.

1. Measure 6-10 floor points visible in BOTH cameras (tape marks / tile corners) with a tape measure, in metres,
   in ONE floor coordinate system. Pick >= 4 for fitting and >= 2 as held-out checks (spread over the area).
2. Get a still per camera and read each point's pixel position (any image viewer):
       python scripts/reid_calibrate.py snapshot --camera office1 --stream c302_2k --out data/reid_office1.jpg
3. Write points.json:
       {"office1": {"fit": [[px, py, fx, fy], ...], "holdout": [[px, py, fx, fy], ...],
                    "overlap": [[fx, fy], ...], "exclusions": [[[fx, fy], ...]], "zones": {"door": [[fx, fy], ...]}},
        "office2": {...}}
4. Fit + validate (held-out error must be <= 0.35 m or the camera stays "invalid_fit"):
       python scripts/reid_calibrate.py fit --points points.json --out data/reid_calibration.json --snapshots data/
   The output also stores a structure signature per camera (data/reid_ref_<cam>.npy) used to detect camera MOVEMENT.
The pixel coordinates are in the PROCESSED frame (config video.width x video.height, 2304 x 1296).
"""
import argparse
import json
import sys
import urllib.request
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.reid import geometry as G  # noqa: E402


def snapshot(a):
    url = f"{a.go2rtc}/api/frame.jpeg?src={a.stream}"
    data = urllib.request.urlopen(url, timeout=15).read()
    Path(a.out).write_bytes(data)
    import cv2
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    print(f"{a.out}: {img.shape[1]} x {img.shape[0]} (scale pixel positions to 2304 x 1296 if different)")


def fit(a):
    import cv2
    pts = json.loads(Path(a.points).read_text())
    out = {"cameras": {}}
    prev = json.loads(Path(a.out).read_text()) if Path(a.out).exists() else {"cameras": {}}
    for cam, p in pts.items():
        version = int(prev["cameras"].get(cam, {}).get("version", 0)) + 1
        fitp, hold = np.asarray(p["fit"], float), np.asarray(p.get("holdout", []), float).reshape(-1, 4)
        cal = G.Calibration(cam, version, fitp[:, :2].tolist(), fitp[:, 2:].tolist(), hold[:, :2].tolist(),
                            hold[:, 2:].tolist(), overlap=p.get("overlap", []), exclusions=p.get("exclusions", []),
                            zones=p.get("zones", {})).fit()
        fit_err = G.reprojection_error(np.asarray(cal.H), cal.img_pts, cal.floor_pts)
        print(f"{cam} v{version}: status {cal.status}; fit error max {max(fit_err):.3f} m; "
              f"HELD-OUT error {', '.join(f'{e:.3f}' for e in cal.holdout_error_m) or 'none'} m")
        snap = Path(a.snapshots) / f"reid_{cam}.jpg"
        if snap.exists():
            gray = cv2.imread(str(snap), cv2.IMREAD_GRAYSCALE)
            gray = cv2.resize(gray, (192, 108))                   # same scale as the runtime check (every 12th px)
            sig = G.structure_signature(gray)
            np.save(Path(a.out).with_name(f"reid_ref_{cam}.npy"), sig)
            cal.reference_sig_sha = str(abs(hash(sig.tobytes())))
        else:
            print(f"  no snapshot {snap}: movement detection disabled for {cam}")
        out["cameras"][cam] = json.loads(cal.to_json())
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(f"written {a.out}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--camera", required=True)
    s.add_argument("--stream", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--go2rtc", default="http://127.0.0.1:1984")
    f = sub.add_parser("fit")
    f.add_argument("--points", required=True)
    f.add_argument("--out", default="data/reid_calibration.json")
    f.add_argument("--snapshots", default="data")
    a = ap.parse_args()
    snapshot(a) if a.cmd == "snapshot" else fit(a)


if __name__ == "__main__":
    main()
