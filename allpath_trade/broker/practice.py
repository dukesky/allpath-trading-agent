"""Practice account: a built-in simulated broker that needs no account
anywhere (V2 track C).

A new user can try the whole product with one model key: this broker takes
the place of Alpaca in the `paper` account slot when `PRACTICE_MODE` is on.
It is `ShadowLedger`'s bookkeeping, unchanged, on its own SQLite file next
to the main database (`<db>-practice.db`), so the practice book and the
shadow ledger can never share a row. An order "fills" at once at the latest
quote from the app's market-data source (Yahoo Finance: free, no key, may be
delayed). Nothing is ever sent to a broker and no real money is involved.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from allpath_trade.broker.shadow import ShadowLedger
from allpath_trade.data.base import DataSource
from allpath_trade.store.db import LockedConnection, connect

DEFAULT_PRACTICE_CASH = Decimal(100000)
MIN_PRACTICE_CASH = Decimal(100)
MAX_PRACTICE_CASH = Decimal(10000000)
# What the wizard offers. The user can type any other amount in range.
CASH_CHOICES = (Decimal(10000), Decimal(25000), Decimal(100000))


# One connection per practice file for the life of the process: the web
# app rebuilds its components on every settings save, and each rebuild must
# reuse the open book instead of opening the file again.
_CONNECTIONS: dict[str, LockedConnection] = {}


def practice_db_path(db_path: Path | str) -> Path | str:
    if str(db_path) == ":memory:":
        return ":memory:"
    path = Path(db_path)
    return path.with_name(f"{path.stem}-practice{path.suffix or '.db'}")


def _connection(db_path: Path | str) -> LockedConnection:
    target = practice_db_path(db_path)
    if target == ":memory:":
        return connect(target)
    key = str(Path(target).resolve())
    conn = _CONNECTIONS.get(key)
    if conn is None or not Path(key).exists():
        conn = _CONNECTIONS[key] = connect(target)
    return conn


def parse_practice_cash(raw: str) -> Decimal:
    """A typed amount ("25,000", "$10000") as a Decimal in range, or
    ValueError with a sentence the wizard can show as it is."""
    text = (raw or "").replace(",", "").replace("$", "").strip()
    try:
        amount = Decimal(text)
    except ArithmeticError as exc:
        raise ValueError("Enter the practice cash as a number, for example 25000.") from exc
    if not amount.is_finite() or not MIN_PRACTICE_CASH <= amount <= MAX_PRACTICE_CASH:
        raise ValueError(
            f"Practice cash must be between ${MIN_PRACTICE_CASH:,.0f} and "
            f"${MAX_PRACTICE_CASH:,.0f}.")
    return amount.quantize(Decimal("0.01"))


_CENT = Decimal("0.01")


class _RoundedQuotes(DataSource):
    """The app's data source with prices rounded to the cent (four places
    under $1), so a practice fill reads $452.15 and not the float tail a
    free quote feed carries."""

    def __init__(self, inner: DataSource) -> None:
        self._inner = inner

    def get_quote(self, ticker: str):
        quote = self._inner.get_quote(ticker)
        places = Decimal("0.01") if quote.price >= 1 else Decimal("0.0001")
        return quote.model_copy(update={"price": quote.price.quantize(places)})

    def get_bars(self, ticker: str, days: int):
        return self._inner.get_bars(ticker, days)


class PracticeBroker(ShadowLedger):
    """`ShadowLedger` in the paper slot: simulated fills, virtual cash."""

    name = "practice"
    is_paper = True

    def __init__(self, conn: LockedConnection, data: DataSource) -> None:
        super().__init__(conn, _RoundedQuotes(data))

    @classmethod
    def open(cls, db_path: Path | str, data: DataSource,
             starting_cash: Decimal = DEFAULT_PRACTICE_CASH) -> PracticeBroker:
        """The practice book beside `db_path`, funded with `starting_cash`
        the first time it is opened and left alone after that."""
        broker = cls(_connection(db_path), data)
        if not broker.is_funded():
            broker.fund(starting_cash)
        return broker

    def _set_cash_raw(self, cash: Decimal, now: datetime) -> None:
        # Cash in whole cents: a dollar-amount order buys a share count
        # rounded to six places, which otherwise leaves a tail like
        # 23999.99994440 on the balance.
        super()._set_cash_raw(cash.quantize(Decimal("0.01")), now)

    # Equity and position values in whole cents, as a broker states them.
    # A dollar-amount buy gets a 6-place share count, so qty x price is a
    # hair off the dollars spent (5.921364 x $337.76 = $1,999.9999), while
    # cash is kept in cents: unrounded, a $100,000 book read as
    # $99,999.9999 right after a buy at the current price, and a "10% of
    # equity" limit came out as $9,999.99999. Rounded here, it reads
    # $100,000.00 again. The ledger itself is unchanged.

    def get_account(self):
        account = super().get_account()
        return account.model_copy(update={"equity": account.equity.quantize(_CENT)})

    def get_positions(self):
        return [p.model_copy(update={"market_value": p.market_value.quantize(_CENT),
                                     "unrealized_pl": p.unrealized_pl.quantize(_CENT)})
                for p in super().get_positions()]

    def is_funded(self) -> bool:
        row = self._conn.execute("SELECT 1 FROM shadow_cash WHERE id = 1").fetchone()
        return row is not None

    def fund(self, amount: Decimal) -> None:
        self.set_cash(amount)

    def is_untouched(self) -> bool:
        """True while nothing has been bought or sold yet, so the starting
        cash can still be changed without losing anything."""
        if self._conn.execute("SELECT 1 FROM shadow_positions LIMIT 1").fetchone():
            return False
        row = self._conn.execute(
            "SELECT 1 FROM shadow_orders WHERE side IN ('buy', 'sell') LIMIT 1").fetchone()
        return row is None

    def bought_today(self, now: datetime | None = None) -> dict[str, tuple[Decimal, Decimal]]:
        """Shares bought today (US/Eastern calendar day) per ticker, with
        what they cost: `{ticker: (qty, cost)}`. Today's P/L of those
        shares counts from their purchase price, not yesterday's close."""
        from allpath_trade.market_hours import ET

        today = (now or datetime.now(UTC)).astimezone(ET).date()
        out: dict[str, tuple[Decimal, Decimal]] = {}
        for row in self._conn.execute(
                "SELECT ticker, qty, fill_price, filled_at FROM shadow_orders"
                " WHERE side = 'buy' AND status = 'filled' AND filled_at IS NOT NULL"
                " ORDER BY id DESC LIMIT 500"):
            try:
                at = datetime.fromisoformat(row["filled_at"])
                at = at if at.tzinfo else at.replace(tzinfo=UTC)
                if at.astimezone(ET).date() != today:
                    continue
                qty, price = Decimal(row["qty"]), Decimal(row["fill_price"])
            except (TypeError, ValueError, ArithmeticError):
                continue
            q, cost = out.get(row["ticker"], (Decimal(0), Decimal(0)))
            out[row["ticker"]] = (q + qty, cost + qty * price)
        return out

    def reset(self, amount: Decimal) -> None:
        """Start over: no positions, `amount` in cash. The order history is
        kept and one audit row records the reset."""
        now = datetime.now(UTC)
        with self._conn.transaction():
            self._conn.execute("DELETE FROM shadow_positions")
            self._conn.execute("DELETE FROM shadow_option_positions")
            self._conn.execute("DELETE FROM shadow_equity_daily")
            self._set_cash_raw(amount, now)
            self._audit(now, "", f"practice account reset: cash {amount}")


def day_change(qty: Decimal, price: Decimal, previous_close: Decimal,
               bought: tuple[Decimal, Decimal] | None) -> Decimal:
    """Today's change of a practice position: shares held since before
    today move from the previous close, shares bought today from what they
    cost. `bought` is `PracticeBroker.bought_today()[ticker]` (or None).
    When more was bought today than is held now (some sold again), the
    held shares count as today's buys first, at their average cost."""
    if not bought or bought[0] <= 0:
        return qty * (price - previous_close)
    b_qty, b_cost = bought
    today_qty = min(b_qty, qty)
    avg = b_cost / b_qty
    return (qty - today_qty) * (price - previous_close) + today_qty * (price - avg)
