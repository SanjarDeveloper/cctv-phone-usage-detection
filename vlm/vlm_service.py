"""vlm-service: moondream2 on Photon/kestrel, judging "is this person using a phone?".

Runs as its own process (own venv, own CUDA context) so a VLM crash never stops
the video pipeline. The DeepStream probe POSTs person crops (JPEG) here.

  POST /check      body = JPEG bytes, header X-Track: "<camera>:<track_id>"
                   -> {"yes": bool, "answer": str, "ms": float}
  GET  /health     -> model, uptime, calls, mean/p90 latency, yes-rate, errors

Concurrent requests are micro-batched by kestrel (max_batch_size), so the
client may keep several requests in flight.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import deque

from aiohttp import web
from kestrel.config import RuntimeConfig
from kestrel.engine import InferenceEngine

MODEL = os.environ.get("VLM_MODEL", "moondream2")
QUESTION = os.environ.get("VLM_QUESTION",
                          "Is this person using a mobile phone right now? Answer with one word: yes, no, or unknown.")
MAX_TOKENS = int(os.environ.get("VLM_MAX_TOKENS", "4"))
PORT = int(os.environ.get("VLM_PORT", "8765"))
BATCH = int(os.environ.get("VLM_BATCH", "8"))
KV_PAGES = int(os.environ.get("VLM_KV_PAGES", "1536"))

log = logging.getLogger("vlm")
state = {"engine": None, "started": time.time(), "calls": 0, "yes": 0, "errors": 0,
         "lat": deque(maxlen=500), "last_error": ""}


UNSURE = ("unknown", "uncertain", "unsure", "not sure", "cannot", "can't", "unclear", "not visible", "maybe")


def parse_verdict(answer: str) -> str:
    """-> "yes" | "no" | "unknown".  Also maps multiple-choice activity answers ("using a phone", "typing" ...)."""
    a = answer.strip().lower().lstrip("\"' ").rstrip(".")
    if a.startswith("yes"):
        return "yes"
    if a.startswith("no") and not a.startswith("not sure"):
        return "no"
    if any(u in a for u in UNSURE):
        return "unknown"
    if "phone" in a:                      # activity-style prompt: "using a phone"
        return "yes"
    if a:                                 # any other activity ("typing on a laptop", "talking") = not phone use
        return "no"
    return "unknown"


def parse_yes(answer: str) -> bool:
    return parse_verdict(answer) == "yes"


async def check(request: web.Request) -> web.Response:
    img = await request.read()
    if not img:
        return web.json_response({"error": "empty body"}, status=400)
    question = request.headers.get("X-Question") or QUESTION        # per-request override (prompt tests)
    max_tokens = int(request.headers.get("X-Max-Tokens") or MAX_TOKENS)
    t = time.perf_counter()
    try:
        r = await state["engine"].query(image=img, question=question, reasoning=False,
                                        settings={"temperature": 0, "max_tokens": max_tokens})
        answer = str(r.output.get("answer", ""))
    except Exception as e:  # keep serving; the client treats errors as "no answer"
        state["errors"] += 1
        state["last_error"] = repr(e)[:200]
        log.exception("query failed")
        return web.json_response({"error": state["last_error"]}, status=500)
    ms = (time.perf_counter() - t) * 1000
    verdict = parse_verdict(answer)
    state["calls"] += 1
    state["yes"] += verdict == "yes"
    state["unknown"] = state.get("unknown", 0) + (verdict == "unknown")
    state["lat"].append(ms)
    return web.json_response({"verdict": verdict, "yes": verdict == "yes", "answer": answer, "ms": round(ms, 1)})


async def health(_request: web.Request) -> web.Response:
    lat = sorted(state["lat"])
    return web.json_response({
        "ok": state["engine"] is not None, "model": MODEL, "question": QUESTION,
        "uptime_s": round(time.time() - state["started"]), "calls": state["calls"],
        "yes_rate": round(state["yes"] / state["calls"], 3) if state["calls"] else None,
        "ms_median": round(lat[len(lat) // 2], 1) if lat else None,
        "ms_p90": round(lat[int(len(lat) * 0.9)], 1) if lat else None,
        "unknown_rate": round(state.get("unknown", 0) / state["calls"], 3) if state["calls"] else None,
        "errors": state["errors"], "last_error": state["last_error"]})


async def on_startup(_app):
    t = time.time()
    eng = await InferenceEngine.create(RuntimeConfig(model=MODEL, max_batch_size=BATCH, kv_cache_pages=KV_PAGES))
    # warm up so the first real check is not slow (graph capture, allocator)
    with open(os.path.join(os.path.dirname(__file__), "warmup.jpg"), "rb") as f:
        img = f.read()
    for _ in range(3):
        await eng.query(image=img, question=QUESTION, reasoning=False, settings={"temperature": 0, "max_tokens": 4})
    state["engine"] = eng
    log.info("%s ready in %.1fs (batch %d) on :%d", MODEL, time.time() - t, BATCH, PORT)


async def on_cleanup(_app):
    if state["engine"] is not None:
        await state["engine"].shutdown()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = web.Application(client_max_size=4 * 1024 * 1024)
    app.router.add_post("/check", check)
    app.router.add_get("/health", health)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    web.run_app(app, host="127.0.0.1", port=PORT, access_log=None, print=None)


if __name__ == "__main__":
    main()
