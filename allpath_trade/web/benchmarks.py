"""Compare the account's equity line with index funds (SPY, QQQ, ...) or any
other ticker, as percent change since the start of the selected range.

Pure math only -- no I/O. `web/api/benchmarks.py` fetches the account's
equity history and the comparison closes and hands them here.

How the lines are lined up (the "fair comparison"):
- The account's first data point in the range is day 0 for every line. The
  account's value that day is its base; each comparison's base is its close
  on that day, or the last close before it (a weekend or market holiday).
- On every later account date a comparison uses its close that day, or the
  last close before it (forward fill over holidays and missing days), so all
  lines share the account's dates and start at 0% on the same first date.
- A ticker whose data starts after day 0 (a young fund, a recent listing)
  starts on its own first date instead; its gap in percentage points is then
  measured against the account's change over that same shorter window, and
  the series says so (`starts_late`).

Display only: nothing here reaches the model, Telegram, stored trading data
or any order path.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from datetime import UTC, date, datetime

from allpath_trade.scheduler import ET

DEFAULT_SYMBOLS = ("SPY", "QQQ")
MAX_COMPARISONS = 4
# Plain names for well-known index funds. Anything else shows as its ticker.
NAMES = {
    "SPY": "S&P 500",
    "QQQ": "Nasdaq 100",
    "DIA": "Dow Jones 30",
    "IWM": "Russell 2000",
}
_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


class SymbolError(ValueError):
    """A user-typed symbol list that cannot be used; the message is a
    sentence the page can show as it is."""


def parse_symbols(raw: str | None) -> list[str]:
    """`"spy, QQQ,spy"` -> `["SPY", "QQQ"]`. None means the default pair;
    an empty string means no comparison at all. Raises SymbolError for a
    malformed ticker or more than MAX_COMPARISONS of them."""
    if raw is None:
        return list(DEFAULT_SYMBOLS)
    out: list[str] = []
    for part in raw.split(","):
        sym = part.strip().upper()
        if not sym:
            continue
        if not _SYMBOL_RE.match(sym):
            raise SymbolError(f"{part.strip()[:12]!r} is not a ticker symbol.")
        if sym not in out:
            out.append(sym)
    if len(out) > MAX_COMPARISONS:
        raise SymbolError(f"Compare with at most {MAX_COMPARISONS} tickers at a time.")
    return out


def label_for(symbol: str) -> str:
    name = NAMES.get(symbol)
    return f"{name} ({symbol})" if name else symbol


def short_label(symbol: str) -> str:
    return NAMES.get(symbol, symbol)


def point_date(ts: datetime) -> date:
    """The market day a data point belongs to. A stamp at exactly midnight
    UTC is a date-only row (the shadow/practice ledger's
    `shadow_equity_daily`), whose UTC date IS the day; converting it to ET
    would move it to the evening before. Everything else (Alpaca's portfolio
    history, Yahoo's bars stamped midnight New York time, the demo's 20:00
    UTC series) is read as its ET calendar date, like the rest of the app."""
    if ts.tzinfo is None:
        return ts.date()
    utc = ts.astimezone(UTC)
    if (utc.hour, utc.minute, utc.second, utc.microsecond) == (0, 0, 0, 0):
        return utc.date()
    return ts.astimezone(ET).date()


def _finite_positive(value) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError, ArithmeticError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def daily_series(points) -> list[tuple[date, float]]:
    """(datetime, value) pairs -> one (date, value) per market day, oldest
    first; the last value of a day wins. Non-positive or non-finite values
    are dropped (a pre-funding zero is not a data point)."""
    by_day: dict[date, float] = {}
    for ts, value in points:
        v = _finite_positive(value)
        if v is None:
            continue
        by_day[point_date(ts)] = v
    return sorted(by_day.items())


def closes_from_bars(bars) -> list[tuple[date, float]]:
    return daily_series((b.ts, b.close) for b in bars)


def _pct(value: float, base: float) -> float:
    return (value / base - 1.0) * 100.0


def _round(x: float) -> float:
    return round(x, 4)


def compare(account_points, closes: dict[str, list[tuple[date, float]] | None]) -> dict:
    """Normalize the account's equity and each comparison series.

    `account_points`: the broker's equity history, (datetime, value).
    `closes`: symbol -> (date, close) oldest first (`closes_from_bars`), or
    None when the data could not be fetched. Returns a JSON-ready dict:

        {"start": "2026-01-02", "end": "2026-12-18",
         "account": {"points": [{"date", "pct"}...], "change_pct": -9.08},
         "benchmarks": [{"symbol", "label", "name", "status": "ok",
                         "points": [...], "change_pct", "diff_pts",
                         "starts_late": False, "from": "2026-01-02"}...]}

    A comparison that cannot be drawn has `status` "unavailable" (fetch
    failed), "unknown" (no data for that ticker at all) or "no_overlap"
    (its data does not reach into the range), and no points.
    """
    acct = daily_series(account_points)
    result: dict = {"start": None, "end": None,
                    "account": {"points": [], "change_pct": None}, "benchmarks": []}
    if len(acct) < 2:
        for sym in closes:
            result["benchmarks"].append(_empty(sym, "no_account_history"))
        return result
    dates = [d for d, _ in acct]
    values = [v for _, v in acct]
    base = values[0]
    acct_pcts = [_pct(v, base) for v in values]
    result["start"], result["end"] = dates[0].isoformat(), dates[-1].isoformat()
    result["account"] = {
        "points": [{"date": d.isoformat(), "pct": _round(p)} for d, p in zip(dates, acct_pcts)],
        "change_pct": _round(acct_pcts[-1]),
        "start_value": _round(base), "end_value": _round(values[-1]),
    }
    for sym, series in closes.items():
        result["benchmarks"].append(_one(sym, series, dates, values))
    return result


def _empty(sym: str, status: str) -> dict:
    return {"symbol": sym, "label": label_for(sym), "name": short_label(sym),
            "status": status, "points": [], "change_pct": None, "diff_pts": None,
            "account_change_pct": None, "starts_late": False, "from": None}


def _one(sym: str, series, dates: list[date], values: list[float]) -> dict:
    if series is None:
        return _empty(sym, "unavailable")
    if not series:
        return _empty(sym, "unknown")
    c_dates = [d for d, _ in series]
    c_vals = [v for _, v in series]
    if c_dates[-1] < dates[0]:
        return _empty(sym, "no_overlap")  # its data ends before the range starts

    def close_on_or_before(d: date) -> float | None:
        i = bisect_right(c_dates, d)
        return c_vals[i - 1] if i else None

    # Day 0 is the account's first date when the comparison has a close on
    # or before it; otherwise the first account date its data reaches.
    start_idx = next((i for i, d in enumerate(dates) if close_on_or_before(d) is not None), None)
    if start_idx is None or start_idx >= len(dates) - 1:
        return _empty(sym, "no_overlap")
    base = close_on_or_before(dates[start_idx])
    pts = []
    for d in dates[start_idx:]:
        pts.append({"date": d.isoformat(), "pct": _round(_pct(close_on_or_before(d), base))})
    change = pts[-1]["pct"]
    acct_change = _pct(values[-1], values[start_idx])
    return {"symbol": sym, "label": label_for(sym), "name": short_label(sym),
            "status": "ok", "points": pts, "change_pct": change,
            "diff_pts": _round(acct_change - change),
            "account_change_pct": _round(acct_change),
            "starts_late": start_idx > 0, "from": dates[start_idx].isoformat()}

