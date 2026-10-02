"""FastAPI for the Numenor console: pages, REST, WebSocket push hub, authenticated stream signaling.

Access control (see app/auth.py for the mechanisms)
  public       /login, /static/*, /healthz (status word only), POST /api/auth/login
  viewer/admin every page except Settings, GET API, /ws, snapshots, POST incident feedback, WebRTC signaling
  superadmin   Settings (read and change), restart, bench, labelling, dataset export, /tools
  machine key  read-only GET /health, /api/incidents, /api/stats, /api/events  (Authorization: Bearer nmk_...)
Every state-changing request needs the session's CSRF token (X-CSRF-Token) and a same-host Origin.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.requests import ClientDisconnect
import uvicorn

from app.auth import Auth, Session

ROOT = Path(__file__).resolve().parent.parent / "ui"
COOKIE = "nm_session"


class Hub:
    """Thread-safe fan-out: publish() may be called from any thread. A client may carry a camera allow-list:
    messages about other cameras never reach it."""

    def __init__(self):
        self.loop: asyncio.AbstractEventLoop | None = None
        self.clients: set[asyncio.Queue] = set()
        self.allowed: dict = {}         # queue -> set of cameras (absent = all)
        self.identity_viewers: set = set()   # queues of superadmin sessions: may receive identity labels

    def publish(self, msg: dict):
        if self.loop is None or not self.clients:
            return
        data = json.dumps(msg)
        plain = data
        if msg.get("type") == "tracks" and any("person" in t for t in msg.get("tracks") or ()):
            # experimental identity labels (admin-only shadow): stripped for everyone else, server-side
            plain = json.dumps({**msg, "tracks": [{k: v for k, v in t.items() if k != "person"} for t in msg["tracks"]]})
        self.loop.call_soon_threadsafe(self._fanout, data, msg.get("camera"), plain)

    def _fanout(self, data, camera=None, plain=None):
        for q in list(self.clients):
            a = self.allowed.get(q)
            if camera is not None and a is not None and camera not in a:
                continue
            if q.qsize() > 50:          # slow client: drop, don't grow memory
                continue
            q.put_nowait(data if (plain is None or q in self.identity_viewers) else plain)


hub = Hub()
app = FastAPI(title="Numenor", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")
_core = None
_auth: Auth | None = None
_g2r = httpx.Client(timeout=httpx.Timeout(8.0, connect=2.0))

from app.incidents.adapter import IncidentAdapter
from app.coverage import CoverageStore

_incident_adapter: IncidentAdapter | None = None
_coverage_store: CoverageStore | None = None


def _get_incident_adapter() -> IncidentAdapter | None:
    global _incident_adapter
    if _core is None:
        return None
    if _incident_adapter is None or getattr(_incident_adapter, "core", None) is not _core:
        _incident_adapter = IncidentAdapter(_core)
    return _incident_adapter


def _get_coverage_store() -> CoverageStore | None:
    global _coverage_store
    if _core is None:
        return None
    cov = getattr(_core, "coverage_store", None)
    if cov is not None:
        return cov
    if _coverage_store is None:
        db_path = (_core.cfg.get("storage") or {}).get("db", "data/phonewatch_ds.db")
        _coverage_store = CoverageStore(db_path)
    return _coverage_store


@app.on_event("startup")
async def _startup():
    hub.loop = asyncio.get_running_loop()


# ---------------------------------------------------------------- auth plumbing
def _auth_cfg() -> dict:
    return (_core.cfg.get("auth", {}) if _core else {}) or {}


def _public_hosts() -> set[str]:
    c = _core.cfg if _core else {}
    return {urlparse(u).netloc for u in (c.get("public_url", ""), c.get("public_url_alt", ""))
            if u and u.startswith("https://")}


def _via_public(req) -> bool:
    """Request came in through an HTTPS public address (Cloudflare tunnel / Tailscale Funnel proxy to localhost)."""
    peer = req.client.host if req.client else ""
    return req.headers.get("host", "") in _public_hosts() and peer in ("127.0.0.1", "::1")


def _is_https(req) -> bool:
    if req.url.scheme == "https" or _via_public(req):
        return True
    return bool(_auth_cfg().get("trust_proxy", False)) and req.headers.get("x-forwarded-proto", "") == "https"


def _client_ip(req) -> str:
    if (_via_public(req) or _auth_cfg().get("trust_proxy", False)) and req.headers.get("x-forwarded-for"):
        return req.headers["x-forwarded-for"].split(",")[0].strip()
    return req.client.host if req.client else ""


def _session(req) -> Session | None:
    return _auth.session(req.cookies.get(COOKIE))


def _same_origin(req) -> bool:
    """Origin (or Referer) must be this host. Browsers always send Origin on cross-site POST/PUT/DELETE."""
    src = req.headers.get("origin") or req.headers.get("referer")
    if not src:
        return True                          # non-browser client: the CSRF token check still applies
    return urlparse(src).netloc == req.headers.get("host", "")


class Principal:
    def __init__(self, session: Session | None = None, key: str | None = None):
        self.session, self.key = session, key

    @property
    def name(self) -> str:
        return self.session.username if self.session else f"key:{self.key}"


def viewer(req: Request) -> Principal:
    s = _session(req)
    if s:
        return Principal(s)
    raise HTTPException(401, "sign in required")


def reader(req: Request) -> Principal:
    """GET endpoints a machine may read with a read-only key."""
    s = _session(req)
    if s:
        return Principal(s)
    h = req.headers.get("authorization", "")
    k = _auth.key(h[7:].strip()) if h.lower().startswith("bearer ") else None
    if k:
        return Principal(key=k)
    raise HTTPException(401, "sign in required")


def _csrf(req: Request, s: Session):
    if not _same_origin(req):
        raise HTTPException(403, "cross-site request rejected")
    import hmac
    if not hmac.compare_digest(req.headers.get("x-csrf-token", ""), s.csrf):
        raise HTTPException(403, "missing or invalid CSRF token")


def writer(req: Request) -> Principal:
    p = viewer(req)
    _csrf(req, p.session)
    return p


def admin(req: Request) -> Principal:
    """Settings / restart / tools / training data: super administrators only."""
    p = viewer(req)
    if p.session.role != "superadmin":
        raise HTTPException(403, "administrator role required")
    if req.method not in ("GET", "HEAD"):
        _csrf(req, p.session)
    return p


def cameras_for(p) -> set | None:
    """THE camera-access policy (one place). None = every configured camera.
      - no `auth.camera_access` configured: None for everyone (the behaviour before this setting existed)
      - superadmin: None, always (explicit: administrators configure the system and see everything)
      - a user: rules[username], else rules["role:<role>"], else None (unlisted users are unrestricted)
      - a machine key: rules["machine_keys"] if present, else None
    Read per request, so a changed permission applies to the next request and the next live message."""
    rules = (_auth_cfg().get("camera_access") or {}) if _core else {}
    if not rules or p is None:
        return None
    s = getattr(p, "session", None)
    if s is None:
        return {str(c) for c in rules["machine_keys"]} if "machine_keys" in rules else None
    if s.role == "superadmin":
        return None
    for k in (s.username, f"role:{s.role}"):
        if k in rules:
            return {str(c) for c in (rules[k] or [])}
    return None


def _restricted(p) -> bool:
    a = cameras_for(p)
    return a is not None and not ({c.name for c in _core.cams} <= a)


def _event_camera_ok(eid: int, p) -> dict:
    """An incident only exists for a viewer who may see its camera (guessed ids -> 404)."""
    ev = _core.store.get(eid)
    if not ev or not _camera_ok(p, ev["camera"]):
        raise HTTPException(404)
    return ev


def _health_for(p, h: dict) -> dict:
    a = cameras_for(p)
    if a is None:
        return h
    h = dict(h)
    h["cameras"] = [c for c in h.get("cameras", []) if c.get("name") in a]
    if isinstance(h.get("video"), dict):
        h["video"] = {**h["video"], "cameras": [c for c in h["video"].get("cameras", []) if c.get("name") in a]}
    if isinstance(h.get("zones"), dict) and _core is not None and hasattr(_core, "zone_health"):
        try:
            h["zones"] = _core.zone_health(cameras=a)
        except Exception:
            h["zones"] = {"state": "unavailable"}
    return h


def no_camera_restriction(req: Request):
    """Features that aggregate across cameras or keep saved answers (assistant, people directory) are NOT yet
    scoped per camera: they fail closed for a camera-restricted account instead of leaking other cameras."""
    s = _session(req)
    if s is not None and _restricted(Principal(s)):
        raise HTTPException(403, "not available for accounts limited to some cameras")


def _camera_ok(p, camera: str) -> bool:
    a = cameras_for(p)
    return a is None or camera in a


def _page(name: str) -> HTMLResponse:
    # framing is allowed ONLY for Telegram's own clients (Mini App in Telegram Web / Desktop)
    content = (ROOT / name).read_text(encoding="utf-8")
    v = int(time.time())
    if name == "app.html":
        content = content.replace('/static/css/numenor.css', f'/static/css/numenor.css?v={v}')
        content = content.replace('/static/js/app.js', f'/static/js/app.js?v={v}')
    return HTMLResponse(content,
                        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                                 "Pragma": "no-cache",
                                 "Expires": "0",
                                 "Referrer-Policy": "same-origin",
                                 "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "frame-ancestors 'self' https://web.telegram.org "
                                                            "https://*.telegram.org"})


@app.middleware("http")
async def _headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    if request.url.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    elif request.url.path.startswith("/static/"):
        # Always re-fetch freshest JS modules: prevent browser disk cache from serving stale modules
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
    return resp


# ---------------------------------------------------------------- pages
@app.get("/landing", response_class=HTMLResponse)
@app.get("/portal", response_class=HTMLResponse)
def landing_page(req: Request):
    return _page("landing.html")


@app.get("/login", response_class=HTMLResponse)
def login_page(req: Request):
    if _session(req):
        host = req.headers.get("host", "").lower().split(":")[0]
        target = "/" if host.startswith("vision.") else "https://vision.numenor.tech/"
        return RedirectResponse(target, 303)
    return _page("login.html")


@app.get("/", response_class=HTMLResponse)
def index(req: Request):
    host = req.headers.get("host", "").lower().split(":")[0]
    if host.startswith("erp."):
        return _page("erp.html")
    # Root apex domain numenor.tech and www.numenor.tech serve the Ecosystem Landing Page
    if not host.startswith("vision."):
        return _page("landing.html")
    # vision.numenor.tech routes directly to Vision Console
    if not _session(req):
        return RedirectResponse("/login", 303)
    return _page("app.html")


@app.get("/erp", response_class=HTMLResponse)
@app.get("/employee", response_class=HTMLResponse)
@app.get("/kiosk", response_class=HTMLResponse)
def erp_kiosk_page(req: Request):
    return _page("erp.html")


@app.get("/identities", response_class=HTMLResponse)
def identities_page(req: Request):
    """Same-day anonymous identity review (docs/REID.md §7): super administrators only."""
    s = _session(req)
    if not s:
        return RedirectResponse("/login", 303)
    if s.role != "superadmin":
        raise HTTPException(403, "administrator role required")
    return _page("reid.html")


@app.get("/tools", response_class=HTMLResponse)
def tools_page(req: Request):
    s = _session(req)
    if not s:
        return RedirectResponse("/login", 303)
    if s.role != "superadmin":
        raise HTTPException(403, "administrator role required")
    return _page("tools.html")


@app.get("/settings")
def old_settings():
    return RedirectResponse("/#/settings", 303)


@app.get("/healthz")
def healthz():
    """Unauthenticated liveness for docker / uptime checks: one word, no details."""
    return {"status": _core.health()["status"]}


# ---------------------------------------------------------------- auth API
@app.post("/api/auth/login")
async def login(req: Request, body: dict = Body(...)):
    if not _same_origin(req):
        raise HTTPException(403, "cross-site request rejected")
    token, why = await asyncio.to_thread(_auth.login, str(body.get("username", "")), str(body.get("password", "")),
                                         _client_ip(req), req.headers.get("user-agent", ""))
    if why.startswith("throttled"):
        wait = float(why.split(":")[1])
        return JSONResponse({"detail": f"Too many attempts. Try again in {int(wait // 60) + 1} min."}, 429,
                            headers={"Retry-After": str(int(wait) + 1)})
    if not token:
        return JSONResponse({"detail": "Incorrect username or password."}, 401)
    resp = JSONResponse({"ok": True})
    https = _is_https(req) or _auth_cfg().get("cookie_secure") == "always"
    # over HTTPS: SameSite=None so the session also works inside Telegram's Mini App frame; writes stay
    # protected by the per-session CSRF token + Origin check. Plain HTTP (office LAN): SameSite=Lax.
    resp.set_cookie(COOKIE, token, max_age=int(_auth.absolute_s), httponly=True,
                    samesite="none" if https else "lax", secure=https, path="/")
    return resp


@app.post("/api/auth/logout")
def logout(req: Request):
    s = _session(req)
    if s:
        _csrf(req, s)
        _auth.logout(req.cookies.get(COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


@app.get("/api/auth/me")
def me(p: Principal = Depends(viewer)):
    s = p.session
    return {"username": s.username, "role": s.role, "csrf": s.csrf, "expires": s.expires}


# ---------------------------------------------------------------- settings (admin)
@app.get("/api/settings")
def get_settings(p: Principal = Depends(admin)):
    return {"fields": _core.settings.describe(_core.cfg), "can_edit": True}


@app.put("/api/settings")
def put_settings(changes: dict = Body(...), p: Principal = Depends(admin)):
    try:
        return _core.update_settings(changes)
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/settings/reset")
def reset_settings(keys: list | None = Body(None), p: Principal = Depends(admin)):
    _core.settings.reset(keys)
    _core.cfg = _core.settings.merged()
    _core.apply_live()
    return {"ok": True}


@app.post("/api/restart")
def restart(body: dict = Body(...), p: Principal = Depends(admin)):
    """Pipeline-level settings need a restart: exit, docker's restart policy brings us back (~20-40 s).
    The client must send {"confirm": "RESTART"} (typed by the operator in a confirmation dialog)."""
    if body.get("confirm") != "RESTART":
        raise HTTPException(400, 'confirmation required: {"confirm": "RESTART"}')
    import logging
    logging.getLogger("phonewatch").warning("restart requested by %s", p.name)
    from gi.repository import GLib
    GLib.timeout_add(500, lambda: (_core.loop.quit(), False)[1])
    return {"ok": True, "message": "Restarting — detection resumes in about 20–40 s."}


# ---------------------------------------------------------------- test bench (admin)
@app.get("/api/bench/items")
def bench_items(p: Principal = Depends(admin)):
    return _core.bench.items


@app.get("/api/bench/items/{item_id}/image")
def bench_image(item_id: str, margin: float = 0.5, size: int = 378, p: Principal = Depends(admin)):
    jpg = _core.bench.item_jpeg(item_id, max(0.0, min(margin, 2.0)), max(64, min(size, 1536)))
    if jpg is None:
        raise HTTPException(404)
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.put("/api/bench/items/{item_id}")
def bench_label(item_id: str, body: dict = Body(...), p: Principal = Depends(admin)):
    _core.bench.label(item_id, body.get("label"))
    return {"ok": True}


@app.delete("/api/bench/items/{item_id}")
def bench_delete(item_id: str, p: Principal = Depends(admin)):
    _core.bench.delete_item(item_id)
    return {"ok": True}


@app.post("/api/bench/snapshot")
async def bench_snapshot(camera: str = "", p: Principal = Depends(admin)):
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
def bench_run(variant: dict = Body(...), p: Principal = Depends(admin)):
    """Runs at the lowest priority on the shared verifier: production verification is never paused."""
    try:
        v = {"name": str(variant.get("name") or "variant"), "prompt": str(variant["prompt"]).strip(),
             "max_tokens": int(variant.get("max_tokens", 6)), "margin": float(variant["margin"]),
             "size": int(variant["size"]),
             "answer_format": str(variant.get("answer_format") or _core.cfg["judge"].get("answer_format", "yesno"))}
    except (KeyError, ValueError) as e:
        raise HTTPException(400, f"bad variant: {e}")
    try:
        rid = _core.bench.start_run(v)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"run": rid}


@app.get("/api/bench/status")
def bench_status(p: Principal = Depends(admin)):
    return _core.bench.status


@app.get("/api/bench/runs")
def bench_runs(p: Principal = Depends(admin)):
    return _core.bench.runs_with_metrics()


@app.delete("/api/bench/runs/{run_id}")
def bench_run_delete(run_id: str, p: Principal = Depends(admin)):
    _core.bench.delete_run(run_id)
    return {"ok": True}


@app.post("/api/bench/runs/{run_id}/apply")
def bench_apply(run_id: str, p: Principal = Depends(admin)):
    r = next((r for r in _core.bench.runs if r["id"] == run_id), None)
    if not r:
        raise HTTPException(404)
    v = r["variant"]
    return _core.update_settings({"judge.prompt": v["prompt"], "judge.max_tokens": v["max_tokens"],
                                  "judge.crop_margin": v["margin"], "judge.crop_max": v["size"],
                                  "judge.answer_format": v.get("answer_format", "yesno")})


# ---------------------------------------------------------------- training data (admin)
@app.get("/api/samples")
def samples(status: str = "unlabelled", verdict: str | None = None, limit: int = 60, offset: int = 0,
            p: Principal = Depends(admin)):
    rows = _core.samples.queue(status, verdict, max(1, min(limit, 300)), max(0, offset))
    for r in rows:
        r.pop("path", None)               # never expose server paths
    return rows


@app.get("/api/samples/stats")
def samples_stats(p: Principal = Depends(admin)):
    return _core.samples.stats()


@app.get("/api/samples/{sid}/image")
def sample_image(sid: int, p: Principal = Depends(admin)):
    s = _core.samples.get(sid)
    if not s or not Path(s["path"]).exists():
        raise HTTPException(404)
    return FileResponse(s["path"], media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.put("/api/samples/{sid}")
def sample_label(sid: int, body: dict = Body(...), p: Principal = Depends(admin)):
    try:
        _core.samples.label(sid, body.get("label"), "manual")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/samples/export")
def samples_export(p: Principal = Depends(admin)):
    path = _core.samples.export("data/exports")
    return {"file": path.name, "mb": round(path.stat().st_size / 1e6, 1)}


@app.get("/api/samples/export/{name}")
def samples_export_file(name: str, p: Principal = Depends(admin)):
    path = Path("data/exports") / Path(name).name          # no path traversal
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/gzip", filename=path.name)


# ---------------------------------------------------------------- incidents
def _mask(chat: str) -> str:
    return "Recipient ••" + str(chat)[-4:]


def _day(s: str | None, end=False):
    """Local calendar day in the reporting timezone (not the container's UTC)."""
    if not s:
        return None
    from app.analytics.periods import get_tz
    tz = get_tz(((_core.cfg.get("reporting") or {}) if _core else {}).get("timezone", "Asia/Tashkent"))
    try:
        d = datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, "dates must be YYYY-MM-DD")
    from datetime import timedelta
    return (d.replace(tzinfo=tz) + (timedelta(days=1) if end else timedelta())).timestamp()


