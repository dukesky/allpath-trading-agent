"""Price bars and the per-ticker chart payload (`/api/v1/bars/{ticker}`,
`/api/v1/chart/{ticker}`).

Bars come from the same `DataSource.get_bars` the agent's `get_bars` tool
reads (`Components.data`: yfinance in production, the offline series under
`allpath-trade demo`), behind the dashboard's bounded broker pool and a
five-minute cache. The chart payload adds what to draw on top: price levels
from the strategies on that ticker, the account's fills, every rule fire
(with the trigger price from its review snapshot when there is one) and the
position's average cost.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Query, Request

from allpath_trade.web.api.common import api_bundle, loads_or_none, num
from allpath_trade.web.api.portfolio import portfolio_snapshot
from allpath_trade.web.api.strategies import price_levels, valid_ticker
from allpath_trade.web.routes import dashboard as dashboard_route

router = APIRouter()

_BARS_TTL_SECONDS = 300
_BARS_FAILURE_TTL_SECONDS = 30
_bars_cache: dict[tuple[str, int], tuple[float, list]] = {}


def cached_bars(data, ticker: str, days: int) -> list:
    key = (ticker, days)
    now = time.monotonic()
    hit = _bars_cache.get(key)
    if hit is not None:
        ttl = _BARS_TTL_SECONDS if hit[1] else _BARS_FAILURE_TTL_SECONDS
        if now - hit[0] < ttl:
            return hit[1]
    try:
        bars = dashboard_route._with_timeout(lambda: data.get_bars(ticker, days=days))
    except Exception:  # noqa: BLE001 -- an empty chart, never a 500
        bars = []
    _bars_cache[key] = (now, bars)
    return bars


def _bars_json(bars: list) -> list[dict]:
    return [{"t": b.ts.isoformat(), "o": round(b.open, 4), "h": round(b.high, 4),
             "l": round(b.low, 4), "c": round(b.close, 4), "v": b.volume} for b in bars]


def _days(raw: int) -> int:
    return max(5, min(int(raw), 1000))


@router.get("/bars/{ticker}")
def bars(request: Request, ticker: str, days: int = Query(180)) -> dict:
    _account, c, _b = api_bundle(request)
    t = valid_ticker(ticker)
    return {"ticker": t, "days": _days(days),
            "bars": _bars_json(cached_bars(c.data, t, _days(days)))}


def chart_payload(c, b, ticker: str, days: int, strategy_id: str | None = None) -> dict:
    docs = [d for d in b.strategies.load_all(status=None, errors=[])
            if d.position.ticker == ticker and d.status.value != "archived"]
    if strategy_id:
        docs = [d for d in docs if d.id == strategy_id] or docs
    levels = []
    for d in docs:
        for level in price_levels(d):
            levels.append({**level, "strategy_id": d.id})
    fills = []
    for r in b.conn.execute(
            "SELECT id, ts, side, qty, filled_qty, filled_avg_price, filled_at, status,"
            " strategy_id, reason FROM trades WHERE account = ? AND ticker = ?"
            " ORDER BY id DESC LIMIT 200", (b.account, ticker)):
        price = num(r["filled_avg_price"])
        if price is None:
            continue
        fills.append({"id": r["id"], "t": r["filled_at"] or r["ts"], "side": r["side"],
                      "qty": num(r["filled_qty"] or r["qty"]), "price": price,
                      "strategy_id": r["strategy_id"], "reason": r["reason"]})
    ids = [d.id for d in docs]
    fires = []
    if ids:
        marks = ",".join("?" * len(ids))
        snapshots: dict[tuple[str, str], list[tuple[str, float]]] = {}
        for r in b.conn.execute(
                f"SELECT strategy_id, rule_id, ts, snapshot FROM pending_reviews"
                f" WHERE account = ? AND strategy_id IN ({marks}) AND kind = 'order'",
                [b.account, *ids]):
            snap = loads_or_none(r["snapshot"]) or {}
            if snap.get("price") is not None and num(snap["price"]) is not None:
                snapshots.setdefault((r["strategy_id"], r["rule_id"]), []).append(
                    (r["ts"], num(snap["price"])))
        for r in b.conn.execute(
                f"SELECT id, strategy_id, rule_id, ts FROM rule_fires"
                f" WHERE account = ? AND strategy_id IN ({marks}) ORDER BY id DESC LIMIT 200",
                [b.account, *ids]):
            price = None
            for ts, p in snapshots.get((r["strategy_id"], r["rule_id"]), []):
                if ts[:16] >= r["ts"][:16]:  # the review is written just after the fire
                    price = p
                    break
            fires.append({"id": r["id"], "t": r["ts"], "strategy_id": r["strategy_id"],
                          "rule_id": r["rule_id"], "price": price})
    position = None
    for p in portfolio_snapshot(c, b)["positions"]:
        if p["ticker"] == ticker:
            position = {"qty": p["qty"], "avg_entry_price": p["avg_entry_price"],
                        "weight_pct": p["weight_pct"], "cost_known": p["cost_known"]}
    quote = dashboard_route.cached_quote(c.data, ticker)
    return {"ticker": ticker, "days": days,
            "bars": _bars_json(cached_bars(c.data, ticker, days)),
            "price": num(quote.price) if quote else None,
            "previous_close": num(quote.previous_close) if quote else None,
            "levels": levels, "fills": fills, "fires": fires, "position": position,
            "strategies": [{"id": d.id, "name": d.name} for d in docs]}


@router.get("/chart/{ticker}")
def chart(request: Request, ticker: str, days: int = Query(180),
          strategy_id: str | None = Query(None)) -> dict:
    account, c, b = api_bundle(request)
    t = valid_ticker(ticker)
    try:
        payload = chart_payload(c, b, t, _days(days), strategy_id)
    except Exception as exc:  # noqa: BLE001 -- a broken overlay must not kill the chart
        payload = {"ticker": t, "days": _days(days),
                   "bars": _bars_json(cached_bars(c.data, t, _days(days))),
                   "levels": [], "fills": [], "fires": [], "position": None,
                   "strategies": [], "error": str(exc)}
    return {"account": account, **payload}
