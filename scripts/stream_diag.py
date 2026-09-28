"""Bounded camera-stream diagnosis (runs on egox; changes nothing; stores nothing but counts).

    python3 scripts/stream_diag.py [--seconds 20] [--streams c302_2k,cam2_2k] [--rtsp rtsp://127.0.0.1:8554]
                                   [--go2rtc http://127.0.0.1:1984]

For each stream, in parallel, for a FIXED window:
  go2rtc   producer bytes at start/end (does the camera session deliver data?)
  decode   ffprobe decodes the go2rtc RTSP output: decoded frames, PTS span, fps, keyframes, PTS gaps > 0.5 s,
           decoder error lines (counted by kind; URLs redacted)
Interpretation (A-D in docs/STREAMS.md): no producer bytes = A (camera/P2P); bytes but few decodable frames or
reference errors = A/B (broken GOP from the camera session); good decode here while the app shows no frames = C/D.
"""
import argparse
import json
import re
import subprocess
import threading
import time
import urllib.request


def g2r_bytes(api, name):
    try:
        d = json.load(urllib.request.urlopen(f"{api}/api/streams", timeout=5))
        return sum(p.get("bytes_recv", 0) for p in (d.get(name) or {}).get("producers") or [])
    except Exception:
        return None


def decode(rtsp, name, seconds, out):
    cmd = ["ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-select_streams", "v:0",
           "-show_entries", "frame=pts_time,pict_type", "-of", "csv=p=0", "-read_intervals", f"%+{seconds}",
           f"{rtsp}/{name}"]
    t0 = time.monotonic()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=seconds + 15, stdin=subprocess.DEVNULL)
        stdout, stderr = r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        stdout, stderr = (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""), "timeout"
    rows = [l.split(",") for l in stdout.splitlines() if l.strip()]
    def _f(r):
        for x in r:
            try:
                return float(x)
            except ValueError:
                pass
        return None
    ts = [v for v in (_f(r) for r in rows) if v is not None]
    gaps = sorted(b - a for a, b in zip(ts, ts[1:]))
    errs = {}
    for line in stderr.splitlines():
        k = re.sub(r"rtsp://\S+", "<url>", re.sub(r"0x[0-9a-f]+", "", line))
        k = re.sub(r"\d+", "N", k)[:80]
        errs[k] = errs.get(k, 0) + 1
    out[name] = {"decoded_frames": len(rows), "pts_span_s": round(ts[-1] - ts[0], 2) if len(ts) > 1 else 0,
                 "fps": round(len(ts) / (ts[-1] - ts[0]), 2) if len(ts) > 1 and ts[-1] > ts[0] else 0,
                 "keyframes": sum(1 for r in rows if "I" in r),
                 "max_pts_gap_s": round(gaps[-1], 2) if gaps else None,
                 "gaps_over_0_5s": sum(1 for g in gaps if g > 0.5), "wall_s": round(time.monotonic() - t0, 1),
                 "decoder_errors": dict(sorted(errs.items(), key=lambda kv: -kv[1])[:5])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=20)
    ap.add_argument("--streams", default="c302_2k,cam2_2k")
    ap.add_argument("--rtsp", default="rtsp://127.0.0.1:8554")
    ap.add_argument("--go2rtc", default="http://127.0.0.1:1984")
    a = ap.parse_args()
    names = a.streams.split(",")
    b0 = {n: g2r_bytes(a.go2rtc, n) for n in names}
    out, th = {}, []
    for n in names:
        t = threading.Thread(target=decode, args=(a.rtsp, n, min(a.seconds, 60), out))
        t.start()
        th.append(t)
    for t in th:
        t.join()
    b1 = {n: g2r_bytes(a.go2rtc, n) for n in names}
    for n in names:
        d = out.get(n, {})
        if b0[n] is not None and b1[n] is not None:
            d["go2rtc_bytes_per_s"] = round((b1[n] - b0[n]) / max(1, d.get("wall_s", a.seconds)))
            d["go2rtc_counter_reset"] = b1[n] < b0[n]
        print(json.dumps({"stream": n, **d}))


if __name__ == "__main__":
    main()
