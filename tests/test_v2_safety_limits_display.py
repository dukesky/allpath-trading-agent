"""Real-model walk 3, item 2: the safety limits (risk gate) were hidden until
Approve failed. Display and advice only -- the gate's logic, its stored
reasons and how a review's status is stored are unchanged."""

from __future__ import annotations

import json
from decimal import Decimal

from allpath_trade import safety_words as sw
from allpath_trade.agent.plan_tools import register_plan_tools
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.broker.base import OrderIntent, OrderSide
from allpath_trade.llm.base import ToolCall
from allpath_trade.plan_profile import PlanStore
from allpath_trade.risk.gate import RiskLimits
from allpath_trade.store.db import connect
from tests.test_onboarding import make_client  # noqa: F401 -- fixture
from tests.test_v2_plan_check import Broker, Data

GATE_REASONS = ["order value 40000 exceeds max_order_value 5000",
                "resulting position weight 40.00% exceeds max_position_weight 25%"]


def test_gate_reasons_in_plain_words():
    assert sw.plain_reasons(GATE_REASONS) == [
        "one order may be at most $5,000; this one is $40,000",
        "one stock may be at most 25% of the account; this would make it 40%"]
    assert sw.plain_reason("daily trade limit reached (10/10)") == (
        "at most 10 trades a day, and 10 were made today")
    assert sw.plain_reason("buy would violate cash reserve minimum 1000") == (
        "at least $1,000 must always stay in cash")
    assert sw.plain_reason("something new") == "something new"
    assert sw.blocked_sentence(GATE_REASONS[:1]) == (
        "You approved it, but it was not placed: stopped by the safety limits (one order "
        "may be at most $5,000; this one is $40,000).")
    assert sw.safety_block("passes") is None
    assert sw.safety_block("could not be checked (x)") is None
    block = sw.safety_block("would be rejected: " + "; ".join(GATE_REASONS))
    assert block["text"].startswith("This would be stopped by your safety limits: one order "
                                    "may be at most $5,000; this one is $40,000; also one stock")
    assert block["settings_href"] == "/settings#brokerage"


def test_limit_lines():
    assert sw.limit_lines(RiskLimits()) == [
        "One order may be at most $5,000.", "One stock may be at most 25% of the account.",
        "At most 10 trades a day."]


def _queue_order(client, notional: str, preview: str):
    q = client.app.state.holder.get().accounts["paper"].queue
    return q.add(strategy_id="", rule_id="", ticker="NVDA", rule_type="chat",
                 condition="proposed in conversation", action="buy", snapshot={},
                 intent=OrderIntent(ticker="NVDA", side=OrderSide.BUY, notional=notional,
                                    reason="You asked to buy NVDA."),
                 source="chat", risk_preview=preview)


def test_cards_show_the_safety_limits_before_approve_and_plainly_after(make_client):
    with make_client() as client:
        rid = _queue_order(client, "40000", "would be rejected: " + "; ".join(GATE_REASONS))
        ok = _queue_order(client, "3000", "passes")
        items = {r["id"]: r for r in client.get("/api/v1/reviews").json()["reviews"]}
        assert items[rid]["safety_block"]["text"].startswith(
            "This would be stopped by your safety limits: one order may be at most $5,000")
        assert "safety_block" not in items[ok]
        page = client.get("/reviews").text
        assert "This would be stopped by your safety limits" in page
        assert "see your safety limits in Settings" in page

        r = client.post(f"/reviews/{rid}/approve")
        assert "You approved it, but it was not placed: stopped by the safety limits" in r.text
        row = client.app.state.holder.get().accounts["paper"].queue.get(rid)
        # Storage unchanged: approved, nothing submitted.
        assert row["status"] == "approved"
        assert json.loads(row["execution_result"])["submitted"] is False
        resolved = client.get("/api/v1/reviews?status=resolved").json()["reviews"]
        mine = next(i for i in resolved if i["id"] == rid)
        assert mine["blocked_text"].startswith("You approved it, but it was not placed")
        events = client.get("/api/v1/events").json()
        text = json.dumps(events)
        assert f"Approved, not placed: Buy $40,000 NVDA (order card {rid})" in text


def test_settings_lists_the_safety_limits(make_client):
    with make_client() as client:
        page = client.get("/settings").text
        assert 'id="safety-limits-card"' in page
        assert "One order may be at most $5,000." in page
        assert "MAX_ORDER_VALUE" in page


def test_plan_size_reports_the_smaller_of_the_plan_and_the_safety_limits(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    store = PlanStore(conn, "paper")
    store.accept_edit(store.propose_edit({"max_position_weight": "50%"})["id"], via="web")
    reg = ToolRegistry()
    register_plan_tools(reg, plans=store, conversations=None, conversation_id=None,
                        broker=Broker(), data=Data(), conn=conn,
                        limits=RiskLimits(max_order_value=Decimal(3000)))
    out = reg.execute(ToolCall(id="1", name="plan_size", arguments={"ticker": "ZETA"}))
    assert out.startswith("Largest buy of ZETA that would go through now: up to $3,000 "
                          "(about 30 sh at $100.00).")
    assert "Why: the safety limit for one order is $3,000." in out
    assert "Their plan alone would allow more:" in out
    assert "Size the plan allows for a buy of ZETA now: up to $10,000" in out
    # A plan limit smaller than the safety limits: the plan's size, one "also" line.
    store.accept_edit(store.propose_edit({"max_position_weight": "5%"})["id"], via="web")
    out = reg.execute(ToolCall(id="1", name="plan_size", arguments={"ticker": "ZETA"}))
    assert out.startswith("Size the plan allows for a buy of ZETA now: up to $1,000")
    assert "Also, the safety limits (Settings): the safety limit for one order is $3,000" in out
    # Without limits (as before): unchanged text.
    reg2 = ToolRegistry()
    register_plan_tools(reg2, plans=store, conversations=None, conversation_id=None,
                        broker=Broker(), data=Data(), conn=conn)
    out2 = reg2.execute(ToolCall(id="1", name="plan_size", arguments={"ticker": "ZETA"}))
    assert "safety" not in out2


def test_the_plan_names_the_per_order_cap_beside_the_one_stock_limit(make_client):
    with make_client(plan_profile=True) as client:
        c = client.app.state.holder.get()
        store = PlanStore(c.conn, "paper")
        store.accept_edit(store.propose_edit({"max_position_weight": "10%"})["id"], via="web")
        for path in ("/plan", "/partials/plan"):
            page = client.get(path).text
            assert "Most in any one stock: 10.0% of the portfolio" in page
            assert ("Separately, your safety limits stop any single order above $5,000, so a "
                    "larger position is built in more than one order.") in page
