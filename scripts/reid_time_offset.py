"""Inter-camera time offset for re-identification (docs/REID.md §4). Runs on egox; changes nothing in production.

Arrival times differ from capture times (Xiaomi P2P, go2rtc, jitter buffer); nothing guarantees the two cameras
are aligned. Procedure: while this runs, flash a bright light (phone torch) 5-8 times, a few seconds apart, at a
spot BOTH cameras see. For each camera the tool reads the go2rtc RTSP stream and keeps ONLY the mean brightness of
a small region per frame with its ARRIVAL time (no image is stored), finds the flashes and reports the offset of
the second camera relative to the first (median + spread over flashes). Put the result into
`reid.engine.camera_offset_s` (capture = arrival - offset) and re-measure after camera / network changes.

    python scripts/reid_time_offset.py --a c302_2k --b cam2_2k --seconds 60 [--rtsp rtsp://127.0.0.1:8554]
"""
import argparse
import statistics
import threading
import time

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
        small = cv2.resize(frame, (64, 36))
        out.append((t, float(small.mean())))
    cap.release()


def flashes(s, k=4.0, min_gap=1.5):
    t = np.array([x[0] for x in s])
    v = np.array([x[1] for x in s])
    med = np.median(v)
    mad = np.median(np.abs(v - med)) or 1.0
    up = np.where((v - med) / mad > k)[0]
    out = []
    for i in up:
        if not out or t[i] - out[-1] > min_gap:
            out.append(t[i])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", required=True)
    ap.add_argument("--b", required=True)
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--rtsp", default="rtsp://127.0.0.1:8554")
    a = ap.parse_args()
    sa, sb = [], []
    th = [threading.Thread(target=series, args=(f"{a.rtsp}/{n}", a.seconds, s)) for n, s in ((a.a, sa), (a.b, sb))]
    for x in th:
        x.start()
    for x in th:
        x.join()
    fa, fb = flashes(sa), flashes(sb)
    pairs = [(x, min(fb, key=lambda y: abs(y - x))) for x in fa if fb]
    d = [y - x for x, y in pairs if abs(y - x) < 3]
    print(f"frames {len(sa)} / {len(sb)}; flashes {len(fa)} / {len(fb)}; matched {len(d)}")
    if len(d) >= 3:
        print(f"offset {a.b} - {a.a}: median {statistics.median(d):+.3f} s, spread {max(d) - min(d):.3f} s "
              f"(frame interval ~{(sa[-1][0] - sa[0][0]) / max(1, len(sa)):.3f} s)")
    else:
        print("not enough matched flashes - repeat with a brighter light / clearer spot")


if __name__ == "__main__":
    main()
