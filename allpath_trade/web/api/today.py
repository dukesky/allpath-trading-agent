"""The morning note's questions on the Desk (MORNING_NOTE): the same deck the
Telegram message shows, so an answer in one place closes it in the other.
Nothing here places an order, and a strategy change is approved or rejected
through the existing /reviews/{id}/... endpoints, never here. 404 for an
account whose flag is off."""

from __future__ import annotations

import threading
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from allpath_trade.morning_note import Deck, enabled, redraw_note
from allpath_trade.web.api.common import api_bundle
from allpath_trade.web.api.plan import refresh_chat

router = APIRouter()


class Answer(BaseModel):
    id: int
    action: Literal["answer", "snooze", "undo"] = "answer"
    option: str = ""
    label: str | None = None  # the words on the button
    confirm: bool = False
    seen: dict | None = None


def _deck(request: Request) -> tuple[str, object, Deck]:
    account, c, _b = api_bundle(request)
    if not enabled(c.settings, account):
        raise HTTPException(status_code=404)
    return account, c, Deck(c, account)


def _redraw(c: object, account: str) -> None:
    """The Telegram message follows; the request does not wait for it."""
    threading.Thread(target=redraw_note, args=(c, account), daemon=True).start()


@router.get("/today")
def today(request: Request) -> dict:
    account, c, deck = _deck(request)
    before = len(deck.asks.rows("open"))
    deck.refresh_if_old()
    if len(deck.asks.rows("open")) != before:  # e.g. a change decided on its card
        _redraw(c, account)
    return deck.payload()


@router.post("/today/answer")
def answer(request: Request, body: Answer) -> dict:
    """`status`: done, confirm (send it again with `confirm`), changed (the
    facts moved; `today` has the new ones), closed, already, talk or failed."""
    account, c, deck = _deck(request)
    if deck.asks.get(body.id) is None:
        raise HTTPException(status_code=404)
    if body.action == "undo":
        undone = deck.undo(body.id)
        result = {"status": {"done": "done", "late": "already"}.get(undone, "failed")}
        if undone == "tripped":
            result["text"] = ("The safety stop has gone on again since then, so the reset was not "
                              "taken back.")
    elif body.action == "snooze":
        result = {"status": deck.snooze(body.id, "web")}
    else:
        result = deck.answer(body.id, body.option, via="web", confirmed=body.confirm,
                             seen=body.seen, label=body.label)
        result.pop("option", None)
    if result["status"] in ("done", "closed", "changed") or body.action == "undo":
        refresh_chat(request, account)
        _redraw(c, account)
    return {**result, "today": deck.payload()}


@router.post("/today/quiet/{quiet_id}/end")
def end_quiet(request: Request, quiet_id: int) -> dict:
    _account, _c, deck = _deck(request)
    if not deck.quiet.end(quiet_id, "the owner took it back", deck.now):
        raise HTTPException(status_code=404)
    return {"today": deck.payload()}
