"""`allpath-trade demo`: a no-keys tour of the web UI on seeded sample data.

A first-time visitor usually has neither Alpaca nor LLM keys, and a fresh
`serve` without them shows nothing but empty pages. The demo answers "what
does this look like when it is running?" in one command, without an account
anywhere:

* it runs in its OWN working directory (a fresh temp dir by default), so its
  `.env`, SQLite DB, `strategies/` and `memory/` never touch a real install;
* paper's broker is `DemoBroker` (static positions, simulated fills: nothing
  is sent anywhere) and market data is `DemoData` (fixed sample prices, no
  network);
* no scheduler, no Telegram poller, and every outbound channel (Alpaca,
  Telegram, email, ntfy, webhooks, publish) is scrubbed from the process
  environment first, so a demo started from a shell that exports real keys
  still cannot reach them.

LLM keys in the environment are left alone on purpose: with one, the chat
page talks to a real model against the sandboxed demo data; without one it
runs on a small scripted stand-in (allpath_trade/demo_chat.py) that answers
a few sample questions through the real tool loop.
"""

from __future__ import annotations

import difflib
import functools
import ipaddress
import itertools
import json
import math
import os
import random
import secrets
import sqlite3
import threading
from collections.abc import MutableMapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from allpath_trade.broker.base import (
    Account,
    Broker,
    BrokerError,
    Order,
    OrderIntent,
    OrderSide,
    OrderStatus,
    Position,
)
from allpath_trade.data.base import Bar, DataSource, Quote

DEMO_PORT = 8790
DEMO_TOKEN = "demo"
SEEDED_KEY = "demo_seeded"


def _last_close(now: datetime | None = None) -> datetime:
    """The sample data's "today": 20:00 UTC on New York's calendar date. The
    UTC date is already tomorrow every evening in New York, which would put the
    sample prices a day ahead of the pages that show them."""
    et = (now or datetime.now(UTC)).astimezone(ZoneInfo("America/New_York"))
    return datetime(et.year, et.month, et.day, 20, tzinfo=UTC)


# Settings fields that reach anything outside this process. Matched
# case-insensitively against the environment, the way pydantic-settings
# reads it. LLM keys are deliberately absent (see the module docstring).
OUTBOUND_ENV = (
    "alpaca_api_key", "alpaca_secret_key", "telegram_bot_token",
    "smtp_host", "smtp_user", "smtp_password", "smtp_from", "notify_to",
    "ntfy_url", "agent_webhook_url", "agent_webhook_token",
    "publish_url", "publish_token", "web_base_url", "web_token",
)

# Sample prices: illustrative, not market data.
DEMO_PRICES: dict[str, Decimal] = {
    "NVDA": Decimal("212.40"),
    "AAPL": Decimal("268.10"),
    "MSFT": Decimal("505.20"),
    "AMZN": Decimal("231.50"),  # not held: the keyless chat drafts a strategy on it
}
_PREV_CLOSE: dict[str, Decimal] = {
    "NVDA": Decimal("217.90"),
    "AAPL": Decimal("270.02"),
    "MSFT": Decimal("501.10"),
    "AMZN": Decimal("229.90"),
}
_HOLDINGS: dict[str, tuple[Decimal, Decimal]] = {  # ticker: (qty, avg entry)
    "NVDA": (Decimal(40), Decimal("188.25")),
    "AAPL": (Decimal(25), Decimal("241.60")),
}
DEMO_CASH = Decimal("86500.00")


def scrub_outbound_env(environ: MutableMapping[str, str] | None = None) -> list[str]:
    """Remove every outbound credential from `environ` (default: this
    process's own environment). Returns the removed names."""
    env = os.environ if environ is None else environ
    wanted = set(OUTBOUND_ENV)
    removed = [k for k in list(env) if k.lower() in wanted]
    for k in removed:
        del env[k]
    return removed


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def demo_token(host: str) -> str:
    """The well-known token is only ever used on a loopback bind. Anything
    reachable from another machine gets a random one."""
    return DEMO_TOKEN if is_loopback(host) else secrets.token_urlsafe(16)


