"""Test bench: a labelled set of real person snapshots + runs of VLM variants over it.

Items are full 2K frames with one person box each, so any margin / resolution can be
re-cropped later. Labels ("yes" / "no" / None) are set by the operator in the UI; metrics are
computed against the CURRENT labels every time, so relabelling updates every run's scores.
"""
from __future__ import annotations

import json
import statistics
import threading
import time
import uuid
from pathlib import Path

import cv2


def crop_person(img, box, margin: float, size: int):
    H, W = img.shape[:2]
    x1, y1, x2, y2 = box
    mx, my = (x2 - x1) * margin, (y2 - y1) * margin
    x1, y1 = max(0, int(x1 - mx)), max(0, int(y1 - my))
    x2, y2 = min(W, int(x2 + mx)), min(H, int(y2 + my))
    crop = img[y1:y2, x1:x2]
    if crop.size == 0:
        return None
    s = size / max(crop.shape[:2])
    if abs(s - 1) > 0.02:
        crop = cv2.resize(crop, (max(1, int(crop.shape[1] * s)), max(1, int(crop.shape[0] * s))),
                          interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
    return crop


def metrics(results: dict, items: list) -> dict:
    """Confusion counts against labelled items only. 'unknown' answers are reported separately
    and counted as NOT alerting (that is how the live timer treats them)."""
    tp = fp = fn = tn = unk = 0
    ms = []
    for it in items:
        r = results.get(it["id"])
        if not r:
            continue
        ms.append(r["ms"])
        if it.get("label") not in ("yes", "no"):
            continue
        v = r["verdict"]
        unk += v == "unknown"
        pred = v == "yes"
        truth = it["label"] == "yes"
        tp += pred and truth
        fp += pred and not truth
        fn += (not pred) and truth
        tn += (not pred) and not truth
    n = tp + fp + fn + tn
    return {"labelled": n, "tp": tp, "fp": fp, "fn": fn, "tn": tn, "unknown": unk,
            "accuracy": round((tp + tn) / n, 3) if n else None,
            "precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "recall": round(tp / (tp + fn), 3) if tp + fn else None,
            "ms_median": round(statistics.median(ms)) if ms else None}


class Bench:
    def __init__(self, root: str, check):
        """check(jpeg, prompt, max_tokens) -> vlm-service JSON. Production passes Verifier.bench, which
        runs bench requests at the LOWEST priority on the shared dispatcher: a bench run never pauses
        live verification (it just takes longer while people are being checked)."""
        self.root = Path(root)
        (self.root / "frames").mkdir(parents=True, exist_ok=True)
        self.items_path, self.runs_path = self.root / "items.json", self.root / "runs.json"
        self.items: list = json.loads(self.items_path.read_text()) if self.items_path.exists() else []
        self.runs: list = json.loads(self.runs_path.read_text()) if self.runs_path.exists() else []
        self.check = check
        self.lock = threading.Lock()
        self.status = {"running": False, "run": None, "done": 0, "total": 0, "error": ""}
        self._cache: dict = {}

    # ---------------------------------------------------------------- items
    def _save(self):
        self.items_path.write_text(json.dumps(self.items, indent=1))
        self.runs_path.write_text(json.dumps(self.runs, indent=1))

    def frame(self, name: str):
        if name not in self._cache:
            if len(self._cache) > 40:
                self._cache.clear()
            self._cache[name] = cv2.imread(str(self.root / "frames" / name))
        return self._cache[name]

    def add_snapshot(self, bgr, boxes: list, camera: str) -> int:
        name = f"{camera}_{int(time.time() * 1000)}.jpg"
        cv2.imwrite(str(self.root / "frames" / name), bgr, [cv2.IMWRITE_JPEG_QUALITY, 95])
        with self.lock:
            for b in boxes:
                self.items.append({"id": uuid.uuid4().hex[:8], "frame": name, "box": [float(v) for v in b],
                                   "camera": camera, "t": time.time(), "label": None})
            self._save()
        return len(boxes)

    def label(self, item_id: str, label):
        with self.lock:
            for it in self.items:
                if it["id"] == item_id:
                    it["label"] = label if label in ("yes", "no") else None
            self._save()

    def delete_item(self, item_id: str):
        with self.lock:
            self.items = [it for it in self.items if it["id"] != item_id]
            self._save()

    def item_jpeg(self, item_id: str, margin: float, size: int):
        it = next((i for i in self.items if i["id"] == item_id), None)
        if not it:
            return None
        img = self.frame(it["frame"])
        c = crop_person(img, it["box"], margin, size) if img is not None else None
        return cv2.imencode(".jpg", c, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes() if c is not None else None

    # ---------------------------------------------------------------- runs
    def start_run(self, variant: dict) -> str:
        if self.status["running"]:
            raise RuntimeError("a run is already in progress")
        run = {"id": uuid.uuid4().hex[:8], "t": time.time(), "variant": variant, "results": {}}
        self.status = {"running": True, "run": run["id"], "done": 0, "total": len(self.items), "error": ""}
        threading.Thread(target=self._run, args=(run,), daemon=True, name="bench").start()
        return run["id"]

    def _run(self, run):
        from app.vlm import parse_answer
        v = run["variant"]
        fmt = v.get("answer_format", "categories")
        try:
            for it in list(self.items):
                jpg = self.item_jpeg(it["id"], v["margin"], v["size"])
                if jpg is None:
                    continue
                r = self.check(jpg, v["prompt"], v["max_tokens"])
                label, kind = parse_answer(r.get("answer", ""), fmt)
                verdict = {"pos": "yes", "neg": "no", "unk": "unknown"}[kind]
                run["results"][it["id"]] = {"verdict": verdict, "label": label, "answer": r.get("answer", ""),
                                            "ms": r.get("ms", 0)}
                self.status["done"] += 1
            with self.lock:
                self.runs.append(run)
                self._save()
        except Exception as e:
            self.status["error"] = repr(e)[:200]
        finally:
            self.status["running"] = False

    def delete_run(self, run_id: str):
        with self.lock:
            self.runs = [r for r in self.runs if r["id"] != run_id]
            self._save()

    def runs_with_metrics(self) -> list:
        return [{"id": r["id"], "t": r["t"], "variant": r["variant"], "metrics": metrics(r["results"], self.items),
                 "results": r["results"]} for r in self.runs]
