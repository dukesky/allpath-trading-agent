"""The owner's habits over the API (HABITS): what code found, and the
owner's own controls. No endpoint creates a moment or lets a model set a
focus. 404 for an account whose flag is off."""

from __future__ import annotations

import sys

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from allpath_trade import habits
from allpath_trade.config import account_flag
from allpath_trade.habit_report import view
from allpath_trade.habit_store import HabitError, HabitStore, last_scan, scan
from allpath_trade.web.api.common import api_bundle
from allpath_trade.web.api.plan import refresh_chat

router = APIRouter()


def first_scan(c, b) -> None:
    """The nightly step keeps the moments up to date; the first visit after
    switching the feature on does not wait for it."""
    if last_scan(c.conn, b.account) is not None:
        return
    try:
        scan(b, data=c.data)
    except Exception as exc:  # noqa: BLE001 — the page says none were found yet
        print(f"[habits:{b.account}] first scan failed: {exc}", file=sys.stderr)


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
    account, c, b, _store = _open(request)
    first_scan(c, b)
    return view(c.conn, account)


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
