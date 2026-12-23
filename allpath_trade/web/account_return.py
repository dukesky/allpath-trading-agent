"""How much the account has made since a stated date, in dollars and
percent, and how that compares with the S&P 500 over the same dates
(`GET /api/v1/portfolio/return`).

The rule is to say nothing rather than something wrong. Money or holdings
put in or taken out by hand are not a return:

- The shadow ledger and the practice account record every hand edit, so the
  figure starts after the latest one: from the exact amount when the book
  held only cash at that point, else from the first daily value of a later
  day.
- A broker's own history does not list deposits. On a paper account the
  figure is given with that caveat; on a real-money account it is not given.

Pure apart from reading the ledger's own rows; the endpoint fetches the
broker history and the index closes. Display only.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, date, datetime, time

from allpath_trade.web import benchmarks as bm
from allpath_trade.web import timeline

# Audit notes that move no money in or out: a corrected fill price, an
# option's price update, an option trade at its price, and bookkeeping.
# Any other note counts as money moved, one added later included.
_NOT_A_FLOW = ("record_fill ", "mark_option ", "option fill reported by the owner",
               "cost basis of ", "reconciliation:")
_CASH_SET = re.compile(r"^(?:set_cash: \S+ -> |practice account reset: cash )(?P<v>[\d.]+)$")
_RESET = "practice account reset"

HAND_NOTE = "Counted since the last time cash or holdings were changed by hand."
UNKNOWN_NOTE = ("From the broker's own history (up to a year). It does not list deposits or "
                "withdrawals, so any would show up here as gains or losses.")


def _none(reason: str, equity: float | None) -> dict:
    return {"available": False, "reason": reason, "note": "", "start": None, "end": None,
            "start_equity": None, "equity": equity, "return_amount": None, "return_pct": None,
            "cash_flows": None, "sp500": None, "sp500_note": ""}


def _ledger_base(broker) -> tuple[date | None, float | None]:
    """`(day of the last hand edit, the exact book value it left)`. The
    value is None when the book held more than cash; the day is None when
    nothing was ever edited."""
    rows = broker._conn.execute(
        "SELECT ts, side, status, note FROM shadow_orders ORDER BY id").fetchall()
    day, exact, holdings = None, None, False
    for r in rows:
        if r["side"] != "adjust":
            holdings = holdings or r["status"] == "filled"
            continue
        note = r["note"] or ""
        if note.startswith(_NOT_A_FLOW):
            holdings = holdings or note.startswith("option fill")
            continue
        at = timeline.parse_ts(r["ts"])
        day = at.astimezone(timeline.ET).date() if at else day
        cash = _CASH_SET.match(note)
        if note.startswith(_RESET):
            holdings = False
        elif not cash:
            holdings = True
        exact = float(cash["v"]) if cash and not holdings else None
    return day, exact


def _ledger_points(broker, today: date) -> tuple[list[tuple[date, float]], str]:
    edited, exact = _ledger_base(broker)
    points = [(date.fromisoformat(r["date"]), float(r["equity"])) for r in broker._conn.execute(
        "SELECT date, equity FROM shadow_equity_daily ORDER BY date")]
    points = [(d, v) for d, v in points if v > 0 and d <= today
              and (edited is None or d > edited)]
    if edited is not None and exact:
        points.insert(0, (edited, exact))
    return points, HAND_NOTE if edited is not None else ""


def _sp500(points: list[tuple[date, float]], closes: list | None) -> dict | None:
    """The index over the account's own dates, up to the last day both have."""
    if not closes:
        return None
    last = closes[-1][0]
    shared = [(d, v) for d, v in points if d <= last]
    if len(shared) < 2 or closes[0][0] > shared[0][0]:
        return None
    at = [(datetime.combine(d, time(0), tzinfo=UTC), v) for d, v in shared]
    line = bm.compare(at, {"SPY": closes})["benchmarks"][0]
    if line["status"] != "ok" or line["starts_late"]:
        return None
    return {"name": line["name"], "symbol": "SPY", "change_pct": line["change_pct"],
            "account_change_pct": line["account_change_pct"], "diff_pts": line["diff_pts"],
            "start": shared[0][0].isoformat(), "end": shared[-1][0].isoformat()}


def account_return(broker, *, equity: float | None, today: date, history: list,
                   closes: Callable[[], list | None]) -> dict:
    """`history` is the broker's own equity history (unused for the ledger
    books, which are read in full); `closes` fetches SPY's daily closes and
    is only called when there is a return to compare."""
    if equity is None:
        return _none("The account's value is not available right now.", None)
    name = getattr(broker, "name", "")
    if name in ("shadow", "practice"):
        points, note = _ledger_points(broker, today)
        flows = "none"
        missing = ("Cash or holdings were changed by hand and there is no later day to "
                   "count from yet." if note else "There is not enough history yet.")
    else:
        if name != "demo" and not broker.is_paper:
            return _none("The broker's history does not separate deposits and withdrawals from "
                         "gains, so no return is shown for a real-money account.", equity)
        points = bm.daily_series(history)
        flows, note = ("none", "") if name == "demo" else ("unknown", UNKNOWN_NOTE)
        missing = "There is not enough history yet."
    points = [p for p in points if p[0] < today] + [(today, equity)]
    if len(points) < 2:
        return _none(missing, equity)
    start, base = points[0]
    sp500 = _sp500(points, closes())
    return {"available": True, "reason": "", "note": note,
            "start": start.isoformat(), "end": today.isoformat(),
            "start_equity": round(base, 2), "equity": equity,
            "return_amount": round(equity - base, 2),
            "return_pct": round((equity / base - 1) * 100, 4),
            "cash_flows": flows, "sp500": sp500,
            "sp500_note": ("" if sp500 else
                           "S&P 500 prices do not cover these dates, so there is no comparison.")}
