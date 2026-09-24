"""Large synthetic benchmark (default 90 days x 1000 incidents/day, ~2.8 M evidence intervals, ~20x current
production volume). Laptop / isolated machine only - never on the detection host.

    python scripts/bench_large.py [--days 90] [--per-day 1000]
"""
import argparse
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
sys_argv, sys.argv = sys.argv, [sys.argv[0]]
import bench_analytics as B  # noqa: E402
sys.argv = sys_argv
from app.analytics.periods import resolve  # noqa: E402
from app.analytics.queries import Access, Reports, Snapshot  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--per-day", type=int, default=1000)
    a = ap.parse_args()
    now = time.time()
    p = str(Path(tempfile.mkdtemp()) / "huge.db")
    t = time.perf_counter()
    n_ev, n_seg = B.build(p, a.days, a.per_day, now)
    print(f"built {n_ev} incidents / {n_seg} evidence intervals in {time.perf_counter() - t:.0f} s, "
          f"{Path(p).stat().st_size / 1e6:.0f} MB")
    acc = Access("b", "superadmin", ("office2", "office1"), True)
    n = min(a.days, 92)
    for name, spec, fn in [(f"summary {n} days", {"kind": "last_n_days", "n": n}, lambda R, P: R.get_usage_summary(P)),
                           (f"daily trend {n} days", {"kind": "last_n_days", "n": n}, lambda R, P: R.get_usage_trend(P, "day")),
                           (f"latest incidents {n} days", {"kind": "last_n_days", "n": n}, lambda R, P: R.find_incidents(P, order="latest")),
                           ("camera ranking 7 days", {"kind": "last_n_days", "n": 7}, lambda R, P: R.get_usage_ranking(P, "camera")),
                           ("summary today", {"kind": "today"}, lambda R, P: R.get_usage_summary(P))]:
        tracemalloc.start()
        t = time.perf_counter()
        with Snapshot(p, now) as s:
            fn(Reports(s, acc, B.CAMS, "Asia/Tashkent"), resolve(spec, now))
        ms = (time.perf_counter() - t) * 1000
        peak = tracemalloc.get_traced_memory()[1] / 1e6
        tracemalloc.stop()
        print(f"{name:28s} {ms:8.0f} ms   peak Python memory {peak:6.0f} MB")


if __name__ == "__main__":
    main()
