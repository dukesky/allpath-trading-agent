from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from allpath_trade.broker.base import (
    Account,
    Broker,
    Order,
    OrderIntent,
    OrderSide,
    OrderStatus,
    Position,
    parse_occ_symbol,
)
from allpath_trade.data.base import DataSource
from allpath_trade.scheduler import today_et_date
from allpath_trade.store.db import LockedConnection

# Fractional-share and weighted-average-cost precision. Both a notional
# order's derived quantity (notional / price) and a weighted-average
# avg_cost ((old_qty*old_avg + new_qty*price) / total_qty) can produce a
# repeating decimal -- Decimal division rounds to the *context* precision
# (28 significant digits) rather than raising, which would make stored
# values effectively random-length and defeat the "exact string, no float
# artifacts" test goal. Quantizing both to a fixed 6dp keeps every stored
# number finite, reproducible, and fine enough for fractional-share
# bookkeeping (a broker's own fractional fills are typically 6dp or coarser).
# The rounding this introduces is bounded and tiny: ROUND_HALF_UP at 6dp is
# off by at most 0.0000005 per unit, so a $20k notional order's derived qty
# (and the avg_cost a buy folds into the position) drifts by at most
# roughly $0.001 -- far below a single cent on any position size this
# ledger deals in.
_QTY_QUANT = Decimal("0.000001")
_AVG_COST_QUANT = Decimal("0.000001")
_OPTION_MULTIPLIER = Decimal(100)


