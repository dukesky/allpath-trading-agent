"""`GET /api/v1/portfolio/benchmarks`: the account's equity line next to
index funds or other tickers, as percent change since the start of the
range (the dashboard's "Compare with" chips use it; a phone app can too).

Data: the account's own equity history through the dashboard's cached
broker call (the same points the chart draws), and daily closes from the
app's market-data source (`Components.data`: Yahoo Finance on every real
install, Alpaca, shadow and practice alike; the deterministic sample series
under `allpath-trade demo`, which never touches the network). Closes are
cached per ticker for an hour (a failure for five minutes), and one fetch
covers every range, so switching tabs costs nothing new. Nothing is fetched
unless a comparison is asked for.

Display only. Nothing here reaches the model, Telegram, stored trading data
or any order path.
"""

from __future__ import annotations

import threading
import time

from fastapi import APIRouter, HTTPException, Query, Request

from allpath_trade.web import benchmarks as bm
from allpath_trade.web.api.common import api_bundle
from allpath_trade.web.routes import dashboard as dashboard_route

router = APIRouter()

# One fetch per ticker covers the longest range (a year) plus a margin for
# the close before day 0 over a long weekend or holiday.
FETCH_DAYS = 380
_CLOSES_TTL_SECONDS = 3600
_CLOSES_FAILURE_TTL_SECONDS = 300
# All comparison fetches of one request share this budget (seconds), like
# the dashboard's quote budget; a ticker past it reads "unavailable".
FETCH_BUDGET_SECONDS = 10
# (data source identity, ticker) -> (fetched_at, closes or None on failure)
_closes_cache: dict[tuple[int, str], tuple[float, list | None]] = {}
_closes_lock = threading.Lock()


def _fetch(data, symbol: str) -> list:
    special = getattr(data, "benchmark_bars", None)
    if callable(special):  # the demo's offline sample series
        return special(symbol, FETCH_DAYS)
    return data.get_bars(symbol, days=FETCH_DAYS)


def cached_closes(data, symbol: str, deadline: float | None = None) -> list | None:
    """Daily (date, close) for `symbol`, oldest first; [] when the source
    knows no such ticker; None when it could not be fetched right now."""
    key = (id(data), symbol)
    now = time.monotonic()
    with _closes_lock:
        hit = _closes_cache.get(key)
    if hit is not None:
        ttl = _CLOSES_TTL_SECONDS if hit[1] is not None else _CLOSES_FAILURE_TTL_SECONDS
        if now - hit[0] < ttl:
            return hit[1]
    if deadline is not None and now >= deadline:
        return None  # out of time for this request; not cached
    try:
        closes = bm.closes_from_bars(dashboard_route._with_timeout(lambda: _fetch(data, symbol)))
    except Exception:  # noqa: BLE001 -- a missing comparison, never a 500
        closes = None
    with _closes_lock:
        _closes_cache[key] = (time.monotonic(), closes)
    return closes


def cash_flow_check(broker, start: str | None) -> dict:
    """Whether deposits, withdrawals or hand edits may have moved the
    account's line in the range. "none" (the demo's sample account),
    "found" (the shadow/practice ledger records a hand edit after day 0),
    or "unknown" (a broker account: its history does not say)."""
    name = getattr(broker, "name", "")
    if name == "demo":
        return {"status": "none", "count": 0}
    edits = getattr(broker, "hand_edits_after", None)
    if callable(edits) and start:
        from datetime import date

        try:
            n = edits(date.fromisoformat(start))
        except Exception:  # noqa: BLE001 -- fall back to the general caveat
            return {"status": "unknown", "count": None}
        return {"status": "found" if n else "none", "count": n}
    return {"status": "unknown", "count": None}


def _notes(cash: dict) -> list[str]:
    notes = []
    if cash["status"] == "found":
        notes.append("Cash or holdings were changed by hand in this range, so part of "
                     "your line's change is not from prices.")
    elif cash["status"] == "unknown":
        notes.append("Deposits or withdrawals in this range move your line but not "
                     "the others, so the comparison is off by that much.")
    notes.append("The other lines are for reference, not advice, and past results "
                 "say nothing about the future.")
    return notes


def _message(result: dict, symbols: list[str], shown: list) -> str:
    if not symbols or shown:
        return ""
    if result["start"] is None:
        return "There is not enough account history in this range to compare yet."
    return "Comparison data is not available right now."


def benchmarks_payload(c, b, range_key: str, symbols: list[str]) -> dict:
    days = dashboard_route._range_days(range_key, dashboard_route._utcnow())
    history = dashboard_route._cached_equity_history(b.broker, range_key, days)
    deadline = time.monotonic() + FETCH_BUDGET_SECONDS
    closes = {s: cached_closes(c.data, s, deadline) for s in symbols}
    result = bm.compare(history, closes)
    dividends = getattr(c.data, "closes_include_dividends", None)
    demo = getattr(b.broker, "name", "") == "demo"
    cash = cash_flow_check(b.broker, result["start"])
    if dividends is True:
        price_basis = "Daily closes adjusted for dividends and splits (dividends included)."
    elif demo:
        price_basis = "Sample daily closes (made up for the demo)."
    else:
        price_basis = "Daily closes; dividends may not be included."
    shown = [x for x in result["benchmarks"] if x["status"] == "ok"]
    return {
        "range": range_key, "range_label": dashboard_route._RANGE_LABELS[range_key],
        "symbols": symbols, "max_symbols": bm.MAX_COMPARISONS,
        "basis": "percent change since the first day of the range",
        "start": result["start"], "end": result["end"],
        "account_line": {"label": "You", **result["account"]},
        "benchmarks": result["benchmarks"],
        "dividends_included": dividends,
        "price_basis": price_basis,
        "cash_flows": cash,
        "notes": _notes(cash),
        "available": bool(shown) or not symbols,
        "message": _message(result, symbols, shown),
    }


@router.get("/portfolio/benchmarks")
def portfolio_benchmarks(request: Request, range_key: str = Query("1m", alias="range"),
                         symbols: str | None = Query(None)) -> dict:
    account, c, b = api_bundle(request)
    if range_key not in dashboard_route._RANGE_LABELS:
        raise HTTPException(status_code=400, detail=f"unknown range: {range_key[:12]!r}")
    try:
        wanted = bm.parse_symbols(symbols)
    except bm.SymbolError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"account": account, **benchmarks_payload(c, b, range_key, wanted)}
