"""V2 track C: which account the agent trades on -- the built-in practice
account or an Alpaca paper account. Settings -> Account posts here; each
action takes effect at once, like the shadow-ledger actions on the same tab.
Nothing here can select live trading: ALPACA_PAPER stays a hand edit of
`.env`."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from allpath_trade.broker.practice import PracticeBroker, parse_practice_cash
from allpath_trade.web.settings_apply import apply_settings
from allpath_trade.web.setup_status import alpaca_keys_missing

router = APIRouter()

TAB = "/settings#brokerage"


def _back(*, notice: str = "", error: str = "") -> RedirectResponse:
    query = f"notice={quote(notice)}" if notice else f"error={quote(error)}"
    return RedirectResponse(f"/settings?{query}#brokerage", status_code=303)


def practice_summary(c) -> dict | None:
    """What Settings shows about the practice account, or None when the
    paper slot is not the practice account."""
    broker = getattr(c, "broker", None)
    if not isinstance(broker, PracticeBroker):
        return None
    try:
        account = broker.get_account()
        return {"cash": account.cash, "equity": account.equity,
                "position_count": len(broker.get_positions()),
                "untouched": broker.is_untouched()}
    except Exception:  # noqa: BLE001 -- a summary line must not break Settings
        return {"cash": None, "equity": None, "position_count": 0, "untouched": False}


def start_practice(request: Request, cash_raw: str,
                   extra: dict[str, str] | None = None) -> str:
    """Turn the practice account on with `cash_raw` as its starting cash.
    Returns "" or a sentence to show. An existing practice book that has
    already traded is kept as it is; an untouched one takes the new amount.
    `extra`: more settings written in the same save (the wizard's advisor
    flags for a new practice install, allpath_trade/advisor_features.py)."""
    try:
        cash = parse_practice_cash(cash_raw)
    except ValueError as exc:
        return str(exc)
    error = apply_settings(request, {"practice_mode": "true",
                                     "practice_starting_cash": str(cash), **(extra or {})})
    if error:
        return error
    broker = request.app.state.holder.get().broker
    if isinstance(broker, PracticeBroker) and broker.is_untouched():
        broker.fund(cash)
    return ""


@router.post("/settings/account/practice")
def use_practice(request: Request, practice_cash: str = Form("")) -> Response:
    error = start_practice(request, practice_cash)
    if error:
        return _back(error=error)
    return _back(notice="The agent now trades on the practice account. "
                        "No broker is connected and no real money is involved.")


@router.post("/settings/account/alpaca")
def use_alpaca(request: Request) -> Response:
    settings = request.app.state.holder.get().settings
    if alpaca_keys_missing(settings):
        return _back(error="Save both Alpaca paper keys first, then switch.")
    error = apply_settings(request, {"practice_mode": "false"})
    if error:
        return _back(error=error)
    return _back(notice="The agent now trades on your Alpaca paper account. "
                        "The practice account is kept and you can switch back.")


@router.post("/settings/account/practice-reset")
def reset_practice(request: Request, practice_cash: str = Form("")) -> Response:
    broker = request.app.state.holder.get().broker
    if not isinstance(broker, PracticeBroker):
        return _back(error="The practice account is not in use.")
    try:
        cash = parse_practice_cash(practice_cash)
    except ValueError as exc:
        return _back(error=str(exc))
    error = apply_settings(request, {"practice_starting_cash": str(cash)})
    if error:
        return _back(error=error)
    request.app.state.holder.get().broker.reset(cash)
    return _back(notice=f"Practice account reset to ${cash:,.2f} in cash.")