# ---------------------------------------------------------------- Incidents page: three categories
# phone usage (events), possible sleeping posture (posture_events), danger zone (zone_events). Same camera-access
# policy everywhere; the phone list and drawer are unchanged.
def _range(date_from, date_to):
    return _day(date_from), _day(date_to, True)


def _delivery_state(kind: str, eid: int, stored: str | None) -> str:
    """What the reader should see for a sleep / zone event: the REAL outbox state, not just 'we queued it'."""
    if stored == "suppressed":
        return "suppressed"
    if stored != "queued":
        return "not_sent"
    states = list(_core.store.outbox_delivery(eid, kind).values())
    if not states:
        return "pending"
    ok = sum(s == "sent" for s in states)
    bad = sum(s in ("failed", "expired") for s in states)
    if ok == len(states):
        return "delivered"
    if bad == len(states):
        return "failed"
    return "partial" if ok and bad else "pending"


def _with_delivery(kind: str, r: dict) -> dict:
    for it in r["items"]:
        it["delivery_state"] = _delivery_state(kind, it["id"], it.get("delivery"))
    return r


@app.get("/api/incidents/summary")
def incidents_summary(p: Principal = Depends(reader)):
    cams = cameras_for(p)
    phone = _core.store.search(judges=("vlm", "yolo"), offset=0, limit=1, cameras=cams)["total"]
    ps = getattr(_core, "posture", None)
    zs = getattr(_core, "zone_store", None)
    rev = _core.store.review_stats(cameras=cams) if hasattr(_core.store, "review_stats") else {"pending": 0}
    return {"phone": phone,
            "sleep": ps.store.count(cams) if ps is not None else 0,
            "zone": zs.count(cams) if zs is not None else 0,
            "pending_review": rev.get("pending", 0),
            "review_stats": rev,
            "sleep_available": ps is not None, "zone_available": zs is not None}


