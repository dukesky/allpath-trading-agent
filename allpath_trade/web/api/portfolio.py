"""Portfolio summary and positions (V2 Track A, `/api/v1/portfolio`,
`/api/v1/positions`).

Built on the dashboard's own broker/quote plumbing (`dashboard._with_timeout`
for the bounded broker pool, `dashboard.cached_quote` for the shared quote
cache) so the Desk and the classic dashboard can never disagree about a
number, and a stalled broker costs the same bounded wait on either.

Day P/L is computed from the positions, not read from the broker: `Account`
has no such field. Each position's day change is `qty * (price -
previous_close)` from the same cached quote the strategy cards use; a
position whose quote (or previous close) is missing contributes nothing and
marks the total `partial`. Shares bought today are counted from the previous
close too, which overstates an intraday buy's move -- the honest limit of a
quote-based figure, flagged in the payload's `day_pl_basis`. The practice
account knows its own fills, so there shares bought today count from their
purchase price instead (broker/practice.py `day_change`).
"""

from __future__ import annotations

import concurrent.futures
import time
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Request

from allpath_trade.broker.unconfigured import UnconfiguredBroker
from allpath_trade.scheduler import is_market_hours, today_et_date
from allpath_trade.strategy.model import StrategyStatus
from allpath_trade.web.api.common import api_bundle, num
from allpath_trade.web.routes import dashboard as dashboard_route

router = APIRouter()

_SNAPSHOT_TTL_SECONDS = 5.0
# (account, broker identity) -> (fetched_at, snapshot). A short cache so an
# SSE tick for three open tabs costs one broker round-trip, not three.
_snapshot_cache: dict[tuple[str, int], tuple[float, dict]] = {}


def _owner_map(b) -> dict[str, dict]:
    """ticker -> the strategy that owns it: an active one first, then
    paused, then draft; archived strategies never own a position."""
    rank = {StrategyStatus.ACTIVE: 0, StrategyStatus.PAUSED: 1, StrategyStatus.DRAFT: 2}
    owners: dict[str, tuple[int, dict]] = {}
    for doc in b.strategies.load_all(status=None, errors=[]):
        if doc.status not in rank:
            continue
        r = rank[doc.status]
        current = owners.get(doc.position.ticker)
        if current is None or r < current[0]:
            owners[doc.position.ticker] = (r, {
                "id": doc.id, "name": doc.name, "status": doc.status.value,
                "target_weight_pct": (float(doc.position.target_weight * 100)
                                      if doc.position.target_weight is not None else None)})
    return {t: v for t, (_r, v) in owners.items()}


def sentinel_line(c, b) -> dict:
    """The dashboard's sentinel heartbeat line for this account (same pure
    function, same app_state keys), with a plainer sentence in the keyless
    demo, where no scheduler runs at all."""
    from allpath_trade.store.app_state import (
        SENTINEL_HEARTBEAT_KEY,
        SENTINEL_LAST_OK_KEY,
        SENTINEL_MARKET_OPEN_KEY,
    )

    if getattr(b.broker, "name", "") == "demo":
        return {"text": "The price watcher is off in the demo: rules are not being checked.",
                "warn": False}
    return dashboard_route.sentinel_heartbeat_status(
        c.app_state.get(f"{SENTINEL_HEARTBEAT_KEY}:{b.account}"),
        c.settings.sentinel_interval_minutes,
        market_open_raw=c.app_state.get(SENTINEL_MARKET_OPEN_KEY),
        last_ok_raw=c.app_state.get(f"{SENTINEL_LAST_OK_KEY}:{b.account}"),
        broker_unconfigured=isinstance(b.broker, UnconfiguredBroker))


def forget_snapshot(account: str) -> None:
    """Drop the short cache for `account`, so the figures read right after
    an order was placed show it."""
    for key in [k for k in _snapshot_cache if k[0] == account]:
        _snapshot_cache.pop(key, None)


