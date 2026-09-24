"""FastAPI: dashboard, REST and a WebSocket push hub (fed from the GStreamer thread)."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, Response
import uvicorn

UI = Path(__file__).resolve().parent.parent / "ui" / "index.html"
SETTINGS_UI = Path(__file__).resolve().parent.parent / "ui" / "settings.html"


class Hub:
    """Thread-safe fan-out: publish() may be called from any thread."""

    def __init__(self):
        self.loop: asyncio.AbstractEventLoop | None = None
        self.clients: set[asyncio.Queue] = set()

    def publish(self, msg: dict):
        if self.loop is None or not self.clients:
            return
        data = json.dumps(msg)
        self.loop.call_soon_threadsafe(self._fanout, data)

    def _fanout(self, data):
        for q in list(self.clients):
            if q.qsize() > 50:          # slow client: drop, don't grow memory
                continue
            q.put_nowait(data)


hub = Hub()
app = FastAPI(title="PhoneWatch-DS")
_core = None


@app.on_event("startup")
async def _startup():
    hub.loop = asyncio.get_running_loop()


@app.get("/", response_class=HTMLResponse)
def index():
    return UI.read_text()


@app.get("/settings", response_class=HTMLResponse)
def settings_page():
    return SETTINGS_UI.read_text()


# ---------------------------------------------------------------- configurator
@app.get("/api/settings")
def get_settings():
    return {"fields": _core.settings.describe(_core.cfg)}


@app.put("/api/settings")
def put_settings(changes: dict = Body(...)):
    try:
        return _core.update_settings(changes)
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/settings/reset")
def reset_settings(keys: list | None = Body(None)):
    _core.settings.reset(keys)
    _core.cfg = _core.settings.merged()
    _core.apply_live()
    return {"ok": True}


@app.post("/api/restart")
def restart():
    """Pipeline-level settings need a restart: exit, docker's restart policy brings us back (~20 s)."""
    from gi.repository import GLib
    GLib.timeout_add(500, lambda: (_core.loop.quit(), False)[1])
    return {"ok": True, "message": "restarting - back in ~20 s"}


# ---------------------------------------------------------------- test bench
@app.get("/api/bench/items")
def bench_items():
    return _core.bench.items


@app.get("/api/bench/items/{item_id}/image")
def bench_image(item_id: str, margin: float = 0.5, size: int = 378):
    jpg = _core.bench.item_jpeg(item_id, max(0.0, min(margin, 2.0)), max(64, min(size, 1536)))
    if jpg is None:
        raise HTTPException(404)
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@app.put("/api/bench/items/{item_id}")
def bench_label(item_id: str, body: dict = Body(...)):
    _core.bench.label(item_id, body.get("label"))
    return {"ok": True}


@app.delete("/api/bench/items/{item_id}")
def bench_delete(item_id: str):
    _core.bench.delete_item(item_id)
    return {"ok": True}


@app.post("/api/bench/snapshot")
async def bench_snapshot(camera: str = ""):
    cam = camera or _core.cams[0].name
    _core._snap_req = req = {"camera": cam}
    for _ in range(100):
        if "added" in req or "error" in req:
            break
        await asyncio.sleep(0.05)
    _core._snap_req = None
    if "added" not in req:
        raise HTTPException(504, req.get("error", "no frame arrived"))
    return {"added": req["added"]}


@app.post("/api/bench/run")
def bench_run(variant: dict = Body(...)):
    try:
        v = {"name": str(variant.get("name") or "variant"), "prompt": str(variant["prompt"]).strip(),
             "max_tokens": int(variant.get("max_tokens", 4)), "margin": float(variant["margin"]),
             "size": int(variant["size"])}
    except (KeyError, ValueError) as e:
        raise HTTPException(400, f"bad variant: {e}")

    def pause():
        _core._bench_pause = True

    def resume():
        _core._bench_pause = False
    try:
        rid = _core.bench.start_run(v, pause, resume)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"run": rid}


@app.get("/api/bench/status")
def bench_status():
    return _core.bench.status


@app.get("/api/bench/runs")
def bench_runs():
    return _core.bench.runs_with_metrics()


@app.delete("/api/bench/runs/{run_id}")
def bench_run_delete(run_id: str):
    _core.bench.delete_run(run_id)
    return {"ok": True}


@app.post("/api/bench/runs/{run_id}/apply")
def bench_apply(run_id: str):
    r = next((r for r in _core.bench.runs if r["id"] == run_id), None)
    if not r:
        raise HTTPException(404)
    v = r["variant"]
    return _core.update_settings({"judge.prompt": v["prompt"], "judge.max_tokens": v["max_tokens"],
                                  "judge.crop_margin": v["margin"], "judge.crop_max": v["size"]})


