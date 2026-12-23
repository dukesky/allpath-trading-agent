"""Finding things in the timeline: text search, one ticker, a jump to a
date, where the next events are when a window has none, and the grouped form
in which one order's steps are a single entry.

Built on `timeline.events` (the one query layer), read-only, one account at
a time. Only web/api/activity.py uses it.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from datetime import date, datetime, timedelta

from allpath_trade.web import timeline

# Rows read per table when a filter has to look past the newest ones.
SCAN = 50_000
# How far outside the window the other steps of an order are looked for.
_ORDER_SPAN = timedelta(days=45)
# A safety-limit stop has no broker id to match by; its trade row is written
# within moments of the answer.
_NO_ID_MATCH = timedelta(seconds=120)
_ORDER_KINDS = {"review_created", "review_resolved", "order", "fill"}
_OCC_TAIL = re.compile(r"^\d{6}[CP]\d{8}$")
_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,20}$")

Keep = Callable[[dict], bool]


def clean_ticker(raw: str) -> str | None:
    text = raw.strip().upper()
    return text if _TICKER.match(text) else None


def _strategies_on(b, ticker: str) -> set[str]:
    """The strategies about `ticker`: files, plus anything proposed under an
    id whose file is gone."""
    ids = {doc.id for doc in b.strategies.load_all(status=None, errors=[])
           if doc.position.ticker == ticker}
    ids |= {r["strategy_id"] for r in b.conn.execute(
        "SELECT DISTINCT strategy_id FROM pending_reviews WHERE account = ? AND ticker = ?"
        " AND kind IN ('order', 'strategy_revision')", (b.account, ticker)) if r["strategy_id"]}
    return ids


def _is_about(symbol: str | None, ticker: str) -> bool:
    if not symbol:
        return False
    return symbol == ticker or (symbol.startswith(ticker)
                                and bool(_OCC_TAIL.match(symbol[len(ticker):])))


def make_filter(b, *, q: str = "", ticker: str | None = None, minor: bool = True) -> Keep | None:
    words = q.lower().split()
    if not words and not ticker and minor:
        return None
    strategies = _strategies_on(b, ticker) if ticker else set()

    def keep(ev: dict) -> bool:
        if not minor and ev["minor"]:
            return False
        if ticker and not (_is_about(ev.get("ticker"), ticker)
                           or ev.get("strategy_id") in strategies
                           or (ev.get("memory_layer") == "stock" and ev["memory_key"] == ticker)
                           or (ev.get("memory_layer") == "strategy"
                               and ev["memory_key"] in strategies)):
            return False
        if words:
            text = " ".join(str(ev.get(k) or "") for k in (
                "title", "say", "detail", "ticker", "strategy_id", "rule_id")).lower()
            return all(w in text for w in words)
        return True

    return keep


def window_for(day: date, days: int) -> tuple[datetime, datetime]:
    """The `days` New York calendar days that end with `day`."""
    return (timeline.et_day_bounds(day - timedelta(days=days - 1))[0],
            timeline.et_day_bounds(day)[1])


def _place(ev: dict | None) -> dict | None:
    return {"date": ev["et_date"], "ts": ev["ts"]} if ev else None


def next_older(b, before: datetime, *, kinds, keep) -> dict | None:
    """The newest matching event before `before`. Looks a month back, then a
    year, then at everything, so the usual answer is cheap."""
    for back in (31, 366, None):
        since = before - timedelta(days=back) if back else None
        found = timeline.events(b.conn, b.account, since=since, until=before, kinds=kinds,
                                keep=keep, limit=1, scan=SCAN)
        if found:
            return _place(found[0])
    return None


def next_newer(b, after: datetime, *, kinds, keep) -> dict | None:
    """The oldest matching event at or after `after`."""
    for ahead in (31, 366, None):
        until = after + timedelta(days=ahead) if ahead else None
        found = timeline.events(b.conn, b.account, since=after, until=until, kinds=kinds,
                                keep=keep, limit=SCAN, scan=SCAN)
        if found:
            return _place(found[-1])
    return None


# -- one entry per order ----------------------------------------------------


def _order_ids(result) -> list[str]:
    if not isinstance(result, dict):
        return []
    parts = result["results"] if isinstance(result.get("results"), list) else [result]
    return [str(p["order"]["id"]) for p in parts
            if isinstance(p, dict) and isinstance(p.get("order"), dict) and p["order"].get("id")]


def _link(conn: sqlite3.Connection, account: str, since: datetime | None,
          until: datetime | None) -> tuple[dict[int, int], dict[int, sqlite3.Row]]:
    """`(trade row id -> the review it came from, order reviews by id)`."""
    sql, params = timeline._range_sql("ts", since, until)
    reviews = {r["id"]: r for r in conn.execute(
        "SELECT * FROM pending_reviews WHERE account = ? AND kind IN ('order', 'option_order')"
        + sql, [account, *params])}
    trades = list(conn.execute(
        "SELECT id, ts, ticker, side, strategy_id, broker_order_id FROM trades"
        " WHERE account = ?" + sql, [account, *params]))
    owner: dict[int, int] = {}

    def nearest(rows, at: datetime):
        rows = [(abs(timeline.parse_ts(t["ts"]) - at), t) for t in rows
                if t["id"] not in owner and timeline.parse_ts(t["ts"]) is not None]
        return min(rows, key=lambda x: (x[0], x[1]["id"]), default=None)

    by_order_id: dict[str, list] = {}
    without_id = []
    for t in trades:
        if t["broker_order_id"]:
            by_order_id.setdefault(t["broker_order_id"], []).append(t)
        else:
            without_id.append(t)
    unmatched = []
    for r in sorted(reviews.values(), key=lambda r: r["id"]):
        at = timeline.parse_ts(r["resolved_ts"])
        if at is None or r["status"] != "approved":
            continue
        ids = _order_ids(timeline._loads(r["execution_result"]))
        for oid in ids:
            # Two books can reuse a number: the one placed when this was approved.
            hit = nearest(by_order_id.get(oid, []), at)
            if hit is not None:
                owner[hit[1]["id"]] = r["id"]
        if not ids:
            unmatched.append((r, at))
    for r, at in unmatched:
        side = (timeline._loads(r["intent"]) or {}).get("side")
        hit = nearest([t for t in without_id if t["ticker"] == r["ticker"]
                       and t["strategy_id"] == r["strategy_id"]
                       and (side is None or t["side"] == side)], at)
        if hit is not None and hit[0] <= _NO_ID_MATCH:
            owner[hit[1]["id"]] = r["id"]
    return owner, reviews


_FIRE_TO_CARD = timedelta(hours=1)


def day_rest(b, view: dict) -> list[dict]:
    """The events of a day page that nothing else on it tells: not a step of
    one of its decisions, a saved strategy version, a memory note or the
    review shown in full. An order that was proposed on another day is one
    entry, at its last step of this day."""
    told = {s["review_id"] for s in view["stories"]}
    evts = view["events"]  # oldest first
    here = {e["id"] for e in evts}
    fired = {}  # a decision's rule fire: the last one before its card
    for s in view["stories"]:
        at = timeline.parse_ts(s["steps"][0]["ts"])
        for e in reversed(evts):
            when = timeline.parse_ts(e["ts"])
            if (e["kind"] == "rule_fire" and e["id"] not in fired and s["rule_id"]
                    and (e["strategy_id"], e["rule_id"]) == (s["strategy_id"], s["rule_id"])
                    and at - _FIRE_TO_CARD <= when <= at + timedelta(seconds=5)):
                fired[e["id"]] = s["review_id"]
                break
    shown = view["report"]["date"] if view["report"] else None
    out = []
    for g in group(b, evts[::-1]):
        if (g["review_id"] in told or g["id"] in fired
                or g["kind"] in ("memory", "strategy_version")
                or (g["kind"] == "report" and g["steps"][0]["report_date"] == shown)):
            continue
        last = [s for s in g["steps"] if s["id"] in here][-1]
        out.append(last)
    return out[::-1]


_STEP = {"review_created": "proposed", "review_resolved": "decided", "order": "placed",
         "fill": "filled"}
_NOT_PLACED = ("rejected", "error", "canceled", "expired")


def _outcome(steps: list[dict], status: str | None) -> str:
    orders = [s for s in steps if s["kind"] == "order"]
    filled = {s["id"].split(":")[1] for s in steps if s["kind"] == "fill"}
    if orders:
        # A cancelled order can have filled in part first, and the broker
        # gives such a fill no date, so there is no fill step to go by.
        some = [o for o in orders if o["id"].split(":")[1] in filled or o.get("filled_qty")]
        if some:
            whole = len(some) == len(orders) and all(
                o["status"] != "partially_filled" and o["status"] not in _NOT_PLACED
                for o in orders)
            return "filled" if whole else "partially_filled"
        return "not_placed" if all(o["status"] in _NOT_PLACED for o in orders) else "placed"
    if status == "pending":
        return "waiting"
    if status == "approved":  # approved, and no order row: placing it failed
        return "not_placed"
    return status or "placed"


def _title(steps: list[dict]) -> str:
    first = steps[0]
    if first["kind"] == "review_created":
        return first["title"].split(": ", 1)[-1]
    if first["kind"] == "fill":
        return first["title"]
    return re.split(r" \(| — ", first["title"], maxsplit=1)[0]


def group(b, evts: list[dict]) -> list[dict]:
    """`evts` (one window, newest first) with every order as one entry that
    carries all its steps, those outside the window too. An entry's `id` is
    the same in every window it shows up in; `ts` is its latest step inside
    this one, so it sorts under the right day."""
    def single(ev: dict) -> dict:
        return {"id": ev["id"], "type": "event", "kind": ev["kind"], "ts": ev["ts"],
                "last_ts": ev["ts"], "et_date": ev["et_date"], "title": ev["title"],
                "say": ev["say"], "detail": ev["detail"], "ticker": ev["ticker"],
                "strategy_id": ev["strategy_id"], "review_id": ev["review_id"],
                "link": ev["link"], "tone": ev["tone"], "minor": ev["minor"], "outcome": None,
                "steps": [ev]}

    def is_step(ev: dict) -> bool:
        return ev["kind"] in ("order", "fill") or (
            ev["kind"] in _ORDER_KINDS and ev.get("review_kind") in ("order", "option_order"))

    if not any(is_step(e) for e in evts):
        return [single(e) for e in evts]
    # The span is set by the events shown, not the window asked for, so an
    # open-ended request does not read the whole history.
    times = [timeline.parse_ts(e["ts"]) for e in evts if is_step(e)]
    lo, hi = min(times) - _ORDER_SPAN, max(times) + _ORDER_SPAN
    owner, reviews = _link(b.conn, b.account, lo, hi)

    def key_of(ev: dict) -> str:
        number = int(ev["id"].split(":")[1])
        if ev["kind"] in ("order", "fill"):
            if number not in owner:
                return f"order:trade:{number}"
            number = owner[number]
        return f"order:review:{number}"

    steps: dict[str, list[dict]] = {}
    for ev in reversed(timeline.events(b.conn, b.account, since=lo, until=hi,
                                       kinds=_ORDER_KINDS, limit=SCAN, scan=SCAN)):
        if is_step(ev):
            steps.setdefault(key_of(ev), []).append({"step": _STEP[ev["kind"]], **ev})
    order = {name: i for i, name in enumerate(("proposed", "decided", "placed", "filled"))}
    out, seen = [], set()
    for ev in evts:  # newest first, so the first step met is the latest in the window
        if not is_step(ev):
            out.append(single(ev))
            continue
        key = key_of(ev)
        if key in seen:
            continue
        seen.add(key)
        mine = sorted(steps.get(key) or [{"step": _STEP[ev["kind"]], **ev}],
                      key=lambda s: (order[s["step"]], timeline.parse_ts(s["ts"])))
        last = max(mine, key=lambda s: timeline.parse_ts(s["ts"]))
        rid = next((s["review_id"] for s in mine if s["review_id"] is not None), None)
        status = reviews[rid]["status"] if rid in reviews else None
        outcome = _outcome(mine, status)
        out.append({"id": key, "type": "order", "kind": "order", "ts": ev["ts"],
                    "last_ts": last["ts"], "et_date": ev["et_date"], "title": _title(mine),
                    "say": next((s["what"] for s in mine if s.get("what")), mine[0]["say"]),
                    "outcome_note": next((s["say"].split(", ", 1)[-1] for s in mine
                                          if "the rest was cancelled" in s["say"]), ""),
                    "detail": mine[0]["detail"], "ticker": mine[0]["ticker"],
                    "strategy_id": mine[0]["strategy_id"], "review_id": rid,
                    "link": next((s["link"] for s in mine if s["link"]), None),
                    "tone": mine[-1]["tone"], "minor": False, "outcome": outcome, "steps": mine})
    return out
