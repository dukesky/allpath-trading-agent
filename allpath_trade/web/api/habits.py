"""The owner's habits over the API (HABITS): what code found, and the
owner's own controls. No endpoint creates a moment or lets a model set a
focus. 404 for an account whose flag is off."""

from __future__ import annotations

import threading

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from allpath_trade import habits
from allpath_trade.config import account_flag
from allpath_trade.habit_report import view
from allpath_trade.habit_store import HabitError, HabitStore, first_scan, last_scan, tried
from allpath_trade.web.api.common import api_bundle
from allpath_trade.web.api.plan import refresh_chat

router = APIRouter()


_LOCK = threading.Lock()


def looking(request: Request, c, b) -> str:
    """"" once the past trades were scanned. Before that: "now" while the
    one background scan of a first visit runs (started here), "tonight" when
    it was tried and the nightly step has to do it. Nothing here waits."""
    with _LOCK:
        if last_scan(c.conn, b.account) is not None:
            return ""
        running = getattr(request.app.state, "habit_scans", None)
        if running is None:
            running = request.app.state.habit_scans = {}
        thread = running.get(b.account)
        if thread is not None:
            return "now" if thread.is_alive() else "tonight"
        if tried(c.conn, b.account):
            return "tonight"
        running[b.account] = thread = threading.Thread(
            target=first_scan, args=(b, c.data), name=f"habits-{b.account}", daemon=True)
        thread.start()
        return "now"


def shown(request: Request, c, b) -> dict:
    state = looking(request, c, b)  # first: what it says must not be newer than the view
    return {**view(c.conn, b.account), "looking": state}


def _open(request: Request):
    account, c, b = api_bundle(request)
    if not account_flag(c.settings, habits.FLAG, account):
        raise HTTPException(status_code=404)
    return account, c, b, HabitStore(c.conn, account)


class Focus(BaseModel):
    habit: str
    direction: str = "break"
    own_words: str = ""


class End(BaseModel):
    how: str = "stopped"


class Decline(BaseModel):
    habit: str


class Counts(BaseModel):
    counts: bool


@router.get("/habits")
def get_habits(request: Request) -> dict:
    _account, c, b, _store = _open(request)
    return shown(request, c, b)


@router.post("/habits/focus")
def start_focus(request: Request, body: Focus) -> dict:
    account, c, _b, store = _open(request)
    try:
        store.start(body.habit, body.direction, body.own_words, via="web")
    except HabitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    refresh_chat(request, account)
    return view(c.conn, account)


@router.post("/habits/focus/end")
def end_focus(request: Request, body: End) -> dict:
    account, c, _b, store = _open(request)
    try:
        ended = store.end(body.how, via="web")
    except HabitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ended:
        raise HTTPException(status_code=409, detail="no habit is being worked on")
    refresh_chat(request, account)
    return view(c.conn, account)


@router.post("/habits/decline")
def decline_suggestion(request: Request, body: Decline) -> dict:
    account, c, _b, store = _open(request)
    try:
        store.decline_suggestion(body.habit, via="web")
    except HabitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return view(c.conn, account)


@router.post("/habits/proposals/{proposal_id}/accept")
def accept_proposal(request: Request, proposal_id: int) -> dict:
    account, c, _b, store = _open(request)
    try:
        store.accept(proposal_id, via="web")
    except HabitError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    refresh_chat(request, account)
    return view(c.conn, account)


@router.post("/habits/proposals/{proposal_id}/decline")
def decline_proposal(request: Request, proposal_id: int) -> dict:
    account, c, _b, store = _open(request)
    if not store.decline(proposal_id, via="web"):
        raise HTTPException(status_code=409, detail="that proposal is no longer open")
    return view(c.conn, account)


@router.post("/habits/moments/{event_id}/counts")
def set_counts(request: Request, event_id: int, body: Counts) -> dict:
    account, c, _b, store = _open(request)
    if not store.set_counts(event_id, body.counts):
        raise HTTPException(status_code=404, detail="no such moment")
    return view(c.conn, account)
