"""HTTP API for same-day re-identification (docs/REID.md §7). Registered by app/server.py.

  GET  /api/reid/health                      viewer   state, backlog, calibration health (no personal data)
  GET  /api/reid/review?day=YYYY-MM-DD       admin    identities, associations with score components + reasons
  GET  /api/reid/thumb/{tracklet}            admin    the tracklet's best review thumbnail (memory only, JPEG)
  POST /api/reid/edges/{id}/confirm|reject   admin    audited, reversible
  POST /api/reid/tracklets/{tid}/split       admin    audited, reversible
  POST /api/reid/merge {keep, other}         admin    audited, contradiction-checked
  GET  /api/reid/audit                       admin
Embeddings and storage paths are never returned. Daily scope is explicit in every response.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import Response


def build_router(*, viewer, admin, get_runtime) -> APIRouter:
    r = APIRouter()

    def rt():
        x = get_runtime()
        if x is None:
            raise HTTPException(404, "re-identification is not enabled")
        return x

    @r.get("/api/reid/health")
    def health(p=Depends(viewer)):
        x = get_runtime()
        return x.health() if x else {"enabled": False}

    @r.get("/api/reid/review")
    def review(day: str | None = None, p=Depends(admin)):
        x = rt()
        e = x.engine
        from app.reid.engine import local_day
        import time
        day = day or local_day(time.time(), e.cfg.tz_offset_h)
        with e.lock:
            trk = {t.tid: t for t in e.tracklets.values() if t.day == day}
            ids = [{"uid": i.uid, "label": i.label, "tracklets": sorted(i.tracklets)} for i in e.identities.values()
                   if i.day == day]
            edges = [{"id": g.id, "tracklet": g.tracklet, "identity": g.identity,
                      "label": e.identities[g.identity].label if g.identity in e.identities else None,
                      "kind": g.kind, "state": g.state, "superseded": g.superseded, "components": g.components,
                      "reasons": g.reasons, "t": g.t, "actor": g.actor} for g in e.edges if g.day == day]
            tracklets = [{"tid": t.tid, "camera": t.camera, "first_t": t.first_t, "last_t": t.last_t,
                          "closed": t.closed, "identity": e.identities[t.identity].label if t.identity in e.identities else None,
                          "gallery": len(t.gallery), "has_thumb": t.tid in x.thumbs} for t in trk.values()]
        return {"day": day, "scope": "anonymous IDs are valid for this local day only (Asia/Tashkent)",
                "identities": ids, "tracklets": tracklets, "edges": edges}

    @r.get("/api/reid/thumb/{tracklet:path}")
    def thumb(tracklet: str, p=Depends(admin)):
        jpg = rt().thumbs.get(tracklet)
        if not jpg:
            raise HTTPException(404, "no thumbnail")
        return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    def _act(fn):
        try:
            g = fn()
        except (KeyError, IndexError):
            raise HTTPException(404, "not found")
        except ValueError as ex:
            raise HTTPException(409, f"contradiction: {ex}")
        return {"ok": True, "edges": [x.id for x in (g if isinstance(g, list) else [g])]}

    @r.post("/api/reid/edges/{edge_id}/confirm")
    def confirm(edge_id: int, p=Depends(admin)):
        return _act(lambda: rt().engine.confirm(edge_id, p.name))

    @r.post("/api/reid/edges/{edge_id}/reject")
    def reject(edge_id: int, p=Depends(admin)):
        return _act(lambda: rt().engine.reject(edge_id, p.name))

    @r.post("/api/reid/tracklets/{tid:path}/split")
    def split(tid: str, p=Depends(admin)):
        return _act(lambda: rt().engine.split(tid, p.name))

    @r.post("/api/reid/merge")
    def merge(body: dict = Body(...), p=Depends(admin)):
        return _act(lambda: rt().engine.merge(str(body["keep"]), str(body["other"]), p.name))

    @r.get("/api/reid/audit")
    def audit(p=Depends(admin)):
        return {"audit": rt().engine.audit[-500:]}

    return r
