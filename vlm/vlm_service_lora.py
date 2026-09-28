"""vlm-lora: moondream2 (revision 2024-08-26) + the PhoneWatch LoRA fine-tune, served with the SAME HTTP API as
vlm_service.py (kestrel), so the DeepStream verifier does not change.

  POST /check   body = JPEG, headers X-Question / X-Max-Tokens  -> {"verdict", "yes", "answer", "ms"}
  GET  /health  -> model, adapter, uptime, calls, latency, yes-rate, errors

Model: Hugging Face transformers 4.44.2 remote code of vikhyatk/moondream2 @ 92d3d73b (tag 2024-08-26), fp16, one
request at a time (a lock; the GPU is shared with DeepStream). The adapter was trained on `model.text_model`
(train_moondream_laptop.py) and MUST be loaded there: loading it on the whole model silently attaches empty adapters
(measured 2026-09-26: identical answers to the base model). Startup refuses to serve when a checksum is wrong or when
the merge did not change the text-model weights.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import time
from collections import deque

import torch
from aiohttp import web
from PIL import Image


REPO = "vikhyatk/moondream2"
REVISION = os.environ.get("VLM_REVISION", "92d3d73b6fd61ab84d9fe093a9c7fd8c04bf2c0d")      # tag 2024-08-26
MODEL_SHA = os.environ.get("VLM_MODEL_SHA", "4bf7aed8ba4325d23fa7cd348d795a27f3b272682536f08aca4cdd62cde79293")
ADAPTER = os.environ.get("VLM_ADAPTER", "/media/egox/42/VLM_LORA/adapter")
ADAPTER_SHA = os.environ.get("VLM_ADAPTER_SHA", "300aa56026fc631c2b6e032def80e5296a37ebea94b5ef0633214c68f28bb93e")
QUESTION = os.environ.get("VLM_QUESTION",
                          "Is the person holding a mobile phone in their hand AND looking at its screen? Answer yes or no.")
MAX_TOKENS = int(os.environ.get("VLM_MAX_TOKENS", "4"))
PORT = int(os.environ.get("VLM_PORT", "8765"))
NAME = f"moondream2@{REVISION[:8]}+phonewatch-lora@{ADAPTER_SHA[:8]}"

log = logging.getLogger("vlm-lora")
state = {"model": None, "tok": None, "started": time.time(), "calls": 0, "yes": 0, "errors": 0,
         "lat": deque(maxlen=500), "last_error": ""}
_lock = asyncio.Lock()


# verbatim copy of vlm_service.parse_verdict (that module imports kestrel); tests/test_vlm_lora.py keeps them equal
UNSURE = ("unknown", "uncertain", "unsure", "not sure", "cannot", "can't", "unclear", "not visible", "maybe")


def parse_verdict(answer: str) -> str:
    """-> "yes" | "no" | "unknown"."""
    a = answer.strip().lower().lstrip("\"' ").rstrip(".")
    if a.startswith("yes"):
        return "yes"
    if a.startswith("no") and not a.startswith("not sure"):
        return "no"
    if any(u in a for u in UNSURE):
        return "unknown"
    if "phone" in a:
        return "yes"
    if a:
        return "no"
    return "unknown"


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def load():
    from huggingface_hub import hf_hub_download
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer
    weights = hf_hub_download(REPO, "model.safetensors", revision=REVISION)
    if _sha(weights) != MODEL_SHA:
        raise RuntimeError("base model checksum mismatch - refusing to serve")
    if _sha(os.path.join(ADAPTER, "adapter_model.safetensors")) != ADAPTER_SHA:
        raise RuntimeError("adapter checksum mismatch - refusing to serve")
    tok = AutoTokenizer.from_pretrained(REPO, revision=REVISION)
    m = AutoModelForCausalLM.from_pretrained(REPO, revision=REVISION, trust_remote_code=True,
                                             torch_dtype=torch.float16).to("cuda").eval()
    w0 = m.text_model.transformer.h[0].mixer.Wqkv.weight.detach().clone()
    m.text_model = PeftModel.from_pretrained(m.text_model, ADAPTER).merge_and_unload()
    delta = float((m.text_model.transformer.h[0].mixer.Wqkv.weight - w0).abs().max())
    if delta == 0.0:
        raise RuntimeError("adapter merge changed nothing - refusing to serve the base model as the fine-tune")
    log.info("adapter merged into text_model (max |dW| %.5f)", delta)
    return m.eval(), tok


def _answer(img_bytes: bytes, question: str, max_tokens: int) -> str:
    m, tok = state["model"], state["tok"]
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    with torch.no_grad():
        return m.answer_question(m.encode_image(img), question, tokenizer=tok, max_new_tokens=max_tokens).strip()


async def check(request: web.Request) -> web.Response:
    img = await request.read()
    if not img:
        return web.json_response({"error": "empty body"}, status=400)
    question = request.headers.get("X-Question") or QUESTION
    max_tokens = int(request.headers.get("X-Max-Tokens") or MAX_TOKENS)
    t = time.perf_counter()
    try:
        async with _lock:                        # one GPU generation at a time
            answer = await asyncio.get_running_loop().run_in_executor(None, _answer, img, question, max_tokens)
    except Exception as e:                       # keep serving; the client treats errors as "no answer"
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
        "ok": state["model"] is not None, "model": NAME, "revision": REVISION, "adapter_sha256": ADAPTER_SHA,
        "question": QUESTION, "uptime_s": round(time.time() - state["started"]), "calls": state["calls"],
        "yes_rate": round(state["yes"] / state["calls"], 3) if state["calls"] else None,
        "ms_median": round(lat[len(lat) // 2], 1) if lat else None,
        "ms_p90": round(lat[int(len(lat) * 0.9)], 1) if lat else None,
        "unknown_rate": round(state.get("unknown", 0) / state["calls"], 3) if state["calls"] else None,
        "errors": state["errors"], "last_error": state["last_error"]})


async def on_startup(_app):
    t = time.time()
    state["model"], state["tok"] = await asyncio.get_running_loop().run_in_executor(None, load)
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "warmup.jpg"), "rb") as f:
        img = f.read()
    for _ in range(3):
        await asyncio.get_running_loop().run_in_executor(None, _answer, img, QUESTION, 4)
    log.info("%s ready in %.1fs on :%d", NAME, time.time() - t, PORT)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = web.Application(client_max_size=4 * 1024 * 1024)
    app.router.add_post("/check", check)
    app.router.add_get("/health", health)
    app.on_startup.append(on_startup)
    web.run_app(app, host="127.0.0.1", port=PORT, access_log=None, print=None)


if __name__ == "__main__":
    main()
