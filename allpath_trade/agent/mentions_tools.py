"""Optional, read-only chat tool: is a stock being talked about more than usual?

Uses AssetFeed's daily mention counts (https://assetfeed.com/market-data/api?utm_source=github&utm_medium=pr&utm_campaign=integrations&utm_content=allpath-trading-agent)
and is registered only when ASSETFEED_API_KEY is set. Chat only, on purpose:
the hourly review and the nightly reflection do not get it, so it cannot turn
a "go" into a "skip".

Weekends are much quieter than weekdays for stocks, so a weekday is compared
with the earlier weekdays of the same 7 days, and a weekend day (two per week,
too few for a baseline) is reported without a comparison.
"""

from __future__ import annotations

import json
import re
import statistics
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime

from allpath_trade.agent.tools import ToolRegistry

_URL = "https://api.assetfeed.com/api/v2/get_chart_data"
_DEFAULT_DAYS = 7
_ALLOWED_DAYS = (3, 7, 14, 30, 90, 180, 365)
_TIMEOUT_SECONDS = 10
_CLASSES = ("stock", "etf")
_TICKER = re.compile(r"[A-Z][A-Z0-9.\-]{0,9}")

_MIN_EARLIER_DAYS = 3
_MIN_USUAL_POSTS = 10
_MUCH_MORE = 2.0
_MUCH_LESS = 0.5

_FOOTER = "This is a count of posts, not a price or a trading signal."
_UNAVAILABLE = "Mentions check: AssetFeed is not available right now."


def _fetch(url: str, api_key: str) -> object:
    request = urllib.request.Request(url, headers={"User-Agent": "allpath-trade"})
    # Unredirected: the key is not carried to wherever a redirect points.
    request.add_unredirected_header("Authorization", f"Bearer {api_key}")
    with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
        return json.load(response)


def _daily_counts(payload: object, today: date) -> list[tuple[date, int]]:
    """The days that have a number, oldest first. A null day is unknown, not
    zero, and today's count is still growing: both are left out."""
    counts = []
    for point in payload["data"]["series"]:
        day = date.fromisoformat(point["date"])
        value = point["value"]
        if value is not None and day < today:
            counts.append((day, int(value)))
    return sorted(counts)


def _refusal(exc: urllib.error.HTTPError) -> str | None:
    """Why the key was refused and what to do, or None for other failures."""
    try:
        code = str(json.load(exc)["error"]["code"])
    except Exception:  # noqa: BLE001 -- no body or another shape: the status decides
        code = ""
    if exc.code == 401 or code == "too_many_invalid_keys":
        return "Mentions check: AssetFeed did not accept the key (ASSETFEED_API_KEY)."
    if exc.code == 403 and code == "tier_restricted":
        return ("Mentions check: this AssetFeed key does not include that many days, "
                "set ASSETFEED_DAYS to 7 or fewer.")
    if exc.code == 403:
        return "Mentions check: AssetFeed refused this request for this key."
    if exc.code == 429:
        return "Mentions check: this AssetFeed key has no requests left for now."
    return None


def _describe(ticker: str, counts: list[tuple[date, int]], days: int) -> str:
    if not counts:
        return f"Mentions check: no mention counts for {ticker} in the last {days} days."
    day, latest = counts[-1]
    line = (f"{ticker}: {latest:,} posts mentioned it on {day.isoformat()} "
            f"({day:%a}, UTC), the newest day available.")
    if day.weekday() >= 5:
        return (f"{line}\nNot compared: weekends are much quieter than weekdays, so a "
                f"weekend day is not set against them.\n{_FOOTER}")
    earlier = [value for d, value in counts[:-1] if d.weekday() < 5]
    if len(earlier) < _MIN_EARLIER_DAYS:
        return f"{line}\nNot compared: too few earlier weekdays with a number.\n{_FOOTER}"
    usual = statistics.median(earlier)
    if usual < _MIN_USUAL_POSTS:
        return f"{line}\nNot compared: too few posts to say what is usual.\n{_FOOTER}"
    ratio = latest / usual
    verdict = ("much more talk than usual" if ratio >= _MUCH_MORE else
               "much less talk than usual" if ratio <= _MUCH_LESS else
               "about the usual amount")
    return (f"{line}\nUsual (median of the {len(earlier)} earlier weekdays): {usual:,.0f}. "
            f"That is {ratio:.1f}x: {verdict}.\n{_FOOTER}")


def check_mentions(ticker: str, *, api_key: str, asset_class: str = "stock",
                   days: str = "",
                   fetch: Callable[[str, str], object] | None = None,
                   today: date | None = None) -> str:
    ticker = ticker.strip().upper()
    if not _TICKER.fullmatch(ticker):
        return f"error: not a US ticker: {ticker!r}"
    if asset_class not in _CLASSES:
        return f"error: asset_class must be one of {', '.join(_CLASSES)}"
    raw = days.strip() or str(_DEFAULT_DAYS)
    if raw not in map(str, _ALLOWED_DAYS):
        allowed = ", ".join(map(str, _ALLOWED_DAYS))
        return f"Mentions check: ASSETFEED_DAYS must be one of {allowed}."
    url = f"{_URL}?" + urllib.parse.urlencode(
        {"class": asset_class, "identifier": ticker, "kind": "mentions", "days": raw})
    try:
        payload = (fetch or _fetch)(url, api_key)
        counts = _daily_counts(payload, today or datetime.now(UTC).date())
    except urllib.error.HTTPError as exc:
        refused = _refusal(exc)
        if refused:
            return refused
        if exc.code == 422:
            return (f"Mentions check: AssetFeed has no mention data for {ticker} as "
                    f"{asset_class}. If it is a fund, try asset_class=etf.")
        return _UNAVAILABLE
    except Exception:  # noqa: BLE001 -- network or shape trouble must not end the turn
        return _UNAVAILABLE
    return _describe(ticker, counts, int(raw))


def register_mentions_tools(registry: ToolRegistry, *, api_key: str, days: str = "",
                            fetch: Callable[[str, str], object] | None = None) -> None:
    api_key = api_key.strip()
    if not api_key:
        return

    def get_mentions(ticker: str, asset_class: str = "stock") -> str:
        return check_mentions(ticker, api_key=api_key, asset_class=asset_class, days=days,
                              fetch=fetch)

    registry.register(
        "get_mentions",
        "How much a US stock or ETF is being talked about: posts that mention it on "
        "the newest day available (it can lag by a couple of days), against earlier "
        "weekdays. Check it before you propose an order, and say so if the talk is "
        "much higher than usual. A count only: not a price, a direction or a signal. "
        "If the check is refused, tell the user why.",
        {"type": "object", "properties": {
            "ticker": {"type": "string"},
            "asset_class": {"type": "string", "enum": list(_CLASSES), "default": "stock"}},
         "required": ["ticker"]},
        get_mentions)
