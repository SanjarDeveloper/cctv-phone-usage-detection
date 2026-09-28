"""HTTP routes for the Assistant and the people directory.

Built on the console's own auth dependencies: `viewer` (session cookie only - machine keys are NOT
accepted here) and `writer` (session + CSRF + same origin). Permissions are recomputed from the
session role and config on every request; nothing from the request body (role, user, cameras) is
trusted.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field

from app.analytics.identity import Identity, IdentityError
from app.chat.responses import SUGGESTIONS


class AskBody(BaseModel):
    conversation: str = Field(..., min_length=8, max_length=64)
    question: Optional[str] = Field(None, max_length=2000)
    suggestion: Optional[str] = Field(None, max_length=40)
    lang: str = Field("en", max_length=5)
    request_id: Optional[str] = Field(None, max_length=40)


class PersonBody(BaseModel):
    display_name: Optional[str] = Field(None, max_length=200)
    active: Optional[bool] = None


class AssignBody(BaseModel):
    employee_id: Optional[int] = None
    note: Optional[str] = Field(None, max_length=200)


def build_router(*, viewer, writer, get_assistant, get_identity, control=None) -> APIRouter:
    r = APIRouter()

    def need_assistant(p):
        a = get_assistant()
        acc = a.access_for(p.session.username, p.session.role) if a else None
        if acc is None:
            raise HTTPException(403, "the Assistant is not available for your role")
        return a, acc

    def need_people(p, write=False):
        a = get_assistant()
        role = p.session.role
        if a is None:
            raise HTTPException(403, "not available")
        ok = a.can_manage_people(role) if write else (a.can_manage_people(role) or
                                                       role in a.cfg.get("employee_report_roles", ["superadmin"]))
        if not ok:
            raise HTTPException(403, "people management is not available for your role")
        return a

    # ------------------------------------------------------------ assistant
    @r.get("/api/assistant/meta")
    def meta(p=Depends(viewer)):
        a = get_assistant()
        acc = a.access_for(p.session.username, p.session.role) if a else None
        if acc is None:
            return {"enabled": False}
        sugg = [k for k in SUGGESTIONS if k != "people_today" or acc.employee_reports]
        return {"enabled": True, "interpreter": a.interpreter_info(), "suggestions": sugg,
                "suggestion_text": {k: SUGGESTIONS[k] for k in sugg},
                "employee_reports": acc.employee_reports, "can_manage_people": a.can_manage_people(p.session.role),
                "timezone": (a.rcfg or {}).get("timezone", "Asia/Tashkent"), "max_question": 500}

    @r.get("/api/assistant/conversations")
    def conversations(p=Depends(viewer)):
        a, acc = need_assistant(p)
        return {"items": a.list_conversations(acc.username)}

    @r.post("/api/assistant/conversations")
    def new_conversation(p=Depends(writer)):
        a, acc = need_assistant(p)
        return a.create_conversation(acc.username)

    @r.get("/api/assistant/conversations/{cid}")
    def conversation(cid: str, lang: str = "en", p=Depends(viewer)):
        a, acc = need_assistant(p)
        c = a.get_conversation(acc.username, cid, acc, lang[:5])
        if c is None:
            raise HTTPException(404, "conversation not found")
        return c

    @r.delete("/api/assistant/conversations/{cid}")
    def delete_conversation(cid: str, p=Depends(writer)):
        a, acc = need_assistant(p)
        if not a.delete_conversation(acc.username, cid):
            raise HTTPException(404, "conversation not found")
        return {"ok": True}

    @r.post("/api/assistant/ask")
    async def ask(body: AskBody, p=Depends(writer)):
        a, acc = need_assistant(p)
        if body.question and len(body.question) > 500:
            raise HTTPException(413, "questions are limited to 500 characters")
        if control is not None and body.question:            # service switches: deterministic, confirm-first
            ans = control(p, body.question)
            if ans is not None:
                try:
                    a._save(acc.username, body.conversation, body.question, ans, None)
                except Exception:
                    pass
                return ans
        try:
            return await a.ask(acc, body.conversation, question=body.question or "", suggestion=body.suggestion or "",
                               lang=body.lang, request_id=body.request_id or "")
        except KeyError:
            raise HTTPException(404, "conversation not found")
        except ValueError as e:
            raise HTTPException(400, str(e))

    @r.get("/api/assistant/progress/{request_id}")
    def progress(request_id: str, p=Depends(viewer)):
        """Stage of the caller's own in-flight request: understanding | retrieving | preparing (no facts)."""
        a, acc = need_assistant(p)
        return {"stage": a.progress(acc.username, request_id[:40])}

    @r.post("/api/assistant/cancel/{request_id}")
    def cancel(request_id: str, p=Depends(writer)):
        a, acc = need_assistant(p)
        return {"cancelled": a.cancel(acc.username, request_id[:40])}

    # ------------------------------------------------------------ people (outside chat)
    @r.get("/api/people")
    def people(include_inactive: bool = False, p=Depends(viewer)):
        need_people(p)
        return {"items": get_identity().list(include_inactive)}

    @r.post("/api/people")
    def add_person(body: PersonBody, p=Depends(writer)):
        need_people(p, write=True)
        try:
            return get_identity().create(body.display_name or "", p.session.username)
        except IdentityError as e:
            raise HTTPException(400, str(e))

    @r.patch("/api/people/{emp_id}")
    def edit_person(emp_id: int, body: PersonBody, p=Depends(writer)):
        need_people(p, write=True)
        try:
            return get_identity().update(emp_id, p.session.username, body.display_name, body.active)
        except IdentityError as e:
            raise HTTPException(400, str(e))

    @r.get("/api/incidents/{event_id}/assignment")
    def assignment(event_id: int, p=Depends(viewer)):
        need_people(p)
        idn = get_identity()
        return {"current": idn.current(event_id), "history": idn.history(event_id)}

    @r.put("/api/incidents/{event_id}/assignment")
    def assign(event_id: int, body: AssignBody = Body(...), p=Depends(writer)):
        need_people(p, write=True)
        try:
            return get_identity().assign(event_id, body.employee_id, p.session.username, body.note or "")
        except IdentityError as e:
            raise HTTPException(400, str(e))

    return r