@app.get("/api/incidents/sleep")
def incidents_sleep(date_from: str | None = None, date_to: str | None = None, camera: str | None = None,
                    review: str | None = None, delivery: str | None = None, offset: int = 0, limit: int = 25,
                    p: Principal = Depends(viewer)):
    ps = _posture()
    since, until = _range(date_from, date_to)
    return _with_delivery("sleep", ps.store.search(since=since, until=until, camera=camera or None, review=review or None,
                                                   delivery=delivery or None, cameras=cameras_for(p), offset=offset, limit=limit))


@app.get("/api/incidents/zone")
def incidents_zone(date_from: str | None = None, date_to: str | None = None, camera: str | None = None,
                   review: str | None = None, delivery: str | None = None, offset: int = 0, limit: int = 25,
                   p: Principal = Depends(viewer)):
    c = _zones()
    since, until = _range(date_from, date_to)
    return _with_delivery("zone", c.zone_store.search(since=since, until=until, camera=camera or None, review=review or None,
                                                      delivery=delivery or None, cameras=cameras_for(p), offset=offset, limit=limit))


@app.get("/api/incidents")
def incidents(date_from: str | None = None, date_to: str | None = None, camera: str | None = None,
              review: str | None = None, delivery: str | None = None, status: str | None = None,
              include_shadow: bool = False, ids: str | None = None, offset: int = 0, limit: int = 50,
              p: Principal = Depends(reader)):
    judges = ("vlm", "yolo", "fpi_shadow") if include_shadow else ("vlm", "yolo")
    id_list = None
    if ids:
        try:
            id_list = [int(x) for x in ids.split(",") if x.strip()][:50]
        except ValueError:
            raise HTTPException(400, "ids must be comma-separated numbers")
    r = _core.store.search(since=_day(date_from), until=_day(date_to, True), camera=camera or None,
                           review=review or None, delivery=delivery or None, status=status or None,
                           judges=judges, offset=max(0, offset), limit=max(1, min(limit, 100)), ids=id_list,
                           cameras=cameras_for(p))
    for it in r["items"]:
        it["has_image"] = bool(it.pop("image_path", None))
        it.pop("feedback_by", None) if p.key else None
    return r


