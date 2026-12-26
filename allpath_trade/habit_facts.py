"""What was true when the owner decided (HABITS): from the tables to the
plain facts allpath_trade/habits.py judges.

What counts as the owner's own decision:
- an order they approved (a `pending_reviews` row, not resolved by the agent)
  that was filled, or one they confirmed in a terminal chat;
- a real trade they reported and confirmed for the Shadow ledger.
What never counts: an order an `auto` rule placed, anything the agent
resolved, holdings syncs, hand edits, opening balances, options.

One trade can sit in `trades`, `shadow_orders` and `pending_reviews`. It is
listed once: a trade reported with the owner's own fill replaces the order it
answers, and when it is not clear whether two records are the same trade they
count as one. Several buys (or sells) of one stock on one day are one moment.

A reported trade is dated by evidence only (`_reported_day`): the day the
owner gave, or something else on record that points to the day they reported
it. Without that the day is unknown: nothing that needs it is judged, and the
rest only when the answer is the same for every time it could have been.

Whatever cannot be read for certain is None and the judge then skips. In
particular:
- the average cost comes from replaying every fill, and is used only when the
  replay ends at the position the account holds today;
- the previous close comes from traded (not dividend-adjusted) bars, and only
  when the fill lies inside that day's range on the same bars, so a later
  split cannot turn into a "jump";
- a strategy counts with the text it had at that time (`strategy_versions`).
Reads only."""

from __future__ import annotations

import contextlib
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from allpath_trade import habits
from allpath_trade.habits import NOT_A_MOMENT, Held, PlansAt, StopOut, Trade, Verdict
from allpath_trade.market_hours import ET, OPEN, is_us_market_open

LOOKBACK_DAYS = 90
_OCC = re.compile(r"\d{6}[CP]\d{8}$")
_STOCK = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
_RULE_REASON = re.compile(r"^strategy (\S+) rule ([^:]+): (.*) -> (.*)$", re.DOTALL)
_SET = re.compile(r"^set_position \S+: .* -> ([0-9.E+\-]+)@([0-9.E+\-]+)$")
_REAL = "real fill reported by the owner"
_SAME_SIZE = Decimal("0.10")         # a dollar order and its real fill differ about this much
_ANSWER_DAYS = 7                     # a reported fill and its order card lie this close
_UNKNOWN_DAYS = 5                    # an undated trade may be this many trading days old
_MOMENT_BEFORE = timedelta(microseconds=1)


