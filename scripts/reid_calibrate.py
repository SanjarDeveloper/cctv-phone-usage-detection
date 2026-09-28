"""Floor-plane calibration for the lightweight identity matcher (docs/CALIBRATION.md). Runs on egox; changes
nothing in production until the output file is referenced by `reid.calibration_file`.

WHAT THIS IS: one planar homography per camera, image -> office floor (metres). It is NOT a camera model for NVIDIA
MV3DT (that needs intrinsics + extrinsics / a 3x4 world-to-pixel projection per camera; see docs/CALIBRATION.md §5).

1. Choose ONE office coordinate system (origin = a room corner, x along one wall, y along the other, metres).
2. Per camera: tape-measure >= 6 floor points that this camera sees (tile corners, tape marks), spread over the
   whole visible floor. Points do NOT need to be visible in both cameras. Use >= 4 to fit, >= 2 held out.
3. Snapshot each camera (records the snapshot resolution; you read pixel positions on THIS image):
       python3 scripts/reid_calibrate.py snapshot --camera office1 --stream c302_2k --out data/calib/office1.jpg
4. points.json (pixel positions on the snapshot image, floor positions in metres):
       {"office1": {"fit": [[px, py, fx, fy], ...], "holdout": [[px, py, fx, fy], ...], "measured_by": "tape, 2 people"},
        "office2": {...}}
5. Fit + validate:
       python3 scripts/reid_calibrate.py fit --points points.json --out data/reid_calibration.json --snapshots data/calib
   Pixel positions are converted to the PROCESSED frame (video.width x video.height, nvstreammux scaling without
   padding). Degenerate point sets (clustered, collinear, duplicate) and held-out error > 0.35 m are REJECTED.
   The structure signature of each snapshot is stored for camera-movement detection.
"""
import argparse
import hashlib
import json
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.reid import geometry as G  # noqa: E402


def snapshot(a):
    url = f"{a.go2rtc}/api/frame.jpeg?src={a.stream}"
    data = urllib.request.urlopen(url, timeout=15).read()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_bytes(data)
    import cv2
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    Path(a.out).with_suffix(".json").write_text(json.dumps({"camera": a.camera, "stream": a.stream,
                                                            "size": [img.shape[1], img.shape[0]], "t": time.time()}))
    print(f"{a.out}: {img.shape[1]} x {img.shape[0]} - read pixel positions on THIS image")


def build(cam, p, snap_meta, frame_size, version) -> G.Calibration:
    src = tuple(snap_meta.get("size") or frame_size)
    sx, sy = frame_size[0] / src[0], frame_size[1] / src[1]
    fitp = np.asarray(p["fit"], float).reshape(-1, 4)
    hold = np.asarray(p.get("holdout", []), float).reshape(-1, 4)
    scale = lambda arr: (arr[:, :2] * [sx, sy]).tolist()   # noqa: E731
    return G.Calibration(cam, version, scale(fitp), fitp[:, 2:].tolist(), scale(hold), hold[:, 2:].tolist(),
                         frame_size=tuple(frame_size), source_size=src, created=time.time(),
                         measured_by=str(p.get("measured_by", ""))[:80], overlap=p.get("overlap", []),
                         exclusions=p.get("exclusions", []), zones=p.get("zones", {})).fit()


def fit(a):
    import cv2
    pts = json.loads(Path(a.points).read_text())
    prev = json.loads(Path(a.out).read_text()) if Path(a.out).exists() else {"cameras": {}}
    out = {"cameras": {}, "kind": "floor_homography_per_camera", "not_for": "NVIDIA MV3DT (needs 3x4 projection)"}
    ok = True
    for cam, p in pts.items():
        version = int(prev["cameras"].get(cam, {}).get("version", 0)) + 1
        meta_f = Path(a.snapshots) / f"{cam}.json"
        meta = json.loads(meta_f.read_text()) if meta_f.exists() else {}
        cal = build(cam, p, meta, (a.width, a.height), version)
        if cal.H is not None:
            fit_err = G.reprojection_error(np.asarray(cal.H), cal.img_pts, cal.floor_pts)
            print(f"{cam} v{version}: {cal.status}; fit error max {max(fit_err):.3f} m; held-out "
                  f"{', '.join(f'{e:.3f}' for e in cal.holdout_error_m) or 'NONE (unvalidated)'} m")
        else:
            print(f"{cam} v{version}: REJECTED ({cal.status})")
        ok &= cal.status == "valid"
        snap = Path(a.snapshots) / f"{cam}.jpg"
        if snap.exists():
            gray = cv2.resize(cv2.imread(str(snap), cv2.IMREAD_GRAYSCALE), (192, 108))
            sig = G.structure_signature(gray)
            np.save(Path(a.out).with_name(f"reid_ref_{cam}.npy"), sig)
            cal.reference_sig_sha = hashlib.sha256(sig.tobytes()).hexdigest()[:16]
        else:
            print(f"  no snapshot {snap}: movement detection disabled for {cam}")
        out["cameras"][cam] = json.loads(cal.to_json())
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(f"written {a.out}" + ("" if ok else "  (NOT all cameras valid - geometry stays off for them)"))
    return ok


def main(argv=None):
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
    f.add_argument("--snapshots", default="data/calib")
    f.add_argument("--width", type=int, default=2304)
    f.add_argument("--height", type=int, default=1296)
    a = ap.parse_args(argv)
    return snapshot(a) if a.cmd == "snapshot" else fit(a)


if __name__ == "__main__":
    main()
