"""The Habits page (HABITS), linked from Your plan: the habit the owner
works on, week by week, and what else code found. Every button here is the
owner's own decision. The same actions are in the API (web/api/habits.py).
404 for an account whose flag is off."""

from __future__ import annotations

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from allpath_trade import habits
from allpath_trade.config import account_flag
from allpath_trade.habit_store import HabitError, HabitStore
from allpath_trade.web.account_ctx import bundle_for, current_account
from allpath_trade.web.api.habits import shown
from allpath_trade.web.api.plan import refresh_chat
from allpath_trade.web.deps import components
from allpath_trade.web.routes.dashboard import nav_context
from allpath_trade.web.templating import templates

router = APIRouter()

# Fixed sentences: the query carries a key, never text.
NOTICES = {
    "started": "Set. It is mentioned when the moment comes, in the daily brief and in the weekly "
               "review.",
    "ended": "Ended. Your moments are kept below.",
    "declined": "Noted. This habit is not suggested again for 60 days.",
    "kept_as_is": "Nothing changed.",
    "aside": "Set aside. That moment is no longer counted.",
    "counted": "That moment counts again.",
    "words": "Not set: keep your own words to one short sentence about what you want to do.",
    "unknown": "Not set: that is not one of the habits the app looks at.",
    "gone": "That item is no longer open.",
}


def _back(notice: str, anchor: str = "") -> RedirectResponse:
    return RedirectResponse(f"/habits?notice={notice}{anchor}", status_code=303)


def _open(request: Request):
    c = components(request)
    account = current_account(request)
    if not account_flag(c.settings, habits.FLAG, account):
        raise HTTPException(status_code=404)
    return account, c, HabitStore(c.conn, account)


@router.get("/habits", response_class=HTMLResponse)
def habits_page(request: Request) -> HTMLResponse:
    from allpath_trade.web.routes.v2 import pin_account

    if (pinned := pin_account(request)) is not None:
        return pinned
    account, c, _store = _open(request)
    label = ("Practice" if account == "paper" and getattr(c.settings, "practice_mode", False)
             else account.capitalize())
    return templates.TemplateResponse(request, "habits.html", {
        "page": "plan", "h": shown(request, c, bundle_for(c, account)), "account_label": label,
        "notice": NOTICES.get(request.query_params.get("notice", ""), ""),
        **nav_context(request)})


@router.post("/habits/focus")
def start_focus(request: Request, habit: str = Form(...), direction: str = Form("break"),
                own_words: str = Form("")) -> RedirectResponse:
    account, _c, store = _open(request)
    if habit not in habits.CODES or direction not in habits.DIRECTIONS:
        return _back("unknown")
    try:
        store.start(habit, direction, own_words, via="web")
    except HabitError:
        return _back("words")
    refresh_chat(request, account)
    return _back("started")


@router.post("/habits/focus/end")
def end_focus(request: Request, how: str = Form("stopped")) -> RedirectResponse:
    account, _c, store = _open(request)
    done = store.end("done" if how == "done" else "stopped", via="web")
    refresh_chat(request, account)
    return _back("ended" if done else "gone")


@router.post("/habits/decline")
def decline_suggestion(request: Request, habit: str = Form(...)) -> RedirectResponse:
    _account, _c, store = _open(request)
    try:
        store.decline_suggestion(habit, via="web")
    except HabitError:
        return _back("gone")
    return _back("declined")


@router.post("/habits/proposals/{proposal_id}/accept")
def accept_proposal(request: Request, proposal_id: int) -> RedirectResponse:
    account, _c, store = _open(request)
    try:
        kind = store.accept(proposal_id, via="web")["kind"]
    except HabitError:
        return _back("gone")
    refresh_chat(request, account)
    return _back("ended" if kind == "end" else "started")


@router.post("/habits/proposals/{proposal_id}/decline")
def decline_proposal(request: Request, proposal_id: int) -> RedirectResponse:
    _account, _c, store = _open(request)
    return _back("kept_as_is" if store.decline(proposal_id, via="web") else "gone")


@router.post("/habits/moments/{event_id}/counts")
def set_counts(request: Request, event_id: int, counts: str = Form(...)) -> RedirectResponse:
    _account, _c, store = _open(request)
    on = counts == "1"
    if not store.set_counts(event_id, on):
        return _back("gone")
    return _back("counted" if on else "aside")
