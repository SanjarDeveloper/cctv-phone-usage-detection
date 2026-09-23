"""VLM judge plumbing: who to check next (Scheduler) and talking to vlm-service (VlmClient).

The GPU affords ~6 moondream2 checks/s in total (measured, 160 ms each, shared
with DeepStream), so people cannot all be checked every frame. The scheduler
spends that budget where it matters: everyone is looked at regularly (cold),
people with a phone hint or a recent "yes" much more often (hot).
"""
from __future__ import annotations

import concurrent.futures as cf
import logging
import queue
import threading
import time
from dataclasses import dataclass

import httpx

log = logging.getLogger("vlm")


@dataclass
class _Due:
    last_sent: float = 0.0
    last_yes: float = -1e9        # last "yes" or "unknown" -> stay hot
    inflight: bool = False
    seen: float = 0.0


class Scheduler:
    def __init__(self, cold_s: float = 2.0, hot_s: float = 0.6, hot_hold_s: float = 5.0, forget_s: float = 10.0):
        self.cold_s, self.hot_s, self.hot_hold_s, self.forget_s = cold_s, hot_s, hot_hold_s, forget_s
        self.s: dict = {}

    def interval(self, key, hint: bool, now: float) -> float:
        st = self.s.get(key)
        hot = hint or (st is not None and now - st.last_yes <= self.hot_hold_s)
        return self.hot_s if hot else self.cold_s

    def pick(self, candidates, now: float, slots: int) -> list:
        """candidates: [(key, hint)] -> up to `slots` keys, most overdue first."""
        if slots <= 0:
            return []
        scored = []
        for key, hint in candidates:
            st = self.s.setdefault(key, _Due())
            st.seen = now
            if st.inflight:
                continue
            iv = self.interval(key, hint, now)
            overdue = (now - st.last_sent) / iv
            if overdue >= 1.0:
                scored.append((overdue + (10.0 if hint else 0.0), key))
        scored.sort(reverse=True)
        return [k for _, k in scored[:slots]]

    def sent(self, key, now: float):
        st = self.s.setdefault(key, _Due())
        st.last_sent, st.inflight = now, True

    def result(self, key, verdict, now: float):
        """verdict: "yes" | "no" | "unknown" | None (request failed); True/False accepted too."""
        st = self.s.get(key)
        if st is None:
            return
        st.inflight = False
        if verdict is True or verdict in ("yes", "unknown"):
            st.last_yes = now

    def prune(self, now: float):
        for k in [k for k, st in self.s.items() if now - st.seen > self.forget_s and not st.inflight]:
            del self.s[k]


@dataclass
class Answer:
    key: tuple            # (camera_index, track_id)
    verdict: str | None   # "yes" | "no" | "unknown"; None = request failed
    answer: str
    ms: float
    t: float              # when the crop was taken
    jpeg: bytes = b""     # the exact crop the VLM judged (kept as a training sample)


class VlmClient:
    """Non-blocking: submit() returns immediately, answers arrive on self.results."""

    def __init__(self, url: str, max_inflight: int = 2, timeout: float = 5.0):
        self.url = url.rstrip("/")
        self.max_inflight = max_inflight
        self.http = httpx.Client(timeout=timeout)
        self.pool = cf.ThreadPoolExecutor(3, thread_name_prefix="vlm")   # max_inflight may change live (<=3)
        self.question: str | None = None      # None = vlm-service default
        self.max_tokens: int | None = None
        self.results: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self.inflight = 0
        self.calls = self.errors = self.consecutive_errors = 0
        self.last_ok = 0.0
        self.last_error = ""
        self.lat: list[float] = []

    def free_slots(self) -> int:
        return self.max_inflight - self.inflight

    def submit(self, key, jpeg: bytes, t: float) -> bool:
        with self._lock:
            if self.inflight >= self.max_inflight:
                return False
            self.inflight += 1
        self.pool.submit(self._run, key, jpeg, t)
        return True

    def _run(self, key, jpeg, t):
        try:
            h = {}
            if self.question:
                h["X-Question"] = self.question
            if self.max_tokens:
                h["X-Max-Tokens"] = str(self.max_tokens)
            r = self.http.post(f"{self.url}/check", content=jpeg, headers=h)
            j = r.json()
            if r.status_code != 200 or "yes" not in j:
                raise RuntimeError(j.get("error", f"HTTP {r.status_code}"))
            verdict = j.get("verdict") or ("yes" if j["yes"] else "no")
            self.calls += 1
            self.consecutive_errors = 0
            self.last_ok = time.time()
            self.lat = (self.lat + [j["ms"]])[-200:]
            self.results.put(Answer(key, verdict, j.get("answer", ""), j["ms"], t, jpeg))
        except Exception as e:
            self.errors += 1
            self.consecutive_errors += 1
            self.last_error = repr(e)[:200]
            self.results.put(Answer(key, None, "", 0.0, t))
        finally:
            with self._lock:
                self.inflight -= 1

    def healthy(self, now: float) -> bool:
        """Down = several failures in a row, or nothing answered for 20 s while we were asking."""
        if self.consecutive_errors >= 3:
            return False
        return self.calls == 0 or now - self.last_ok < 20.0 or self.inflight == 0

    def stats(self):
        lat = sorted(self.lat)
        return {"calls": self.calls, "errors": self.errors, "inflight": self.inflight,
                "ms_median": lat[len(lat) // 2] if lat else None, "last_error": self.last_error}