@app.get("/api/incidents/{eid}")
def incident(eid: int, p: Principal = Depends(reader)):
    ev = _event_camera_ok(eid, p)
    ev["has_image"] = bool(ev.pop("image_path", None) and True)
    rec = _core.store.recipients(eid)
    for r in rec:
        r["recipient"] = _mask(r.pop("chat_id"))
        if r.get("last_error"):
            r["last_error"] = r["last_error"].replace(getattr(_core.tg, "token", "") or "\0", "<token>")[:160]
    try:
        ev["timing"] = json.loads(ev.get("timing") or "{}")
    except ValueError:
        ev["timing"] = {}
    return {"incident": ev, "notifications": rec,
            "camera_alerts": next((c.alerts for c in _core.cams if c.name == ev["camera"]), None)}


@app.post("/api/incidents/{eid}/feedback")
def incident_feedback(eid: int, body: dict = Body(...), p: Principal = Depends(writer)):
    """Same as the Telegram buttons: store the review on the incident and label its crops."""
    kind = body.get("kind")
    if kind not in ("correct", "false_alarm", "excused"):
        raise HTTPException(400, "kind must be correct, false_alarm, or excused")
    _event_camera_ok(eid, p)
    who = f"console:{p.session.username}"
    _core.store.set_feedback(eid, kind, who)
    crops = _core.on_feedback(eid, kind, who) if kind in ("correct", "false_alarm") else 0
    return {"ok": True, "crops_labelled": crops}


# kept for the Advanced tools page / older clients
@app.post("/api/events/{eid}/feedback")
def event_feedback(eid: int, body: dict = Body(...), p: Principal = Depends(writer)):
    return incident_feedback(eid, body, p)


