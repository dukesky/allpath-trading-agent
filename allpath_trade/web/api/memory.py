"""The agent's memory as single entries (`/api/v1/memory`), and the owner's
edit and forget (allpath_trade/owner_controls.py)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from allpath_trade import owner_controls
from allpath_trade.web.api.common import api_bundle

router = APIRouter()


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    layer: str
    key: str | None = None
    entry_id: str


class _Edit(_Entry):
    text: str


@router.get("/memory")
def get_memory(request: Request) -> dict:
    account, _c, b = api_bundle(request)
    return {"account": account, **owner_controls.memory_view(b)}


@router.post("/memory/edit")
def edit(request: Request, body: _Edit) -> dict:
    account, _c, b = api_bundle(request)
    try:
        done = owner_controls.edit_entry(b, body.layer, body.key, body.entry_id, body.text)
    except owner_controls.OwnerControlError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return {"account": account, "layer": body.layer, "key": body.key, **done}


@router.post("/memory/forget")
def forget(request: Request, body: _Entry) -> dict:
    account, _c, b = api_bundle(request)
    try:
        done = owner_controls.forget_entry(b, body.layer, body.key, body.entry_id)
    except owner_controls.OwnerControlError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return {"account": account, "layer": body.layer, "key": body.key, **done}
