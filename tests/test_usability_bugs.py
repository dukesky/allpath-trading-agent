"""Usability round: the server side of the bugs found while walking the app."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from allpath_trade import cli
from allpath_trade.broker.base import BrokerError, OrderIntent, OrderSide
from allpath_trade.demo import DEMO_CASH, DEMO_PRICES, DemoBroker
from allpath_trade.web.markdown import render_markdown

NEW_YAML = """\
id: amzn-starter
name: AMZN starter
status: draft
version: 1
authorization: confirm
thesis: Retail margin story.
position:
  ticker: AMZN
  target_weight: '0.05'
rules:
- id: entry
  type: soft
  condition: price < 220 and position_weight < 0.05
  action: buy $1000
"""


def _intent(ticker="NVDA", side=OrderSide.BUY, **size):
    return OrderIntent(ticker=ticker, side=side, reason="t", **size)


# -- (a) demo fills move the demo portfolio --------------------------------


def test_demo_buy_moves_shares_and_cash():
    b = DemoBroker()
    before = {p.ticker: p for p in b.get_positions()}["NVDA"]
    equity = b.get_account().equity
    order = b.submit_order(_intent(qty=Decimal(10)))
    after = {p.ticker: p for p in b.get_positions()}["NVDA"]
    assert after.qty == before.qty + 10
    cost = 10 * DEMO_PRICES["NVDA"]
    assert after.avg_entry_price == (before.qty * before.avg_entry_price + cost) / after.qty
    account = b.get_account()
    assert account.cash == DEMO_CASH - cost == account.buying_power
    assert account.equity == equity
    assert order.filled_qty == 10


def test_demo_sell_all_closes_the_position_and_new_ticker_opens_one():
    b = DemoBroker()
    b.submit_order(_intent("AAPL", OrderSide.SELL, qty=Decimal(25)))
    b.submit_order(_intent("MSFT", qty=Decimal(1)))
    assert {p.ticker for p in b.get_positions()} == {"NVDA", "MSFT"}
    assert b.get_account().cash == DEMO_CASH + 25 * DEMO_PRICES["AAPL"] - DEMO_PRICES["MSFT"]


def test_demo_refuses_an_oversell_and_an_unaffordable_buy_without_moving():
    b = DemoBroker()
    before = (b.get_positions(), b.get_account())
    with pytest.raises(BrokerError):
        b.submit_order(_intent("AAPL", OrderSide.SELL, qty=Decimal(26)))
    with pytest.raises(BrokerError):
        b.submit_order(_intent("MSFT", qty=Decimal(1000)))
    assert (b.get_positions(), b.get_account()) == before


def test_two_demo_brokers_do_not_share_a_portfolio():
    DemoBroker().submit_order(_intent(qty=Decimal(10)))
    assert DemoBroker().get_account().cash == DEMO_CASH


def test_approving_in_the_demo_changes_the_portfolio(demo_client):
    before = demo_client.get("/api/v1/portfolio").json()
    order = next(r for r in demo_client.get("/api/v1/reviews").json()["reviews"]
                 if r["kind"] == "order")
    demo_client.post(f"/reviews/{order['id']}/approve")
    after = demo_client.get("/api/v1/portfolio").json()  # no wait for the short cache
    assert after["cash"] == pytest.approx(before["cash"] - 2000, abs=0.05)
    nvda = next(p for p in demo_client.get("/api/v1/positions").json()["positions"]
                if p["ticker"] == "NVDA")
    assert nvda["qty"] == pytest.approx(40 + 2000 / 212.40, abs=0.001)


def test_a_reopened_demo_folder_keeps_the_portfolio(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from tests.conftest import _demo

    client, token = _demo(tmp_path, monkeypatch)
    with client:
        order = next(r for r in client.get("/api/v1/reviews").json()["reviews"]
                     if r["kind"] == "order")
        client.post(f"/reviews/{order['id']}/approve")
        cash = client.get("/api/v1/portfolio").json()["cash"]
    app, _ = cli.prepare_demo(tmp_path / "demo", "127.0.0.1")
    broker = app.state.holder.get().broker
    assert float(broker.get_account().cash) == pytest.approx(cash)
    again = broker.submit_order(_intent(qty=Decimal(1)))
    rows = app.state.holder.get().conn.execute(
        "SELECT broker_order_id FROM trades").fetchall()
    assert again.id not in {r[0] for r in rows}
    assert TestClient(app) is not None


# -- (b) the port on Settings ----------------------------------------------


def test_settings_shows_the_port_the_demo_really_uses(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.chdir(tmp_path)
    seen = {}

    def run(app, host, port, log_level):
        client = TestClient(app)
        client.post("/login", data={"token": app.state.demo_token})
        seen["body"], seen["port"] = client.get("/settings").text, port

    cli.cmd_demo(str(tmp_path / "d"), "127.0.0.1", None, open_browser=False, run=run)
    assert f"Listening on 127.0.0.1:{seen['port']}" in seen["body"]
    assert "allpath-trade start</code>, so only" not in seen["body"]


# -- (c) wrapped bullets ---------------------------------------------------


def test_a_wrapped_bullet_stays_one_bullet():
    out = render_markdown("- **NVDA:** thesis intact; the pullback\n  rule fired as designed.\n"
                          "- AAPL is up. The stop\nnow sits lower.\n\nDone.")
    assert out == ("<ul><li><strong>NVDA:</strong> thesis intact; the pullback rule fired as "
                   "designed.</li><li>AAPL is up. The stop now sits lower.</li></ul><p>Done.</p>")


def test_a_wrapped_numbered_item_stays_one_item():
    assert render_markdown("1. first half\n   second half\n2. two") == (
        "<ol><li>first half second half</li><li>two</li></ol>")


def test_a_new_line_after_a_list_is_still_its_own_paragraph():
    assert render_markdown("- a\n- b\nThese are holdings.") == (
        "<ul><li>a</li><li>b</li></ul><p>These are holdings.</p>")
    assert render_markdown("- a\n## Next") == "<ul><li>a</li></ul><h3>Next</h3>"
    assert render_markdown("- a\n  - nested") == "<ul><li>a</li><li>nested</li></ul>"


def test_a_wrapped_bullet_cannot_smuggle_html():
    assert "<script>" not in render_markdown("- a\n  <script>alert(1)</script>")


# -- (d) the day page's sentence -------------------------------------------


def test_a_day_with_a_review_does_not_say_nothing_happened(demo_client):
    day = next(r["date"] for r in demo_client.get("/api/v1/reports").json()["reports"])
    view = demo_client.get(f"/api/v1/day/{day}").json()
    assert view["report"] is not None
    assert "Nothing happened" not in view["summary"]["sentence"]


def test_a_quiet_kind_is_still_something():
    from allpath_trade.web.timeline import summarize

    assert summarize([])["sentence"] == "Nothing happened"
    assert summarize([{"kind": "review_resolved"}])["sentence"] == "1 decision"
    assert summarize([{"kind": "strategy_version"}] * 2)["sentence"] == "2 strategy saves"


# -- (e) a ticker whose first strategy is still a waiting draft -------------


@pytest.fixture
def waiting(demo_client):
    b = demo_client.app.state.holder.get()
    rid = int(b.queue.add_strategy_revision(
        strategy_id="amzn-starter", ticker="AMZN", old_yaml="", new_yaml=NEW_YAML, diff="",
        rationale="r", source="chat", is_new=True))
    return demo_client, rid


def test_a_waiting_draft_is_described_not_missing(waiting):
    client, rid = waiting
    r = client.get("/api/v1/strategies/amzn-starter")
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "proposed" and d["waiting_review_id"] == rid
    assert d["ticker"] == "AMZN" and d["rules"][0]["id"] == "entry"
    assert d["pending"][0]["id"] == rid and d["versions"] == []
    listing = client.get("/api/v1/strategies").json()
    assert listing["waiting_drafts"] == [{"id": "amzn-starter", "ticker": "AMZN",
                                          "name": "AMZN starter", "review_id": rid,
                                          "price": d["price"],
                                          "day_change_pct": pytest.approx(
                                              (d["price"] / d["previous_close"] - 1) * 100)}]
    assert "amzn-starter" not in {s["id"] for s in listing["strategies"]}


def test_the_page_of_a_waiting_draft_leads_to_the_draft(waiting):
    client, _rid = waiting
    r = client.get("/strategies/amzn-starter", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/reviews")


def test_a_rejected_draft_and_the_other_account_stay_missing(waiting):
    client, rid = waiting
    assert client.get("/api/v1/strategies/amzn-starter?account=shadow").status_code == 404
    client.post(f"/reviews/{rid}/reject")
    assert client.get("/api/v1/strategies/amzn-starter").status_code == 404
    assert client.get("/api/v1/strategies").json()["waiting_drafts"] == []


# -- (f) "Skip for now" on step 1 -------------------------------------------


def test_skip_on_step_one_goes_to_step_two(demo_client):
    r = demo_client.post("/setup/skip", data={"step": "1"}, follow_redirects=False)
    assert r.headers["location"] == "/setup?step=2"


@pytest.mark.parametrize("data", [{}, {"step": "2"}, {"step": "x"}])
def test_other_skips_still_leave_the_wizard(demo_client, data):
    r = demo_client.post("/setup/skip", data=data, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"


# -- (g) the old dashboard's trades -----------------------------------------


def test_dashboard_trades_are_newest_first(demo_client):
    body = demo_client.get("/dashboard").text.split("Recent trades", 1)[1]
    # Seeded: NVDA 112 days ago, NVDA 47 days ago, AAPL 76 days ago.
    from allpath_trade.web.routes.dashboard import recent_trades

    b = demo_client.app.state.holder.get()
    days = [r["ts"] for r in recent_trades(b.journal, 8)]
    assert days == sorted(days, reverse=True)
    assert "AAPL" in body


def test_recent_trades_reads_the_date_not_the_row_number():
    from allpath_trade.web.routes.dashboard import recent_trades

    now = datetime.now(UTC)
    rows = [{"id": i, "ts": (now - timedelta(days=d)).isoformat()} for i, d in
            ((3, 5), (2, 1), (1, 9))]
    journal = SimpleNamespace(recent=lambda limit: rows[:limit])
    assert [r["id"] for r in recent_trades(journal, 2)] == [2, 3]