@app.get("/api/events/{eid}/image")
def event_image(eid: int, p: Principal = Depends(viewer)):
    ev = _event_camera_ok(eid, p)
    if not ev.get("image_path") or not Path(ev["image_path"]).exists():
        raise HTTPException(404)
    # no-store: a shared browser must not show one user's cached image to the next user
    return FileResponse(ev["image_path"], media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@app.get("/api/shifts")
def get_shifts(p: Principal = Depends(viewer)):
    if not hasattr(_core, "shifts") or _core.shifts is None:
        raise HTTPException(503, "Shift engine not available")
    return {
        "schedule": _core.shifts.schedule.to_dict(),
        "status": _core.shifts.status(),
    }


@app.post("/api/shifts")
def update_shifts(body: dict = Body(...), p: Principal = Depends(admin)):
    if not hasattr(_core, "shifts") or _core.shifts is None:
        raise HTTPException(503, "Shift engine not available")
    try:
        _core.shifts.update_schedule(body)
    except Exception as e:
        raise HTTPException(400, f"Invalid shift schedule: {e}")
    return {"ok": True, "status": _core.shifts.status()}


@app.get("/api/shifts/status")
def get_shifts_status(p: Principal = Depends(viewer)):
    if not hasattr(_core, "shifts") or _core.shifts is None:
        raise HTTPException(503, "Shift engine not available")
    return _core.shifts.status()


@app.get("/api/reviews/pending")
def get_pending_reviews(limit: int = 50, p: Principal = Depends(viewer)):
    """Pending events awaiting human review by supervisor."""
    cams = cameras_for(p)
    rows = _core.store.pending_reviews(limit=max(1, min(limit, 100)), cameras=cams)
    for r in rows:
        r["has_image"] = bool(r.get("image_path") and Path(r["image_path"]).exists())
        r.pop("image_path", None)
        try:
            r["timing"] = json.loads(r.get("timing") or "{}")
        except ValueError:
            r["timing"] = {}
    return {"total": len(rows), "items": rows}


@app.post("/api/reviews/{eid}/action")
def review_action(eid: int, body: dict = Body(...), p: Principal = Depends(writer)):
    """Supervisor review action: confirm (true incident), reject (false alarm -> model training), excuse (break/work)."""
    action = body.get("action")
    if action not in ("confirm", "reject", "excuse"):
        raise HTTPException(400, "action must be 'confirm', 'reject', or 'excuse'")
    reason = str(body.get("reason", "")).strip()[:200]
    ev = _event_camera_ok(eid, p)
    who = f"console:{p.session.username}"

    status = "confirmed" if action == "confirm" else ("rejected" if action == "reject" else "excused")
    _core.store.set_review(eid, status=status, reason=reason, by=who)

    crops_labelled = 0
    if action == "reject":
        crops_labelled = _core.on_feedback(eid, "false_alarm", who)
    elif action == "confirm":
        crops_labelled = _core.on_feedback(eid, "correct", who)

    hub.publish({"type": "review_update", "id": eid, "action": action, "status": status, "who": who})
    return {"ok": True, "action": action, "status": status, "crops_labelled": crops_labelled}


@app.get("/api/reviews/stats")
def get_review_stats(p: Principal = Depends(viewer)):
    """Summary statistics for supervisor reviews: pending count, confirmed, rejected, excused, and accuracy percentage."""
    cams = cameras_for(p)
    return _core.store.review_stats(cameras=cams)


# ---------------------------------------------------------------- Common Incident Contract v1 (Phase 4)
@app.get("/api/v1/incidents")
def get_incidents_v1(modules: str | None = None, date_from: str | None = None, date_to: str | None = None,
                     camera: str | None = None, review: str | None = None, offset: int = 0, limit: int = 50,
                     p: Principal = Depends(reader)):
    adapter = _get_incident_adapter()
    if not adapter:
        raise HTTPException(503, "incident service unavailable")
    since, until = _range(date_from, date_to)
    mods = [m.strip() for m in modules.split(",") if m.strip()] if modules else None
    return adapter.search(modules=mods, since=since, until=until, camera=camera or None,
                          cameras=cameras_for(p), review=review or None,
                          offset=max(0, offset), limit=max(1, min(limit, 100)))


@app.get("/api/v1/incidents/{incident_id}")
def get_incident_v1(incident_id: str, p: Principal = Depends(reader)):
    adapter = _get_incident_adapter()
    if not adapter:
        raise HTTPException(503, "incident service unavailable")
    inc = adapter.get(incident_id, cameras=cameras_for(p))
    if not inc:
        raise HTTPException(404, "incident not found")
    return inc.to_dict()


# ---------------------------------------------------------------- Coverage & Health v1 (Phase 1)
@app.get("/api/v1/coverage")
def get_coverage_v1(p: Principal = Depends(reader)):
    if _core is None:
        raise HTTPException(503, "service starting")
    cams = cameras_for(p)
    out = []
    now = time.monotonic()
    for c in _core.cams:
        if cams is not None and c.name not in cams:
            continue
        tracker = getattr(c, "coverage_tracker", None)
        if tracker is not None:
            out.append(tracker.snapshot(now))
        else:
            out.append({
                "site_id": "default",
                "camera_id": c.name,
                "stream_epoch": getattr(c, "epoch", 0),
                "state": c.state(now, 20.0),
                "fps": round(c.fps_now(now), 1),
                "is_monitored": c.state(now, 20.0) in ("healthy", "degraded")
            })
    return {"cameras": out}


@app.get("/api/v1/coverage/{camera_id}/breakdown")
def get_coverage_breakdown_v1(camera_id: str, module: str = "video", hours: float = 24.0,
                              p: Principal = Depends(reader)):
    cams = cameras_for(p)
    if cams is not None and camera_id not in cams:
        raise HTTPException(404, "camera not accessible")
    cs = _get_coverage_store()
    if cs is None:
        raise HTTPException(503, "coverage store unavailable")
    now = time.time()
    since = now - min(hours, 24 * 90) * 3600
    site_id = getattr(_core, "site_id", "default")
    return cs.coverage_breakdown(site_id=site_id, camera_id=camera_id, module=module, since=since, until=now)


# ---------------------------------------------------------------- EXPERIMENTAL possible sleeping posture (dashboard only)
def _posture():
    ps = getattr(_core, "posture", None)
    if ps is None:
        raise HTTPException(404, "sleep posture analysis is not available")
    return ps


@app.get("/api/posture")
def posture_status(p: Principal = Depends(viewer)):
    ps = _posture()
    a = cameras_for(p)
    return {"health": ps.health(), "live": [m for m in ps.view() if a is None or m.get("camera") in a],
            "events": ps.store.list(20, cameras=a)}


@app.get("/api/posture/events")
def posture_events(limit: int = 50, p: Principal = Depends(viewer)):
    return _posture().store.list(min(limit, 200), cameras=cameras_for(p))


def _posture_camera_ok(eid: int, p) -> None:
    cam = _posture().store.camera_of(eid)
    if cam is None or not _camera_ok(p, cam):
        raise HTTPException(404)                 # a guessed id on a hidden camera looks like a missing one


@app.get("/api/posture/events/{eid}")
def posture_event(eid: int, p: Principal = Depends(viewer)):
    _posture_camera_ok(eid, p)
    ev = _posture().store.get(eid)
    if not ev:
        raise HTTPException(404)
    ev["has_image"] = bool(ev.pop("image_path", None))
    ev["delivery_state"] = _delivery_state("sleep", eid, ev.get("delivery"))
    return ev


@app.get("/api/posture/events/{eid}/image")
def posture_image(eid: int, p: Principal = Depends(viewer)):
    _posture_camera_ok(eid, p)
    path = _posture().store.image_path(eid)
    if not path or not Path(path).exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@app.post("/api/posture/events/{eid}/review")
def posture_review(eid: int, body: dict = Body(...), p: Principal = Depends(writer)):
    _posture_camera_ok(eid, p)
    try:
        ok = _posture().store.review(eid, str(body.get("review", "")), p.name)
    except ValueError:
        raise HTTPException(400, "review must be possible_resting, not_resting or unclear")
    if not ok:
        raise HTTPException(404)
    return {"ok": True}


# ---------------------------------------------------------------- spatial layer, danger zones, 3D scene
# Static room layout (furniture) is shared with every signed-in user (it shows no camera content); live people,
# zone events, calibration images and camera names are filtered by camera access. Edits: superadmin + CSRF + audit.
def _zones():
    if getattr(_core, "zones", None) is None or getattr(_core, "spatial", None) is None:
        raise HTTPException(404, "danger zones / spatial layer are not available")
    return _core


def _cal_public(c: dict | None, include_h: bool) -> dict | None:
    if not c:
        return None
    keep = ("tier", "version", "status", "fit_error_m", "val_error_m", "val_errors_m", "region", "created", "created_by",
            "transform", "captured_at")
    d = {k: c.get(k) for k in keep}
    if include_h:
        d["H"], d["Hinv"] = c.get("H"), c.get("Hinv")
        d["fit_img"], d["fit_world"], d["val_img"], d["val_world"] = (c.get("fit_img"), c.get("fit_world"),
                                                                      c.get("val_img"), c.get("val_world"))
    return d


@app.get("/api/zones")
def zones_get(p: Principal = Depends(viewer)):
    from dataclasses import asdict
    c = _zones()
    a = cameras_for(p)
    allowed = [x.name for x in c.cams if a is None or x.name in a]
    cals = {cam: {t: _cal_public(asdict(v) if v else None, True) for t, v in d.items()}
            for cam, d in c.spatial.cals.items() if cam in allowed}
    scene, rev = c.zone_store.scene()
    return {"zoneset": c.zones.zs.to_dict(), "health": c.zone_health(cameras=set(allowed)),
            "events": c.zone_store.events(30, cameras=a), "calibration": cals, "cameras": allowed,
            "frame": {"width": c.W, "height": c.H}, "scene": scene, "scene_revision": rev,
            "can_edit": p.session is not None and p.session.role == "superadmin",
            "viewer_3d": bool((c.cfg.get("spatial") or {}).get("viewer_3d", False)),
            "people_cameras": str((c.cfg.get("spatial") or {}).get("people_cameras", "all"))}


@app.put("/api/zones")
def zones_put(body: dict = Body(...), p: Principal = Depends(admin)):
    c = _zones()
    try:
        zs = c.zone_store.save(body.get("zoneset") or {}, int(body.get("version", -1)), p.name, [x.name for x in c.cams])
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except (ValueError, TypeError, KeyError) as e:
        raise HTTPException(400, str(e)[:200])
    c.zones.set_zoneset(zs, time.time())
    c.spatial.room = (zs.room.width_m, zs.room.depth_m)
    if getattr(c, "workspaces", None) is not None:
        c.workspaces.set_desks(zs.zones, time.time())
    return {"ok": True, "version": zs.version, "zoneset": zs.to_dict()}


# ---------------------------------------------------------------- workspaces (per-desk occupancy, docs/WORKSPACES.md)
def _workspaces():
    c = _core
    if getattr(c, "workspaces", None) is None or getattr(c, "zones", None) is None:
        raise HTTPException(404, "workspaces are not available")
    return c


def _desk_day(c, camera: str, day: str | None):
    """Desks of one camera + the day's segments (closed from SQLite, open from memory) clipped to working hours."""
    from datetime import datetime as _dt
    from app.workspaces.store import summarise, work_windows
    tz = c.shifts.get_tz() if getattr(c, "shifts", None) is not None else None
    now = time.time()
    d = _dt.strptime(day, "%Y-%m-%d") if day else _dt.fromtimestamp(now, tz)
    work, brk = work_windows(getattr(c, "shifts", None), d)
    span = (min(w[0] for w in work), max(w[1] for w in work)) if work else None
    desks = [z for z in c.zones.zs.zones if getattr(z, "zone_type", "") == "desk" and z.space == "image"
             and (z.cameras or [None])[0] == camera]
    ids = [z.id for z in desks]
    live = {v["id"]: v for v in c.workspaces.view(camera)}
    segs = []
    if span:
        segs = c.workspace_store.segments(span[0], span[1], set(ids))
        for v in live.values():
            if v["label"] != "unknown" and v["since"] < span[1] and now > span[0]:
                segs.append({"desk_id": v["id"], "camera": camera, "label": v["label"], "start": v["since"],
                             "end": now, "open": True})
    tot = summarise(segs, ids, work, brk, now)
    return {"camera": camera, "date": d.strftime("%Y-%m-%d"), "now": now, "work": work, "breaks": brk,
            "desks": [{"id": z.id, "name": z.name, "enabled": z.enabled, "polygon": z.polygon,
                       "live": live.get(z.id), "totals": tot.get(z.id)} for z in desks],
            "segments": [{k: (round(v, 1) if isinstance(v, float) else v) for k, v in x.items()} for x in segs]}


@app.get("/api/workspaces")
def workspaces_get(camera: str = "", date: str = "", p: Principal = Depends(viewer)):
    c = _workspaces()
    a = cameras_for(p)
    allowed = [x.name for x in c.cams if (a is None or x.name in a) and x.name in c.workspaces.cameras]
    if not allowed:
        raise HTTPException(403, "no access to a workspace camera")
    cam = camera if camera in allowed else allowed[0]
    if date and (len(date) != 10 or date[4] != "-" or date[7] != "-"):
        raise HTTPException(400, "date must be YYYY-MM-DD")
    try:
        body = _desk_day(c, cam, date or None)
    except ValueError as e:
        raise HTTPException(400, str(e)[:200])
    ws = c.cfg.get("workspaces") or {}
    return {**body, "cameras": allowed, "can_edit": p.session is not None and p.session.role == "superadmin",
            "zoneset_version": c.zones.zs.version, "frame": {"width": c.W, "height": c.H},
            "rules": {"present_s": c.workspaces.present_s, "away_s": c.workspaces.away_s},
            "enabled": c.workspaces.enabled and ws.get("enabled", True)}


@app.put("/api/scene")
def scene_put(body: dict = Body(...), p: Principal = Depends(admin)):
    c = _zones()
    objs = body.get("objects")
    if not isinstance(objs, list) or len(objs) > 400:
        raise HTTPException(400, "objects must be a list of at most 400 items")
    import math
    for o in objs:
        if not isinstance(o, dict) or not all(isinstance(o.get(k), (int, float)) and math.isfinite(o[k])
                                              for k in ("x", "y", "w", "d", "h", "rot")):
            raise HTTPException(400, "every object needs finite x, y, w, d, h, rot")
        o["type"] = str(o.get("type", "box"))[:30]
        o["id"] = str(o.get("id", ""))[:40]
        o["label"] = str(o.get("label", ""))[:60]
        o["measured"] = bool(o.get("measured", False))
    try:
        rev = c.zone_store.save_scene({"objects": objs, "provenance": str(body.get("provenance", ""))[:300]},
                                      int(body.get("revision", -1)), p.name)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"ok": True, "revision": rev}


