"""Runtime probes for a LOCAL llama.cpp chat server (synthetic prompts only):

    python scripts/llm_probe.py --base-url http://127.0.0.1:8766 --key-file F --out results/probe_<model>.json

  props        build, model path, n_ctx, chat template sha256 + whether it supports thinking
  thinking     a free-text prompt must come back with NO reasoning_content and no <think> tag
  grammar      the TurnPlan schema (incl. HH:MM pattern) is sent; the server log is checked separately
  warm         5 identical interpretation calls: prompt/decode timings from the server's own `timings`
  overflow     a prompt larger than the context must be refused (HTTP 4xx), never silently truncated
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.chat.provider import TURN_SYSTEM  # noqa: E402
from app.chat.schemas import turn_schema  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8766")
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    key = open(a.key_file).read().strip()
    h = {"Authorization": f"Bearer {key}"}
    out = {}
    with httpx.Client(base_url=a.base_url, headers=h, timeout=120) as c:
        p = c.get("/props").json()
        tmpl = p.get("chat_template") or ""
        out["props"] = {"build": p.get("build_info"), "model_path": p.get("model_path"),
                        "n_ctx": (p.get("default_generation_settings") or {}).get("n_ctx"),
                        "chat_template_sha256": hashlib.sha256(tmpl.encode()).hexdigest(),
                        "template_mentions_thinking": "enable_thinking" in tmpl or "<think>" in tmpl,
                        "modalities": p.get("modalities")}
        out["no_key_status"] = httpx.get(a.base_url + "/v1/models", timeout=10).status_code
        r = c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "Is 17 times 23 more than 400? One word."}],
                                                "max_tokens": 64, "temperature": 0}).json()
        m = r["choices"][0]["message"]
        out["thinking"] = {"reasoning_content": bool(m.get("reasoning_content")), "think_tag": "<think>" in (m.get("content") or ""),
                           "completion_tokens": r.get("usage", {}).get("completion_tokens")}
        msg = json.dumps({"question": "How much phone usage today between 9 and 10 on office2?", "today": "2026-09-24",
                          "language": "en", "cameras": ["office2", "office3", "office1"],
                          "context": {"previous_requests": [], "awaiting_clarification": None}})
        body = {"messages": [{"role": "system", "content": TURN_SYSTEM}, {"role": "user", "content": msg}], "max_tokens": 320,
                "temperature": 0, "response_format": {"type": "json_schema", "json_schema": {"name": "out", "schema": turn_schema()}}}
        warm = []
        for i in range(6):
            t = time.perf_counter()
            r = c.post("/v1/chat/completions", json=body).json()
            tm = r.get("timings") or {}
            warm.append({"wall_s": round(time.perf_counter() - t, 2), "prompt_n": tm.get("prompt_n"),
                         "prompt_tps": round(tm.get("prompt_per_second") or 0, 1), "decode_n": tm.get("predicted_n"),
                         "decode_tps": round(tm.get("predicted_per_second") or 0, 1)})
            if i == 0:
                out["grammar_output"] = r["choices"][0]["message"]["content"]
        out["cold_first_call"], out["warm"] = warm[0], warm[1:]
        big = "phone usage " * 5000
        r = c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": big}], "max_tokens": 8})
        out["overflow"] = {"status": r.status_code, "error": (r.json().get("error") or {}).get("type") if r.status_code >= 400 else None}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out, indent=1)[:3000])


if __name__ == "__main__":
    main()
