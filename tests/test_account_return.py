"""Total return since a stated date, and per-holding totals: only when the
data supports them; money put in by hand is never a gain."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from allpath_trade.broker.base import OrderIntent, OrderSide
from allpath_trade.broker.practice import PracticeBroker
from allpath_trade.broker.shadow import ShadowLedger
from allpath_trade.data.base import DataSource, Quote
from allpath_trade.store.db import connect
from allpath_trade.web.account_return import account_return

TODAY = date(2026, 12, 18)  # a Friday


class Data(DataSource):
    price = Decimal(100)

    def get_quote(self, ticker):
        return Quote(ticker=ticker, price=self.price, previous_close=Decimal(99),
                     as_of=datetime.now(UTC))

    def get_bars(self, ticker, days):
        return []


def closes(start=date(2026, 11, 2), end=TODAY, first=100.0, step=0.5):
    out, d, v = [], start, first
    while d <= end:
        if d.weekday() < 5:
            out.append((d, v))
            v += step
        d += timedelta(days=1)
    return out


@pytest.fixture
def ledger():
    return ShadowLedger(connect(":memory:"), Data())


def daily(broker, rows):
    for day, equity in rows:
        broker._conn.execute("INSERT OR REPLACE INTO shadow_equity_daily VALUES (?, ?, '0')",
                             (day, str(equity)))
    broker._conn.commit()


def backdate(broker, ts):
    broker._conn.execute("UPDATE shadow_orders SET ts = ?", (ts,))
    broker._conn.commit()


def ret(broker, equity, spy=None, history=None):
    return account_return(broker, equity=equity, today=TODAY, history=history or [],
                          closes=lambda: spy)


def test_practice_counts_from_its_starting_cash():
    b = PracticeBroker(connect(":memory:"), Data())
    b.fund(Decimal(25000))
    backdate(b, "2026-12-01T15:00:00+00:00")
    b.submit_order(OrderIntent(ticker="AAPL", side=OrderSide.BUY, qty=Decimal(10), reason="t"))
    daily(b, [("2026-12-01", 25000), ("2026-12-10", 25100)])
    r = ret(b, 25500.0, closes())
    assert r["available"] is True and r["start"] == "2026-12-01" and r["end"] == "2026-12-18"
    assert (r["start_equity"], r["return_amount"], r["return_pct"]) == (25000.0, 500.0, 2.0)
    assert r["cash_flows"] == "none"
    sp = r["sp500"]
    spy = dict(closes())
    change = (spy[TODAY] / spy[date(2026, 12, 1)] - 1) * 100
    assert sp["change_pct"] == pytest.approx(change, abs=1e-3)
    assert sp["diff_pts"] == pytest.approx(2.0 - change, abs=1e-3)
    assert (sp["start"], sp["end"]) == ("2026-12-01", "2026-12-18")


def test_practice_reset_starts_again():
    b = PracticeBroker(connect(":memory:"), Data())
    b.fund(Decimal(25000))
    b.submit_order(OrderIntent(ticker="AAPL", side=OrderSide.BUY, qty=Decimal(10), reason="t"))
    backdate(b, "2026-12-01T15:00:00+00:00")
    b.reset(Decimal(10000))
    b._conn.execute("UPDATE shadow_orders SET ts='2026-12-08T15:00:00+00:00'"
                    " WHERE note LIKE 'practice account reset%'")
    daily(b, [("2026-12-08", 10000), ("2026-12-10", 10100)])
    r = ret(b, 10100.0)
    assert (r["start"], r["start_equity"], r["return_amount"]) == ("2026-12-08", 10000.0, 100.0)
    assert r["sp500"] is None and r["sp500_note"]


def test_a_shadow_deposit_never_counts_as_return(ledger):
    ledger.set_cash(Decimal(10000))
    ledger.set_position("AAPL", Decimal(10), Decimal(90))
    ledger.set_cash(Decimal(50000))
    backdate(ledger, "2026-12-08T20:00:00+00:00")
    daily(ledger, [("2026-12-01", 10900), ("2026-12-08", 51000), ("2026-12-09", 51100),
                   ("2026-12-10", 51200)])
    r = ret(ledger, 51611.0, closes())
    assert (r["start"], r["start_equity"]) == ("2026-12-09", 51100.0)
    assert r["return_amount"] == 511.0 and r["return_pct"] == 1.0


def test_a_change_made_today_means_no_figure_yet(ledger):
    ledger.set_cash(Decimal(10000))
    ledger.set_position("AAPL", Decimal(10), Decimal(90))
    backdate(ledger, "2026-12-18T15:00:00+00:00")
    daily(ledger, [("2026-12-01", 10900), ("2026-12-18", 11000)])
    r = ret(ledger, 11000.0, closes())
    assert r["available"] is False and r["return_pct"] is None and r["sp500"] is None
    assert "changed by hand" in r["reason"]


def test_a_late_evening_edit_belongs_to_its_new_york_day(ledger):
    ledger.set_position("AAPL", Decimal(10), Decimal(90))
    backdate(ledger, "2026-12-09T03:00:00+00:00")  # 8 December, 10 PM New York
    daily(ledger, [("2026-12-08", 1), ("2026-12-09", 1000), ("2026-12-10", 1010)])
    assert ret(ledger, 1020.0)["start"] == "2026-12-09"


def test_price_corrections_and_marks_are_not_deposits(ledger):
    ledger.set_cash(Decimal(10000))
    ledger.set_position("AAPL", Decimal(1), Decimal(90))
    backdate(ledger, "2026-12-01T15:00:00+00:00")
    order = ledger.submit_order(OrderIntent(ticker="AAPL", side=OrderSide.BUY, qty=Decimal(1),
                                            reason="t"))
    ledger.record_fill(order.id, Decimal(101))
    ledger.set_cost_unknown("AAPL", True)
    daily(ledger, [("2026-12-02", 10000), ("2026-12-03", 10100)])
    assert ret(ledger, 10100.0)["start"] == "2026-12-02"


def test_sp500_is_left_out_when_its_data_does_not_cover_the_dates(ledger):
    ledger.set_cash(Decimal(10000))
    backdate(ledger, "2026-12-01T15:00:00+00:00")
    daily(ledger, [("2026-12-02", 10000)])
    assert ret(ledger, 10100.0, None)["sp500"] is None
    assert ret(ledger, 10100.0, [])["sp500"] is None
    assert ret(ledger, 10100.0, closes(start=date(2026, 12, 7)))["sp500"] is None
    assert ret(ledger, 10100.0, closes(end=date(2026, 12, 1)))["sp500"] is None


def test_sp500_uses_the_account_value_of_its_own_last_day(ledger):
    ledger.set_cash(Decimal(10000))
    backdate(ledger, "2026-12-01T15:00:00+00:00")
    daily(ledger, [("2026-12-02", 10050), ("2026-12-17", 10200)])
    sp = ret(ledger, 12000.0, closes(end=date(2026, 12, 17)))["sp500"]
    assert sp["end"] == "2026-12-17" and sp["account_change_pct"] == 2.0


def test_a_broker_history_says_it_cannot_see_deposits():
    history = [(datetime(2026, 12, d, 21, tzinfo=UTC), Decimal(v))
               for d, v in ((1, 100000), (2, 100500), (17, 101000))]
    paper = SimpleNamespace(name="alpaca", is_paper=True)
    r = ret(paper, 102000.0, closes(), history)
    assert r["available"] is True and r["return_pct"] == 2.0 and r["cash_flows"] == "unknown"
    assert r["note"]
    live = ret(SimpleNamespace(name="alpaca", is_paper=False), 102000.0, closes(), history)
    assert live["available"] is False and "deposits" in live["reason"]


def test_no_equity_or_no_history_is_unavailable():
    paper = SimpleNamespace(name="alpaca", is_paper=True)
    assert ret(paper, None)["available"] is False
    assert ret(paper, 1.0)["available"] is False


# -- endpoints --------------------------------------------------------------


def test_endpoint_in_the_demo(demo_client):
    r = demo_client.get("/api/v1/portfolio/return").json()
    assert r["account"] == "paper" and r["available"] is True
    assert r["return_amount"] == pytest.approx(r["equity"] - r["start_equity"], abs=0.01)
    assert r["sp500"]["diff_pts"] is not None
    shadow = demo_client.get("/api/v1/portfolio/return?account=shadow").json()
    assert shadow["available"] is False and shadow["reason"]


def test_holdings_carry_total_pl(demo_client):
    nvda = next(p for p in demo_client.get("/api/v1/positions").json()["positions"]
                if p["ticker"] == "NVDA")
    assert nvda["cost_known"] is True
    assert nvda["total_pl"] == nvda["unrealized_pl"]
    assert nvda["total_pl_pct"] == nvda["unrealized_pl_pct"]
    assert {"qty", "market_value", "day_change", "day_change_pct"} <= set(nvda)


def test_an_unknown_cost_has_no_total_pl(demo_client):
    b = demo_client.app.state.holder.get().accounts["shadow"]
    b.broker.set_position("AAPL", Decimal(2), Decimal(1))
    b.broker.set_cost_unknown("AAPL", True)
    row = demo_client.get("/api/v1/positions?account=shadow").json()["positions"][0]
    assert row["cost_known"] is False
    assert row["total_pl"] is None and row["total_pl_pct"] is None
