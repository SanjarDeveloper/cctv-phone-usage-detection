"""Re-ID embedding model export + CPU benchmark (reproducible; runs OUTSIDE the detection container).

    python scripts/reid_bench.py --torchreid <deep-person-reid checkout> --weights <dir> --out <dir>
        [--threads 1,2,4] [--batch 1,4]

Exports each OSNet checkpoint to ONNX (opset 17, input N x 3 x 256 x 128 RGB, ImageNet mean/std), checks ONNX vs
PyTorch parity on random inputs (max |diff| of L2-normalised embeddings), then measures onnxruntime CPU latency.
Prints JSON lines. Provenance (weights revision + sha256, torchreid commit, runtime versions) is printed too.
"""
import argparse
import hashlib
import importlib.util
import json
import platform
import statistics
import time
from pathlib import Path

import numpy as np

MODELS = {
    "osnet_x0_25_msmt17": ("osnet", "osnet_x0_25",
                           "osnet_x0_25_msmt17_combineall_256x128_amsgrad_ep150_stp60_lr0.0015_b64_fb10_softmax_labelsmooth_flip_jitter.pth"),
    "osnet_x0_5_msmt17": ("osnet", "osnet_x0_5",
                          "osnet_x0_5_msmt17_combineall_256x128_amsgrad_ep150_stp60_lr0.0015_b64_fb10_softmax_labelsmooth_flip_jitter.pth"),
    "osnet_ain_x1_0_msmt17": ("osnet_ain", "osnet_ain_x1_0",
                              "osnet_ain_x1_0_msmt17_256x128_amsgrad_ep50_lr0.0015_coslr_b64_fb10_softmax_labsmth_flip_jitter.pth"),
}


def load_module(root: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, root / "torchreid" / "models" / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def build(root, mod, fn, wpath):
    import torch
    m = getattr(load_module(root, mod), fn)(num_classes=1000, pretrained=False, loss="softmax")
    sd = torch.load(wpath, map_location="cpu", weights_only=False)
    sd = sd.get("state_dict", sd)
    cls = next((v for k, v in sd.items() if k.endswith("classifier.weight")), None)
    # an ImageNet-only backbone has a 1000-way classifier; a person-ReID checkpoint has one row per training identity
    build.classes = None if cls is None else int(cls.shape[0])
    if build.classes == 1000:
        raise SystemExit(f"{wpath.name}: 1000-class classifier = ImageNet backbone weights, not a person-ReID checkpoint")
    sd = {k.replace("module.", "", 1): v for k, v in sd.items() if not k.startswith(("classifier", "module.classifier"))}
    missing, unexpected = m.load_state_dict(sd, strict=False)
    bad = [k for k in missing if not k.startswith("classifier")]
    assert not bad and not unexpected, (bad[:5], unexpected[:5])
    return m.eval()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--torchreid", required=True)
    ap.add_argument("--weights", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--threads", default="1,2,4")
    ap.add_argument("--batch", default="1,4")
    ap.add_argument("--iters", type=int, default=60)
    a = ap.parse_args()
    import onnxruntime as ort
    import torch
    root, out = Path(a.torchreid), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    print(json.dumps({"python": platform.python_version(), "torch": torch.__version__, "onnxruntime": ort.__version__,
                      "cpu": platform.processor() or platform.machine()}))
    for key, (mod, fn, wfile) in MODELS.items():
        wpath = Path(a.weights) / wfile
        model = build(root, mod, fn, wpath)
        onnx_path = out / f"{key}.onnx"
        x = torch.randn(4, 3, 256, 128)
        torch.onnx.export(model, x[:1], str(onnx_path), input_names=["images"], output_names=["features"],
                          dynamic_axes={"images": {0: "n"}, "features": {0: "n"}}, opset_version=17, dynamo=False)
        with torch.no_grad():
            ref = model(x).numpy()
        sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
        got = sess.run(None, {"images": x.numpy()})[0]
        n = lambda v: v / np.linalg.norm(v, axis=1, keepdims=True)   # noqa: E731
        print(json.dumps({"model": key, "weights_sha256": hashlib.sha256(wpath.read_bytes()).hexdigest(),
                          "onnx_sha256": hashlib.sha256(onnx_path.read_bytes()).hexdigest(), "dim": int(got.shape[1]),
                          "train_identities": build.classes, "input": "RGB 256x128, /255, ImageNet mean/std, NCHW",
                          "output": "L2-normalise after the model (service does it)",
                          "params_M": round(sum(p.numel() for p in model.parameters()) / 1e6, 2),
                          "parity_max_abs_diff": float(np.abs(n(ref) - n(got)).max())}))
        for th in [int(t) for t in a.threads.split(",")]:
            so = ort.SessionOptions()
            so.intra_op_num_threads, so.inter_op_num_threads = th, 1
            s = ort.InferenceSession(str(onnx_path), so, providers=["CPUExecutionProvider"])
            for b in [int(v) for v in a.batch.split(",")]:
                inp = np.random.rand(b, 3, 256, 128).astype(np.float32)
                for _ in range(5):
                    s.run(None, {"images": inp})
                ts = []
                for _ in range(a.iters):
                    t0 = time.perf_counter()
                    s.run(None, {"images": inp})
                    ts.append((time.perf_counter() - t0) * 1000)
                ts.sort()
                print(json.dumps({"model": key, "threads": th, "batch": b, "p50_ms": round(statistics.median(ts), 2),
                                  "p90_ms": round(ts[int(len(ts) * 0.9)], 2),
                                  "per_crop_ms": round(statistics.median(ts) / b, 2),
                                  "crops_per_s": round(1000 * b / statistics.median(ts), 1)}))


if __name__ == "__main__":
    main()