# ---------------------------------------------------------------- training data (label queue)
@app.get("/api/samples")
def samples(status: str = "unlabelled", verdict: str | None = None, limit: int = 60, offset: int = 0):
    rows = _core.samples.queue(status, verdict, max(1, min(limit, 300)), max(0, offset))
    for r in rows:
        r.pop("path", None)               # never expose server paths
    return rows


@app.get("/api/samples/stats")
def samples_stats():
    return _core.samples.stats()


@app.get("/api/samples/{sid}/image")
def sample_image(sid: int):
    s = _core.samples.get(sid)
    if not s or not Path(s["path"]).exists():
        raise HTTPException(404)
    return FileResponse(s["path"], media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.put("/api/samples/{sid}")
def sample_label(sid: int, body: dict = Body(...)):
    try:
        _core.samples.label(sid, body.get("label"), "manual")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/samples/export")
def samples_export():
    p = _core.samples.export("data/exports")
    return {"file": p.name, "mb": round(p.stat().st_size / 1e6, 1)}


@app.get("/api/samples/export/{name}")
def samples_export_file(name: str):
    p = Path("data/exports") / Path(name).name          # no path traversal
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="application/gzip", filename=p.name)


@app.post("/api/events/{eid}/feedback")
def event_feedback(eid: int, body: dict = Body(...)):
    """Same as the Telegram buttons: store feedback on the incident and label its crops."""
    kind = body.get("kind")
    if kind not in ("correct", "false_alarm"):
        raise HTTPException(400, "kind must be correct or false_alarm")
    if not _core.store.get(eid):
        raise HTTPException(404)
    _core.store.set_feedback(eid, kind, "dashboard")
    return {"ok": True, "crops_labelled": _core.on_feedback(eid, kind, "dashboard")}


@app.get("/health")
def health():
    return _core.health()


@app.get("/api/config")
def config():
    g = _core.cfg["go2rtc"]
    return {"go2rtc_port": g.get("public_port", 1984),
            # without the annotated re-encode the UI plays the camera's own stream and draws boxes itself
            "overlay": not _core.cfg["video"].get("publish_annotated", True),
            "cameras": [{"name": c.name, "raw": c.stream, "alerts": c.alerts, "vlm": c.vlm,
                         "stream": c.out_stream if _core.cfg["video"].get("publish_annotated", True) else c.stream}
                        for c in _core.cams],
            "usage_seconds": _core.cfg["rules"]["usage_seconds"],
            "judge": _core.judge_mode}


@app.get("/api/events")
def events(limit: int = 50, judge: str | None = None):
    return _core.store.recent(min(limit, 500), judge=judge)


@app.get("/api/stats")
def stats(hours: float = 24, judge: str | None = None):
    # default: count only the judge that sends alerts, so shadow episodes don't double the numbers
    return _core.store.stats(time.time() - hours * 3600, judge or _core.judge_mode)


@app.get("/api/trace")
async def trace(camera: str = "office2", timeout: float = 8.0):
    """Arm a trace, wait for the next frame with people to go through every stage, return the timings."""
    _core.trace = {"state": "armed", "camera": camera, "t_armed": time.time()}
    t0 = time.time()
    while time.time() - t0 < timeout:
        if _core.trace.get("state") == "done":
            break
        await asyncio.sleep(0.05)
    out = dict(_core.trace)
    _core.trace = None
    return out


@app.get("/api/trace/crop/{tid}")
def trace_crop(tid: int):
    p = Path(f"data/trace/crop_{tid}.jpg")
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/jpeg")


@app.get("/api/events/{eid}/image")
def event_image(eid: int):
    ev = _core.store.get(eid)
    if not ev or not ev.get("image_path") or not Path(ev["image_path"]).exists():
        raise HTTPException(404)
    return FileResponse(ev["image_path"], media_type="image/jpeg")


@app.websocket("/ws")
async def ws(sock: WebSocket):
    await sock.accept()
    q: asyncio.Queue = asyncio.Queue()
    hub.clients.add(q)
    try:
        await sock.send_text(json.dumps({"type": "hello", "health": _core.health()}))
        while True:
            await sock.send_text(await q.get())
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        hub.clients.discard(q)


def start(core, port: int):
    global _core
    _core = core
    cfg = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning", ws="websockets")
    threading.Thread(target=uvicorn.Server(cfg).run, daemon=True, name="api").start()