class ShadowLedger(Broker):
    """A local bookkeeping ledger, not a real broker connection.

    The shadow account mirrors a real brokerage the app has no API access
    to (e.g. Robinhood): the user trades there by hand, and tells the agent
    what happened so this ledger matches reality. `submit_order` therefore
    "fills" instantly at the current quote -- there is no order routing, no
    network call of any kind beyond the injected `DataSource` quote lookup,
    and never any real-brokerage credentials. Downstream copy (Task 7)
    makes this explicit to the user ("place this order in your brokerage
    now"); `is_paper=True` here just means "not real-money execution",
    consistent with the Broker base default -- the shadow/paper distinction
    itself is carried by `name`, not by this flag.

    The four `set_position`/`set_cash`/`remove_position`/`record_fill`
    methods below are NOT part of the `Broker` interface -- they are the
    only other way this ledger's tables are ever written, and only Task 6's
    human-approval applier calls them (never the agent directly). Every
    write path, `Broker.submit_order` included, appends an audit row to
    `shadow_orders`.
    """

    name = "shadow"
    # Not real-money execution -- this is a bookkeeping ledger, never a live
    # order route. The paper/shadow distinction downstream copy needs is
    # carried by `name` ("shadow"), not by this flag; Task 7 wires the
    # wording that tells the user to place the order at their real broker.
    is_paper = True

    def __init__(self, conn: LockedConnection, data: DataSource) -> None:
        self._conn = conn
        self._data = data

    # -- Broker interface -----------------------------------------------

    def get_account(self) -> Account:
        cash = self._get_cash()
        equity = cash
        for row in self._conn.execute("SELECT * FROM shadow_positions"):
            avg_cost = Decimal(row["avg_cost"])
            price = self._valuation_price(row["ticker"], row["last_price"], avg_cost)
            equity += Decimal(row["qty"]) * price
        # Long options the owner holds (allpath_trade/shadow_options.py):
        # contracts x 100 x the last price they supplied, or cost until then.
        for row in self._conn.execute("SELECT * FROM shadow_option_positions"):
            mark = Decimal(row["last_price"] if row["last_price"] is not None
                           else row["avg_cost"])
            equity += Decimal(row["contracts"]) * _OPTION_MULTIPLIER * mark
        try:
            self._upsert_equity_daily(equity, cash)
        except Exception:  # noqa: BLE001, S110 -- best-effort: a write failure
            pass  # must never break a read
        return Account(equity=equity, cash=cash, buying_power=cash)

    def get_positions(self) -> list[Position]:
        out = []
        for row in self._conn.execute("SELECT * FROM shadow_positions ORDER BY ticker"):
            qty = Decimal(row["qty"])
            avg_cost = Decimal(row["avg_cost"])
            price = self._valuation_price(row["ticker"], row["last_price"], avg_cost)
            out.append(Position(
                ticker=row["ticker"], qty=qty, avg_entry_price=avg_cost,
                market_value=qty * price, unrealized_pl=(price - avg_cost) * qty,
            ))
        return out

    def get_order(self, order_id: str) -> Order:
        row = self._get_order_row(order_id)
        if row is None:
            raise LookupError(f"no such shadow order: {order_id}")
        return self._row_to_order(row)

    def get_orders(self, open_only: bool = True) -> list[Order]:
        # Every shadow order fills or rejects synchronously inside
        # submit_order -- nothing is ever left "open" to report here.
        if open_only:
            return []
        rows = self._conn.execute(
            "SELECT * FROM shadow_orders WHERE side IN ('buy', 'sell') ORDER BY id DESC")
        return [self._row_to_order(r) for r in rows]

    def submit_order(self, intent: OrderIntent) -> Order:
        now = datetime.now(UTC)
        try:
            quote = self._data.get_quote(intent.ticker)
        except Exception:  # noqa: BLE001 -- a raising DataSource == no quote
            # No quote, no book entry at an unknown price -- reject outright,
            # nothing to record a fill price for and nothing to touch on
            # shadow_positions. `get_quote`'s contract always returns a
            # `Quote` or raises (never a bare `None`), so handling this
            # straight from the except -- rather than funneling it through a
            # `quote = None` sentinel checked afterward -- covers the one
            # real "no quote" case without a second branch that can never
            # otherwise be reached.
            return self._record_order(
                intent, now, OrderStatus.REJECTED, qty=None, price=None,
                note=f"no quote available for {intent.ticker}")
        price = quote.price
        qty = self._resolve_qty(intent, price)
        with self._conn.transaction():
            if qty <= 0:
                # A notional order that rounds to less than one 6dp share at
                # the current price (e.g. a fraction-of-a-cent notional
                # against a normal share price) -- reject outright rather
                # than writing a 0-share FILLED order and a phantom
                # shadow_positions row for a purchase that never actually
                # bought anything.
                note = (
                    f"notional ${intent.notional} too small at price ${price}"
                    if intent.notional is not None else f"invalid order quantity {qty}")
                order = self._record_order(
                    intent, now, OrderStatus.REJECTED, qty=None, price=None, note=note)
            elif intent.side == OrderSide.BUY:
                order = self._fill_buy(intent, now, qty, price)
            else:
                order = self._fill_sell(intent, now, qty, price)
            # Refresh the ticker's last-known price even on a rejection
            # (insufficient cash / oversell / too-small-notional) -- we did
            # get a fresh quote, so a position row that already exists for
            # this ticker should reflect it. No-op (rowcount 0) if no
            # position row exists yet.
            self._conn.execute(
                "UPDATE shadow_positions SET last_price = ?, last_price_ts = ?"
                " WHERE ticker = ?",
                (str(price), now.isoformat(), intent.ticker))
        return order

    def order_note(self, order_id: str) -> str:
        """Why an order was rejected, as the ledger noted it ("" for none)."""
        row = self._get_order_row(order_id)
        return str(row["note"] or "") if row is not None else ""

    def cancel_order(self, order_id: str) -> None:
        # Nothing is ever "open" (see get_orders) -- there is no in-flight
        # order to cancel. A genuine no-op, not an error: callers that
        # unconditionally cancel a stale review-queue row must not blow up
        # just because the shadow account never has anything left to cancel.
        return None

    def get_equity_history(self, days: int) -> list[tuple[datetime, Decimal]]:
        # Anchor "today" to the same ET calendar date `_upsert_equity_daily`
        # stamps rows with (`today_et_date()`), not a raw UTC-now
        # truncation -- otherwise a call made late evening ET but already
        # past UTC midnight (or the reverse, early UTC morning but still
        # the prior ET day) computes a cutoff one calendar day off from the
        # dates actually stored in shadow_equity_daily.
        today = date.fromisoformat(today_et_date())
        cutoff = (today - timedelta(days=days)).isoformat()
        rows = self._conn.execute(
            "SELECT date, equity FROM shadow_equity_daily WHERE date >= ?"
            " ORDER BY date ASC", (cutoff,))
        out = []
        for r in rows:
            equity = Decimal(r["equity"])
            if equity == 0:
                # Pre-funding / never-written days report equity as exactly
                # 0 -- not a real data point. Base Broker.get_equity_history's
                # contract (and AlpacaBroker's implementation) already
                # filters these; match that parity here.
                continue
            out.append((datetime.fromisoformat(r["date"]).replace(tzinfo=UTC), equity))
        return out

    # -- Ledger mutation helpers (Task 6's applier; never called by the
    # agent directly -- these are the human-approval-gated write path) ----

    def set_position(self, ticker: str, qty: Decimal, avg_cost: Decimal) -> None:
        # No silent shorts: a shadow position mirrors real holdings the
        # user actually has, never a short thesis this ledger has no
        # borrow/margin model to represent. avg_cost must be strictly
        # positive too -- a zero or negative cost basis isn't a real
        # correction, just corrupt input. (Cash going negative is a
        # different question, deliberately left unguarded -- see set_cash
        # below.)
        if qty < 0:
            raise ValueError(f"set_position: qty must be >= 0 (got {qty})")
        if avg_cost <= 0:
            raise ValueError(f"set_position: avg_cost must be > 0 (got {avg_cost})")
        ticker = ticker.strip().upper()
        if qty == 0:
            # A zero-qty position isn't a real holding -- "set to 0" means
            # "I no longer hold this", i.e. remove_position, not a phantom
            # shadow_positions row that then shows up everywhere a real
            # position would (get_positions, the dashboard, get_account's
            # equity sum) contributing exactly nothing but still needing to
            # be filtered/ignored by every reader. remove_position is
            # already a safe no-op when there's nothing to remove, so this
            # covers both "correcting an existing position to zero" and "a
            # qty-0 edit against a ticker with no position at all" the same
            # way.
            self.remove_position(ticker)
            return
        now = datetime.now(UTC)
        with self._conn.transaction():
            existing = self._conn.execute(
                "SELECT qty, avg_cost FROM shadow_positions WHERE ticker = ?",
                (ticker,)).fetchone()
            before = f"{existing['qty']}@{existing['avg_cost']}" if existing else "none"
            self._conn.execute(
                "INSERT INTO shadow_positions"
                " (ticker, qty, avg_cost, last_price, last_price_ts, updated_ts)"
                " VALUES (?, ?, ?, NULL, NULL, ?)"
                " ON CONFLICT(ticker) DO UPDATE SET"
                " qty = excluded.qty, avg_cost = excluded.avg_cost,"
                " updated_ts = excluded.updated_ts",
                (ticker, str(qty), str(avg_cost), now.isoformat()))
            self._audit(now, ticker,
                       f"set_position {ticker}: {before} -> {qty}@{avg_cost}")

    def hand_edits_after(self, day: date) -> int:
        """How many hand edits (cash, holdings, options: the `adjust` audit
        rows) were made after the calendar date `day` (stamps are UTC).
        Read only by the dashboard's index comparison, which says so when
        an edit moved the equity line for a reason other than prices."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM shadow_orders WHERE side = 'adjust' AND ts >= ?",
            ((day + timedelta(days=1)).isoformat(),)).fetchone()
        return int(row["n"]) if row else 0

    def set_cash(self, amount: Decimal) -> None:
        # Deliberately no non-negative guard here (unlike set_position's
        # qty/avg_cost guards above) -- this covers cash only. A shadow
        # account's cash going negative (e.g. correcting toward a margin or
        # debit balance) is a real state Task 6's human-approval applier
        # gets to decide about, not something this low-level ledger
        # primitive should reject outright.
        now = datetime.now(UTC)
        with self._conn.transaction():
            before = self._get_cash()
            self._set_cash_raw(amount, now)
            self._audit(now, "", f"set_cash: {before} -> {amount}")

    def remove_position(self, ticker: str) -> None:
        ticker = ticker.strip().upper()
        now = datetime.now(UTC)
        with self._conn.transaction():
            existing = self._conn.execute(
                "SELECT qty, avg_cost FROM shadow_positions WHERE ticker = ?",
                (ticker,)).fetchone()
            before = f"{existing['qty']}@{existing['avg_cost']}" if existing else "none (no-op)"
            self._conn.execute("DELETE FROM shadow_positions WHERE ticker = ?", (ticker,))
            self._audit(now, ticker, f"remove_position {ticker}: was {before}")

    # --- option holdings (allpath_trade/shadow_options.py) -----------------
    # Long options the owner holds at their real broker. NOT part of
    # `get_positions()`: nothing that trades (rules, the expiry sweep, the
    # risk gate, the executor) ever sees them. Written only through the
    # human-approved `shadow_edit` path, like the helpers above; each write
    # appends an `adjust` audit row.

    def get_option_rows(self) -> list[dict]:
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM shadow_option_positions ORDER BY underlying, symbol")]

    def get_option_positions(self) -> list[Position]:
        """The option holdings as `Position`s (ticker = OCC symbol, qty =
        contracts, avg_entry_price = premium per share), valued at the last
        price the owner supplied, or at cost when they have given none."""
        out = []
        for row in self.get_option_rows():
            contracts = Decimal(row["contracts"])
            avg_cost = Decimal(row["avg_cost"])
            mark = Decimal(row["last_price"]) if row["last_price"] is not None else avg_cost
            out.append(Position(
                ticker=row["symbol"], qty=contracts, avg_entry_price=avg_cost,
                market_value=contracts * _OPTION_MULTIPLIER * mark,
                unrealized_pl=contracts * _OPTION_MULTIPLIER * (mark - avg_cost)))
        return out

    def _option_row(self, symbol: str):
        return self._conn.execute(
            "SELECT * FROM shadow_option_positions WHERE symbol = ?", (symbol,)).fetchone()

    @staticmethod
    def _option_root(symbol: str) -> str:
        occ = parse_occ_symbol(symbol)
        if occ is None:
            raise ValueError(f"not an option symbol: {symbol!r}")
        return occ.root

    def set_option_position(self, symbol: str, contracts: Decimal, avg_cost: Decimal,
                            last_price: Decimal | None = None) -> None:
        """Set an option holding to an exact size and cost (0 contracts
        removes it). `last_price`, when given, is the owner's current price
        per share and becomes the mark; without it an existing mark is kept.
        Cash is not touched: this states what is held, it is not a trade."""
        root = self._option_root(symbol)
        if contracts < 0 or contracts != contracts.to_integral_value():
            raise ValueError(f"set_option_position: contracts must be a whole number >= 0 "
                             f"(got {contracts})")
        if avg_cost <= 0:
            raise ValueError(f"set_option_position: avg_cost must be > 0 (got {avg_cost})")
        if last_price is not None and last_price < 0:
            raise ValueError(f"set_option_position: last_price must be >= 0 (got {last_price})")
        if contracts == 0:
            self.remove_option_position(symbol)
            return
        now = datetime.now(UTC)
        with self._conn.transaction():
            existing = self._option_row(symbol)
            before = (f"{existing['contracts']}@{existing['avg_cost']}" if existing
                      else "none")
            self._conn.execute(
                "INSERT INTO shadow_option_positions"
                " (symbol, underlying, contracts, avg_cost, last_price, last_price_ts,"
                "  updated_ts) VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(symbol) DO UPDATE SET contracts = excluded.contracts,"
                " avg_cost = excluded.avg_cost, updated_ts = excluded.updated_ts,"
                " last_price = COALESCE(excluded.last_price, last_price),"
                " last_price_ts = COALESCE(excluded.last_price_ts, last_price_ts)",
                (symbol, root, str(contracts), str(avg_cost),
                 None if last_price is None else str(last_price),
                 None if last_price is None else now.isoformat(), now.isoformat()))
            mark = f", mark {last_price}" if last_price is not None else ""
            self._audit(now, symbol, f"set_option_position {symbol}: {before} -> "
                                     f"{contracts}@{avg_cost}{mark}")

    def remove_option_position(self, symbol: str) -> None:
        now = datetime.now(UTC)
        with self._conn.transaction():
            existing = self._option_row(symbol)
            before = (f"{existing['contracts']}@{existing['avg_cost']}" if existing
                      else "none (no-op)")
            self._conn.execute(
                "DELETE FROM shadow_option_positions WHERE symbol = ?", (symbol,))
            self._audit(now, symbol, f"remove_option_position {symbol}: was {before}")

    def mark_option(self, symbol: str, price: Decimal) -> None:
        """Record the price per share the owner says this option is at
        now. The only way a mark changes: the app has no option quotes."""
        if price < 0:
            raise ValueError(f"mark_option: price must be >= 0 (got {price})")
        now = datetime.now(UTC)
        with self._conn.transaction():
            existing = self._option_row(symbol)
            if existing is None:
                raise ValueError(f"no option position {symbol} to mark")
            self._conn.execute(
                "UPDATE shadow_option_positions SET last_price = ?, last_price_ts = ?"
                " WHERE symbol = ?", (str(price), now.isoformat(), symbol))
            self._audit(now, symbol, f"mark_option {symbol}: "
                                     f"{existing['last_price'] or 'none'} -> {price}")

    def record_option_fill(self, symbol: str, side: str, contracts: Decimal,
                           price: Decimal) -> None:
        """Book an option trade the owner made at their real broker, at THEIR
        fill: a buy adds contracts at a weighted average cost and takes
        contracts x 100 x price from cash; a sell (to close) removes
        contracts and adds the proceeds. The fill price becomes the mark.
        Raises ValueError, writing nothing, when the ledger cannot hold it
        (selling more contracts than it has; a buy costing more than its
        cash): the book is then out of sync and must be corrected first."""
        self._option_root(symbol)
        if contracts <= 0 or contracts != contracts.to_integral_value():
            raise ValueError(f"contracts must be a whole number > 0 (got {contracts})")
        if price < 0:
            raise ValueError(f"price must be >= 0 (got {price})")
        if side not in ("buy", "sell"):
            raise ValueError(f"side must be buy or sell (got {side!r})")
        now = datetime.now(UTC)
        amount = contracts * _OPTION_MULTIPLIER * price
        with self._conn.transaction():
            existing = self._option_row(symbol)
            held = Decimal(existing["contracts"]) if existing else Decimal(0)
            cash = self._get_cash()
            if side == "buy":
                if price <= 0:
                    raise ValueError("a buy needs a price > 0")
                if amount > cash:
                    raise ValueError(
                        f"insufficient cash in the ledger: need {amount}, have {cash}")
                old_avg = Decimal(existing["avg_cost"]) if existing else Decimal(0)
                new_held = held + contracts
                new_avg = ((held * old_avg + contracts * price) / new_held).quantize(
                    _AVG_COST_QUANT, rounding=ROUND_HALF_UP)
                self._conn.execute(
                    "INSERT INTO shadow_option_positions"
                    " (symbol, underlying, contracts, avg_cost, last_price, last_price_ts,"
                    "  updated_ts) VALUES (?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(symbol) DO UPDATE SET contracts = excluded.contracts,"
                    " avg_cost = excluded.avg_cost, last_price = excluded.last_price,"
                    " last_price_ts = excluded.last_price_ts,"
                    " updated_ts = excluded.updated_ts",
                    (symbol, self._option_root(symbol), str(new_held), str(new_avg),
                     str(price), now.isoformat(), now.isoformat()))
                self._set_cash_raw(cash - amount, now)
            else:
                if contracts > held:
                    raise ValueError(
                        f"oversell: reported {contracts} contracts, the ledger has {held}")
                remaining = held - contracts
                if remaining == 0:
                    self._conn.execute(
                        "DELETE FROM shadow_option_positions WHERE symbol = ?", (symbol,))
                else:
                    self._conn.execute(
                        "UPDATE shadow_option_positions SET contracts = ?, last_price = ?,"
                        " last_price_ts = ?, updated_ts = ? WHERE symbol = ?",
                        (str(remaining), str(price), now.isoformat(), now.isoformat(),
                         symbol))
                self._set_cash_raw(cash + amount, now)
            self._audit(now, symbol,
                        f"option fill reported by the owner: {side} {contracts} {symbol} "
                        f"@ {price} (cash {'-' if side == 'buy' else '+'}{amount})")
    # --- holdings sync (allpath_trade/holdings_sync.py) -------------------

    def set_cost_unknown(self, ticker: str, unknown: bool) -> None:
        """Mark (or clear) a position whose cost the owner's brokerage does
        not show: its `avg_cost` is then a placeholder. An audit row is
        written only when the flag actually changes."""
        ticker = ticker.strip().upper()
        now = datetime.now(UTC)
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT cost_unknown FROM shadow_positions WHERE ticker = ?",
                (ticker,)).fetchone()
            if row is None or bool(row["cost_unknown"]) == bool(unknown):
                return
            self._conn.execute(
                "UPDATE shadow_positions SET cost_unknown = ? WHERE ticker = ?",
                (1 if unknown else 0, ticker))
            self._audit(now, ticker, f"cost basis of {ticker} marked "
                                     f"{'unknown (placeholder cost)' if unknown else 'known'}")

    def cost_unknown_tickers(self) -> list[str]:
        return [r["ticker"] for r in self._conn.execute(
            "SELECT ticker FROM shadow_positions WHERE cost_unknown = 1 ORDER BY ticker")]

    def note_reconciliation(self, note: str) -> None:
        """The marker row of a reconciliation with the real account: an
        `adjust` audit row with no ticker whose note starts with
        "reconciliation:" (the same shape a manual reconciliation left)."""
        if not note.startswith("reconciliation:"):
            raise ValueError("a reconciliation note must start with 'reconciliation:'")
        with self._conn.transaction():
            self._audit(datetime.now(UTC), "", note)

    def record_real_fill(self, ticker: str, side: str, qty: Decimal,
                         price: Decimal) -> Order:
        """Book a trade the owner made at their real brokerage, at THEIR price
        and quantity (allpath_trade/advisor.py, human-approved like the other
        helpers here). Unlike `submit_order` it never looks up a quote: the
        fill price is the one they reported. Raises ValueError, writing
        nothing, when the ledger cannot hold the trade (more shares sold
        than it has, or less cash than the buy cost): the book is then out
        of sync and needs a holdings sync first."""
        ticker = ticker.strip().upper()
        if qty <= 0 or price <= 0:
            raise ValueError("record_real_fill: qty and price must be > 0")
        order_side = OrderSide(side)
        intent = OrderIntent(ticker=ticker, side=order_side, qty=qty,
                             reason="real fill reported by the owner")
        now = datetime.now(UTC)
        with self._conn.transaction():
            if order_side == OrderSide.BUY:
                cash = self._get_cash()
                if qty * price > cash:
                    raise ValueError(
                        f"insufficient cash in the ledger: need {qty * price}, have {cash}")
                order = self._fill_buy(intent, now, qty, price)
            else:
                existing = self._conn.execute(
                    "SELECT qty FROM shadow_positions WHERE ticker = ?", (ticker,)).fetchone()
                held = Decimal(existing["qty"]) if existing else Decimal(0)
                if qty > held:
                    raise ValueError(f"oversell: reported {qty}, the ledger has {held}")
                order = self._fill_sell(intent, now, qty, price)
            self._conn.execute(
                "UPDATE shadow_orders SET note = ? WHERE id = ?",
                ("real fill reported by the owner", int(order.id)))
            self._conn.execute(
                "UPDATE shadow_positions SET last_price = ?, last_price_ts = ?"
                " WHERE ticker = ?", (str(price), now.isoformat(), ticker))
        return order

    def record_fill(self, order_id: str, actual_price: Decimal) -> None:
        """Corrects a past FILLED order's fill price after the fact (e.g.
        the user reports what their real brokerage actually filled at).

        Math: revert this order's original effect, then re-apply it at
        `actual_price` -- rather than trying to patch the delta directly,
        which would double-count if the position has changed shape since
        (extra buys, partial sells) in ways that don't commute with a
        patched-in-place edit.

        BUY: the position's avg_cost is a running weighted average across
        every buy fill. Reverting this fill's contribution means computing
        the total cost basis the position would have had immediately
        *before* this fill: `old_total_value = current_qty*current_avg_cost
        - qty*old_price`. If the position has since been trimmed (sells)
        below this fill's original qty, `current_qty - qty` goes negative
        and that reversal is no longer meaningful -- raise ValueError
        rather than write a nonsensical position. Otherwise re-apply at the
        corrected price: `new_total_value = old_total_value + qty*actual_price`,
        divided back out over the same qty. Cash moves by the same
        revert-then-reapply logic: `+= qty*old_price` (refund), then
        `-= qty*actual_price` (recharge) -- net delta `qty*(old_price -
        actual_price)`. Cash is intentionally NOT guarded to stay
        non-negative here (unlike submit_order's insufficient-cash reject):
        this is a human-approved correction of the historical record, not a
        new trade decision the risk gate should second-guess.

        SELL: a sell fill only ever affects cash (the position's qty/
        avg_cost were already reduced at submit time and are independent of
        the price a share sold at), so only cash is reverted and reapplied:
        net delta `qty*(actual_price - old_price)`. There is no qty to
        revert, so no reversal-impossible case exists on this branch.

        Guard: `remaining_qty < 0` alone isn't enough to catch every case
        where reverting-then-reapplying no longer means what it claims to.
        Two examples: (a) buy, buy a second lot, sell part of the combined
        position, then correct the FIRST buy -- `current_qty` still exceeds
        this fill's qty, so `remaining_qty >= 0`, but the shares the sell
        liquidated could well have been (some of) this very fill's, and
        there is no per-lot tracking to tell. (b) a position is sold to
        zero and later reopened by an unrelated buy -- `current_qty` can
        coincidentally land back at or above the old fill's qty, at which
        point this correction would silently rewrite a brand new,
        unrelated position's avg_cost. Both are caught below by refusing to
        correct a fill if ANY sell fill or manual set_position/
        remove_position adjustment has touched this ticker since -- those
        are exactly the events that break the "nothing else changed this
        position's shape" assumption the revert math depends on.
        Re-correcting THIS SAME order again is explicitly exempted: it
        doesn't change the position's shape, only this order's own recorded
        price, so chaining corrections on one order stays safe and doesn't
        trip its own audit trail.
        """
        if actual_price <= 0:
            raise ValueError(
                f"cannot correct order {order_id} to fill price {actual_price}:"
                " price must be positive")
        try:
            oid = int(order_id)
        except (TypeError, ValueError):
            raise ValueError(f"no such filled shadow order: {order_id}") from None
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT * FROM shadow_orders WHERE id = ? AND side IN ('buy', 'sell')"
                " AND status = 'filled'", (oid,)).fetchone()
            if row is None:
                raise ValueError(f"no such filled shadow order: {order_id}")
            now = datetime.now(UTC)
            ticker = row["ticker"]
            side = row["side"]
            qty = Decimal(row["qty"])
            old_price = Decimal(row["fill_price"])
            cash = self._get_cash()

            # Guard before any write: any filled sell, or any manual
            # set_position/remove_position/record_fill adjustment on this
            # ticker with a later order id, means the book has moved in a
            # way this correction can't safely unwind. A prior record_fill
            # correction of THIS SAME order is exempted (it wrote its own
            # 'adjust' audit row, identifiable by its fixed note prefix)
            # since re-correcting one order repeatedly is safe.
            self_correction_prefix = f"record_fill order #{oid} ("
            blockers = self._conn.execute(
                "SELECT side, note FROM shadow_orders"
                " WHERE ticker = ? AND id > ?"
                " AND ((status = 'filled' AND side = 'sell') OR side = 'adjust')",
                (ticker, oid)).fetchall()
            for b in blockers:
                if b["side"] == "adjust" and b["note"].startswith(self_correction_prefix):
                    continue
                raise ValueError(
                    f"cannot correct order {order_id}: {ticker} has been sold or"
                    " manually adjusted since this fill -- fix the book with"
                    " set_position instead")

            if side == OrderSide.BUY.value:
                pos = self._conn.execute(
                    "SELECT qty, avg_cost FROM shadow_positions WHERE ticker = ?",
                    (ticker,)).fetchone()
                current_qty = Decimal(pos["qty"]) if pos else Decimal(0)
                current_avg = Decimal(pos["avg_cost"]) if pos else Decimal(0)
                remaining_qty = current_qty - qty
                if remaining_qty < 0:
                    # Belt-and-suspenders: the guard above should already
                    # have refused any ticker with an intervening sell (the
                    # only way remaining_qty could go negative with no
                    # other buys involved), so this is not expected to be
                    # reachable in practice -- kept as a defensive invariant
                    # check rather than trusting the guard's SQL alone.
                    raise ValueError(
                        f"cannot correct order {order_id}: position {ticker} now holds"
                        f" only {current_qty}, less than this fill's {qty} -- reversal"
                        " would go negative")
                old_total_value = current_qty * current_avg - qty * old_price
                new_total_value = old_total_value + qty * actual_price
                if remaining_qty == 0:
                    # This fill was the entire position; re-adding it back
                    # restores the same qty at the corrected price.
                    new_avg = actual_price.quantize(_AVG_COST_QUANT, rounding=ROUND_HALF_UP)
                else:
                    new_avg = (new_total_value / current_qty).quantize(
                        _AVG_COST_QUANT, rounding=ROUND_HALF_UP)
                # The guard above guarantees no sell or manual adjustment
                # has touched this ticker since this fill, so a position row
                # is always present here -- a plain UPDATE, never a fresh
                # INSERT. record_fill corrects a historical fill price, not
                # the current market price, so last_price/last_price_ts are
                # deliberately left untouched (unlike _fill_buy's write).
                self._conn.execute(
                    "UPDATE shadow_positions SET qty = ?, avg_cost = ?, updated_ts = ?"
                    " WHERE ticker = ?",
                    (str(current_qty), str(new_avg), now.isoformat(), ticker))
                new_cash = cash + qty * old_price - qty * actual_price
            else:
                new_avg = None
                new_cash = cash - qty * old_price + qty * actual_price

            self._set_cash_raw(new_cash, now)
            # Keep the audit row's notional truthful too: a notional-based
            # order's `notional` column holds the actual dollar amount
            # transacted, which changes when the fill price is corrected. A
            # qty-based order never had a notional value and keeps it NULL.
            new_notional = str(qty * actual_price) if row["notional"] is not None else None
            self._conn.execute(
                "UPDATE shadow_orders SET fill_price = ?, notional = ? WHERE id = ?",
                (str(actual_price), new_notional, oid))
            avg_note = f", avg_cost -> {new_avg}" if new_avg is not None else ""
            self._audit(
                now, ticker,
                f"record_fill order #{oid} ({side}, qty {qty}):"
                f" fill_price {old_price} -> {actual_price}{avg_note}")

    # -- internals ---------------------------------------------------------

    def _resolve_qty(self, intent: OrderIntent, price: Decimal) -> Decimal:
        if intent.qty is not None:
            return intent.qty
        return (intent.notional / price).quantize(_QTY_QUANT, rounding=ROUND_HALF_UP)

    def _fill_buy(self, intent: OrderIntent, now: datetime, qty: Decimal,
                  price: Decimal) -> Order:
        cost = qty * price
        cash = self._get_cash()
        if cost > cash:
            return self._record_order(
                intent, now, OrderStatus.REJECTED, qty, price,
                note=f"insufficient cash: need {cost}, have {cash}")
        existing = self._conn.execute(
            "SELECT qty, avg_cost FROM shadow_positions WHERE ticker = ?",
            (intent.ticker,)).fetchone()
        if existing is None:
            new_qty, new_avg = qty, price
        else:
            old_qty = Decimal(existing["qty"])
            old_avg = Decimal(existing["avg_cost"])
            new_qty = old_qty + qty
            new_avg = ((old_qty * old_avg + qty * price) / new_qty).quantize(
                _AVG_COST_QUANT, rounding=ROUND_HALF_UP)
        self._conn.execute(
            "INSERT INTO shadow_positions"
            " (ticker, qty, avg_cost, last_price, last_price_ts, updated_ts)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(ticker) DO UPDATE SET"
            " qty = excluded.qty, avg_cost = excluded.avg_cost,"
            " last_price = excluded.last_price, last_price_ts = excluded.last_price_ts,"
            " updated_ts = excluded.updated_ts",
            (intent.ticker, str(new_qty), str(new_avg), str(price), now.isoformat(),
             now.isoformat()))
        self._set_cash_raw(cash - cost, now)
        return self._record_order(intent, now, OrderStatus.FILLED, qty, price, note="")

    def _fill_sell(self, intent: OrderIntent, now: datetime, qty: Decimal,
                   price: Decimal) -> Order:
        existing = self._conn.execute(
            "SELECT qty, avg_cost FROM shadow_positions WHERE ticker = ?",
            (intent.ticker,)).fetchone()
        held = Decimal(existing["qty"]) if existing else Decimal(0)
        if qty > held:
            return self._record_order(
                intent, now, OrderStatus.REJECTED, qty, price,
                note=f"oversell: requested {qty}, have {held}")
        remaining = held - qty
        if remaining == 0:
            self._conn.execute(
                "DELETE FROM shadow_positions WHERE ticker = ?", (intent.ticker,))
        else:
            self._conn.execute(
                "UPDATE shadow_positions SET qty = ?, last_price = ?, last_price_ts = ?,"
                " updated_ts = ? WHERE ticker = ?",
                (str(remaining), str(price), now.isoformat(), now.isoformat(),
                 intent.ticker))
        self._set_cash_raw(self._get_cash() + qty * price, now)
        return self._record_order(intent, now, OrderStatus.FILLED, qty, price, note="")

    def _record_order(self, intent: OrderIntent, now: datetime, status: OrderStatus,
                      qty: Decimal | None, price: Decimal | None, note: str) -> Order:
        filled = status == OrderStatus.FILLED
        notional_col = str(intent.notional) if intent.notional is not None else None
        qty_col = str(qty) if qty is not None else (
            str(intent.qty) if intent.qty is not None else None)
        with self._conn.transaction():
            row = self._conn.execute(
                "INSERT INTO shadow_orders"
                " (ts, ticker, side, qty, notional, status, fill_price, filled_at, note)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (now.isoformat(), intent.ticker, intent.side.value, qty_col, notional_col,
                 status.value, str(price) if filled else None,
                 now.isoformat() if filled else None, note))
        return Order(
            id=str(row.lastrowid), ticker=intent.ticker, side=intent.side,
            qty=intent.qty, notional=intent.notional, status=status,
            filled_qty=(qty if filled and qty is not None else Decimal(0)),
            filled_avg_price=(price if filled else None),
            submitted_at=now, filled_at=(now if filled else None),
        )

    def _audit(self, now: datetime, ticker: str, note: str) -> None:
        self._conn.execute(
            "INSERT INTO shadow_orders"
            " (ts, ticker, side, qty, notional, status, fill_price, filled_at, note)"
            " VALUES (?, ?, 'adjust', NULL, NULL, 'adjusted', NULL, NULL, ?)",
            (now.isoformat(), ticker, note))

    def _get_order_row(self, order_id: str):
        try:
            oid = int(order_id)
        except (TypeError, ValueError):
            return None
        return self._conn.execute(
            "SELECT * FROM shadow_orders WHERE id = ? AND side IN ('buy', 'sell')",
            (oid,)).fetchone()

    def _row_to_order(self, row) -> Order:
        side = OrderSide(row["side"])
        status = OrderStatus(row["status"])
        notional = Decimal(row["notional"]) if row["notional"] is not None else None
        qty = None if notional is not None else (
            Decimal(row["qty"]) if row["qty"] is not None else None)
        filled_qty = (
            Decimal(row["qty"])
            if status == OrderStatus.FILLED and row["qty"] is not None
            else Decimal(0))
        filled_avg_price = Decimal(row["fill_price"]) if row["fill_price"] is not None else None
        filled_at = datetime.fromisoformat(row["filled_at"]) if row["filled_at"] else None
        return Order(
            id=str(row["id"]), ticker=row["ticker"], side=side, qty=qty, notional=notional,
            status=status, filled_qty=filled_qty, filled_avg_price=filled_avg_price,
            submitted_at=datetime.fromisoformat(row["ts"]), filled_at=filled_at,
        )

    def _get_cash(self) -> Decimal:
        row = self._conn.execute("SELECT cash FROM shadow_cash WHERE id = 1").fetchone()
        return Decimal(row["cash"]) if row is not None else Decimal(0)

    def _set_cash_raw(self, cash: Decimal, now: datetime) -> None:
        self._conn.execute(
            "INSERT INTO shadow_cash (id, cash, updated_ts) VALUES (1, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET"
            " cash = excluded.cash, updated_ts = excluded.updated_ts",
            (str(cash), now.isoformat()))

    def _valuation_price(self, ticker: str, last_price: str | None,
                         avg_cost: Decimal) -> Decimal:
        """Fresh quote if available, else the last price this ledger itself
        recorded (staleness surfaced to the user via last_price_ts -- Task 7
        renders it), else the cost basis as a last resort. Deliberately does
        NOT write last_price/last_price_ts back to shadow_positions here --
        only submit_order does that -- so a plain valuation read never has
        the side effect of silently refreshing the staleness timestamp it is
        itself supposed to be honest about."""
        try:
            return self._data.get_quote(ticker).price
        except Exception:  # noqa: BLE001, S110 -- a raising DataSource means
            pass  # fall through to last_price/avg_cost below
        if last_price is not None:
            return Decimal(last_price)
        return avg_cost

    def _upsert_equity_daily(self, equity: Decimal, cash: Decimal) -> None:
        # `self._conn.transaction()`, not a bare `execute` + `commit()`: a
        # bare `commit()` commits (and closes out) the underlying sqlite
        # connection's transaction unconditionally, including any SAVEPOINT
        # an outer `transaction()` call currently has open on this same
        # thread (e.g. Task 6's applier doing snapshot-then-mutate inside
        # one outer transaction that calls get_account() along the way).
        # That outer call's later ROLLBACK TO/RELEASE then targets a
        # savepoint that no longer exists and raises OperationalError,
        # masking whatever real error triggered the rollback and leaving
        # this partial write committed underneath it.  `transaction()`
        # nests safely via depth-keyed savepoints and only actually commits
        # at depth 0, so it's correct both standalone (called directly from
        # get_account) and nested inside a caller's own transaction().
        today = today_et_date()
        with self._conn.transaction():
            self._conn.execute(
                "INSERT INTO shadow_equity_daily (date, equity, cash) VALUES (?, ?, ?)"
                " ON CONFLICT(date) DO UPDATE SET"
                " equity = excluded.equity, cash = excluded.cash",
                (today, str(equity), str(cash)))
