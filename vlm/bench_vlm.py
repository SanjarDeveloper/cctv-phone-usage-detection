"""Throughput of vlm-service at different concurrency levels (what the scheduler can afford)."""
import glob, time, concurrent.futures as cf, httpx, statistics
imgs = [open(f, "rb").read() for f in sorted(glob.glob("/media/egox/42/VLM_TEST/crops/live_*.jpg"))]
c = httpx.Client(timeout=10)
def one(i):
    r = c.post("http://127.0.0.1:8765/check", content=imgs[i % len(imgs)]); return r.json()["ms"]
for conc in (1, 2, 4, 8):
    n = 48; t = time.perf_counter()
    with cf.ThreadPoolExecutor(conc) as ex: lat = list(ex.map(one, range(n)))
    dt = time.perf_counter() - t
    print(f"concurrency {conc}: {n/dt:5.1f} checks/s, server latency median {statistics.median(lat):.0f} ms")