def dec(value: Any) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def when(iso: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def et_day(at: datetime) -> date:
    return at.astimezone(ET).date()


def is_stock(ticker: Any) -> bool:
    text = str(ticker or "").upper()
    return bool(_STOCK.match(text)) and not _OCC.search(text)


def _loads(raw: Any) -> Any:
    try:
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None


@dataclass
class Fill:
    ref: str
    at: datetime
    ticker: str
    side: str
    qty: Decimal
    price: Decimal | None
    by: str                              # 'owner' | 'auto' | 'agent' | 'unknown'
    book_key: Any = None                 # its row in the replayed book
    rule: tuple[str, str] | None = None  # (strategy id, rule id) that raised it
    rule_text: tuple[str, str] = ("", "")  # (condition, action)
    snapshot: dict = field(default_factory=dict)
    decided: datetime | None = None      # when it was placed, if not at the fill
    reported: datetime | None = None     # when the owner told us (a trade of their own)
    day: date | None = None              # a reported trade's day, None: not known
    own_keys: frozenset = frozenset()    # book rows that are this same trade

    @property
    def undated(self) -> bool:
        return self.reported is not None and self.day is None


# ---------------------------------------------------------------------------
# The position before each fill.
# ---------------------------------------------------------------------------

class _Book:
    """Replays quantity and average cost. `before[key]` is the position just
    before that fill, for tickers whose replay ends where the account is."""

    def __init__(self) -> None:
        self.pos: dict[str, tuple[Decimal, Decimal | None]] = {}
        self.unknown: set[str] = set()       # cost marked unknown
        self.opened: dict[str, tuple[date, Decimal]] = {}
        self.before: dict[Any, tuple[str, Held]] = {}
        self.bad: set[str] = set()
        # Every change of a ticker: (when, key, state before, state after).
        self.line: dict[str, list[tuple[datetime | None, Any, tuple, tuple]]] = {}

    def _state(self, ticker: str) -> tuple[Decimal, Decimal | None]:
        have, avg = self.pos.get(ticker, (Decimal(0), None))
        return have, (avg if have > 0 and ticker not in self.unknown else None)

    @contextlib.contextmanager
    def change(self, ticker: str, at: datetime | None, key: Any = None) -> Iterator[None]:
        before = self._state(ticker)
        yield
        self.line.setdefault(ticker, []).append((at, key, before, self._state(ticker)))

    def held_at(self, ticker: str, t: datetime, own: frozenset) -> Held | None:
        """The position at `t` without the trade itself (`own` rows)."""
        line = self.line.get(ticker, [])
        if ticker in self.bad or not line or any(e[0] is None for e in line):
            return None
        mine = next((e for e in line if e[1] in own and e[0] <= t), None)
        others = [e for e in line if e[1] not in own and e[0] <= t]
        if mine is not None:
            if any(e[0] >= mine[0] for e in others):
                return None  # later changes were booked on top of the trade itself
            qty, avg = mine[2]
        else:
            qty, avg = others[-1][3] if others else line[0][2]
        opened = next((e[2][0] for e in others if et_day(e[0]) == et_day(t)), qty)
        return Held(qty, avg, min(opened, qty))

    def fill(self, key: Any, ticker: str, side: str, qty: Decimal | None,
             price: Decimal | None, at: datetime | None) -> None:
        if qty is None or price is None or at is None or qty <= 0:
            self.bad.add(ticker)
            return
        have, avg = self.pos.get(ticker, (Decimal(0), None))
        day = et_day(at)
        if self.opened.get(ticker, (None, None))[0] != day:
            self.opened[ticker] = (day, have)
        earlier = min(self.opened[ticker][1], have)
        known = avg if ticker not in self.unknown else None
        self.before[key] = (ticker, Held(have, known if have > 0 else None, earlier))
        with self.change(ticker, at, key):
            self._book(ticker, side, qty, price, have, avg)

    def _book(self, ticker: str, side: str, qty: Decimal, price: Decimal, have: Decimal,
              avg: Decimal | None) -> None:
        if side == "buy":
            total = have + qty
            cost = (have * avg if avg is not None else Decimal(0)) + qty * price
            self.pos[ticker] = (total, cost / total)
        else:
            left = have - qty
            if left < 0:
                self.bad.add(ticker)
            if left <= 0:
                self.clear(ticker)
            else:
                self.pos[ticker] = (left, avg)

    def clear(self, ticker: str) -> None:
        self.pos.pop(ticker, None)
        self.unknown.discard(ticker)

    def settle(self, actual: dict[str, tuple[Decimal, Decimal | None]]) -> None:
        """Distrust every ticker whose replay does not end at `actual`."""
        for ticker in set(self.pos) | set(actual):
            have, avg = self.pos.get(ticker, (Decimal(0), None))
            now, now_avg = actual.get(ticker, (Decimal(0), None))
            same_qty = abs(have - now) <= Decimal("0.0001")
            same_avg = (have <= 0 or ticker in self.unknown or bool(
                avg and now_avg and abs(avg - now_avg) / now_avg <= Decimal("0.005")))
            if not (same_qty and same_avg):
                self.bad.add(ticker)

    def held(self, key: Any) -> Held | None:
        ticker, held = self.before.get(key, ("", None))
        return None if held is None or ticker in self.bad else held


def _by_hand(book: _Book, ticker: str, note: str) -> None:
    if note.startswith("set_position "):
        m = _SET.match(note)
        qty, avg = (dec(m.group(1)), dec(m.group(2))) if m else (None, None)
        if qty is None or avg is None:
            book.bad.add(ticker)
        else:
            book.pos[ticker] = (qty, avg)
    elif note.startswith("remove_position "):
        book.clear(ticker)
    else:
        (book.unknown.add if "unknown" in note else book.unknown.discard)(ticker)


def _ledger_book(ledger: Any) -> tuple[_Book, dict[int, Any]]:
    """The Shadow (or practice) ledger, from its own order rows."""
    book, orders = _Book(), {}
    conn = ledger._conn
    for r in conn.execute("SELECT * FROM shadow_orders ORDER BY id"):
        ticker, note = str(r["ticker"]).upper(), str(r["note"] or "")
        if r["side"] in ("buy", "sell"):
            if r["status"] != "filled":
                continue
            orders[int(r["id"])] = r
            book.fill(int(r["id"]), ticker, r["side"], dec(r["qty"]), dec(r["fill_price"]),
                      when(r["filled_at"] or r["ts"]))
        elif note.startswith("practice account reset"):
            for held in list(book.pos):
                with book.change(held, when(r["ts"])):
                    book.clear(held)
            book.unknown.clear()
        elif note.startswith(("set_position ", "remove_position ", "cost basis of ")):
            with book.change(ticker, when(r["ts"])):
                _by_hand(book, ticker, note)
    actual = {}
    for r in conn.execute("SELECT * FROM shadow_positions"):
        actual[r["ticker"]] = (dec(r["qty"]) or Decimal(0), dec(r["avg_cost"]))
        if r["cost_unknown"]:
            book.unknown.add(r["ticker"])
    book.settle(actual)
    return book, orders


def _journal_book(rows: list[Any], broker: Any) -> _Book:
    """An account at a broker: the journal's fills, checked against what the
    broker says is held now."""
    book = _Book()
    for r in sorted(rows, key=lambda r: (r["filled_at"] or r["ts"], r["id"])):
        book.fill(int(r["id"]), str(r["ticker"]).upper(), r["side"], dec(r["filled_qty"]),
                  dec(r["filled_avg_price"]), when(r["filled_at"] or r["ts"]))
    try:
        actual = {p.ticker.upper(): (dec(p.qty) or Decimal(0), dec(p.avg_entry_price))
                  for p in broker.get_positions()}
    except Exception:  # noqa: BLE001 — cannot check the replay: use none of it
        book.bad.update(t for t, _held in book.before.values())
        return book
    book.settle(actual)
    return book


# ---------------------------------------------------------------------------
# The strategies as they were.
# ---------------------------------------------------------------------------

_UNKNOWN = object()


class Plans:
    """Which active strategies covered a stock at a moment."""

    def __init__(self, strategies: Any, conn: Any, account: str) -> None:
        self._versions: dict[str, list[Any]] = {}
        for r in conn.execute("SELECT * FROM strategy_versions WHERE account=?"
                              " ORDER BY ts, id", (account,)):
            self._versions.setdefault(r["strategy_id"], []).append(r)
        self._broken: set[str] = set()
        errors: list[str] = []
        self._now = {d.id: d for d in strategies.load_all(status=None, errors=errors)}
        self._broken = {e.split(".yaml", 1)[0] for e in errors}
        self._parsed: dict[int, Any] = {}
        # A strategy whose first draft the owner approved at a known time did
        # not exist before it.
        self._born: dict[str, datetime] = {}
        for r in conn.execute(
                "SELECT strategy_id, resolved_ts, snapshot FROM pending_reviews WHERE account=?"
                " AND kind='strategy_revision' AND status='approved' ORDER BY id", (account,)):
            snap, at = _loads(r["snapshot"]), when(r["resolved_ts"])
            if isinstance(snap, dict) and snap.get("is_new") and at is not None:
                self._born.setdefault(r["strategy_id"], at)

    def _doc(self, row: Any) -> Any:
        from allpath_trade.strategy.loader import StrategyValidationError, parse_strategy_text

        key = int(row["id"])
        if key not in self._parsed:
            try:
                self._parsed[key] = parse_strategy_text(row["strategy_id"], row["content"])
            except (StrategyValidationError, ValueError):
                self._parsed[key] = None
        return self._parsed[key]

    @staticmethod
    def _text(doc: Any) -> tuple:
        """What a judge reads of a strategy; not the rules' spent/armed state."""
        return (doc.position.ticker.upper(), doc.status,
                tuple((r.id, r.condition, r.action) for r in doc.rules))

    def _at(self, sid: str, at: datetime) -> Any:
        """The strategy's text at `at`; None: it did not exist; _UNKNOWN."""
        rows = self._versions.get(sid, [])
        earlier = [r for r in rows if (when(r["ts"]) or at) <= at]
        if not earlier:
            born = self._born.get(sid)
            return None if born is not None and born > at else _UNKNOWN
        doc = self._doc(earlier[-1])
        if doc is None:
            return _UNKNOWN
        if earlier[-1] is rows[-1]:
            # The newest saved version should be the file of today. If it is
            # not, the file was edited or removed by hand at an unknown time.
            now = self._now.get(sid)
            if now is None or self._text(now) != self._text(doc):
                return _UNKNOWN
        return doc

    def _ever_covers(self, sid: str, ticker: str) -> bool:
        docs = [self._now.get(sid), *(self._doc(r) for r in self._versions.get(sid, []))]
        return sid in self._broken or any(
            d is None or d.position.ticker.upper() == ticker for d in docs[1:]) or (
            docs[0] is not None and docs[0].position.ticker.upper() == ticker)

    def at(self, ticker: str, at: datetime) -> PlansAt:
        from allpath_trade.strategy.model import StrategyStatus

        docs, complete = [], True
        for sid in sorted(set(self._versions) | set(self._now) | self._broken):
            if not self._ever_covers(sid, ticker):
                continue
            doc = self._at(sid, at)
            if doc is _UNKNOWN:
                complete = False
            elif (doc is not None and doc.status == StrategyStatus.ACTIVE
                  and doc.position.ticker.upper() == ticker):
                docs.append(doc)
        return PlansAt(tuple(docs), complete)

    def changes(self, ticker: str) -> list[datetime]:
        """When a strategy that ever covered the stock was written."""
        return [at for sid in set(self._versions) | set(self._born)
                if self._ever_covers(sid, ticker)
                for at in [*(when(r["ts"]) for r in self._versions.get(sid, [])),
                           self._born.get(sid)] if at is not None]

    def auto(self, sid: str, at: datetime) -> bool:
        """Whether the strategy may have run by itself then."""
        from allpath_trade.strategy.model import Authorization

        doc = self._at(sid, at)
        if doc is _UNKNOWN:
            now = self._now.get(sid)
            return now is None or now.authorization == Authorization.AUTO
        return doc is None or doc.authorization == Authorization.AUTO


def plans_now(strategies: Any, ticker: str) -> PlansAt | None:
    try:
        errors: list[str] = []
        docs = strategies.load_all(errors=errors)
    except Exception:  # noqa: BLE001 — unreadable strategies: not known
        return None
    return PlansAt(tuple(d for d in docs if d.position.ticker.upper() == ticker), not errors)


# ---------------------------------------------------------------------------
# The previous close.
# ---------------------------------------------------------------------------

class Closes:
    def __init__(self, data: Any, today: date) -> None:
        self._data, self._today = data, today
        self._bars: dict[str, dict[date, Any]] = {}

    def _by_day(self, ticker: str, day: date) -> dict[date, Any]:
        if ticker not in self._bars:
            self._bars[ticker] = {}
            days = max((self._today - day).days, LOOKBACK_DAYS) + 15
            read = getattr(self._data, "get_traded_bars", None) or self._data.get_bars
            try:
                for b in read(ticker, days):
                    self._bars[ticker][_bar_day(b.ts)] = b
            except Exception:  # noqa: BLE001 — no bars: the close is not known
                self._bars[ticker] = {}
        return self._bars[ticker]

    def before(self, ticker: str, day: date, price: Decimal) -> Decimal | None:
        """The close of the trading day before `day`, or None unless `price`
        was a real price on `day` by the same bars."""
        if self._data is None:
            return None
        bars = self._by_day(ticker, day)
        own = bars.get(day)
        if own is None or not all(math.isfinite(x) and x > 0 for x in (own.low, own.high)):
            return None
        if not Decimal(str(own.low)) * Decimal("0.99") <= price \
                <= Decimal(str(own.high)) * Decimal("1.01"):
            return None
        earlier = [d for d in bars if d < day]
        if not earlier or (day - max(earlier)).days > 5:
            return None
        close = bars[max(earlier)].close
        return Decimal(str(close)) if math.isfinite(close) and close > 0 else None


    def only_on(self, ticker: str, day: date, price: Decimal) -> bool:
        """`price` traded on `day` and on none of the three trading days
        before it."""
        if self._data is None:
            return False
        bars = self._by_day(ticker, day)
        own, earlier = bars.get(day), sorted(d for d in bars if d < day)[-3:]
        if own is None or len(earlier) < 3 or (day - earlier[0]).days > 8 or not all(
                math.isfinite(x) for d in (day, *earlier) for x in (bars[d].low, bars[d].high)):
            return False
        p = float(price)
        return own.low <= p <= own.high and not any(
            bars[d].low * 0.99 <= p <= bars[d].high * 1.01 for d in earlier)


def _bar_day(ts: datetime) -> date:
    """A daily bar stamped at midnight (naive or UTC) names its own day."""
    if ts.tzinfo is None or (ts.utcoffset() == timedelta(0) and ts.hour == ts.minute == 0):
        return ts.date()
    return et_day(ts)


# ---------------------------------------------------------------------------
# The owner's fills.
# ---------------------------------------------------------------------------

@dataclass
class History:
    fills: list[Fill]                 # everyone's, oldest first
    book: _Book
    plans: Plans
    stops: list[dict]                 # stop cards that asked the owner
    replaced: list[tuple[Fill, str]]  # another record of a trade, and the ref that stands for it
    closes: Closes


def _is_ledger(broker: Any) -> bool:
    from allpath_trade.broker.shadow import ShadowLedger

    return isinstance(broker, ShadowLedger)


def _who(review: Any, plans: Plans) -> str:
    if review["resolved_by"] == "agent":
        return "agent"
    if review["source"] == "sentinel" and str(review["rule_type"]) == "soft" \
            and review["resolved_by"] is None \
            and plans.auto(review["strategy_id"], when(review["ts"]) or datetime.now(UTC)):
        # The agent may decide soft rules of an `auto` strategy, and before
        # this feature nothing recorded that it did.
        return "unknown"
    return "owner"


def history(*, conn: Any, account: str, broker: Any, strategies: Any, data: Any = None,
            now: datetime | None = None) -> History:
    plans = Plans(strategies, conn, account)
    rows = list(conn.execute(
        "SELECT * FROM trades WHERE account=? AND side IN ('buy', 'sell')"
        " AND status NOT IN ('rejected', 'error') ORDER BY id", (account,)))
    rows = [r for r in rows if is_stock(r["ticker"]) and (dec(r["filled_qty"]) or 0) > 0]
    reviews = list(conn.execute(
        "SELECT * FROM pending_reviews WHERE account=? AND kind IN ('order', 'shadow_edit')"
        " ORDER BY id", (account,)))
    orders: dict[int, Any] = {}
    if ledger := _is_ledger(broker):
        book, orders = _ledger_book(broker)
    else:
        book = _journal_book(rows, broker)

    by_order: dict[str, Any] = {}
    for r in reviews:
        done = _loads(r["execution_result"])
        order = done.get("order") if isinstance(done, dict) else None
        if r["kind"] == "order" and isinstance(order, dict) and order.get("id"):
            by_order[str(order["id"])] = r

    fills: list[Fill] = []
    for r in rows:
        at = when(r["filled_at"] or r["ts"])
        qty = dec(r["filled_qty"])
        if at is None or qty is None:
            continue
        oid = str(r["broker_order_id"] or "")
        price, key = dec(r["filled_avg_price"]), int(r["id"])
        if ledger:
            row = orders.get(int(oid)) if oid.isdigit() else None
            if row is None or str(row["ticker"]).upper() != str(r["ticker"]).upper():
                continue
            price, key = dec(row["fill_price"]), int(oid)
        f = Fill(f"trade:{int(r['id'])}", at, str(r["ticker"]).upper(), r["side"], qty, price,
                 "unknown", key, decided=when(r["ts"]))
        review = by_order.get(oid) if oid else None
        if review is not None:
            f.by = _who(review, plans)
            if review["rule_id"]:
                f.rule = (review["strategy_id"], review["rule_id"])
                f.rule_text = (review["condition"], review["action"])
                f.snapshot = _loads(review["snapshot"]) or {}
        elif r["strategy_id"]:
            f.by = "auto"
            if m := _RULE_REASON.match(str(r["reason"] or "")):
                f.rule, f.rule_text = (m.group(1), m.group(2)), (m.group(3), m.group(4))
        else:
            f.by = "owner"
        fills.append(f)
    replaced: list[tuple[Fill, str]] = []
    closes = Closes(data, et_day(now or datetime.now(UTC)))
    if ledger:
        told = _told(conn, account, reviews)
        fills, replaced = _with_real_fills(fills, reviews, orders, told, closes)
    fills.sort(key=lambda f: f.at)
    return History(fills, book, plans, _stop_cards(reviews, plans, fills), replaced, closes)


def _told(conn: Any, account: str, reviews: list[Any]) -> set[tuple[str, str, date]]:
    """`(stock, side, New York day)` of every pre-trade check and order card."""
    out = set()
    for r in conn.execute("SELECT ts, ticker, side FROM trade_consults WHERE account=?",
                          (account,)):
        if at := when(r["ts"]):
            out.add((str(r["ticker"]).upper(), str(r["side"]).lower(), et_day(at)))
    for r in reviews:
        intent = _loads(r["intent"]) if r["kind"] == "order" else None
        if isinstance(intent, dict) and (at := when(r["ts"])):
            out.add((str(r["ticker"]).upper(), str(intent.get("side") or "").lower(),
                     et_day(at)))
    return out


def _reported_day(args: dict, reported: datetime, price: Decimal, fills: list[Fill],
                  told: set, closes: Closes) -> date | None:
    """The New York day of a reported trade, None when nothing shows it. What
    the owner said counts; else the day they reported it, if a check or an
    order card for it is from that day, or the price traded only that day."""
    try:
        return date.fromisoformat(str(args["trade_date"]))
    except (KeyError, ValueError):
        pass
    local, day = reported.astimezone(ET), et_day(reported)
    ticker, side = str(args["ticker"]).upper(), args["side"]
    if local.weekday() >= 5 or local.time() < OPEN:
        return None  # nothing traded yet that day: it was an earlier one
    if (ticker, side, day) in told or any(
            f.ticker == ticker and f.side == side and et_day(f.at) == day for f in fills):
        return day
    return day if closes.only_on(ticker, day, price) else None


def _real_fills(fills: list[Fill], reviews: list[Any], orders: dict[int, Any], told: set,
                closes: Closes) -> list[Fill]:
    """The trades the owner reported and confirmed."""
    used: set[int] = set()
    out = []
    for r in reviews:
        snap = _loads(r["snapshot"])
        if r["kind"] != "shadow_edit" or r["status"] != "approved" \
                or not isinstance(snap, dict) or snap.get("op") != "real_fill":
            continue
        if (_loads(r["execution_result"]) or {}).get("applied") is not True:
            continue
        args, confirmed = snap.get("args") or {}, when(r["resolved_ts"])
        reported = when(r["ts"])
        ticker, side = str(args.get("ticker") or "").upper(), str(args.get("side") or "")
        qty, price = dec(args.get("qty")), dec(args.get("price"))
        if confirmed is None or reported is None or qty is None or price is None \
                or side not in ("buy", "sell") or not is_stock(ticker):
            continue
        key = None
        for oid, row in sorted(orders.items()):
            booked = when(row["ts"])
            if oid not in used and row["note"] == _REAL and row["side"] == side \
                    and str(row["ticker"]).upper() == ticker and dec(row["qty"]) == qty \
                    and booked is not None and booked >= confirmed:
                key = oid
                used.add(oid)
                price = dec(row["fill_price"]) or price
                break
        day = _reported_day(args, reported, price, fills, told, closes)
        at = reported if day in (None, et_day(reported)) else datetime.combine(
            day, time(12), tzinfo=ET).astimezone(UTC)
        out.append(Fill(f"review:{int(r['id'])}", at, ticker, side, qty, price, "owner", key,
                        reported=reported, day=day,
                        own_keys=frozenset(() if key is None else (key,))))
    return out


def _with_real_fills(fills: list[Fill], reviews: list[Any], orders: dict[int, Any], told: set,
                     closes: Closes) -> tuple[list[Fill], list[tuple[Fill, str]]]:
    """Add the trades the owner reported. One that answers an order already
    listed (same stock and side, within _ANSWER_DAYS either way) stands for
    it, at the owner's price. Orders of about its size are matched first;
    then, because it is not clear they are two trades, any order not yet
    answered in full. Two reports of one order are parts of one trade.
    `(all fills, the records another one now stands for)`."""
    reals = _real_fills(fills, reviews, orders, told, closes)
    left = {f.ref: f.qty for f in fills}
    answers: dict[str, list[Fill]] = {}

    def slack(card: Fill) -> Decimal:
        return max(card.qty * _SAME_SIZE, Decimal(1))

    waiting = list(reals)
    for same_size in (True, False):
        for real in list(waiting):
            near = [f for f in fills if f.ticker == real.ticker and f.side == real.side
                    and abs((et_day(f.at) - et_day(real.at)).days) <= _ANSWER_DAYS
                    and (f.ref not in answers or left[f.ref] > f.qty * _SAME_SIZE)
                    and (not same_size or abs(left[f.ref] - real.qty) <= slack(f))]
            if near:
                card = min(near, key=lambda f: (abs(left[f.ref] - real.qty) > slack(f),
                                                abs(f.at - real.at)))
                answers.setdefault(card.ref, []).append(real)
                left[card.ref] -= real.qty
                waiting.remove(real)
    replaced: list[tuple[Fill, str]] = []
    out = list(waiting)
    for card in fills:
        parts = answers.get(card.ref)
        if not parts:
            out.append(card)
            continue
        fill = next((p for p in parts if p.day is not None), parts[0])
        if card.by == "auto":
            fill.by = "auto"  # the rule's own order, reported by hand
        fill.rule, fill.rule_text, fill.snapshot = card.rule, card.rule_text, card.snapshot
        fill.own_keys = frozenset(k for p in parts for k in p.own_keys) | {card.book_key}
        out.append(fill)
        replaced += [(f, fill.ref) for f in (card, *parts) if f is not fill]
    return out, replaced


def _placed(raw: Any) -> bool:
    """Whether an approved card's order was taken: not refused by the safety
    limits, and no error."""
    done = _loads(raw)
    if not isinstance(done, dict) or done.get("submitted") is not True:
        return False
    order = done.get("order")
    return isinstance(order, dict) and order.get("status") not in (
        "rejected", "canceled", "expired", "error")


def _stop_cards(reviews: list[Any], plans: Plans, fills: list[Fill]) -> list[dict]:
    out = []
    for r in reviews:
        if r["kind"] != "order" or r["source"] != "sentinel" or not is_stock(r["ticker"]) \
                or r["status"] not in ("approved", "rejected"):
            continue
        asked, answered = when(r["ts"]), when(r["resolved_ts"])
        if asked is None or _who(r, plans) != "owner":
            continue
        answered = answered or asked
        week = timedelta(days=_ANSWER_DAYS)
        # A sale they had made already and told us about after the card came
        # up is an answer to it too, whichever day it is dated.
        sold = any(f.side == "sell" and f.ticker == str(r["ticker"]).upper()
                   and (asked <= f.at <= answered + timedelta(days=1)
                        or (f.reported is not None and asked <= f.reported <= answered + week
                            and f.at >= asked - week))
                   for f in fills)
        out.append({"ref": f"review:{int(r['id'])}", "at": answered, "asked": asked,
                    "ticker": str(r["ticker"]).upper(), "status": r["status"],
                    "condition": r["condition"], "action": r["action"],
                    "strategy": r["strategy_id"], "rule": r["rule_id"], "sold_anyway": sold,
                    "placed": _placed(r["execution_result"])})
    return out


# ---------------------------------------------------------------------------
# Moments.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Moment:
    habit: str
    ref: str
    at: datetime
    ticker: str
    verdict: Verdict | None        # None: not known; NOT_A_MOMENT: known, none
    instead: str = ""              # none, because this ref stands for the same moment


def stop_out(fills: list[Fill], ticker: str, at: datetime) -> StopOut | None:
    """The last time a stop rule sold all of `ticker` before `at`."""
    earlier = [f for f in fills if f.ticker == ticker and f.at < at]
    last = next((f for f in reversed(earlier) if f.side == "sell" and f.rule is not None
                 and habits.is_stop(*f.rule_text, whole=True)), None)
    if last is None:
        return None
    return StopOut(None if last.undated else et_day(last.at), last.rule[0], last.rule[1],
                   bought_since=any(f.side == "buy" and f.at > last.at for f in earlier))


def _trade(f: Fill, h: History, *, need_close: bool) -> Trade:
    day = et_day(f.at)
    decided = f.decided or f.at
    if et_day(decided) != day or (f.at - decided > timedelta(minutes=30)):
        need_close = False  # placed earlier than it filled: they did not see this price
    held = h.book.held(f.book_key)
    weight = dec(f.snapshot.get("position_weight")) if f.snapshot else None
    return Trade(
        ticker=f.ticker, side=f.side, day=day, price=f.price, held=held,
        previous_close=(h.closes.before(f.ticker, day, f.price)
                        if need_close and f.price else None),
        plans=h.plans.at(f.ticker, min(decided, f.at)), stop_out=stop_out(h.fills, f.ticker, f.at),
        from_rule=f.rule, weight=weight)


def _back(day: date, trading_days: int) -> date:
    while trading_days:
        day -= timedelta(days=1)
        trading_days -= day.weekday() < 5
    return day


def _judge(code: str, f: Fill, h: History) -> Verdict | None:
    if f.reported is None:
        return habits.JUDGES[code](_trade(f, h, need_close=code == "chase"))
    # A trade the owner told us about: its hour is not known, and maybe not
    # its day.
    trade = _trade(f, h, need_close=code == "chase" and f.day is not None)
    if code in ("chase", "quick_rebuy"):
        if f.day is None or (code == "quick_rebuy" and trade.stop_out is not None
                             and trade.stop_out.day == f.day):
            return None
        return habits.JUDGES[code](trade)
    first = f.day or _back(et_day(f.reported), _UNKNOWN_DAYS)
    start = datetime.combine(first, time(), tzinfo=ET).astimezone(UTC)
    end = f.reported if f.day in (None, et_day(f.reported)) else start + timedelta(days=1)
    changes = h.plans.changes(f.ticker) + [
        e[0] for e in h.book.line.get(f.ticker, []) if e[0] is not None and e[1] not in f.own_keys]
    times = {start, end} | {t for c in changes if start < c <= end
                            for t in (c, c - _MOMENT_BEFORE)}
    found = []
    for t in sorted(times, reverse=True):
        held = h.book.held_at(f.ticker, t, f.own_keys)
        found.append(habits.JUDGES[code](
            replace(trade, held=held, plans=h.plans.at(f.ticker, t))))
        if found[-1] is None or found[-1] != found[0]:
            return None
    verdict = found[0]
    if verdict.outcome and f.day is None:
        return Verdict(verdict.outcome, {**verdict.facts, "reported": "1"})
    return verdict


def moments(h: History, *, now: datetime, since: datetime,
            known_close: dict[str, str] | None = None) -> list[Moment]:
    """Every moment of every habit from `since` on, with those that turned
    out to be none (so a stored one can be taken back). `known_close`:
    `{ref: price}` of `chase` events already stored at that price; their
    prices are not fetched again."""
    known_close = known_close or {}
    out: list[Moment] = []
    groups: dict[tuple, list[Fill]] = {}
    for f in h.fills:
        if f.by == "owner" and f.at >= since:
            groups.setdefault((f.ticker, f.side, et_day(f.at)), []).append(f)
    for (ticker, side, _day), group in groups.items():
        for code in habits.BUY_CODES if side == "buy" else habits.SELL_CODES:
            if code == "chase" and (et_day(now) - et_day(group[0].at)).days > 3 and any(
                    f.price is not None and known_close.get(f.ref) == habits._n(f.price)
                    for f in group):
                continue
            found = []
            for f in group:
                found.append((f, _judge(code, f, h)))
            out.extend(_one_per_day(code, ticker, found))
    out.extend(Moment(code, f.ref, f.at, f.ticker, NOT_A_MOMENT, instead=ref)
               for f, ref in h.replaced for code in habits.JUDGES)
    out.extend(_stop_moments(h, since))
    return out


def _one_per_day(code: str, ticker: str,
                 found: list[tuple[Fill, Verdict | None]]) -> list[Moment]:
    """Several buys of one stock on one day are one moment: the first slip,
    else the first one kept. The others are none."""
    real = [(f, v) for f, v in found if v is not None and v is not NOT_A_MOMENT]
    pick = next((x for x in real if x[1].outcome == habits.SLIPPED), real[0] if real else None)
    if any(v is None for _f, v in found) and pick and pick[1].outcome == habits.KEPT:
        pick = None  # the one that cannot be read might have been the slip
        found = [(f, None) for f, _v in found]
    return [Moment(code, f.ref, f.at, ticker,
                   v if v is None or (pick and f is pick[0]) else NOT_A_MOMENT,
                   instead=pick[0].ref if pick and f is not pick[0] else "")
            for f, v in found]


def _stop_moments(h: History, since: datetime) -> list[Moment]:
    """A stop that fires again and again on one day asked one question."""
    days: dict[tuple, list[tuple[dict, Verdict | None]]] = {}
    for s in h.stops:
        if s["at"] < since:
            continue
        verdict = habits.judge_skip_stop(
            condition=s["condition"], action=s["action"], status=s["status"],
            sold_anyway=s["sold_anyway"], placed=s["placed"], strategy_id=s["strategy"])
        days.setdefault((s["strategy"], s["rule"], et_day(s["asked"])), []).append((s, verdict))
    out = []
    for cards in days.values():
        real = [(s, v) for s, v in cards if v is not None and v is not NOT_A_MOMENT]
        pick = next((x for x in real if x[1].outcome == habits.KEPT), real[0] if real else None)
        unclear = any(v is None for _s, v in cards) and not (
            pick and pick[1].outcome == habits.KEPT)
        for s, v in cards:
            verdict = None if unclear else v if pick and s is pick[0] else NOT_A_MOMENT
            out.append(Moment("skip_stop", s["ref"], s["at"], s["ticker"], verdict,
                              instead=pick[0]["ref"] if pick and s is not pick[0] else ""))
    return out


# ---------------------------------------------------------------------------
# A trade the owner is about to make.
# ---------------------------------------------------------------------------

def live_trade(*, conn: Any, account: str, broker: Any, strategies: Any, data: Any,
               ticker: str, side: str, price: Any = None,
               rule: tuple[str, str] | None = None, now: datetime | None = None) -> Trade:
    """The same facts for a trade not made yet."""
    now = now or datetime.now(UTC)
    ticker = ticker.strip().upper()
    day = et_day(now)
    own = dec(price)
    quote = close = None
    try:
        q = data.get_quote(ticker)
        quote, close = dec(q.price), dec(q.previous_close)
    except Exception:  # noqa: BLE001 — no quote: the close is not known
        quote = close = None
    at_price = own if own and own > 0 else quote
    if at_price is None or quote is None or abs(at_price - quote) / quote > Decimal("0.25"):
        close = None  # a price far from the market is likely a typing slip
    if not is_us_market_open(now):
        close = None  # it would fill on another day, against another close
    h = history(conn=conn, account=account, broker=broker, strategies=strategies)
    held = weight = None
    try:
        p = next((p for p in broker.get_positions() if p.ticker.upper() == ticker), None)
        qty = dec(p.qty) if p is not None else Decimal(0)
        today = sum((f.qty for f in h.fills if f.ticker == ticker and f.side == "buy"
                     and et_day(f.at) == day), Decimal(0))
        unknown = _is_ledger(broker) and ticker in broker.cost_unknown_tickers()
        held = Held(qty, dec(p.avg_entry_price) if p is not None and not unknown else None,
                    max(qty - today, Decimal(0)))
        equity = dec(broker.get_account().equity)
        if equity:
            weight = (dec(p.market_value) if p is not None else Decimal(0)) / equity
    except Exception:  # noqa: BLE001 — the position is not known
        held = weight = None
    return Trade(ticker=ticker, side=side, day=day, price=at_price, previous_close=close,
                 held=held, plans=plans_now(strategies, ticker),
                 stop_out=stop_out(h.fills, ticker, now), from_rule=rule, weight=weight)

