"""What approving an item really did, as fields (for a client that asks the
approve endpoint for JSON, and for `GET /api/v1/reviews/{id}`).

Read back from what was stored: the review row's `execution_result` and the
order's row in `trades`, which also carries the fill the executor's
follow-up poll found. Nothing here places, retries or changes anything.
"""

from __future__ import annotations

from datetime import datetime

from allpath_trade import market_hours, safety_words
from allpath_trade.web.api.common import loads_or_none, num

_FILLED, _PARTIAL, _QUEUED = "filled", "partially_filled", "queued"
_NOT_PLACED = {"rejected", "canceled", "expired", "error"}


def cancelled_rest(status: object, filled_qty: object) -> bool:
    """Part of the order filled and the broker closed the rest (cancelled,
    or a day order that expired): some shares did trade, and no more will."""
    return str(status or "") in _NOT_PLACED and bool(num(filled_qty))


def fill_words(qty: object, price: object) -> str:
    """`4 shares at $187.20`, or "" when either is missing."""
    n, at = num(qty), num(price)
    if not n or at is None:
        return ""
    return f"{_qty(n)} {'share' if n == 1 else 'shares'} at ${at:,.2f}"


def _journal_row(b, order: dict):
    if not order.get("id"):
        return None
    # Newest first: order ids are the broker's, unique per account in practice.
    return b.conn.execute(
        "SELECT status, filled_qty, filled_avg_price, filled_at FROM trades"
        " WHERE account = ? AND broker_order_id = ? AND ticker = ? ORDER BY id DESC LIMIT 1",
        (b.account, str(order["id"]), order.get("ticker"))).fetchone()


def _broker_reason(b, order: dict) -> str:
    note = getattr(b.broker, "order_note", None)
    if callable(note):
        try:
            return note(str(order.get("id") or ""))
        except Exception:  # noqa: BLE001 -- a missing reason, never an error
            return ""
    return ""


def _leg(b, execution: dict) -> dict:
    """One order's outcome from its stored ExecutionResult."""
    order = execution.get("order") or {}
    decision = execution.get("decision") or {}
    leg = {"outcome": "refused", "ticker": order.get("ticker"), "side": order.get("side"),
           "filled_qty": None, "filled_price": None, "filled_at": None, "reasons": [],
           "rest_cancelled": False}
    if not execution.get("submitted"):
        leg["reasons"] = safety_words.plain_reasons(decision.get("reasons") or [])
        leg["refused_by"] = "safety_limits"
        return leg
    row = _journal_row(b, order)
    now = dict(row) if row is not None else order
    status = str(now.get("status") or "")
    qty = num(now.get("filled_qty"))
    if qty:
        leg.update(filled_qty=qty, filled_price=num(now.get("filled_avg_price")),
                   filled_at=now.get("filled_at"))
    if cancelled_rest(status, qty):
        leg.update(outcome=_PARTIAL, rest_cancelled=True)
    elif status in _NOT_PLACED:
        reason = _broker_reason(b, order)
        leg["refused_by"] = "broker"
        leg["reasons"] = [reason or f"the order was {status} by the broker"]
    else:
        leg["outcome"] = {"filled": _FILLED, "partially_filled": _PARTIAL}.get(status, _QUEUED)
    return leg


def _open(leg: dict) -> bool:
    """The broker may still fill (the rest of) it."""
    return leg["outcome"] == _QUEUED or (leg["outcome"] == _PARTIAL
                                         and not leg["rest_cancelled"])


def _overall(legs: list[dict]) -> str:
    kinds = {leg["outcome"] for leg in legs}
    if len(kinds) == 1:
        return kinds.pop()
    return _QUEUED if _QUEUED in kinds else _PARTIAL


def _may_fill(now: datetime | None = None) -> tuple[str | None, str]:
    if market_hours.is_us_market_open(now):
        return None, "The market is open, so it usually fills within moments."
    at = market_hours.next_us_market_open(now)
    return at.isoformat(), (
        f"The market is closed. It may fill from {at.strftime('%A, %B %-d')} at 9:30 AM "
        "New York time (later if that day is a market holiday).")


def _qty(value: float) -> str:
    return f"{value:,.4f}".rstrip("0").rstrip(".")


def _sentence(result: dict) -> str:
    outcome = result["outcome"]
    fill = fill_words(result["filled_qty"], result["filled_price"])
    if result["ledger_only"] and outcome == _FILLED:
        return (f"Recorded in your shadow ledger: {fill}. Nothing was sent to a broker; "
                "place it in your brokerage now.")
    if outcome == _FILLED:
        return f"Filled: {fill}." if fill else "Filled."
    if outcome == _PARTIAL and result["rest_cancelled"]:
        return (f"Partly filled: {fill}; the rest was cancelled." if fill
                else "Partly filled; the rest was cancelled.")
    if outcome == _PARTIAL:
        return f"Partly filled so far: {fill}." if fill else "Partly filled so far."
    if outcome == _QUEUED:
        return f"Sent, not filled yet. {result['may_fill_note']}"
    if outcome == "refused":
        return f"Not placed: {'; '.join(result['reasons'])}." if result["reasons"] else "Not placed."
    if outcome == "failed":
        return ("Approved, but placing it failed, so check your account before trying "
                f"again: {'; '.join(result['reasons'])}")
    return ""


def order_result(b, row) -> dict | None:
    """The outcome of an approved order or option-order row, or None when
    the row is something else or was not approved."""
    if row["kind"] not in ("order", "option_order") or row["status"] != "approved":
        return None
    stored = loads_or_none(row["execution_result"])
    if not isinstance(stored, dict):
        return None
    out: dict = {"outcome": "failed", "filled_qty": None, "filled_price": None,
                 "filled_at": None, "may_fill_from": None, "may_fill_note": "",
                 "reasons": [], "refused_by": None, "rest_cancelled": False,
                 "ledger_only": b.account == "shadow"}
    still_open = False
    if stored.get("error"):
        out["reasons"] = [str(stored["error"])]
    elif row["kind"] == "option_order":
        legs = [_leg(b, r) for r in stored.get("results") or []]
        out["legs"] = legs
        if legs:
            out["outcome"] = _overall(legs)
            still_open = any(_open(leg) for leg in legs)
            if len(legs) == 1:
                out.update(legs[0])
        else:
            out["outcome"] = "refused"
        out["reasons"] = out["reasons"] or [str(x) for x in stored.get("reasons") or []]
    else:
        out.update(_leg(b, stored))
        still_open = _open(out)
    if still_open:
        out["may_fill_from"], out["may_fill_note"] = _may_fill()
    out["message"] = (str(stored.get("summary") or "") if row["kind"] == "option_order"
                      and not stored.get("error") else "") or _sentence(out)
    return out