# Where each sample price path passes through, as {days ago: price}. Today's
# quote and yesterday's close are added to it, and the seeded fills sit on it,
# so a fill marker on the chart touches the line.
_FILL_DAYS = {"nvda-entry": 112, "nvda-add": 47, "aapl-entry": 76}
_PATH_POINTS: dict[str, dict[int, float]] = {
    "NVDA": {400: 128.0, 230: 168.0, 160: 196.0, 112: 181.40, 80: 207.0,
             47: 199.66, 12: 221.30},
    "AAPL": {400: 205.0, 230: 228.0, 130: 251.0, 76: 241.60, 30: 263.0},
    "MSFT": {400: 418.0, 220: 471.0, 120: 512.0, 60: 488.0},
    "AMZN": {400: 186.0, 200: 214.0, 90: 205.0, 35: 236.0},
}


@functools.cache
def _sample_path(ticker: str) -> tuple[float, ...]:
    """Closes by days ago (index 0 is today): a fixed random walk pinned to
    the points above, so it looks like a price and never changes between
    runs. Illustrative, not market data."""
    return _pinned_walk(ticker, {**_PATH_POINTS[ticker], 1: float(_PREV_CLOSE[ticker]),
                                 0: float(DEMO_PRICES[ticker])}, 0.012)


def _pinned_walk(name: str, points: dict[int, float], step: float) -> tuple[float, ...]:
    rng = random.Random(f"allpath-demo-{name}")
    days = sorted(points)
    path = [0.0] * (days[-1] + 1)
    for near, far in itertools.pairwise(days):
        span = far - near
        walk = [0.0]
        for _ in range(span):
            walk.append(walk[-1] + rng.gauss(0, step))
        start, end = math.log(points[near]), math.log(points[far])
        for k in range(span + 1):
            part = k / span
            path[near + k] = round(math.exp(
                start + (end - start) * part + walk[k] - walk[-1] * part), 2)
    return tuple(path)


class DemoData(DataSource):
    """Offline market data: fixed sample quotes and a deterministic daily
    bar series. Unknown tickers raise, like a real source would."""

    def get_quote(self, ticker: str) -> Quote:
        t = ticker.strip().upper()
        if t not in DEMO_PRICES:
            raise LookupError(f"demo data has no quote for {t}")
        return Quote(ticker=t, price=DEMO_PRICES[t], as_of=datetime.now(UTC),
                     previous_close=_PREV_CLOSE[t])

    def get_bars(self, ticker: str, days: int = 365) -> list[Bar]:
        t = ticker.strip().upper()
        self.get_quote(t)  # unknown tickers raise
        path = _sample_path(t)
        today = _last_close()
        bars = []
        for i in range(min(days, len(path) - 1) - 1, -1, -1):
            close, before = path[i], path[i + 1]
            bars.append(Bar(ts=today - timedelta(days=i), open=before,
                            high=max(close, before) * 1.006,
                            low=min(close, before) * 0.994, close=close,
                            volume=1_000_000))
        return bars

    def benchmark_bars(self, ticker: str, days: int = 365) -> list[Bar]:
        """Daily closes for the dashboard's index comparison only
        (web/api/benchmarks.py): a deterministic synthetic series for the
        well-known index funds, the sample series above for the sample
        stocks, and nothing (an unknown ticker) otherwise. Never the
        network; never seen by the agent's tools."""
        t = ticker.strip().upper()
        if t not in DEMO_BENCHMARKS:
            try:
                return self.get_bars(t, days)
            except LookupError:
                return []
        path = _pinned_walk(t, DEMO_BENCHMARKS[t], 0.007)
        today = _last_close()
        return [Bar(ts=today - timedelta(days=i), open=c, high=c, low=c, close=c, volume=0)
                for i in range(min(days, len(path) - 1), -1, -1) for c in [path[i]]]


# Sample index-fund series for the demo's comparison lines, as {days ago:
# price}. Illustrative only.
DEMO_BENCHMARKS: dict[str, dict[int, float]] = {
    "SPY": {400: 618.0, 200: 655.0, 110: 644.0, 40: 688.0, 0: 680.0},
    "QQQ": {400: 540.0, 200: 581.0, 110: 566.0, 40: 622.0, 0: 610.0},
    "DIA": {400: 428.0, 200: 452.0, 0: 470.0},
    "IWM": {400: 214.0, 200: 229.0, 0: 240.0},
}


