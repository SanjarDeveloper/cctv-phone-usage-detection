"""VLM verification: who to check next, and talking to vlm-service - off the video thread.

Flow
----
  probe (video thread)                       dispatcher thread(s)             results thread (App)
  wants(key, cls)? -> copy crop ROI -> offer() -> pending{key: latest job}
                                                pick best job, drop if stale,
                                                JPEG encode, POST /check  ---->  results queue
                                                circuit breaker on failures        -> EpisodeManager

* ONE global scheduler for all cameras. Classes, highest priority first:
    confirm   - person already has a candidate / active episode (closest to confirmation first)
    new       - phone attributed to the person (near wrist / pose unknown / ambiguous owner)
    far       - phone attributed but the visible wrists are far from it (desk phone?)
    discovery - no phone detected: checked rarely, so detector misses do not exclude anyone forever
  Every `reserve_every`-th dispatch goes to the oldest non-confirm job, so a long confirmation
  never starves new candidates / discovery.
* Pending work is bounded: one job per person (a newer crop REPLACES the older one) and at most
  `max_pending` jobs overall (the lowest-priority, oldest job is dropped). Jobs older than
  `max_crop_age_s` at dispatch time are discarded, not sent.
* Answers are parsed strictly (parse_answer). Anything malformed or ambiguous is "unk".
* Failures open a circuit breaker with exponential backoff; while open nothing is sent and the
  health endpoint says so. A half-open probe request closes it again.
* Bench runs share the same dispatcher at the lowest priority: they never pause production.
"""
from __future__ import annotations

import concurrent.futures as cf
import logging
import queue
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import cv2
import httpx
import numpy as np

log = logging.getLogger("vlm")

CLASSES = ("confirm", "new", "far", "discovery")
RANK = {c: i for i, c in enumerate(CLASSES)}

# ------------------------------------------------------------------ strict answer parsing
POSITIVE = {"screen_use", "phone_call"}
LABELS = {"screen_use", "phone_call", "not_using", "uncertain"}
_ALIASES = {"screen use": "screen_use", "screen-use": "screen_use", "screenuse": "screen_use",
            "phone call": "phone_call", "phone-call": "phone_call", "phonecall": "phone_call",
            "not using": "not_using", "not-using": "not_using", "notusing": "not_using",
            "unknown": "uncertain", "unsure": "uncertain", "unclear": "uncertain"}


def parse_answer(answer: str, fmt: str = "categories") -> tuple[str, str]:
    """-> (label, kind) with kind in pos/neg/unk. Strict: the WHOLE answer must be one label
    (surrounding quotes, whitespace and a final period are tolerated). "using a phone",
    "the phone is on the desk" or a sentence mentioning a phone are NOT positive -> unk."""
    a = (answer or "").strip().lower()
    a = re.sub(r"^[\s\"'`*]+|[\s\"'`*.!]+$", "", a)
    if fmt == "yesno":
        if a in ("yes",):
            return "yes", "pos"
        if a in ("no",):
            return "no", "neg"
        return "malformed" if a not in ("unknown", "uncertain") else "uncertain", "unk"
    a = _ALIASES.get(a, a)
    if a not in LABELS:
        return "malformed", "unk"
    if a in POSITIVE:
        return a, "pos"
    return a, ("neg" if a == "not_using" else "unk")


# ------------------------------------------------------------------ jobs / results
@dataclass
class CropJob:
    key: object                  # episodes.TrackKey
    cls: str                     # one of CLASSES
    camera: str
    capture_mono: float          # when the frame was in the probe (monotonic)
    capture_wall: float
    frame_ts: float | None       # mux arrival (wall, s) from DeepStream, for latency reporting
    roi: np.ndarray              # RGBA pixels of the crop region (a copy)
    target: tuple                # target person box inside roi (x1, y1, x2, y2)
    others: list = field(default_factory=list)   # other people's boxes inside roi
    credit: float = 0.0          # episode credit (confirm priority)
    hint: str = ""               # association level when offered (logged with samples)
    offered_mono: float = 0.0


@dataclass
class Result:
    job: CropJob
    kind: str | None             # pos / neg / unk ; None = request failed
    label: str
    answer: str
    ms: float                    # vlm-service reported inference ms
    rtt_ms: float                # HTTP round trip
    done_mono: float
    jpeg: bytes = b""


class Lat:
    """Rolling latency percentiles (ms)."""

    def __init__(self, n: int = 500):
        self.v: deque = deque(maxlen=n)

    def add(self, ms: float):
        self.v.append(float(ms))

    def pct(self, p: float):
        if not self.v:
            return None
        s = sorted(self.v)
        return round(s[min(len(s) - 1, int(p / 100 * len(s)))], 1)

    def summary(self) -> dict:
        return {"n": len(self.v), "p50": self.pct(50), "p90": self.pct(90), "p95": self.pct(95), "p99": self.pct(99)}


