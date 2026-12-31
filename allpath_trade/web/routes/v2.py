"""V2 Track A pages: thin server-rendered shells whose data comes from the
JSON API (`/api/v1`), so a phone client can draw the same screens later."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from allpath_trade import owner_controls
from allpath_trade.config import account_flag
from allpath_trade.scheduler import today_et_date
from allpath_trade.web.routes.dashboard import nav_context
from allpath_trade.web.templating import templates

router = APIRouter()


def pin_account(request: Request):
    """A deep link with `?account=paper|shadow` switches this browser's
    account view (the same cookie the switcher sets) and redirects to the
    same page without the parameter, so the switcher, the data and every
    later link agree on one account. Only the view preference changes."""
    from urllib.parse import urlencode

    from allpath_trade.store.accounts import is_valid_account
    from allpath_trade.web.account_ctx import current_account, set_account_cookie

    wanted = request.query_params.get("account")
    if not wanted:
        return None
    rest = urlencode([(k, v) for k, v in request.query_params.multi_items() if k != "account"])
    response = RedirectResponse(request.url.path + (f"?{rest}" if rest else ""), status_code=303)
    if is_valid_account(wanted) and wanted != current_account(request):
        set_account_cookie(response, wanted)
    return response


def _parse_day(raw: str) -> date | None:
    if len(raw) != 10 or not raw[:4].isdigit():
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


@router.get("/day", response_class=HTMLResponse)
def today() -> RedirectResponse:
    return RedirectResponse(f"/day/{today_et_date()}", status_code=303)


@router.get("/day/{day}", response_class=HTMLResponse)
def day_page(request: Request, day: str) -> HTMLResponse:
    if (pinned := pin_account(request)) is not None:
        return pinned
    parsed = _parse_day(day)
    if parsed is not None and parsed > date.fromisoformat(today_et_date()):
        parsed = None
    if parsed is None:
        return templates.TemplateResponse(request, "day.html", {
            "page": "day", "date": today_et_date(), "date_label": "Not a date",
            "prev": today_et_date(), "next": None, **nav_context(request)}, status_code=404)
    today_d = date.fromisoformat(today_et_date())
    nxt = parsed + timedelta(days=1)
    return templates.TemplateResponse(request, "day.html", {
        "page": "day", "date": parsed.isoformat(),
        "date_label": parsed.strftime("%A, %B %-d, %Y"),
        "prev": (parsed - timedelta(days=1)).isoformat(),
        "next": nxt.isoformat() if nxt <= today_d else None,
        **nav_context(request)})


@router.get("/timeline", response_class=HTMLResponse)
def timeline_page(request: Request) -> HTMLResponse:
    if (pinned := pin_account(request)) is not None:
        return pinned
    return templates.TemplateResponse(request, "timeline.html", {
        "page": "timeline", **nav_context(request)})


@router.get("/", response_class=HTMLResponse)
def desk(request: Request) -> HTMLResponse:
    """The Desk: the V2 home screen. A shell; desk.js draws it from the API."""
    if (pinned := pin_account(request)) is not None:
        return pinned
    ctx = nav_context(request)
    if ctx.get("plan_nav"):
        # V2 integration: the read-only plan fragment (track D) on the Desk,
        # only for an account with PLAN_PROFILE on.
        from allpath_trade.web.routes.plan import plan_view

        ctx = {**ctx, **plan_view(request), "desk_plan": True}
    from allpath_trade.web.account_ctx import current_account

    if account_flag(request.app.state.holder.settings(), "morning_note",
                    current_account(request)):
        ctx = {**ctx, "desk_today": True}  # MORNING_NOTE: its questions on the Desk
    # A paused order confirmed or dropped from the Desk comes back here with
    # a fixed notice key (routes/plan.py `_back_from`); never free text.
    from allpath_trade.web.routes.plan import BAD_NOTICES, DESK_NOTICES

    key = request.query_params.get("notice", "")
    desk_notice = DESK_NOTICES.get(key) if key in ("order_made", "dropped", *BAD_NOTICES) else None
    return templates.TemplateResponse(request, "desk.html", {
        "page": "desk", **ctx, "desk_notice": desk_notice,
        "desk_notice_bad": key in BAD_NOTICES})


@router.get("/strategies/{strategy_id}", response_class=HTMLResponse)
def workspace(request: Request, strategy_id: str) -> HTMLResponse:
    """The strategy workspace: chart, thesis, rules with their fire log,
    versions, lifecycle controls. Drawn by workspace.js from the API; the
    lifecycle forms post to the existing /strategies/{id}/... endpoints."""
    if (pinned := pin_account(request)) is not None:
        return pinned
    from allpath_trade.strategy.loader import is_valid_strategy_id
    from allpath_trade.web.account_ctx import bundle
    from allpath_trade.web.routes import strategies as strategies_route

    b = bundle(request)
    if not is_valid_strategy_id(strategy_id):
        return strategies_route._not_found(request, b, "Strategy not found")
    doc = strategies_route._find_doc(b, strategy_id)
    if doc is None:
        from allpath_trade.web.api.strategies import find_waiting_draft
        from allpath_trade.web.routes.dashboard import notice_redirect

        if find_waiting_draft(b, strategy_id) is not None:
            return notice_redirect("/reviews", f"{strategy_id} is a draft waiting for your "
                                               "answer. It gets its own page once you approve it.")
        return strategies_route._not_found(request, b, "Strategy not found")
    moves = [(to.value, label) for (frm, to), label in _MOVES.items() if frm == doc.status]
    return templates.TemplateResponse(request, "workspace.html", {
        "page": "strategies", "strategy_id": doc.id, "name": doc.name,
        "status": doc.status.value, "notify_email": doc.notify_email, "moves": moves,
        "authorization": doc.authorization.value,
        "authorization_control": owner_controls.authorization_control(b),
        "error": request.query_params.get("error"), **nav_context(request)})


def _moves():
    from allpath_trade.strategy.model import StrategyStatus as S

    return {(S.DRAFT, S.ACTIVE): "Activate", (S.ACTIVE, S.PAUSED): "Pause",
            (S.PAUSED, S.ACTIVE): "Resume"}


_MOVES = _moves()