class DemoBroker(Broker):
    """A sample portfolio at fixed sample prices. Orders fill instantly and
    move this object's own shares and cash, in memory only: every demo starts
    from the same holdings. `replay` puts back the fills of a demo folder
    that is opened again."""

    name = "demo"
    is_paper = True

    def __init__(self) -> None:
        self._orders: dict[str, Order] = {}
        self._cash = DEMO_CASH
        self._holdings = dict(_HOLDINGS)
        self._next_id = 1
        self._lock = threading.Lock()

    def get_account(self) -> Account:
        equity = self._cash + sum(p.market_value for p in self.get_positions())
        return Account(equity=equity, cash=self._cash, buying_power=self._cash)

    def get_positions(self) -> list[Position]:
        out = []
        for ticker, (qty, avg) in list(self._holdings.items()):
            value = qty * DEMO_PRICES[ticker]
            out.append(Position(ticker=ticker, qty=qty, avg_entry_price=avg,
                                market_value=value, unrealized_pl=value - qty * avg))
        return out

    def get_order(self, order_id: str) -> Order:
        try:
            return self._orders[order_id]
        except KeyError:
            raise BrokerError(f"demo broker has no order {order_id}") from None

    def get_orders(self, open_only: bool = True) -> list[Order]:
        orders = list(self._orders.values())
        return [] if open_only else orders  # every demo order fills at once

    def submit_order(self, intent: OrderIntent) -> Order:
        price = DEMO_PRICES.get(intent.ticker)
        if price is None:
            raise BrokerError(f"demo broker only trades {', '.join(DEMO_PRICES)}")
        qty = intent.qty if intent.qty is not None else (
            intent.notional / price).quantize(Decimal("0.0001"))
        now = datetime.now(UTC)
        with self._lock:
            self._move(intent.ticker, intent.side, qty, price)
            order = Order(id=f"demo-{self._next_id}", ticker=intent.ticker,
                          side=intent.side, qty=intent.qty, notional=intent.notional,
                          status=OrderStatus.FILLED, filled_qty=qty,
                          filled_avg_price=price, submitted_at=now, filled_at=now)
            self._next_id += 1
            self._orders[order.id] = order
        return order

    def _move(self, ticker: str, side: OrderSide, qty: Decimal, price: Decimal) -> None:
        """Apply one fill to the sample shares and cash, or raise and change
        nothing."""
        held, avg = self._holdings.get(ticker, (Decimal(0), Decimal(0)))
        value = qty * price
        if side == OrderSide.BUY:
            if value > self._cash:
                raise BrokerError(f"not enough cash: this costs ${value:,.2f} and the demo "
                                  f"account has ${self._cash:,.2f}")
            self._cash -= value
            self._holdings[ticker] = (held + qty, (held * avg + value) / (held + qty))
            return
        if qty > held:
            raise BrokerError(f"the demo account holds only {held.normalize():f} shares of {ticker}")
        self._cash += value
        if qty == held:
            del self._holdings[ticker]
        else:
            self._holdings[ticker] = (held - qty, avg)

    def replay(self, conn: sqlite3.Connection) -> None:
        """Re-apply the simulated fills an earlier run of this demo folder
        recorded (the seeded sample trades are already in the holdings), and
        carry on numbering orders after them."""
        for r in conn.execute(
                "SELECT ticker, side, filled_qty, filled_avg_price, broker_order_id FROM trades"
                " WHERE account = 'paper' AND status = 'filled'"
                " AND broker_order_id LIKE 'demo-%' ORDER BY id"):
            number = r["broker_order_id"].removeprefix("demo-")
            if not number.isdigit() or r["ticker"] not in DEMO_PRICES:
                continue
            self._next_id = max(self._next_id, int(number) + 1)
            try:
                self._move(r["ticker"], OrderSide(r["side"]), Decimal(r["filled_qty"]),
                           Decimal(r["filled_avg_price"]))
            except (ArithmeticError, TypeError, BrokerError):
                continue  # a fill from before the demo moved its shares

    def cancel_order(self, order_id: str) -> None:
        self.get_order(order_id)  # filled already: nothing to cancel

    def get_equity_history(self, days: int) -> list[tuple[datetime, Decimal]]:
        end = self.get_account().equity
        start = Decimal(100000)
        today = _last_close()
        path = _pinned_walk("equity", {200: float(start), 130: 101600.0, 80: 99900.0,
                                       30: 102900.0, 0: float(end)}, 0.004)
        points = [(today - timedelta(days=i), Decimal(str(path[i])))
                  for i in range(len(path) - 1, 0, -1)]
        points.append((today, end))
        return points[-(days + 1):] if days >= 0 else []