@app.get("/api/zones/events/{eid}")
def zone_event(eid: int, p: Principal = Depends(viewer)):
    c = _zones()
    ev = c.zone_store.event(eid)
    if not ev or not _camera_ok(p, ev["camera"]):
        raise HTTPException(404)
    ev["has_image"] = bool(ev.pop("image_path", None))
    ev.pop("image_error", None)
    ev["reviews"] = c.zone_store.reviews(eid)
    ev["delivery_state"] = _delivery_state("zone", eid, ev.get("delivery"))
    return ev


@app.get("/api/zones/events/{eid}/image")
def zone_event_image(eid: int, p: Principal = Depends(viewer)):
    ev = _zones().zone_store.event(eid)
    if not ev or not _camera_ok(p, ev["camera"]) or not ev.get("image_path") or not Path(ev["image_path"]).exists():
        raise HTTPException(404)
    return FileResponse(ev["image_path"], media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@app.api_route("/api/zones/sessions/{eid}/video", methods=["GET", "HEAD"])
def zone_session_video(
    eid: int,
    duration: float = Query(10.0, ge=3.0, le=60.0),
    pre_roll: float = Query(2.0, ge=0.0, le=10.0),
    p: Principal = Depends(viewer),
):
    """Returns a 10-second evidence video clip for a zone session/event."""
    ev = _zones().zone_store.event(eid)
    if not ev or not _camera_ok(p, ev["camera"]):
        raise HTTPException(404, "Session not found or camera access denied")
    from app.zones.video import extract_evidence_clip
    start_ts = float(ev.get("first_inside_at") or ev.get("at"))
    clip = extract_evidence_clip(
        camera=ev["camera"],
        start_ts=start_ts,
        duration_s=duration,
        pre_roll_s=pre_roll,
        clip_id=str(eid),
    )
    if not clip or not clip.exists():
        raise HTTPException(404, "Evidence video is not available for this session")
    return FileResponse(
        str(clip),
        media_type="video/mp4",
        headers={
            "Accept-Ranges": "bytes",
            "Cache-Control": "public, max-age=86400",
            "Content-Disposition": f'inline; filename="evidence_{ev["camera"]}_{eid}.mp4"',
        },
    )


@app.api_route("/api/zones/video", methods=["GET", "HEAD"])
def zone_video(
    camera: str = Query(...),
    ts: float = Query(...),
    duration: float = Query(10.0, ge=3.0, le=60.0),
    pre_roll: float = Query(2.0, ge=0.0, le=10.0),
    p: Principal = Depends(viewer),
):
    """Returns a short evidence video clip around arbitrary camera timestamp."""
    if not _camera_ok(p, camera):
        raise HTTPException(403, "Camera access denied")
    from app.zones.video import extract_evidence_clip
    clip = extract_evidence_clip(
        camera=camera,
        start_ts=ts,
        duration_s=duration,
        pre_roll_s=pre_roll,
    )
    if not clip or not clip.exists():
        raise HTTPException(404, "Evidence video is not available for this timestamp")
    return FileResponse(
        str(clip),
        media_type="video/mp4",
        headers={
            "Accept-Ranges": "bytes",
            "Cache-Control": "public, max-age=86400",
            "Content-Disposition": f'inline; filename="evidence_{camera}_{int(ts)}.mp4"',
        },
    )


@app.post("/api/zones/events/{eid}/review")
def zone_event_review(eid: int, body: dict = Body(...), p: Principal = Depends(writer)):
    c = _zones()
    ev = c.zone_store.event(eid)
    if not ev or not _camera_ok(p, ev["camera"]):
        raise HTTPException(404)
    try:
        c.zone_store.review(eid, str(body.get("review", "")), p.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/zones/analytics")
def zone_analytics(
    from_ts: float | None = Query(None),
    to_ts: float | None = Query(None),
    camera: str | None = Query(None),
    zone_id: str | None = Query(None),
    zone_type: str | None = Query(None),
    min_dwell_s: float = Query(2.0),
    p: Principal = Depends(viewer),
):
    from app.zones.analytics import aggregate_zone_analytics
    c = _zones()
    a = cameras_for(p)
    if camera:
        if a is not None and camera not in a:
            raise HTTPException(403, "Camera access denied")
        cams = [camera]
    else:
        cams = a
    return aggregate_zone_analytics(
        zone_store=c.zone_store,
        zone_set=c.zones.zs,
        from_ts=from_ts,
        to_ts=to_ts,
        cameras=cams,
        zone_id=zone_id,
        zone_type=zone_type,
        min_dwell_s=min_dwell_s,
        zone_engine=getattr(c, "zones", None),
    )


@app.get("/api/zones/analytics/export.csv")
def zone_analytics_csv(
    from_ts: float | None = Query(None),
    to_ts: float | None = Query(None),
    camera: str | None = Query(None),
    zone_id: str | None = Query(None),
    zone_type: str | None = Query(None),
    min_dwell_s: float = Query(2.0),
    p: Principal = Depends(viewer),
):
    from app.zones.analytics import aggregate_zone_analytics, export_zone_analytics_csv
    c = _zones()
    a = cameras_for(p)
    if camera:
        if a is not None and camera not in a:
            raise HTTPException(403, "Camera access denied")
        cams = [camera]
    else:
        cams = a
    data = aggregate_zone_analytics(
        zone_store=c.zone_store,
        zone_set=c.zones.zs,
        from_ts=from_ts,
        to_ts=to_ts,
        cameras=cams,
        zone_id=zone_id,
        zone_type=zone_type,
        min_dwell_s=min_dwell_s,
        zone_engine=getattr(c, "zones", None),
    )
    csv_text = export_zone_analytics_csv(data)
    filename = f"numenor_zones_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/reports/send-daily")
def trigger_daily_report(
    date: str | None = Query(None),
    p: Principal = Depends(admin),
):
    """Manually trigger daily report generation and dispatch to Telegram."""
    if _core is None:
        raise HTTPException(503, "System core not ready")
    return _core.send_daily_report(date_str=date)


_SNAPS: dict = {}          # snapshot id -> (camera, path, src size, captured_at) - calibration wizard, bounded


@app.post("/api/spatial/snapshot/{camera}")
def spatial_snapshot(camera: str, p: Principal = Depends(admin)):
    """Capture a timestamped still (source resolution) for the calibration wizard; kept on disk as the reference."""
    cam = next((x for x in _core.cams if x.name == camera), None)
    if cam is None:
        raise HTTPException(404, "unknown camera")
    api = _core.cfg["go2rtc"].get("api", "http://127.0.0.1:1984").rstrip("/")
    try:
        r = _g2r.get(f"{api}/api/frame.jpeg", params={"src": cam.stream})
    except httpx.HTTPError:
        raise HTTPException(502, "video service unreachable")
    if r.status_code != 200 or not r.content:
        raise HTTPException(502, "no frame from the camera right now")
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(502, "unreadable frame")
    ts = time.time()
    d = Path("data/calib")
    d.mkdir(parents=True, exist_ok=True)
    sid = f"{camera}_{int(ts * 1000)}"
    path = d / f"snap_{sid}.jpg"
    path.write_bytes(r.content)
    _SNAPS[sid] = (camera, str(path), (img.shape[1], img.shape[0]), ts)
    for k in list(_SNAPS)[:-20]:
        _SNAPS.pop(k, None)
    return {"snapshot_id": sid, "captured_at": ts, "source_size": [img.shape[1], img.shape[0]],
            "processed_size": [_core.W, _core.H], "url": f"/api/spatial/snapshot/{sid}.jpg"}


@app.get("/api/spatial/snapshot/{sid}.jpg")
def spatial_snapshot_img(sid: str, p: Principal = Depends(admin)):
    s = _SNAPS.get(sid)
    if not s:
        raise HTTPException(404)
    return FileResponse(s[1], media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/spatial/calibration/{camera}")
def spatial_calibrate(camera: str, body: dict = Body(...), p: Principal = Depends(admin)):
    """Fit + validate one camera. Points are [px, py, X, Y]: pixels on the SNAPSHOT (source resolution), world metres
    measured by the operator. tier 'validated' needs independent validation points; 'approximate' is preview only."""
    import cv2
    from app.spatial.calibration import CameraCalibration
    from app.spatial.frames import FrameTransform
    c = _zones()
    s = _SNAPS.get(str(body.get("snapshot_id", "")))
    if not s or s[0] != camera:
        raise HTTPException(400, "take a fresh snapshot of this camera first")
    tier = body.get("tier")
    if tier not in ("validated", "approximate"):
        raise HTTPException(400, "tier must be validated or approximate")
    ft = FrameTransform(s[2][0], s[2][1], c.W, c.H)
    try:
        fit = [[float(v) for v in r] for r in body.get("fit") or []]
        val = [[float(v) for v in r] for r in body.get("validation") or []]
        if any(len(r) != 4 for r in fit + val) or len(fit) > 40 or len(val) > 40:
            raise ValueError
    except (TypeError, ValueError):
        raise HTTPException(400, "points must be [px, py, X, Y] numbers (max 40)")
    conv = lambda rows: [list(ft.to_processed((r[0], r[1]))) for r in rows]   # noqa: E731
    cal = CameraCalibration(camera, tier, 0, ft.as_dict(), conv(fit), [r[2:] for r in fit], conv(val), [r[2:] for r in val],
                            captured_at=s[3]).fit()
    if not (cal.status == "valid" or (tier == "approximate" and cal.status == "approximate")):
        return {"ok": False, "status": cal.status, "fit_error_m": cal.fit_error_m, "val_errors_m": cal.val_errors_m}
    gray = cv2.resize(cv2.imread(s[1], cv2.IMREAD_GRAYSCALE), (192, 108))
    c.calib_store.save(cal, p.name, gray)
    c.spatial.reload()
    c.zones.calibration_changed(camera, time.time())
    return {"ok": True, "status": cal.status, "version": cal.version, "fit_error_m": cal.fit_error_m,
            "val_errors_m": cal.val_errors_m, "val_error_m": cal.val_error_m}


@app.get("/api/spatial/audit")
def spatial_audit(p: Principal = Depends(admin)):
    return {"calibration": _zones().calib_store.audit(100)}


@app.get("/api/events")
def events(limit: int = 50, judge: str | None = None, p: Principal = Depends(reader)):
    rows = _core.store.recent(min(limit, 200), judge=judge, cameras=cameras_for(p))
    for r in rows:
        r["has_image"] = bool(r.pop("image_path", None))
    return rows


@app.get("/api/stats")
def stats(hours: float = 24, judge: str | None = None, p: Principal = Depends(reader)):
    return _core.store.stats(time.time() - min(hours, 24 * 90) * 3600, judge or _core.judge_mode, cameras=cameras_for(p))


# ---------------------------------------------------------------- health / config
@app.get("/health")
def health(p: Principal = Depends(reader)):
    return _health_for(p, _core.health())


@app.get("/api/config")
def config(req: Request, p: Principal = Depends(viewer)):
    return {"remote": _via_public(req),      # came in over the public Funnel address: WebRTC media can't follow
            "cameras": [{"name": c.name, "alerts": c.alerts, "vlm": c.vlm} for c in _core.cams if _camera_ok(p, c.name)],
            "camera_scope": "restricted" if _restricted(p) else "all",
            "usage_seconds": _core.cfg["episode"]["usage_s"],
            "judge": _core.judge_mode,
            "coverage": "screen_use_only",
            "overlay_max_age_s": _core.cfg.get("ui", {}).get("overlay_max_age_s", 1.0),
            "overlay_delay_ms": _core.cfg.get("ui", {}).get("overlay_delay_ms", 0)}


# ---------------------------------------------------------------- authenticated WebRTC signaling
@app.post("/api/stream/{camera}/webrtc")
async def stream_webrtc(camera: str, req: Request, p: Principal = Depends(writer)):
    """The browser posts its SDP offer here (session + CSRF checked); we forward it to go2rtc on
    localhost and return the answer. Only the few-KB SDP passes through Python; media flows directly
    between go2rtc and the browser (WebRTC, UDP/TCP 8555). Only configured cameras are reachable."""
    cam = next((c for c in _core.cams if c.name == camera), None)
    if cam is None or not _camera_ok(p, camera):
        raise HTTPException(404, "unknown camera")
    try:
        offer = (await req.body()).decode("utf-8", "replace")
    except ClientDisconnect:                  # the browser gave up (page closed / network switch): not an error
        return Response(status_code=499)
    if not offer.startswith("v=0") or len(offer) > 64_000:
        raise HTTPException(400, "SDP offer expected")
    api = _core.cfg["go2rtc"].get("api", "http://127.0.0.1:1984").rstrip("/")
    stream = cam.stream if not _core.cfg["video"].get("publish_annotated", False) else cam.out_stream
    try:
        r = await asyncio.to_thread(_g2r.post, f"{api}/api/webrtc", params={"src": stream}, content=offer,
                                    headers={"Content-Type": "application/sdp"})
    except httpx.HTTPError:
        raise HTTPException(502, "video service unreachable")
    if r.status_code >= 300 or not r.text.startswith("v=0"):
        raise HTTPException(502, "video service rejected the stream request")
    return Response(r.text, media_type="application/sdp", headers={"Cache-Control": "no-store"})


@app.websocket("/ws/stream/{camera}")
async def stream_mse(sock: WebSocket, camera: str):
    """Fallback video path for browsers that cannot reach go2rtc's WebRTC ports (phones on mobile data
    via the public Funnel URL, which only carries TLS). Relays go2rtc's MSE WebSocket (fMP4 over the same
    HTTPS connection) after the same session + origin check as /ws. Only configured cameras."""
    import websockets
    s = _auth.session(sock.cookies.get(COOKIE))
    origin = sock.headers.get("origin")
    cam = next((c for c in _core.cams if c.name == camera), None)
    if s is None or (origin and urlparse(origin).netloc != sock.headers.get("host", "")):
        await sock.close(code=4401)
        return
    if cam is None or not _camera_ok(Principal(s), camera):
        await sock.close(code=4404)
        return
    await sock.accept()
    api = _core.cfg["go2rtc"].get("api", "http://127.0.0.1:1984").rstrip("/")
    stream = cam.stream if not _core.cfg["video"].get("publish_annotated", False) else cam.out_stream
    # remote viewers get a lighter go2rtc transcode (e.g. "<stream>_720": 720p H.264 via NVENC, on demand)
    if sock.query_params.get("q") != "orig":   # H.265-capable browsers ask for the untouched camera stream
        stream += _core.cfg["video"].get("remote_stream_suffix", "") or ""
    url = api.replace("http://", "ws://", 1).replace("https://", "wss://", 1) + "/api/ws?src=" + stream
    try:
        async with websockets.connect(url, max_size=None, open_timeout=10) as up:
            async def browser_to_g2r():
                while True:
                    m = await sock.receive()
                    if m["type"] == "websocket.disconnect":
                        return
                    if m.get("text") is not None:
                        await up.send(m["text"])

            async def g2r_to_browser():
                last = time.monotonic()
                async for m in up:
                    await (sock.send_bytes(m) if isinstance(m, bytes) else sock.send_text(m))
                    if time.monotonic() - last > 30:     # logout / expiry / revocation also stops video
                        last = time.monotonic()
                        if _auth.session(sock.cookies.get(COOKIE), touch=False) is None:
                            return

            tasks = [asyncio.create_task(browser_to_g2r()), asyncio.create_task(g2r_to_browser())]
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
    except Exception:
        pass
    finally:
        try:
            await sock.close()
        except RuntimeError:
            pass


# ---------------------------------------------------------------- live metadata
@app.websocket("/ws")
async def ws(sock: WebSocket):
    s = _auth.session(sock.cookies.get(COOKIE))
    origin = sock.headers.get("origin")
    if s is None or (origin and urlparse(origin).netloc != sock.headers.get("host", "")):
        await sock.close(code=4401)          # unauthenticated or cross-site: never accepted
        return
    await sock.accept()
    q: asyncio.Queue = asyncio.Queue()
    a = cameras_for(Principal(s))
    if a is not None:
        hub.allowed[q] = a
    if s.role == "superadmin":
        hub.identity_viewers.add(q)
    hub.clients.add(q)
    try:
        await sock.send_text(json.dumps({"type": "hello", "health": _health_for(Principal(s), _core.health())}))
        while True:
            try:
                msg = await asyncio.wait_for(q.get(), timeout=30)
            except asyncio.TimeoutError:
                # re-check the session regularly: logout / expiry / revocation closes live sockets too
                s2 = _auth.session(sock.cookies.get(COOKIE), touch=False)
                if s2 is None:
                    await sock.close(code=4401)
                    return
                if s2.role != "superadmin":
                    hub.identity_viewers.discard(q)
                a = cameras_for(Principal(s2))               # permissions re-checked while the socket lives
                if a is None:
                    hub.allowed.pop(q, None)
                else:
                    hub.allowed[q] = a
                continue
            await sock.send_text(msg)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        hub.clients.discard(q)
        hub.allowed.pop(q, None)
        hub.identity_viewers.discard(q)


# ---------------------------------------------------------------- Assistant + people directory
_assistant = None
_identity = None


def _assistant_obj():
    """Built lazily from the running core (also works for the dev server and tests)."""
    global _assistant
    if _core is None:
        return None
    if _assistant is None or _assistant.core is not _core:
        from pathlib import Path as _P
        from app.chat.service import Assistant
        main_db = _core.store.path
        adb = (_core.cfg.get("assistant") or {}).get("db") or str(_P(main_db).with_name("assistant.db"))
        a = Assistant(lambda: _core.cfg, main_db, adb,
                      session_id=lambda: getattr(getattr(_core, "mgr", None), "session", None),
                      get_cams=lambda: [{"name": c.name, "alerts": c.alerts, "vlm": c.vlm} for c in _core.cams])
        a.core = _core
        _assistant = a
    return _assistant


def _identity_obj():
    global _identity
    from app.analytics.identity import Identity
    if _identity is None or _identity.path != _core.store.path:
        _identity = Identity(_core.store.path)
    return _identity


from app.reid.routes import build_router as build_reid_router  # noqa: E402
app.include_router(build_reid_router(viewer=viewer, admin=admin, get_runtime=lambda: getattr(_core, "reid", None),
                                     cameras_for=cameras_for))
# ---- service switches through the Assistant (app/chat/control.py): proposal -> superadmin Confirm -> settings
_PROPOSALS: dict = {}
PROPOSAL_TTL_S = 300


def _control_answer(p: Principal, question: str) -> dict | None:
    from app.chat import control
    from app.chat.responses import simple
    from app.settings import get_path
    c = control.parse(question)
    if c is None:
        return None
    lg, sc = control.lang_of(question)                   # reply in the language of the message
    T = lambda x: control.tr(x, lg, sc)                  # noqa: E731
    meta = {"lang": {"response": lg, "script": sc or ("cyrl" if lg == "ru" else "latn")}}
    if c["kind"] == "status":
        lines = [f"{T(lab)}: {T('ON' if get_path(_core.cfg, k) else 'OFF')}" for k, lab in control.LABELS.items()]
        return simple("control", T("Service status"), notes=lines, **meta)
    if c["kind"] in ("clarify", "unsupported"):
        return simple("clarify", T(c["text"]), **meta)
    if p.session.role != "superadmin":
        return simple("denied", T("Only administrators can turn services on or off. Ask an administrator."), **meta)
    changes = {k: v for k, v in c["changes"].items() if get_path(_core.cfg, k) != v}
    client = c.get("client")
    if not changes and not client:
        now = "; ".join(control.describe_l(c["changes"], None, lg, sc))
        return simple("control", f"{T('Nothing to change - already set')}: {now}.", **meta)
    notes = []
    if changes.get("zones.telegram_enabled") and not (_core.cfg.get("zones") or {}).get("notifications_approved"):
        notes.append(T("Danger-zone Telegram also needs zones.notifications_approved: true in config.yaml; until then "
                       "events stay on the dashboard."))
    if changes.get("zones.telegram_enabled"):
        notes.append(T("Only zones whose notification policy is 'telegram' send messages."))
    if changes.get("phone.enabled") is False:
        notes.append(T("No phone incidents or phone alerts will be created while it is off. Tracking, posture, identity "
                       "and danger zones keep running."))
    import secrets as _s
    now = time.time()
    for k in [k for k, v in _PROPOSALS.items() if v["exp"] < now]:
        _PROPOSALS.pop(k, None)
    tok = _s.token_urlsafe(12)
    items = control.describe_l(changes, client, lg, sc)
    _PROPOSALS[tok] = {"user": p.session.username, "changes": changes, "client": client, "exp": now + PROPOSAL_TTL_S,
                       "items": items}
    return simple("control", T("Confirm this change?"), notes=notes, **meta,
                  control={"token": tok, "items": items, "expires_in_s": PROPOSAL_TTL_S})


@app.post("/api/assistant/control/{token}")
def assistant_control(token: str, body: dict = Body(...), p: Principal = Depends(writer)):
    if p.session.role != "superadmin":
        raise HTTPException(403, "only administrators can switch services")
    pr = _PROPOSALS.pop(token[:40], None)
    if pr is None or pr["exp"] < time.time() or pr["user"] != p.session.username:
        raise HTTPException(410, "this request expired - ask again")
    from app.chat import control
    items = pr.get("items") or control.describe(pr["changes"], pr["client"])
    if not body.get("confirm"):
        return {"ok": True, "cancelled": True, "items": items}
    res = _core.update_settings(pr["changes"]) if pr["changes"] else {"applied": {}, "restart_needed": False}
    import logging
    logging.getLogger("phonewatch").warning("assistant: %s switched %s", p.session.username, items)
    return {"ok": True, "applied": items, "client": pr["client"], "restart_needed": res.get("restart_needed", False)}


from app.chat.routes import build_router  # noqa: E402
app.include_router(build_router(viewer=viewer, writer=writer, get_assistant=_assistant_obj,
                                get_identity=_identity_obj, control=_control_answer),
                   dependencies=[Depends(no_camera_restriction)])


def start(core, port: int):
    global _core, _auth
    _core = core
    a = core.cfg.get("auth", {}) or {}
    _auth = Auth(os.environ.get("PW_AUTH_DB", a.get("db", "data/auth.db")),
                 idle_s=float(a.get("idle_hours", 12)) * 3600, absolute_s=float(a.get("absolute_days", 7)) * 86400)
    if _auth.user_count() == 0:
        import logging
        logging.getLogger("phonewatch").warning(
            "No console accounts yet - create the first administrator with: "
            "docker exec -it phonewatch-ds python3 -m app.auth create-admin <username>")
    cfg = uvicorn.Config(app, host=a.get("bind", "0.0.0.0"), port=port, log_level="warning", ws="websockets",
                         proxy_headers=bool(a.get("trust_proxy", False)), forwarded_allow_ips="127.0.0.1")
    threading.Thread(target=uvicorn.Server(cfg).run, daemon=True, name="api").start()
