"""Approving returns what really happened, as fields, when JSON is asked for."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from allpath_trade import market_hours
from allpath_trade.broker.base import Order, OrderIntent, OrderSide, OrderStatus
from allpath_trade.config import Settings
from allpath_trade.web.app import create_app
from tests.helpers import CONFIGURED_KEYS
from tests.test_sentinel import FakeBroker

JSON = {"Accept": "application/json"}


class SlowBroker(FakeBroker):
    """Accepts an order and reports `later` on the follow-up poll."""

    later = OrderStatus.SUBMITTED

    def submit_order(self, intent):
        self.order = Order(id="o-1", ticker=intent.ticker, side=intent.side, qty=intent.qty,
                           notional=intent.notional, status=OrderStatus.SUBMITTED,
                           filled_qty=Decimal(0), filled_avg_price=None,
                           submitted_at=datetime.now(UTC), filled_at=None)
        return self.order

    def get_order(self, order_id):
        if self.later == OrderStatus.SUBMITTED:
            return self.order
        filled = self.later == OrderStatus.FILLED
        return self.order.model_copy(update={
            "status": self.later, "filled_qty": Decimal(2) if filled else Decimal(0),
            "filled_avg_price": Decimal("101.5") if filled else None,
            "filled_at": datetime.now(UTC) if filled else None})


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "strategies").mkdir()
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="secret", **CONFIGURED_KEYS)
    with TestClient(create_app(settings, broker=SlowBroker())) as c:
        c.post("/login", data={"token": "secret"})
        yield c


def _queue(client, account="paper", **size) -> int:
    c = client.app.state.holder.get()
    b = c if account == "paper" else c.accounts[account]
    intent = OrderIntent(ticker="AAPL", side=OrderSide.BUY, reason="r", strategy_id="s1",
                         **(size or {"notional": Decimal(200)}))
    return int(b.queue.add(strategy_id="s1", rule_id="r1", ticker="AAPL", rule_type="soft",
                           condition="price < 1", action="buy", snapshot={}, intent=intent))


def _approve(client, rid):
    return client.post(f"/reviews/{rid}/approve", headers=JSON)


def test_demo_fill_has_quantity_and_price(demo_client):
    rid = next(r["id"] for r in demo_client.get("/api/v1/reviews").json()["reviews"]
               if r["kind"] == "order")
    body = _approve(demo_client, rid).json()
    assert body["ok"] is True and body["outcome"] == "filled"
    assert body["filled_price"] == 212.4
    assert body["filled_qty"] == pytest.approx(9.4162)
    assert body["message"] == "Filled: 9.4162 shares at $212.40."
    again = _approve(demo_client, rid)
    assert again.status_code == 409 and again.json()["outcome"] == "not_processed"
    assert demo_client.get(f"/api/v1/reviews/{rid}").json()["result"]["outcome"] == "filled"


def test_a_form_post_still_gets_the_redirect(demo_client):
    rid = next(r["id"] for r in demo_client.get("/api/v1/reviews").json()["reviews"]
               if r["kind"] == "order")
    r = demo_client.post(f"/reviews/{rid}/approve", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/reviews"


def test_a_closed_market_order_is_queued_with_a_time(client, monkeypatch):
    real = market_hours.next_us_market_open
    saturday = datetime(2026, 12, 19, 17, tzinfo=UTC)
    monkeypatch.setattr(market_hours, "is_us_market_open", lambda now=None: False)
    monkeypatch.setattr(market_hours, "next_us_market_open", lambda now=None: real(saturday))
    body = _approve(client, _queue(client)).json()
    assert body["ok"] is True and body["outcome"] == "queued"
    assert body["filled_qty"] is None and body["filled_price"] is None
    assert body["may_fill_from"] == "2026-12-21T09:30:00-05:00"
    assert "Monday, December 21" in body["message"]


def test_an_open_market_order_is_queued_without_an_invented_time(client, monkeypatch):
    monkeypatch.setattr(market_hours, "is_us_market_open", lambda now=None: True)
    body = _approve(client, _queue(client)).json()
    assert body["outcome"] == "queued" and body["may_fill_from"] is None


def test_the_follow_up_poll_fill_is_what_is_reported(client):
    client.app.state.holder.get().broker.later = OrderStatus.FILLED
    body = _approve(client, _queue(client)).json()
    assert (body["outcome"], body["filled_qty"], body["filled_price"]) == ("filled", 2.0, 101.5)


def test_a_broker_rejection_is_refused_not_ok(client):
    client.app.state.holder.get().broker.later = OrderStatus.REJECTED
    body = _approve(client, _queue(client)).json()
    assert body["ok"] is False and body["outcome"] == "refused"
    assert body["refused_by"] == "broker" and body["reasons"]


def test_a_safety_limit_refusal_says_why(client):
    body = _approve(client, _queue(client, notional=Decimal(900000))).json()
    assert body["ok"] is False and body["outcome"] == "refused"
    assert body["refused_by"] == "safety_limits"
    assert any("one order may be at most" in r for r in body["reasons"])


def test_a_failed_placement_is_not_called_refused(client, monkeypatch):
    broker = client.app.state.holder.get().broker
    monkeypatch.setattr(broker, "submit_order",
                        lambda intent: (_ for _ in ()).throw(RuntimeError("timed out")))
    body = _approve(client, _queue(client)).json()
    assert body["ok"] is False and body["outcome"] == "failed"
    assert body["reasons"] == ["timed out"]


def test_a_missing_item_is_404_json(client):
    r = _approve(client, 999)
    assert r.status_code == 404 and r.json()["outcome"] == "not_found"


def test_a_shadow_rejection_carries_the_ledger_note(client):
    c = client.app.state.holder.get()
    b = c.accounts["shadow"]
    b.broker.set_cash(Decimal(100000))
    b.broker._data = type("NoQuotes", (), {"get_quote": lambda self, t: 1 / 0})()
    body = _approve(client, _queue(client, "shadow")).json()
    assert body["account"] == "shadow" and body["ledger_only"] is True
    assert body["outcome"] == "refused" and "no quote available" in body["reasons"][0]


def test_revision_approval_is_applied(demo_client):
    rid = next(r["id"] for r in demo_client.get("/api/v1/reviews").json()["reviews"]
               if r["kind"] == "strategy_revision")
    body = _approve(demo_client, rid).json()
    assert body["ok"] is True and body["outcome"] == "applied"
    assert "Revision applied" in body["message"]
