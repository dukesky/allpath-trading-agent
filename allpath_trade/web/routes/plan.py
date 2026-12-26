"""The "Your plan" page and partial (V2 track D).

`GET /partials/plan` is a self-contained, read-only HTML fragment (the plan,
the lessons the owner accepted, what is waiting for them) that any page can
include or fetch. `GET /plan` is the same fragment on a page of its own,
plus the owner's buttons: accept or decline a proposed plan edit, and the
track D items that share the page (lessons, cooling-off orders). The forms
post to this module and redirect back; a button press is the owner's own
confirmation. 404 for an account with none of the track D flags on."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from allpath_trade import plan_profile
from allpath_trade.config import account_flag
from allpath_trade.web.account_ctx import bundle_for, current_account
from allpath_trade.web.deps import components
from allpath_trade.web.routes.dashboard import nav_context
from allpath_trade.web.templating import templates

router = APIRouter()

PAGE_FLAGS = ("plan_profile", "impulse_guard", "lessons", "weekly_review", "habits")


def plan_view(request: Request) -> dict:
    """Everything the fragment and the page show, as plain data."""
    c = components(request)
    account = current_account(request)
    b = bundle_for(c, account)
    flags = {f: account_flag(c.settings, f, account) for f in PAGE_FLAGS}
    if not any(flags.values()):
        raise HTTPException(status_code=404)
    # The account as the switcher names it: "Practice" on a practice
    # install (its internal name stays "paper"), else Paper / Shadow.
    label = ("Practice" if account == "paper" and getattr(c.settings, "practice_mode", False)
             else account.capitalize())
    view: dict = {"plan_account": account, "plan_account_label": label, "flags": flags,
                  "plan": None,
                  "lessons": None, "cooloffs": [], "weekly": []}
    if flags["plan_profile"]:
        view["plan"] = plan_profile.public(plan_profile.PlanStore(c.conn, account))
        # One plain sentence on the per-order cap beside the one-stock limit:
        # a 10% limit on $100,000 is $10,000, above a $5,000 order cap.
        try:
            cap = b.gate.limits.max_order_value
            view["safety_note"] = (f"Separately, your safety limits stop any single order "
                                   f"above ${cap:,.0f}, so a larger position is built in "
                                   "more than one order.")
        except AttributeError:
            view["safety_note"] = ""
    if flags["lessons"]:
        from allpath_trade import lessons

        store = lessons.LessonStore(c.conn, account)
        view["lessons"] = {"active": store.list("active"), "proposed": store.list("proposed")}
    if flags["impulse_guard"]:
        from allpath_trade import impulse_guard

        view["cooloffs"] = impulse_guard.with_safety(
            impulse_guard.CooloffStore(c.conn, account).open(), gate=b.gate,
            broker=b.broker, data=c.data, journal=b.journal)
    if flags["weekly_review"]:
        from allpath_trade import weekly_review

        view["weekly"] = weekly_review.WeeklyStore(c.conn, account).list(limit=4)
    if flags["habits"]:
        from allpath_trade import habit_words
        from allpath_trade.habit_store import HabitStore

        focus = HabitStore(c.conn, account).focus()
        view["habit_focus"] = (habit_words.name(focus["habit"], focus["direction"])
                               if focus else "")
    del b
    return view


@router.get("/partials/plan", response_class=HTMLResponse)
def plan_partial(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "_your_plan.html", plan_view(request))


@router.get("/plan", response_class=HTMLResponse)
def plan_page(request: Request) -> HTMLResponse:
    from allpath_trade.web.routes.v2 import pin_account

    if (pinned := pin_account(request)) is not None:
        return pinned
    return templates.TemplateResponse(request, "plan.html", {
        "page": "plan",
        "notice": NOTICES.get(request.query_params.get("notice", ""), ""),
        **plan_view(request), **nav_context(request)})


# The page only ever shows one of these fixed sentences: the query carries a
# key, never text, so a crafted link cannot put words on the page.
NOTICES = {
    "saved": "Plan updated.",
    "not_saved": "Not saved: that edit is no longer open, or the plan changed after it was "
                 "proposed. Ask the agent to propose it again.",
    "declined": "Edit declined; the plan is unchanged.",
    "gone": "That item is no longer open.",
    "import_none": "Nothing to import: no profile notes found that the plan does not "
                   "already have.",
    "imported": "Imported your profile notes as a proposed edit. Review it below.",
    "order_made": "Order card created. Approve or reject it on the Desk under Action needed.",
    "order_failed": "No order card was made: the paused order could not be read.",
    "queue_failed": "No order card was made: something went wrong. The paused order is still "
                    "open, so you can try again.",
    "not_queued": "No order card was made: the order was refused. The paused order is "
                  "still open, so you can try again; the chat says why.",
    "dropped": "Dropped. No order card was made.",
    "lesson_saved": "Lesson saved.",
    "lesson_declined": "Lesson declined.",
    "lesson_retired": "Lesson retired.",
}


def _back(notice: str = "") -> RedirectResponse:
    return RedirectResponse("/plan" + (f"?notice={notice}" if notice in NOTICES else ""),
                            status_code=303)


# A paused order confirmed or dropped from the Desk (`?from=desk`) lands
# back on the Desk with the notice shown there (real-model walk 6: it went
# to the Plan page). The Desk's own wording where it differs.
DESK_NOTICES = {**NOTICES,
                "order_made": "Order card created. Approve or reject it under Action needed."}
BAD_NOTICES = frozenset({"gone", "order_failed", "queue_failed", "not_queued"})


def _back_from(request: Request, notice: str) -> RedirectResponse:
    """`_back` for the paused-order buttons: the Desk when they were pressed
    there, else the Plan page as before."""
    if request.query_params.get("from") == "desk" and notice in DESK_NOTICES:
        return RedirectResponse(f"/?notice={notice}", status_code=303)
    return _back(notice)


def _store(request: Request) -> tuple[str, plan_profile.PlanStore]:
    c = components(request)
    account = current_account(request)
    if not account_flag(c.settings, plan_profile.FLAG, account):
        raise HTTPException(status_code=404)
    return account, plan_profile.PlanStore(c.conn, account)


@router.post("/plan/edits/{edit_id}/accept")
def accept_edit(request: Request, edit_id: int) -> RedirectResponse:
    from allpath_trade.web.api.plan import refresh_chat, tell_chat

    account, store = _store(request)
    try:
        store.accept_edit(edit_id, via="web")
    except plan_profile.PlanError:
        return _back("not_saved")
    refresh_chat(request, account)
    tell_chat(request, account, edit_id, accepted=True, version=store.version(),
              where="on the Plan page")
    return _back("saved")


@router.post("/plan/edits/{edit_id}/decline")
def decline_edit(request: Request, edit_id: int) -> RedirectResponse:
    from allpath_trade.web.api.plan import refresh_chat, tell_chat

    account, store = _store(request)
    done = store.decline_edit(edit_id, via="web")
    refresh_chat(request, account)
    if done:
        tell_chat(request, account, edit_id, accepted=False, where="on the Plan page")
    return _back("declined" if done else "gone")


@router.post("/plan/import")
def import_interview(request: Request) -> RedirectResponse:
    account, store = _store(request)
    b = bundle_for(components(request), account)
    result = plan_profile.import_interview(store, b.memory)
    from allpath_trade.web.api.plan import plan_changed

    plan_changed(request, account)
    if result["status"] == "nothing":
        return _back("import_none")
    return _back("imported")


# -- cooling-off orders (IMPULSE_GUARD) -------------------------------------

def _cooloffs(request: Request):
    from allpath_trade import impulse_guard

    c = components(request)
    account = current_account(request)
    if not account_flag(c.settings, impulse_guard.FLAG, account):
        raise HTTPException(status_code=404)
    return c, account, impulse_guard.CooloffStore(c.conn, account)


# Where the owner pressed the button, for the chat note: a fixed key in the
# query (the Desk sends `?from=desk`), never free text.
_PLACES = {"desk": "on the Desk"}


def _where(request: Request) -> str:
    return _PLACES.get(request.query_params.get("from", ""), "on the Plan page")


def _tell_chat(request: Request, account: str, line: str) -> None:
    """Put the owner's button press in the transcript, so the agent knows on
    its next turn (the same echo an approval gets). Open Desks refresh their
    plan fragment (its paused-order line)."""
    from allpath_trade.web.api.plan import plan_changed

    plan_changed(request, account)
    try:
        request.app.state.chat_services[account].note_resolution(line)
    except Exception as exc:  # noqa: BLE001 — the action itself is already done
        import sys

        print(f"[plan] chat note failed: {exc}", file=sys.stderr)


@router.post("/plan/cooloffs/{cooloff_id}/confirm")
def confirm_cooloff(request: Request, cooloff_id: int) -> RedirectResponse:
    """The owner still wants the paused order: create its order card now.
    The card is still theirs to approve or reject."""
    from decimal import Decimal

    from allpath_trade import impulse_guard
    from allpath_trade.broker.base import OrderIntent, OrderSide
    from allpath_trade.web.order_sink import QueueingOrderSink

    c, account, store = _cooloffs(request)
    item = store.get(cooloff_id)
    if item is None or item["status"] != "open":
        return _back_from(request, "gone")
    b = bundle_for(c, account)
    try:
        intent = OrderIntent(
            ticker=item["ticker"], side=OrderSide(item["side"]),
            qty=Decimal(item["qty"]) if item["qty"] is not None else None,
            notional=Decimal(item["notional"]) if item["notional"] is not None else None,
            reason=item["reason"] or "confirmed after a second look")
    except Exception:  # noqa: BLE001
        return _back_from(request, "order_failed")
    sink = QueueingOrderSink(
        b.queue, b.gate, b.broker, c.data, b.journal, item["conversation_id"],
        notifier=c.notifier, app_state=c.app_state,
        telegram_bot_token=c.settings.telegram_bot_token,
        web_base_url=c.settings.web_base_url, account=account, strategies=b.strategies)
    # Claim, then queue; a failed queue opens the pause again (it is not
    # lost), and a claim another place (the chat) won first queues nothing.
    try:
        claimed, _result, review_id = store.propose_confirmed(
            cooloff_id, sink,
            lambda: sink.propose(intent, cooloff=impulse_guard.stamp(item, via="web")),
            via="web")
    except Exception as exc:  # noqa: BLE001 -- the owner sees a plain message
        import sys

        print(f"[plan] paused order #{cooloff_id} could not be queued: {exc}", file=sys.stderr)
        return _back_from(request, "queue_failed")
    if not claimed:
        return _back_from(request, "gone")
    if review_id is None:
        _tell_chat(request, account,
                   f"You confirmed the paused {item['side']} of {item['ticker']} "
                   f"{_where(request)}, but no order card was made: {_result}. The paused order "
                   "is still open.")
        return _back_from(request, "not_queued")
    _tell_chat(request, account,
               f"You confirmed the paused {item['side']} of {item['ticker']} {_where(request)}. "
               f"It is queued as order card {review_id}.")
    return _back_from(request, "order_made")


@router.post("/plan/cooloffs/{cooloff_id}/drop")
def drop_cooloff(request: Request, cooloff_id: int) -> RedirectResponse:
    _c, account, store = _cooloffs(request)
    item = store.get(cooloff_id)
    if not store.drop(cooloff_id, via="web"):
        return _back_from(request, "gone")
    _tell_chat(request, account,
               f"You dropped the paused {item['side']} of {item['ticker']} {_where(request)}. "
               "No order card was made.")
    return _back_from(request, "dropped")


# -- lessons (LESSONS) --------------------------------------------------------

def _lessons(request: Request):
    from allpath_trade import lessons

    c = components(request)
    account = current_account(request)
    if not account_flag(c.settings, lessons.FLAG, account):
        raise HTTPException(status_code=404)
    return account, lessons.LessonStore(c.conn, account)


def _refresh(request: Request, account: str) -> None:
    from allpath_trade.web.api.plan import refresh_chat

    refresh_chat(request, account)


@router.post("/plan/lessons/{lesson_id}/accept")
def accept_lesson(request: Request, lesson_id: int) -> RedirectResponse:
    from allpath_trade.lessons import LessonError

    account, store = _lessons(request)
    try:
        store.accept(lesson_id, via="web")
    except LessonError:
        return _back("gone")
    _refresh(request, account)
    return _back("lesson_saved")


@router.post("/plan/lessons/{lesson_id}/decline")
def decline_lesson(request: Request, lesson_id: int) -> RedirectResponse:
    from allpath_trade.web.api.plan import plan_changed

    account, store = _lessons(request)
    done = store.decline(lesson_id, via="web")
    plan_changed(request, account)
    return _back("lesson_declined" if done else "gone")


@router.post("/plan/lessons/{lesson_id}/retire")
def retire_lesson(request: Request, lesson_id: int) -> RedirectResponse:
    account, store = _lessons(request)
    if not store.retire(lesson_id, via="web"):
        return _back("gone")
    _refresh(request, account)
    return _back("lesson_retired")


# -- weekly review (WEEKLY_REVIEW) ---------------------------------------------

@router.get("/review/week/{week_end}", response_class=HTMLResponse)
def weekly_page(request: Request, week_end: str) -> HTMLResponse:
    """The stored weekly review: the text as sent, and its facts."""
    from allpath_trade import weekly_review
    from allpath_trade.web.routes.v2 import pin_account

    if (pinned := pin_account(request)) is not None:
        return pinned
    c = components(request)
    account = current_account(request)
    if not account_flag(c.settings, weekly_review.FLAG, account):
        raise HTTPException(status_code=404)
    store = weekly_review.WeeklyStore(c.conn, account)
    review = store.get(week_end) if len(week_end) == 10 else None
    if review is None:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(request, "weekly.html", {
        "page": "timeline", "review": review, "paragraphs": review["text"].split("\n\n"),
        "others": [r["week_end"] for r in store.list(limit=8) if r["week_end"] != week_end],
        "facts_lines": weekly_review.fact_lines(review["facts"]),
        "plan_account": account, **nav_context(request)})
