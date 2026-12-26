"""A made-up account whose decisions sit at chosen past times (HABITS tests
and the 12-week walk). Rows are written the way the app writes them: an
approved order leaves a review, a journal row and a ledger row; a reported
real trade leaves a review and a ledger row. Invented tickers and prices."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace

from allpath_trade.broker.shadow import ShadowLedger
from allpath_trade.data.base import Bar, DataSource, Quote
from allpath_trade.habit_facts import history, moments
from allpath_trade.market_hours import ET
from allpath_trade.store.db import connect
from allpath_trade.store.reviews import ReviewQueue
from allpath_trade.strategy.store import StrategyStore

NOW = datetime(2026, 11, 20, 20, 0, tzinfo=UTC)  # a Friday, 15:00 in New York

PLAN = """
name: "{ticker} plan"
status: {status}
authorization: {auth}
thesis: "Own it while orders grow."
horizon: long
position: {{ticker: {ticker}, target_weight: 10%, max_weight: 30%}}
rules:
  - {{id: stop, type: hard, condition: "{stop}", action: "sell all"}}
  - {{id: dip, type: soft, condition: "{dip}", action: "buy $500"}}
  - {{id: take, type: hard, condition: "price > {target}", action: "sell 50%"}}
review: {{cadence: daily, invalidation: "Two weak quarters"}}
"""


def plan(ticker="AAAA", *, status="active", auth="confirm", stop="price < 80",
         dip="price < 92", target="140") -> str:
    return PLAN.format(ticker=ticker, status=status, auth=auth, stop=stop, dip=dip,
                       target=target)


def et(day: date, hour: int = 11, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=ET).astimezone(UTC)


class Data(DataSource):
    """Flat at 100 unless told otherwise; every day trades from 40 to 250."""

    def __init__(self) -> None:
        self.closes: dict[tuple[str, date], float] = {}
        self.ranges: dict[tuple[str, date], tuple[float, float]] = {}
        self.quotes: dict[str, tuple[str, str | None]] = {}
        self.today = NOW.astimezone(ET).date()
        self.broken = False
        self.calls = 0

    def get_quote(self, ticker):
        price, close = self.quotes.get(ticker, ("100", "100"))
        return Quote(ticker=ticker, price=Decimal(price), as_of=NOW,
                     previous_close=Decimal(close) if close else None)

    def get_bars(self, ticker, days=365):
        self.calls += 1
        if self.broken:
            raise RuntimeError("no data")
        out = []
        for i in range(days, -1, -1):
            d = self.today - timedelta(days=i)
            if d.weekday() >= 5:
                continue
            low, high = self.ranges.get((ticker, d), (40, 250))
            close = self.closes.get((ticker, d), 100.0)
            out.append(Bar(ts=datetime.combine(d, time(), tzinfo=ET), open=close, high=high,
                           low=low, close=close, volume=1))
        return out


class World:
    def __init__(self, tmp_path, account="shadow", conn=None) -> None:
        self.account = account
        self.conn = conn or connect(tmp_path / "db.sqlite")
        self.data = Data()
        self.ledger = ShadowLedger(self.conn, self.data)
        self.dir = tmp_path / f"strategies-{account}"
        self.dir.mkdir(exist_ok=True)
        self.strategies = StrategyStore(self.dir, self.conn, account=account)
        self.queue = ReviewQueue(self.conn, executor=None, account=account)
        self.queue.habits = True

    @property
    def bundle(self):
        return SimpleNamespace(conn=self.conn, account=self.account, broker=self.ledger,
                               strategies=self.strategies, queue=self.queue, data=self.data)

    # -- strategies ----------------------------------------------------------

    def strategy(self, sid: str, text: str, at: datetime | None = None, *, file=True) -> None:
        """Save a version of a strategy as of `at` (long ago by default)."""
        at = at or NOW - timedelta(days=400)
        n = self.conn.execute("SELECT COUNT(*) FROM strategy_versions WHERE account=? AND"
                              " strategy_id=?", (self.account, sid)).fetchone()[0]
        self.conn.execute("INSERT INTO strategy_versions (account, strategy_id, version, ts,"
                          " content) VALUES (?, ?, ?, ?, ?)",
                          (self.account, sid, n + 1, at.isoformat(), text))
        if file:
            (self.dir / f"{sid}.yaml").write_text(text)
        self.conn.commit()

    # -- the ledger ----------------------------------------------------------

    def _ledger(self, at, ticker, side, qty, price, note="") -> int:
        qty, price = Decimal(str(qty)), Decimal(str(price))
        oid = self.conn.execute(
            "INSERT INTO shadow_orders (ts, ticker, side, qty, status, fill_price, filled_at,"
            " note) VALUES (?, ?, ?, ?, 'filled', ?, ?, ?)",
            (at.isoformat(), ticker, side, str(qty), str(price), at.isoformat(), note)).lastrowid
        row = self.conn.execute("SELECT * FROM shadow_positions WHERE ticker=?",
                                (ticker,)).fetchone()
        have = Decimal(row["qty"]) if row else Decimal(0)
        avg = Decimal(row["avg_cost"]) if row else Decimal(0)
        left = have + qty if side == "buy" else have - qty
        if side == "buy":
            avg = (have * avg + qty * price) / left
        self.conn.execute("DELETE FROM shadow_positions WHERE ticker=?", (ticker,))
        if left > 0:
            self.conn.execute("INSERT INTO shadow_positions (ticker, qty, avg_cost, updated_ts)"
                              " VALUES (?, ?, ?, ?)", (ticker, str(left), str(avg),
                                                       at.isoformat()))
        self.conn.commit()
        return int(oid)

    def _trade(self, at, ticker, side, qty, price, oid, strategy_id="", reason="chat",
               status="filled", placed=None) -> int:
        return int(self.conn.execute(
            "INSERT INTO trades (account, ts, ticker, side, qty, status, reason, strategy_id,"
            " broker_order_id, filled_qty, filled_avg_price, filled_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.account, (placed or at).isoformat(), ticker, side, str(qty), status, reason,
             strategy_id, str(oid), str(qty), str(price), at.isoformat())).lastrowid)

    def review(self, asked, ticker, *, sid="", rule="", rule_type="chat", condition="",
               action="", status="approved", answered=None, by="owner", kind="order",
               source="chat", snapshot=None, result=None) -> int:
        rid = self.conn.execute(
            "INSERT INTO pending_reviews (account, ts, strategy_id, rule_id, ticker, rule_type,"
            " condition, action, snapshot, status, resolved_ts, execution_result, kind, source,"
            " resolved_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.account, asked.isoformat(), sid, rule, ticker, rule_type, condition, action,
             json.dumps(snapshot or {}), status,
             (answered or asked).isoformat() if status != "pending" else None,
             json.dumps(result) if result else None, kind, source, by)).lastrowid
        self.conn.commit()
        return int(rid)

    # -- what the owner (or a rule) did --------------------------------------

    def order(self, at, ticker, side, qty, price, *, by="owner", sid="", rule="", rule_type="hard",
              condition="", action="", placed=None) -> str:
        """An order card approved and filled: `trade:<id>`."""
        oid = self._ledger(at, ticker, side, qty, price)
        self.review(at, ticker, sid=sid, rule=rule, rule_type=rule_type if rule else "chat",
                    condition=condition, action=action, by=by,
                    source="sentinel" if rule else "chat",
                    result={"submitted": True, "order": {"id": str(oid), "status": "filled"}})
        n = self._trade(at, ticker, side, qty, price, oid, sid, placed=placed)
        self.conn.commit()
        return f"trade:{n}"

    def auto(self, at, ticker, side, qty, price, *, sid, rule="dip", condition="price < 92",
             action="buy $500") -> str:
        """An order an `auto` rule placed by itself: no review."""
        oid = self._ledger(at, ticker, side, qty, price)
        n = self._trade(at, ticker, side, qty, price, oid, sid,
                        reason=f"strategy {sid} rule {rule}: {condition} -> {action}")
        self.conn.commit()
        return f"trade:{n}"

    def consult(self, at, ticker, side) -> None:
        """The pre-trade check the owner asked for."""
        self.conn.execute("INSERT INTO trade_consults (ts, account, ticker, side, floor)"
                          " VALUES (?, ?, ?, ?, 'go')", (at.isoformat(), self.account, ticker,
                                                         side))
        self.conn.commit()

    def real(self, at, ticker, side, qty, price, *, book=True, day=None) -> str:
        """A real trade the owner reported and confirmed: `review:<id>`.
        `day`: the trade date they gave."""
        rid = self.review(at - timedelta(minutes=2), ticker, answered=at, kind="shadow_edit",
                          snapshot={"op": "real_fill", "args": {
                              "ticker": ticker, "side": side, "qty": str(qty),
                              "price": str(price),
                              **({"trade_date": day.isoformat()} if day else {})}},
                          result={"applied": True})
        if book:
            self._ledger(at, ticker, side, qty, price, note="real fill reported by the owner")
        return f"review:{rid}"

    # -- what code finds -----------------------------------------------------

    def found(self, habit=None, now=NOW, days=90, **kw):
        h = history(conn=self.conn, account=self.account, broker=self.ledger,
                    strategies=self.strategies, data=self.data, now=now)
        out = [m for m in moments(h, now=now, since=now - timedelta(days=days),
                                  **kw) if m.verdict is not None and m.verdict.outcome]
        return [m for m in out if habit in (None, m.habit)]

    def outcomes(self, habit, **kw):
        return [(m.ref, m.verdict.outcome) for m in self.found(habit, **kw)]
