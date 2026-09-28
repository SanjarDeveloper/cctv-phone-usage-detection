"""Embedding back-ends (docs/REID.md §3).

  HttpEmbedder   client for the local `reid-service` process (127.0.0.1 only, API key file). Used by the app.
  OnnxEmbedder   onnxruntime CPU session - used INSIDE reid-service (and by benchmarks), never in the probe.
Wire format (no pickle): request body = float32 array N x 3 x 256 x 128 (C order), header X-Shape "N,3,256,128";
response body = float32 N x D, header X-Shape "N,D". Embeddings are L2-normalised by the service.
Evaluation mode: when the service runs a SECONDARY model, its N x D2 embeddings follow in the same body (header
X-Secondary-Shape) and are exposed as `last_secondary` - used only by the encoder comparison (worker.ModelEval).
"""
from __future__ import annotations

import numpy as np


class OnnxEmbedder:
    def __init__(self, model_path: str, threads: int = 1):
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads, so.inter_op_num_threads = threads, 1
        self.sess = ort.InferenceSession(model_path, so, providers=["CPUExecutionProvider"])
        self.inp = self.sess.get_inputs()[0].name

    def __call__(self, batch: np.ndarray) -> np.ndarray:
        v = self.sess.run(None, {self.inp: np.ascontiguousarray(batch, np.float32)})[0]
        return v / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-9)


class HttpEmbedder:
    def __init__(self, url: str = "http://127.0.0.1:8768/embed", key_file: str | None = None, timeout: float = 2.0):
        from urllib.parse import urlparse
        if urlparse(url).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("the re-identification service must be local")
        self.url, self.timeout = url, timeout
        self.key = open(key_file).read().strip() if key_file else ""
        self.last_secondary = None

    def __call__(self, batch: np.ndarray) -> np.ndarray:
        import urllib.request
        b = np.ascontiguousarray(batch, np.float32)
        req = urllib.request.Request(self.url, data=b.tobytes(), method="POST",
                                     headers={"X-Shape": ",".join(map(str, b.shape)), "Authorization": f"Bearer {self.key}",
                                              "Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            n, d = (int(x) for x in r.headers["X-Shape"].split(","))
            sec = r.headers.get("X-Secondary-Shape")
            raw = np.frombuffer(r.read(), np.float32)
        prim = raw[:n * d].reshape(n, d)
        if sec:
            n2, d2 = (int(x) for x in sec.split(","))
            self.last_secondary = raw[n * d:n * d + n2 * d2].reshape(n2, d2)
        else:
            self.last_secondary = None
        return prim