# ---------------------------------------------------------------- seed data

NVDA_YAML = """\
id: nvda-ai-infra
name: NVDA - AI infrastructure core position
status: active
version: 3
authorization: confirm
thesis: >
  Core holding on data-center AI demand. Build toward a 12% weight on
  pullbacks, never chase strength. Invalidation: two straight quarters of
  data-center growth below 15%, or a lasting share loss to custom silicon.
position:
  ticker: NVDA
  target_weight: '0.12'
  max_weight: '0.15'
rules:
- id: add-on-pullback
  type: soft
  condition: price < 215 and position_weight < 0.12
  action: buy $2000
  state: armed
- id: take-profit
  type: soft
  condition: pnl_pct > 35
  action: sell 30%
  state: armed
- id: stop-loss
  type: hard
  condition: price < 170
  action: sell all
  state: armed
review:
  cadence: weekly
  invalidation: Data-center growth below 15% for two consecutive quarters
"""

AAPL_YAML = """\
id: aapl-services
name: AAPL - services margin swing
status: active
version: 2
authorization: notify
thesis: >
  Services revenue keeps lifting gross margin. Hold through the product
  cycle, take half off into strength, exit on a break of the summer low.
position:
  ticker: AAPL
  target_weight: '0.07'
  max_weight: '0.10'
rules:
- id: take-profit
  type: hard
  condition: price > 290
  action: sell 50%
  state: armed
- id: stop-loss
  type: hard
  condition: price < 225
  action: sell all
  state: armed
review:
  cadence: weekly
"""

MSFT_YAML = """\
id: msft-dip-buyer
name: MSFT - buy the next dip (draft)
status: draft
version: 1
authorization: confirm
thesis: >
  Drafted with the agent in chat: wait for a pullback under 480 before
  opening a starter position. Not live until you activate it.
position:
  ticker: MSFT
  target_weight: '0.05'
rules:
- id: starter-entry
  type: soft
  condition: position_weight == 0 and price < 480
  action: buy $3000
  state: armed
"""

STRATEGY_FILES = {
    "nvda-ai-infra": NVDA_YAML,
    "aapl-services": AAPL_YAML,
    "msft-dip-buyer": MSFT_YAML,
}

REPORT_BODY = """\
## Day summary
Sample report (demo data). Equity -0.3% on the day as NVDA gave back 2.5%.
One rule fired: **NVDA, add on pullback** (the price, $212.40, is below $215
and the weight, 8.3%, is under 12%). You asked to decide each time, so the
order is waiting under Action needed.

## Per-strategy check
- **NVDA - AI infrastructure core position:** thesis intact; the pullback
  rule fired as designed.
- **AAPL - services margin swing:** up 11% from entry. The stop at 225 now
  sits 16% below price, which gives back most of the gain.

## Lessons
- A fixed stop set at entry drifts out of date after a big move. Re-check
  stops whenever a position is more than 10% in profit.

## Proposed revisions
- **AAPL:** raise the stop from $225 to $245. It is under Action needed;
  nothing changes until you approve it.
"""


def _seed_strategies(strategies_root: Path) -> None:
    paper = strategies_root / "paper"
    paper.mkdir(parents=True, exist_ok=True)
    for sid, text in STRATEGY_FILES.items():
        (paper / f"{sid}.yaml").write_text(text)