def portfolio_snapshot(c, b, *, use_cache: bool = True) -> dict:
    """Account summary + positions for bundle `b`. Never raises: a broker
    failure comes back as `broker_error` with empty figures."""
    key = (b.account, id(b.broker))
    now = time.monotonic()
    if use_cache:
        hit = _snapshot_cache.get(key)
        if hit is not None and now - hit[0] < _SNAPSHOT_TTL_SECONDS:
            return hit[1]

    account = None
    positions: list = []
    broker_error = ""
    unconfigured = isinstance(b.broker, UnconfiguredBroker)
    try:
        account = dashboard_route._with_timeout(b.broker.get_account)
        positions = dashboard_route._with_timeout(b.broker.get_positions)
    except concurrent.futures.TimeoutError:
        broker_error = (f"Broker unavailable: timed out after "
                        f"{dashboard_route.BROKER_TIMEOUT_SECONDS}s")
    except Exception as exc:  # noqa: BLE001 -- surfaced as data, never a 500
        broker_error = ("Broker not configured yet" if unconfigured
                        else f"Broker unavailable: {exc}")

    owners = _owner_map(b)
    equity = account.equity if account is not None else None
    rows = []
    day_pl = Decimal(0)
    partial = False
    deadline = time.monotonic() + dashboard_route.QUOTES_BUDGET_SECONDS
    # Practice account only: shares bought today count from their purchase
    # price (broker/practice.py), so a buy at the current price shows no
    # day change. Every other broker keeps the previous-close basis.
    bought_today = None
    if getattr(b.broker, "name", "") == "practice" and hasattr(b.broker, "bought_today"):
        try:
            bought_today = b.broker.bought_today()
        except Exception:  # noqa: BLE001 -- fall back to the previous-close basis
            bought_today = None
    unknown_cost: set[str] = set()
    if hasattr(b.broker, "cost_unknown_tickers"):
        try:
            unknown_cost = set(b.broker.cost_unknown_tickers())
        except Exception:  # noqa: BLE001 -- the figures themselves still show
            unknown_cost = {p.ticker for p in positions}
    for p in positions:
        quote = (dashboard_route.cached_quote(c.data, p.ticker)
                 if time.monotonic() < deadline else None)
        price = quote.price if quote is not None else None
        prev = quote.previous_close if quote is not None else None
        day_change = day_change_pct = None
        if price is not None and prev:
            if bought_today is not None:
                from allpath_trade.broker.practice import day_change as practice_change

                day_change = practice_change(p.qty, price, prev, bought_today.get(p.ticker))
                start = p.qty * price - day_change
                day_change_pct = float(day_change / start * 100) if start else None
            else:
                day_change = p.qty * (price - prev)
                day_change_pct = float((price - prev) / prev * 100)
            day_pl += day_change
        else:
            partial = True
        if price is None and p.qty:
            price = p.market_value / p.qty
        cost = p.qty * p.avg_entry_price
        cost_known = p.ticker not in unknown_cost
        pl_pct = float(p.unrealized_pl / cost * 100) if cost else None
        rows.append({
            "ticker": p.ticker, "qty": num(p.qty),
            "avg_entry_price": num(p.avg_entry_price), "price": num(price),
            "market_value": num(p.market_value), "unrealized_pl": num(p.unrealized_pl),
            "unrealized_pl_pct": pl_pct,
            # Total P/L of the shares held now. None when the ledger only has
            # a placeholder cost (a holding synced without one).
            "cost_known": cost_known,
            "total_pl": num(p.unrealized_pl) if cost_known else None,
            "total_pl_pct": pl_pct if cost_known else None,
            "day_change": num(day_change), "day_change_pct": day_change_pct,
            "weight_pct": (float(p.market_value / equity * 100) if equity else None),
            "strategy": owners.get(p.ticker),
        })
    rows.sort(key=lambda r: -(r["market_value"] or 0))
    prior_equity = (equity - day_pl) if equity is not None else None
    if bought_today is not None:
        # Practice account: a buy counted from its own price leaves float-
        # sized noise ($0.0000578) where the change is zero; the API gives
        # cents. Other brokers' figures are untouched.
        day_pl = day_pl.quantize(Decimal("0.01"))
        for row in rows:
            if row["day_change"] is not None:
                row["day_change"] = round(row["day_change"], 2)
    snapshot = {
        "account": b.account,
        "broker": getattr(b.broker, "name", ""),
        "broker_error": broker_error,
        "broker_unconfigured": unconfigured,
        "equity": num(equity),
        "cash": num(account.cash) if account is not None else None,
        "buying_power": num(account.buying_power) if account is not None else None,
        "day_pl": num(day_pl) if rows else (0.0 if account is not None else None),
        "day_pl_pct": (float(day_pl / prior_equity * 100)
                       if rows and prior_equity else None),
        "day_pl_basis": "quotes" if not partial else "quotes (partial)",
        "market_open": is_market_hours(),
        "sentinel": sentinel_line(c, b),
        "positions": rows,
    }
    if getattr(b.broker, "name", "") == "practice":
        # V2 track C: only present for the practice account, so every other
        # install's payload is what it was.
        snapshot["practice"] = True
    _snapshot_cache[key] = (now, snapshot)
    return snapshot


@router.get("/portfolio")
def portfolio(request: Request) -> dict:
    _account, c, b = api_bundle(request)
    snap = portfolio_snapshot(c, b)
    return {k: v for k, v in snap.items() if k != "positions"} | {
        "position_count": len(snap["positions"])}


@router.get("/portfolio/return")
def portfolio_return(request: Request) -> dict:
    """Total return since a stated date, and against the S&P 500 over the
    same dates (web/account_return.py says when it is left out)."""
    from allpath_trade.web.account_return import account_return
    from allpath_trade.web.api.benchmarks import FETCH_BUDGET_SECONDS, cached_closes

    _account, c, b = api_bundle(request)
    snap = portfolio_snapshot(c, b)
    history: list = []
    if snap["broker"] not in ("shadow", "practice") and snap["equity"] is not None:
        history = dashboard_route._cached_equity_history(b.broker, "1y", 365)
    return {"account": snap["account"], "broker_error": snap["broker_error"],
            **account_return(
                b.broker, equity=snap["equity"], today=date.fromisoformat(today_et_date()),
                history=history,
                closes=lambda: cached_closes(c.data, "SPY",
                                             time.monotonic() + FETCH_BUDGET_SECONDS))}


@router.get("/positions")
def positions(request: Request) -> dict:
    _account, c, b = api_bundle(request)
    snap = portfolio_snapshot(c, b)
    return {"account": snap["account"], "broker_error": snap["broker_error"],
            "positions": snap["positions"]}
