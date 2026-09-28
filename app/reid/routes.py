"""HTTP API for same-day anonymous global identity (docs/REID.md §7). Registered by app/server.py.

  GET  /api/reid/health                      viewer   state, backlog, calibration/time status (no personal data)
  GET  /api/reid/identities                  viewer   active anonymous ids (dashboard mode only; admins also in shadow)
  GET  /api/reid/review?day=YYYY-MM-DD       admin    identities, associations with score components + reasons
  GET  /api/reid/thumb/{tracklet}            admin    the tracklet's best review thumbnail (memory only, JPEG)
  POST /api/reid/edges/{id}/confirm|reject   admin    audited, reversible
  POST /api/reid/tracklets/{tid}/split       admin    audited, reversible
  POST /api/reid/merge {keep, other}         admin    audited, contradiction-checked
  GET  /api/reid/audit                       admin
  GET  /api/reid/eval                        admin    encoder comparison proxy (statistics only)
Camera access: `cameras_for(principal)` (the ONE policy function, server.py) is applied on EVERY read, list, image and
review action - re-checked per request, so a changed permission applies immediately. An identity is shown only
through tracklets on allowed cameras; other cameras are never named; a guessed id on a forbidden camera is a 404.
Embeddings and storage paths are never returned. Daily scope is explicit in every response.
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import Response

SCOPE = "anonymous IDs are valid for this local day only (Asia/Tashkent); not a real-world identity"


def build_router(*, viewer, admin, get_runtime, cameras_for=None) -> APIRouter:
    r = APIRouter()
    allowed = cameras_for or (lambda p: None)          # None = every configured camera

    def rt():
        x = get_runtime()
        if x is None:
            raise HTTPException(404, "global identity is not enabled")
        return x

    def cam_ok(p, camera: str) -> bool:
        a = allowed(p)
        return a is None or camera in a

    def tracklet_or_404(x, p, tid: str):
        tr = x.engine.tracklets.get(tid)
        if tr is None or not cam_ok(p, tr.camera):
            raise HTTPException(404, "not found")
        return tr

    @r.get("/api/reid/health")
    def health(p=Depends(viewer)):
        x = get_runtime()
        if not x:
            return {"enabled": False}
        h = x.health()
        h.pop("restored", None)
        if isinstance(h.get("calibration"), dict):
            h["calibration"] = {c: v for c, v in h["calibration"].items() if cam_ok(p, c)}
        return h

    @r.get("/api/reid/identities")
    def identities(p=Depends(viewer)):
        x = rt()
        is_admin = getattr(getattr(p, "session", None), "role", None) == "superadmin" or getattr(p, "role", None) == "superadmin"
        if not x.dashboard and not is_admin:
            raise HTTPException(404, "identity display is not enabled")
        return {"scope": SCOPE, "dashboard": x.dashboard, "identities": x.identities(allowed(p)),
                "health": {k: x.health().get(k) for k in ("state", "queue", "queue_age_ms_p95", "drop_rate",
                                                         "embedder", "time_alignment")}}

    @r.get("/api/reid/review")
    def review(day: str | None = None, p=Depends(admin)):
        x = rt()
        e = x.engine
        from app.reid.engine import local_day
        day = day or local_day(time.time())
        a = allowed(p)
        with e.lock:
            trk = {t.tid: t for t in e.tracklets.values() if t.day == day and (a is None or t.camera in a)}
            ids = [{"uid": i.uid, "label": e.display_label(i), "tracklets": sorted(t for t in i.tracklets if t in trk)}
                   for i in e.identities.values() if i.day == day and any(t in trk for t in i.tracklets)]
            edges = [{"id": g.id, "tracklet": g.tracklet, "identity": g.identity,
                      "label": e.display_label(e.identities[g.identity]) if g.identity in e.identities else None,
                      "kind": g.kind, "state": g.state, "superseded": g.superseded, "components": g.components,
                      "reasons": g.reasons, "alternatives": g.alternatives, "revision": g.revision, "t": g.t,
                      "actor": g.actor} for g in e.edges if g.day == day and g.tracklet in trk]
            tracklets = [{"tid": t.tid, "camera": t.camera, "first_t": t.first_t, "last_t": t.last_t,
                          "closed": t.closed, "identity": e.display_label(e.identities[t.identity], t.tid) if t.identity in e.identities else None,
                          "state": e.display_state(t.tid), "gallery": len(t.gallery), "has_thumb": t.tid in x.thumbs,
                          **{k: v for k, v in t.local.items() if k != "camera"}} for t in trk.values()]
        return {"day": day, "scope": SCOPE, "identities": ids, "tracklets": tracklets, "edges": edges}

    @r.get("/api/reid/thumb/{tracklet:path}")
    def thumb(tracklet: str, p=Depends(admin)):
        x = rt()
        tracklet_or_404(x, p, tracklet)
        jpg = x.thumbs.get(tracklet)
        if not jpg:
            raise HTTPException(404, "no thumbnail")
        return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    def _act(fn):
        try:
            g = fn()
        except (KeyError, IndexError):
            raise HTTPException(404, "not found")
        except ValueError as ex:
            raise HTTPException(409, f"contradiction: {str(ex)[:120]}")
        return {"ok": True, "edges": [x.id for x in (g if isinstance(g, list) else [g])]}

    def _edge_ok(x, p, edge_id: int):
        if not 1 <= edge_id <= len(x.engine.edges):
            raise HTTPException(404, "not found")
        e = x.engine.edges[edge_id - 1]
        tracklet_or_404(x, p, e.tracklet)
        ident = x.engine.identities.get(e.identity)
        if ident is None or any(not cam_ok(p, x.engine.tracklets[t].camera) for t in ident.tracklets
                                if t in x.engine.tracklets):
            raise HTTPException(404, "not found")          # a correction may not touch evidence on hidden cameras

    @r.post("/api/reid/edges/{edge_id}/confirm")
    def confirm(edge_id: int, p=Depends(admin)):
        x = rt()
        _edge_ok(x, p, edge_id)
        return _act(lambda: x.engine.confirm(edge_id, p.name))

    @r.post("/api/reid/edges/{edge_id}/reject")
    def reject(edge_id: int, p=Depends(admin)):
        x = rt()
        _edge_ok(x, p, edge_id)
        return _act(lambda: x.engine.reject(edge_id, p.name))

    @r.post("/api/reid/tracklets/{tid:path}/split")
    def split(tid: str, p=Depends(admin)):
        x = rt()
        tracklet_or_404(x, p, tid)
        return _act(lambda: x.engine.split(tid, p.name))

    @r.post("/api/reid/merge")
    def merge(body: dict = Body(...), p=Depends(admin)):
        x = rt()
        keep, other = str(body.get("keep", ""))[:64], str(body.get("other", ""))[:64]
        for uid in (keep, other):
            ident = x.engine.identities.get(uid)
            if ident is None or any(not cam_ok(p, x.engine.tracklets[t].camera) for t in ident.tracklets
                                    if t in x.engine.tracklets):
                raise HTTPException(404, "not found")
        return _act(lambda: x.engine.merge(keep, other, p.name))

    @r.get("/api/reid/audit")
    def audit(p=Depends(admin)):
        return {"audit": rt().engine.audit[-500:]}

    @r.get("/api/reid/eval")
    def evaluation(p=Depends(admin)):
        x = rt()
        if x.evaluator is None:
            raise HTTPException(404, "encoder comparison is not running")
        return x.evaluator.report()

    return r