def _seed_morning_asks(conn: sqlite3.Connection, queue) -> None:
    """MORNING_NOTE: two invented questions for the Desk. The waiting AAPL
    change is a third, which the app finds by itself."""
    from allpath_trade.morning_asks import Ask, Ctx
    from allpath_trade.store.asks import AskStore

    now = datetime.now(UTC)
    c = Ctx(SimpleNamespace(conn=conn, account="paper", queue=queue), now)
    for ticker, stance, days in (("NVDA", "Sample view: buy only on pullbacks", 30),
                                 ("MSFT", "Sample view: hold through the next earnings", 2)):
        c.views.add(subject=ticker, stance=stance, horizon="not stated", conviction="not stated",
                    invalidation="not stated", source="checkin", expires_days=days,
                    now=now - timedelta(hours=20))
    title = "NVDA: still buying only on pullbacks?"
    AskStore(conn, "paper").save(Ask(
        "view_conflict", "NVDA", title,
        [("Sample question (demo data). Orders look strong and the price has not pulled back, so "
          "your buy rule may not fire for a while.")],
        [c.view_answer("m0", "NVDA", "Still only pullbacks", f"{title} Still only pullbacks"),
         c.view_answer("m1", "NVDA", "Plan to buy $500 now", f"{title} Plan to buy $500 now",
                       what="you plan to buy $500 of NVDA", trade="buy")],
        ticker="NVDA", said=c.said("NVDA"), sig=title,
        due=(now + timedelta(days=14)).date().isoformat()), now)


