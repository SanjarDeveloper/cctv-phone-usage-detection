"""Inter-camera time offset (docs/CALIBRATION.md §4). Runs on egox; changes nothing in production.

Timestamp provenance: the pipeline stamps each frame with its ARRIVAL time (nvstreammux attach_sys_ts), after the
Xiaomi P2P / go2rtc / RTSP jitter buffer. Host NTP says nothing about when either camera CAPTURED a frame, and
sequential snapshots cannot measure an offset. This tool measures the arrival-time offset of a SHARED visible event:

  While it runs, flash a bright light (phone torch) >= 6 times, 3-5 s apart, at a spot BOTH cameras see.
  For each stream it keeps only the mean brightness of the frame and its arrival time (no image is stored),
  detects the flash onsets, pairs them, and reports: median offset (b - a), robust spread (MAD), max deviation,
  matched events and a verdict. Limits: resolution is about one frame interval (~50-100 ms at 10-20 fps);
  auto-exposure and rolling shutter smear the onset by up to one frame.

    python3 scripts/reid_time_offset.py --a c302_2k --b cam2_2k --seconds 60 [--out data/reid_time_offset.json]

VERDICT usable = >= 5 matched events AND MAD <= 0.10 s AND max deviation <= 0.25 s. Only a usable result may set
`reid.engine.camera_offset_s` + `sync_measured: true`; a camera reconnect invalidates it (the runtime switches
geometry matching off again until it is re-measured).
"""
import argparse
import json
import statistics
import threading
import time
from pathlib import Path

import numpy as np


def series(url, seconds, out):
    import cv2
    cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
    t_end = time.time() + seconds
    while time.time() < t_end:
        ok, frame = cap.read()
        t = time.time()
        if not ok:
            time.sleep(0.05)
            continue
        out.append((t, float(cv2.resize(frame, (64, 36)).mean())))
    cap.release()


def onsets(s, k=4.0, min_gap=1.5):
    """Flash ONSETS: first frame of each brightness jump above median + k * MAD."""
    if len(s) < 10:
        return []
    t = np.array([x[0] for x in s])
    v = np.array([x[1] for x in s])
    med = np.median(v)
    mad = np.median(np.abs(v - med)) or 1.0
    out = []
    jump = max(k * mad, 0.15 * med, 8.0)                  # an absolute jump too: sensor noise is never a flash
    for i in np.where(v - med > jump)[0]:
        if not out or t[i] - out[-1] > min_gap:
            out.append(float(t[i]))
    return out


def estimate(fa, fb, max_pair_s=1.0) -> dict:
    d = []
    for x in fa:
        y = min(fb, key=lambda y: abs(y - x)) if fb else None
        if y is not None and abs(y - x) <= max_pair_s:
            d.append(y - x)
    if not d:
        return {"matched": 0, "verdict": "unusable: no matched events"}
    med = statistics.median(d)
    mad = statistics.median(abs(x - med) for x in d)
    dev = max(abs(x - med) for x in d)
    ok = len(d) >= 5 and mad <= 0.10 and dev <= 0.25
    return {"matched": len(d), "offset_s": round(med, 3), "mad_s": round(mad, 3), "max_dev_s": round(dev, 3),
            "verdict": "usable" if ok else "unusable: " + ("too few events" if len(d) < 5 else "spread too large")}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", required=True)
    ap.add_argument("--b", required=True)
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--rtsp", default="rtsp://127.0.0.1:8554")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    sa, sb = [], []
    th = [threading.Thread(target=series, args=(f"{a.rtsp}/{n}", min(a.seconds, 180), s)) for n, s in ((a.a, sa), (a.b, sb))]
    for x in th:
        x.start()
    for x in th:
        x.join()
    r = {"a": a.a, "b": a.b, "frames": [len(sa), len(sb)], "events": [len(onsets(sa)), len(onsets(sb))],
         "frame_interval_s": [round((s[-1][0] - s[0][0]) / max(1, len(s)), 3) if s else None for s in (sa, sb)],
         "measured_at": time.time(), **estimate(onsets(sa), onsets(sb))}
    print(json.dumps(r, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(r, indent=1))
    return r


if __name__ == "__main__":
    main()
