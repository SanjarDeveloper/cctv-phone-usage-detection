import threading
import time

import numpy as np
import pytest

from app.vlm import Breaker, CropJob, Verifier, parse_answer

CFG = {"prompt": "q", "max_tokens": 6, "answer_format": "categories", "crop_max": 64, "max_pending": 3,
       "max_crop_age_s": 1.0, "reserve_every": 3, "confirm_s": 0.4, "new_s": 0.0, "far_s": 1.5,
       "discovery_s": 6.0, "max_inflight": 1}


def job(key, cls="new", age=0.0, credit=0.0):
    now = time.monotonic()
    return CropJob(key, cls, "cam", now - age, time.time(), None, np.zeros((40, 30, 4), np.uint8), (5, 5, 25, 35),
                   credit=credit)


# ------------------------------------------------------------------ parsing
@pytest.mark.parametrize("ans,expect", [
    ("screen_use", ("screen_use", "pos")), ("Phone call.", ("phone_call", "pos")),
    ("not_using", ("not_using", "neg")), ("Not using", ("not_using", "neg")),
    ("uncertain", ("uncertain", "unk")), ("unknown", ("uncertain", "unk")),
    ("using a phone", ("malformed", "unk")),                 # old parser: "phone" -> yes
    ("The phone is on the desk", ("malformed", "unk")),
    ("screen_use or phone_call", ("malformed", "unk")), ("", ("malformed", "unk")),
    ("yes", ("malformed", "unk")),                           # yes/no not accepted in categories mode
])
def test_strict_parser(ans, expect):
    assert parse_answer(ans) == expect


def test_yesno_mode_is_also_strict():
    assert parse_answer("Yes.", "yesno") == ("yes", "pos")
    assert parse_answer("no", "yesno") == ("no", "neg")
    assert parse_answer("yes, holding a phone", "yesno")[1] == "unk"


# ------------------------------------------------------------------ scheduling
def test_newer_crop_replaces_stale_pending_crop():
    v = Verifier("http://x", CFG)
    v.offer(job("a", "confirm"))
    v.offer(job("a", "confirm"))
    assert len(v._pending) == 1 and v.c["replaced"] == 1


def test_pending_is_bounded_and_drops_lowest_priority():
    v = Verifier("http://x", CFG)
    v.offer(job("d1", "discovery")); v.offer(job("n1", "new")); v.offer(job("n2", "new"))
    v.offer(job("c1", "confirm"))                      # full: the discovery job goes
    assert set(v._pending) == {"n1", "n2", "c1"}
    v.offer(job("d2", "discovery"))                    # full and lowest priority: rejected
    assert "d2" not in v._pending and v.c["dropped_full"] == 2


def test_priority_confirm_first_closest_to_confirmation_but_reserve_slot_for_others():
    v = Verifier("http://x", {**CFG, "max_pending": 10})
    v.offer(job("c_low", "confirm", credit=0.5)); v.offer(job("c_high", "confirm", credit=2.5))
    v.offer(job("n", "new", age=0.3))
    with v._lock:
        got = [v._pick(time.monotonic()).key for _ in range(3)]
    assert got[0] == "c_high" and got[1] == "c_low" and got[2] == "n"   # 3rd dispatch reserved


def test_stale_crops_are_not_sent():
    v = Verifier("http://x", CFG)
    v.offer(job("a", "new", age=2.0))
    with v._lock:
        assert v._pick(time.monotonic()) is None
    assert v.c["dropped_stale"] == 1


def test_wants_respects_intervals_and_inflight():
    v = Verifier("http://x", CFG)
    now = time.monotonic()
    assert v.wants("a", "discovery", now)
    v.offer(job("a", "discovery"))
    with v._lock:
        v._pick(now)
    assert not v.wants("a", "confirm", now)            # in flight
    v._inflight.clear()
    assert not v.wants("a", "discovery", now + 1.0)    # discovery every 6 s
    assert v.wants("a", "confirm", now + 0.5)


# ------------------------------------------------------------------ failures
def test_breaker_opens_backs_off_and_half_opens():
    b = Breaker(fail_n=3, base_s=2.0)
    for _ in range(3):
        b.fail(10.0)
    assert b.state == "open" and not b.allow(11.0)
    assert b.allow(12.1) and b.state == "half_open"
    assert not b.allow(12.2)                           # only one trial
    b.fail(12.3)
    assert not b.allow(15.0) and b.allow(16.4)         # backoff doubled to 4 s
    b.ok()
    assert b.state == "closed" and b.allow(16.5)


def test_failed_requests_produce_failed_results_and_open_the_breaker(monkeypatch):
    v = Verifier("http://x", CFG)
    monkeypatch.setattr(v, "_post", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    v.start()
    for i in range(3):
        v.offer(job(f"k{i}", "new"))
        r = v.results.get(timeout=2)
        assert r.kind is None
    assert v.breaker.state == "open" and not v.healthy()
    v._stop = True


def test_answers_come_back_through_the_results_queue(monkeypatch):
    v = Verifier("http://x", CFG)
    monkeypatch.setattr(v, "_post", lambda *a: {"answer": "screen_use", "ms": 120.0})
    v.start()
    v.offer(job("k", "new"))
    r = v.results.get(timeout=2)
    assert r.kind == "pos" and r.label == "screen_use" and r.jpeg[:2] == b"\xff\xd8"
    v._stop = True


def test_bench_never_preempts_production(monkeypatch):
    v = Verifier("http://x", {**CFG, "max_pending": 10})
    order = []
    ev = threading.Event()

    def post(jpeg, prompt, mt):
        order.append(prompt)
        ev.wait(0.05)
        return {"answer": "not_using", "ms": 1.0}
    monkeypatch.setattr(v, "_post", post)
    v.offer(job("p1", "new")); v.offer(job("p2", "new"))
    t = threading.Thread(target=lambda: v.bench(b"x", "bench", 4))
    t.start()
    time.sleep(0.05)
    v.start()
    t.join(3)
    assert order[-1] == "bench" and order.count("q") == 2
    v._stop = True
