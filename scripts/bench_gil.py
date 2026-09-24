"""python scripts/bench_gil.py [--proc]   (--proc: reports in a spawned worker pool, as in production)

Does Assistant traffic delay a Python frame-probe-like loop in the same process (GIL contention)?

A thread wakes every 33 ms (30 fps) and does ~2 ms of Python work, like the DeepStream probe; we record
how late each wake-up is, first idle, then while 4 concurrent 7-day / 30-day reports run.
"""
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_PROC = "--proc" in sys.argv
sys.argv = [sys.argv[0]]
import bench_analytics as B  # noqa: E402
from app.analytics.periods import resolve  # noqa: E402
from app.analytics.queries import Access, Reports, Snapshot  # noqa: E402


def probe(stop, lat):
    nxt = time.perf_counter()
    while not stop.is_set():
        nxt += 0.033
        d = nxt - time.perf_counter()
        if d > 0:
            time.sleep(d)
        lat.append((time.perf_counter() - nxt) * 1000)
        x = 0
        for i in range(20000):                     # ~2 ms of Python work
            x += i * i


def run(label, work):
    lat, stop = [], threading.Event()
    t = threading.Thread(target=probe, args=(stop, lat))
    t.start()
    work()
    stop.set()
    t.join()
    lat.sort()
    print(f"{label:34s} probe lateness p50 {statistics.median(lat):5.1f} ms  p95 {lat[int(.95 * len(lat))]:5.1f} ms"
          f"  max {lat[-1]:5.1f} ms  ({len(lat)} frames)")


def main():
    import tempfile
    now = time.time()
    path = str(Path(tempfile.mkdtemp()) / "g.db")
    B.build(path, 30, 500, now)
    acc = Access("b", "superadmin", ("office2", "office1"), True)

    def q(n):
        with Snapshot(path, now) as s:
            Reports(s, acc, B.CAMS, "Asia/Tashkent").get_usage_summary(resolve({"kind": "last_n_days", "n": n}, now))

    run("idle (no chat)", lambda: time.sleep(5))
    run("4 x 7-day summaries in parallel", lambda: list(ThreadPoolExecutor(4).map(q, [7] * 16)))
    run("2 x 30-day summaries in parallel", lambda: list(ThreadPoolExecutor(2).map(q, [30] * 4)))
    run("today summaries x40", lambda: [q(1) for _ in range(40)])


def _q_proc(path, now, n):
    from app.analytics.queries import Access as A, Reports as Rp, Snapshot as S
    from app.analytics.periods import resolve as rs
    with S(path, now) as s:
        Rp(s, A("b", "superadmin", ("office2", "office1"), True), B.CAMS, "Asia/Tashkent").get_usage_summary(
            rs({"kind": "last_n_days", "n": n}, now))


def main_proc():
    import multiprocessing
    import tempfile
    from concurrent.futures import ProcessPoolExecutor
    now = time.time()
    path = str(Path(tempfile.mkdtemp()) / "g.db")
    B.build(path, 30, 500, now)
    pool = ProcessPoolExecutor(2, mp_context=multiprocessing.get_context("spawn"))
    list(pool.map(_q_proc, [path], [now], [1]))                 # warm the workers
    run("PROCESS POOL: 2 x 30-day summaries", lambda: list(pool.map(_q_proc, [path] * 4, [now] * 4, [30] * 4)))
    run("PROCESS POOL: 4 x 7-day summaries", lambda: list(pool.map(_q_proc, [path] * 16, [now] * 16, [7] * 16)))
    pool.shutdown()


if __name__ == "__main__":
    main_proc() if _PROC else main()