def seed_demo(conn: sqlite3.Connection, strategies_root: Path, memory_root: Path) -> bool:
    """Write the sample data into a demo working directory. Idempotent: a
    second call on the same DB is a no-op and returns False."""
    from allpath_trade.memory.store import MemoryStore
    from allpath_trade.risk.gate import RiskDecision
    from allpath_trade.store.app_state import AppState
    from allpath_trade.store.journal import TradeJournal
    from allpath_trade.store.reports import ReportStore
    from allpath_trade.store.reviews import ReviewQueue
    from allpath_trade.strategy.model import RuleState
    from allpath_trade.strategy.store import StrategyStore
    from allpath_trade.web.setup_status import SETUP_DISMISSED_KEY

    app_state = AppState(conn)
    if app_state.get(SEEDED_KEY):
        return False

    _seed_strategies(strategies_root)
    strategies = StrategyStore.for_account(strategies_root, conn, account="paper")

    journal = TradeJournal(conn, account="paper")
    ok = RiskDecision(approved=True)
    fills = [
        ("NVDA", Decimal(25), Decimal("181.40"), "nvda-ai-infra",
         "initial entry: price < 185 (approved by you)", "nvda-entry"),
        ("NVDA", Decimal(15), Decimal("199.66"), "nvda-ai-infra",
         "add-on-pullback (approved by you)", "nvda-add"),
        ("AAPL", Decimal(25), Decimal("241.60"), "aapl-services",
         "entry after services beat (approved by you)", "aapl-entry"),
    ]
    for i, (ticker, qty, price, sid, reason, when) in enumerate(fills, start=1):
        intent = OrderIntent(ticker=ticker, side=OrderSide.BUY, qty=qty,
                             reason=reason, strategy_id=sid)
        ts = _last_close() - timedelta(days=_FILL_DAYS[when])
        order = Order(id=f"demo-seed-{i}", ticker=ticker, side=OrderSide.BUY,
                      qty=qty, notional=None, status=OrderStatus.FILLED,
                      filled_qty=qty, filled_avg_price=price,
                      submitted_at=ts, filled_at=ts)
        trade_id = journal.record(intent, ok, order)
        # `record` stamps now; the sample order belongs to its own day.
        conn.execute("UPDATE trades SET ts = ? WHERE id = ?", (ts.isoformat(), trade_id))
    conn.commit()

    queue = ReviewQueue(conn, executor=None, account="paper")
    # The revision first: the Desk lists the newest card on top and opens on
    # its stock, and the order is the better first thing to see.
    old = AAPL_YAML
    new = (AAPL_YAML.replace("version: 2", "version: 3")
           .replace("price < 225", "price < 245"))
    diff = "".join(difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True),
        fromfile="aapl-services.yaml (current)",
        tofile="aapl-services.yaml (proposed)"))
    revision = queue.add_strategy_revision(
        strategy_id="aapl-services", ticker="AAPL", old_yaml=old, new_yaml=new,
        diff=diff, rationale=(
            "Sample proposal (demo data) from last night's reflection: AAPL is "
            "11% above entry, so the 225 stop would give back most of the "
            "gain. Raise it to 245."))
    queue.attach_brief(int(revision), {
        "why": "AAPL is 11% above entry, so the 225 stop gives back most of the gain.",
        "risk": "A stop at 245 sits closer to the price and can trigger on a normal dip.",
        "plan": "",
        "origin": "demo"})

    price = DEMO_PRICES["NVDA"]
    order_intent = OrderIntent(ticker="NVDA", side=OrderSide.BUY,
                               notional=Decimal(2000),
                               reason="nvda-ai-infra/add-on-pullback",
                               strategy_id="nvda-ai-infra")
    handle = queue.add(
        strategy_id="nvda-ai-infra", rule_id="add-on-pullback", ticker="NVDA",
        rule_type="soft", condition="price < 215 and position_weight < 0.12",
        action="buy $2000",
        snapshot={"price": str(price), "position_weight": "0.0834",
                  "pnl_pct": "12.1"},
        intent=order_intent)
    queue.attach_analysis(int(handle), json.dumps({
        "recommendation": "approve",
        "reasoning": (
            "Sample analysis (demo data). The pullback is orderly (-4% from "
            "the high on falling volume) and nothing in the news flow touches "
            "the thesis. After this buy the weight is about 10%, still under "
            "the 12% target and the 15% cap. The risk gate pre-check passed."),
        "sources": [],
    }))
    # Sample decision brief, shown only with CARD_REASON_BRIEF on.
    queue.attach_brief(int(handle), {
        "why": "NVDA is under the 215 add trigger after an orderly -4% pullback.",
        "risk": "A deeper slide; the weight goes to about 10%, under the 15% cap.",
        "plan": "Fits the plan to add to this core holding only on pullbacks.",
        "origin": "demo"})
    strategies.set_rule_state("nvda-ai-infra", "add-on-pullback", RuleState.TRIGGERED)
    # V2 Track A: the fire behind that review, so the event feed, the day
    # page and the chart's fire marker have something real to show.
    strategies.record_fire("nvda-ai-infra", "add-on-pullback",
                           datetime.now(UTC) - timedelta(minutes=3))

    yesterday = (_last_close() - timedelta(days=1)).date().isoformat()
    ReportStore(conn, account="paper").add(
        date=yesterday, body=REPORT_BODY,
        summary="Sample report: one confirm order and one stop revision await you",
        conversation_id=None, model="demo (sample data)", tokens_used=0)

    memory = MemoryStore(memory_root, conn, account="paper")
    memory.apply("profile", None, "add",
                 "Sample profile (demo data): long-term investor, 3-5 year "
                 "horizon, fine with 20% drawdowns, wants every buy confirmed.")
    memory.apply("stock", "NVDA", "add",
                 "Core AI-infrastructure holding. Adds only on pullbacks; "
                 "watch data-center growth each quarter.")
    memory.apply("strategy", "aapl-services", "add",
                 "Stop has not moved since entry; flagged by reflection.")
    memory.apply("lesson", "trailing-stops", "add",
                 "Re-check fixed stops once a position is more than 10% in profit.")

    from allpath_trade.strategy.loader import parse_strategy_text

    for sid, text in STRATEGY_FILES.items():
        # From the file text, not `strategies.load` (which folds in SQLite
        # rule state): a snapshot must hold what the YAML says.
        strategies.snapshot_version(parse_strategy_text(sid, text), "sample version (demo data)")

    _seed_morning_asks(conn, queue)

    app_state.set(SETUP_DISMISSED_KEY, "1")
    # V2 Track A: a first visit to the demo reads as "back after two days",
    # so the Desk's catch-up panel has a gap to summarise.
    app_state.set("last_seen:paper",
                  (datetime.now(UTC) - timedelta(days=2, hours=3)).isoformat())
    app_state.set(SEEDED_KEY, datetime.now(UTC).isoformat())
    return True