class Breaker:
    def __init__(self, fail_n: int = 3, base_s: float = 2.0, max_s: float = 30.0):
        self.fail_n, self.base_s, self.max_s = fail_n, base_s, max_s
        self.fails = 0
        self.open_until = 0.0
        self.backoff = base_s
        self.half_open = False
        self.opened = 0

    def allow(self, now: float) -> bool:
        if self.fails < self.fail_n:
            return True
        if now >= self.open_until and not self.half_open:
            self.half_open = True          # exactly one trial request
            return True
        return False

    def ok(self):
        self.fails, self.backoff, self.half_open = 0, self.base_s, False

    def fail(self, now: float):
        self.fails += 1
        self.half_open = False
        if self.fails >= self.fail_n:
            if self.open_until <= now:
                self.opened += 1
            self.open_until = now + self.backoff
            self.backoff = min(self.backoff * 2, self.max_s)

    @property
    def state(self) -> str:
        if self.fails < self.fail_n:
            return "closed"
        return "half_open" if self.half_open else "open"


# ------------------------------------------------------------------ the verifier
class Verifier:
    def __init__(self, url: str, cfg: dict):
        self.url = url.rstrip("/")
        self.results: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._pending: dict = {}           # key -> CropJob
        self._last_sent: dict = {}         # key -> monotonic
        self._inflight: set = set()
        self._bench: deque = deque()       # (jpeg, prompt, max_tokens, future)
        self._dispatches = 0
        self.breaker = Breaker()
        self.http = httpx.Client(timeout=httpx.Timeout(3.0, connect=1.0))
        self.lat_rtt, self.lat_vlm, self.lat_wait = Lat(), Lat(), Lat()
        self.c = {"offered": 0, "replaced": 0, "dropped_full": 0, "dropped_stale": 0, "sent": 0,
                  "ok": 0, "errors": 0, "malformed": 0, "bench": 0, "by_class": {c: 0 for c in CLASSES}}
        self.last_ok_mono = 0.0
        self.last_error = ""
        self.apply(cfg)
        self._threads: list[threading.Thread] = []
        self._stop = False

    def apply(self, j: dict):
        """Live settings (judge.* from the Configurator)."""
        self.prompt = j.get("prompt")
        self.max_tokens = int(j.get("max_tokens", 6))
        self.fmt = j.get("answer_format", "categories")
        self.crop_max = int(j.get("crop_max", 756))
        self.mark_target = bool(j.get("mark_target", False))
        self.max_pending = int(j.get("max_pending", 16))
        self.max_crop_age_s = float(j.get("max_crop_age_s", 1.0))
        self.reserve_every = int(j.get("reserve_every", 3))
        self.intervals = {"confirm": float(j.get("confirm_s", 0.4)), "new": float(j.get("new_s", 0.0)),
                          "far": float(j.get("far_s", 1.5)), "discovery": float(j.get("discovery_s", 6.0))}
        self.workers = max(1, int(j.get("max_inflight", 1)))

    def start(self):
        for i in range(3):                       # up to 3; only `workers` are active at a time
            t = threading.Thread(target=self._loop, args=(i,), daemon=True, name=f"vlm-{i}")
            t.start()
            self._threads.append(t)

    # ---------------------------------------------------------------- probe side (cheap)
    def wants(self, key, cls: str, now: float) -> bool:
        """Should the probe copy a fresh crop for this person now?"""
        with self._lock:
            if key in self._inflight:
                return False
            if key in self._pending and cls != "confirm":
                return False                     # confirm crops are refreshed; others keep their slot
            return now - self._last_sent.get(key, -1e9) >= self.intervals[cls]

    def offer(self, job: CropJob):
        job.offered_mono = job.offered_mono or time.monotonic()
        with self._cv:
            self.c["offered"] += 1
            if job.key in self._pending:
                self.c["replaced"] += 1
            elif len(self._pending) >= self.max_pending:
                worst = max(self._pending.values(), key=lambda j: (RANK[j.cls], -j.capture_mono))
                if (RANK[worst.cls], -worst.capture_mono) <= (RANK[job.cls], -job.capture_mono):
                    self.c["dropped_full"] += 1
                    return
                del self._pending[worst.key]
                self.c["dropped_full"] += 1
            self._pending[job.key] = job
            self._cv.notify()

    def forget(self, alive: set):
        """Drop scheduler state of tracks that no longer exist."""
        with self._lock:
            for d in (self._last_sent,):
                for k in [k for k in d if k not in alive]:
                    del d[k]

    # ---------------------------------------------------------------- bench (lowest priority)
    def bench(self, jpeg: bytes, prompt: str, max_tokens: int, timeout: float = 60.0) -> dict:
        fut: cf.Future = cf.Future()
        with self._cv:
            self._bench.append((jpeg, prompt, max_tokens, fut))
            self._cv.notify()
        return fut.result(timeout=timeout)

    # ---------------------------------------------------------------- dispatcher
    def _purge_stale(self, now: float):
        for k, j in list(self._pending.items()):
            if now - j.capture_mono > self.max_crop_age_s:
                del self._pending[k]
                self.c["dropped_stale"] += 1

    def _pick(self, now: float):
        """Called with the lock held. -> CropJob | bench tuple | None."""
        self._purge_stale(now)
        if self._pending:
            jobs = list(self._pending.values())
            self._dispatches += 1
            others = [j for j in jobs if j.cls != "confirm"]
            if others and self.reserve_every > 0 and self._dispatches % self.reserve_every == 0:
                job = min(others, key=lambda j: (j.capture_mono, RANK[j.cls]))   # oldest waiting
            else:
                job = min(jobs, key=lambda j: (RANK[j.cls], -j.credit, j.offered_mono))
            del self._pending[job.key]
            self._inflight.add(job.key)
            self._last_sent[job.key] = now
            return job
        if self._bench:
            return self._bench.popleft()
        return None

    def _loop(self, idx: int):
        while not self._stop:
            with self._cv:
                item = None
                while item is None:
                    now = time.monotonic()
                    if idx < self.workers and (self._pending or self._bench):
                        if self.breaker.allow(now):
                            item = self._pick(now)
                            if item is None and self.breaker.half_open:
                                self.breaker.half_open = False     # nothing to try after all
                        else:
                            self._purge_stale(now)                 # breaker open: do not let work pile up
                    if item is None:
                        self._cv.wait(timeout=0.05)
            if isinstance(item, CropJob):
                self._run_job(item)
            else:
                self._run_bench(*item)

    def _encode(self, job: CropJob) -> bytes | None:
        img = cv2.cvtColor(job.roi, cv2.COLOR_RGBA2BGR)
        if self.mark_target:
            x1, y1, x2, y2 = map(int, job.target)
            t = max(2, int(0.006 * max(img.shape[:2])))
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 0, 255), t)
        s = self.crop_max / max(img.shape[:2])
        if abs(s - 1) > 0.02:
            img = cv2.resize(img, (max(1, int(img.shape[1] * s)), max(1, int(img.shape[0] * s))),
                             interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
        ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
        return jpg.tobytes() if ok else None

    def _post(self, jpeg: bytes, prompt, max_tokens) -> dict:
        h = {"X-Max-Tokens": str(max_tokens)}
        if prompt:
            h["X-Question"] = prompt
        r = self.http.post(f"{self.url}/check", content=jpeg, headers=h)
        j = r.json()
        if r.status_code != 200 or "answer" not in j:
            raise RuntimeError(j.get("error", f"HTTP {r.status_code}"))
        return j

    def _run_job(self, job: CropJob):
        t0 = time.monotonic()
        self.lat_wait.add((t0 - job.capture_mono) * 1000)
        jpeg = b""
        try:
            jpeg = self._encode(job)
            if not jpeg:
                raise RuntimeError("encode failed")
            self.c["sent"] += 1
            self.c["by_class"][job.cls] += 1
            j = self._post(jpeg, self.prompt, self.max_tokens)
            done = time.monotonic()
            self.breaker.ok()
            self.last_ok_mono = done
            label, kind = parse_answer(j.get("answer", ""), self.fmt)
            self.c["ok"] += 1
            self.c["malformed"] += label == "malformed"
            self.lat_rtt.add((done - t0) * 1000)
            self.lat_vlm.add(j.get("ms", 0.0))
            res = Result(job, kind, label, str(j.get("answer", ""))[:80], j.get("ms", 0.0), (done - t0) * 1000, done, jpeg)
        except Exception as e:
            done = time.monotonic()
            self.breaker.fail(done)
            self.c["errors"] += 1
            self.last_error = repr(e)[:200]
            res = Result(job, None, "error", "", 0.0, (done - t0) * 1000, done, jpeg)
        finally:
            with self._cv:
                self._inflight.discard(job.key)
                self._cv.notify_all()
        job.roi = None                       # free the pixels early
        self.results.put(res)

    def _run_bench(self, jpeg, prompt, max_tokens, fut):
        try:
            self.c["bench"] += 1
            fut.set_result(self._post(jpeg, prompt, max_tokens))
        except Exception as e:
            fut.set_exception(e)

    # ---------------------------------------------------------------- health
    def healthy(self) -> bool:
        return self.breaker.state == "closed"

    def stats(self) -> dict:
        now = time.monotonic()
        with self._lock:
            pend = {c: sum(1 for j in self._pending.values() if j.cls == c) for c in CLASSES}
            infl = len(self._inflight)
        return {"breaker": self.breaker.state, "breaker_opened": self.breaker.opened,
                "last_ok_age_s": round(now - self.last_ok_mono, 1) if self.last_ok_mono else None,
                "pending": pend, "inflight": infl, "workers": self.workers, **{k: v for k, v in self.c.items()},
                "wait_ms": self.lat_wait.summary(), "rtt_ms": self.lat_rtt.summary(),
                "vlm_ms": self.lat_vlm.summary(), "last_error": self.last_error,
                "prompt_format": self.fmt, "crop_max": self.crop_max, "mark_target": self.mark_target}
