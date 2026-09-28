"""reid-service: local CPU body-embedding service for same-day re-identification (docs/REID.md §3).

    python reid_service.py --model osnet_x0_25_msmt17.onnx --key-file run/api_key [--port 8768] [--threads 1]
        [--secondary osnet_x0_5_msmt17.onnx]      # encoder comparison: both run on the same crops

127.0.0.1 only, API key required, onnxruntime CPU (no GPU), ONE inference at a time. Body = float32
N x 3 x 256 x 128 (X-Shape header), reply = float32 N x 512 L2-normalised. GET /health -> JSON stats.
No image or embedding is written anywhere by this process.
"""
import argparse
import hashlib
import hmac
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.reid.embedder import OnnxEmbedder  # noqa: E402

MAX_BATCH = 16


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--port", type=int, default=8768)
    ap.add_argument("--threads", type=int, default=1)
    ap.add_argument("--secondary", default=None)
    ap.add_argument("--expect-sha256", default=None, help="refuse to start unless the primary model matches")
    a = ap.parse_args()
    key = Path(a.key_file).read_text().strip()
    model_sha = hashlib.sha256(Path(a.model).read_bytes()).hexdigest()
    if a.expect_sha256 and model_sha != a.expect_sha256:
        sys.exit(f"model checksum mismatch: {model_sha} != {a.expect_sha256} - refusing to serve")
    emb = OnnxEmbedder(a.model, a.threads)
    emb2 = OnnxEmbedder(a.secondary, a.threads) if a.secondary else None
    sec_sha = hashlib.sha256(Path(a.secondary).read_bytes()).hexdigest() if a.secondary else None
    lock = threading.Lock()
    stats = {"model": Path(a.model).name, "model_sha256": model_sha, "threads": a.threads, "calls": 0, "crops": 0,
             "errors": 0, "ms_last": None, "started": time.time(),
             "secondary": Path(a.secondary).name if a.secondary else None, "secondary_sha256": sec_sha}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _auth(self):
            got = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            return hmac.compare_digest(got, key)

        def do_GET(self):
            if self.path != "/health":
                self.send_error(404)
                return
            body = json.dumps({"ok": True, **stats}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path != "/embed" or not self._auth():
                self.send_error(403)
                return
            try:
                shape = tuple(int(x) for x in self.headers["X-Shape"].split(","))
                if len(shape) != 4 or shape[1:] != (3, 256, 128) or not 1 <= shape[0] <= MAX_BATCH:
                    raise ValueError("shape")
                n = int(self.headers["Content-Length"])
                if n != int(np.prod(shape)) * 4:
                    raise ValueError("length")
                x = np.frombuffer(self.rfile.read(n), np.float32).reshape(shape)
                t0 = time.perf_counter()
                with lock:                                  # one inference at a time
                    v = emb(x).astype(np.float32)
                    v2 = emb2(x).astype(np.float32) if emb2 is not None else None
                stats["calls"] += 1
                stats["crops"] += shape[0]
                stats["ms_last"] = round((time.perf_counter() - t0) * 1000, 1)
            except Exception:
                stats["errors"] += 1
                self.send_error(400)
                return
            body = v.tobytes() + (v2.tobytes() if v2 is not None else b"")
            self.send_response(200)
            self.send_header("X-Shape", f"{v.shape[0]},{v.shape[1]}")
            if v2 is not None:
                self.send_header("X-Secondary-Shape", f"{v2.shape[0]},{v2.shape[1]}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    print(f"reid-service on 127.0.0.1:{a.port} model {stats['model']} sha256 {model_sha[:12]}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
