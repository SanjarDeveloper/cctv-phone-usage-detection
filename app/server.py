"""FastAPI: dashboard, REST and a WebSocket push hub (fed from the GStreamer thread)."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse
import uvicorn

UI = Path(__file__).resolve().parent.parent / "ui" / "index.html"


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


@app.get("/health")
def health():
    return _core.health()


@app.get("/api/config")
def config():
    g = _core.cfg["go2rtc"]
    return {"go2rtc_port": g.get("public_port", 1984),
            "cameras": [{"name": c.name, "stream": c.out_stream, "raw": c.stream, "alerts": c.alerts}
                        for c in _core.cams],
            "usage_seconds": _core.cfg["rules"]["usage_seconds"]}


@app.get("/api/events")
def events(limit: int = 50):
    return _core.store.recent(min(limit, 500))


@app.get("/api/stats")
def stats(hours: float = 24):
    return _core.store.stats(time.time() - hours * 3600)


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
