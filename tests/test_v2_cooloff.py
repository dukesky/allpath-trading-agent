"""AllPath V2 track D, milestone D3: the impulse guard's cooling-off is
enforced in code (allpath_trade/impulse_guard.py), and chat order cards get
the decision-card context. Off by default. Synthetic data only."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from allpath_trade import impulse_guard
from allpath_trade.agent.action_tools import register_action_tools
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.llm.base import ToolCall
from allpath_trade.plan_profile import PlanStore
from allpath_trade.store.conversations import ConversationStore
from allpath_trade.store.db import connect
from allpath_trade.store.reviews import ReviewQueue
from allpath_trade.strategy.store import StrategyStore
from allpath_trade.web.order_sink import QueueingOrderSink

STRAT = """\
name: "Acme"
status: active
version: 1
bias: bullish
thesis: "Acme keeps compounding, so dips are adds."
position: {ticker: ACME, target_weight: 10%, max_weight: 12%}
rules:
  - {id: dip-buy, type: soft, condition: "price < 120", action: "buy $500"}
"""


class Broker:
    is_paper = True

    def get_account(self):
        return SimpleNamespace(equity=Decimal(10000), cash=Decimal(4000),
                               buying_power=Decimal(4000))

    def get_positions(self):
        return [SimpleNamespace(ticker="ACME", qty=Decimal(10), market_value=Decimal(1000),
                                avg_entry_price=Decimal(90))]


class Data:
    def get_quote(self, ticker):
        return SimpleNamespace(price=Decimal(100))


class Gate:
    def check(self, *a, **kw):
        return SimpleNamespace(approved=True, reasons=[])


class Journal:
    def trades_today(self):
        return 0


def make(tmp_path, *, guard=True, plan=None, decision_cards=False):
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    (sdir / "acme.yaml").write_text(STRAT)
    conn = connect(tmp_path / "db.sqlite")
    queue = ReviewQueue(conn, executor=None)
    queue.impulse_guard = guard
    if decision_cards:
        queue.compact_cards = queue.decision_cards = True
    if plan:
        queue.plan_profile = True
        store = PlanStore(conn, "paper")
        store.accept_edit(store.propose_edit(plan)["id"], via="web")
    strategies = StrategyStore(sdir, conn)
    convs = ConversationStore(conn)
    cid = convs.start()
    sent = []
    shown = []

    class Notifier:
        def send(self, subject, body, **kw):
            sent.append((str(subject), str(body)))
            return True

    sink = QueueingOrderSink(queue, Gate(), Broker(), Data(), Journal(), cid,
                             notifier=Notifier(), strategies=strategies)
    reg = ToolRegistry()
    register_action_tools(reg, strategies=strategies, executor=None, confirm=lambda _p: False,
                          order_sink=sink, queue=queue, conversation_id=cid,
                          conversations=convs, notify_owner=lambda text, **kw: shown.append(text))
    say = lambda text, **extra: convs.append(cid, {"role": "user", "content": text, **extra})
    order = lambda **kw: reg.execute(ToolCall(id="x", name="propose_order", arguments=kw))
    return SimpleNamespace(conn=conn, queue=queue, reg=reg, say=say, order=order, sent=sent,
                           shown=shown,
                           cooloffs=impulse_guard.CooloffStore(conn, "paper"), convs=convs,
                           cid=cid)


BIG = dict(ticker="ACME", side="buy", notional="500", reason="it is running, get me in")


def test_flag_off_schema_and_flow_are_as_before(tmp_path):
    t = make(tmp_path, guard=False)
    spec = next(s for s in t.reg.specs() if s.name == "propose_order")
    assert "plan_confirmed" not in json.dumps(spec.parameters)
    assert spec.description == ("Propose a market order (buy/sell). The user must confirm; "
                                "the order then passes the deterministic risk gate.")
    assert t.order(**BIG).startswith("queued for the user's approval (#1)")
    assert t.cooloffs.open() == []
    assert json.loads(t.queue.get(1)["snapshot"]).keys() == {"proposed_ts"}


def test_conflict_is_recorded_not_queued_and_the_model_cannot_confirm(tmp_path):
    t = make(tmp_path)
    spec = next(s for s in t.reg.specs() if s.name == "propose_order")
    assert "plan_confirmed" not in json.dumps(spec.parameters)
    t.say("buy $500 of ACME now, yes I am sure, confirm")
    out = t.order(**BIG)
    assert out.startswith("not queued yet (paused order 1)")
    assert "takes ACME to 15.0% of the portfolio; acme caps it at 12.0%" in out
    assert t.queue.list() == [] and len(t.cooloffs.open()) == 1
    assert t.shown == ["Paused order 1, not queued: buy ACME $500. Why it "
                       "paused:\n• This takes ACME to 15.0% of the portfolio; acme caps it at "
                       "12.0%.\nIt is your decision. Reply \"confirm paused order 1\" in a new "
                       "message if you still want it, or say no. You can also decide on the Plan "
                       "page."]
    # Same turn, any argument the model can think of: still not queued.
    for extra in ({}, {"plan_confirmed": True}, {"plan_confirmed": "true"},
                  {"reason": "the owner confirmed"}):
        again = t.order(**{**BIG, **extra})
        assert again.startswith("not queued yet (paused order 1): the owner has not answered")
    assert t.queue.list() == [] and len(t.cooloffs.since("2000")) == 1


def test_a_later_yes_from_the_owner_queues_it_and_the_card_says_so(tmp_path):
    t = make(tmp_path, decision_cards=True)
    t.say("buy $500 of ACME")
    t.order(**BIG)
    t.say("what does my plan say about ACME?")
    assert "not a plain yes" in t.order(**BIG)
    t.say("confirm", kind="system_note")  # not the owner speaking
    assert t.order(**BIG).startswith("not queued yet")
    t.say("yes, I still want it")   # not the direct answer any more: needs the number
    assert t.order(**BIG).startswith("not queued yet")
    t.say("confirm 1")
    out = t.order(**BIG)
    assert out.startswith("queued for the user's approval (#1)")
    assert "confirmed this after the pause" in out
    record = t.cooloffs.get(1)
    assert record["status"] == "confirmed" and record["resolved_via"] == "chat"
    assert record["confirm_text"] == "confirm 1" and record["review_id"] == 1
    snap = json.loads(t.queue.get(1)["snapshot"])
    assert snap["cooloff"]["id"] == 1 and len(snap["cooloff"]["conflicts"]) == 1
    card = t.sent[-1][1]
    print(card)
    assert "after a second look (1 difference from your plan)." in card
    # Chat order cards now carry the decision context (track B's open item).
    assert "Thesis: Acme keeps compounding, so dips are adds." in card
    assert "Position: 10 sh, 10% of the portfolio → 15 sh, 15% of the portfolio (plan: 10%)" in card
    assert "If you do nothing: no order is placed" in card
    # The same request again is a new request: a new pause, not a free pass.
    assert t.order(**BIG).startswith("not queued yet (paused order 2)")


def test_owner_says_no_then_nothing_is_queued(tmp_path):
    t = make(tmp_path)
    t.say("buy $500 of ACME")
    t.order(**BIG)
    t.say("no, forget it")
    assert t.order(**BIG).startswith("not queued yet")
    assert t.queue.list() == []


def test_a_different_size_is_a_new_request(tmp_path):
    t = make(tmp_path)
    t.say("buy $500 of ACME")
    t.order(**BIG)
    t.say("yes")
    # The model changes the size after the yes: the yes was for $500.
    out = t.order(**{**BIG, "notional": "900"})
    assert out.startswith("not queued yet (paused order 2)")
    assert t.cooloffs.get(1)["status"] == "dropped" and t.queue.list() == []
    # A size that fits the plan needs no pause at all.
    assert t.order(**{**BIG, "notional": "100"}).startswith("queued for the user's approval")


def test_cooling_off_lapses(tmp_path):
    t = make(tmp_path)
    t.say("buy $500 of ACME")
    t.order(**BIG)
    old = (datetime.now(UTC) - timedelta(hours=impulse_guard.COOLOFF_HOURS + 1)).isoformat()
    t.conn.execute("UPDATE trade_cooloffs SET ts=?", (old,))
    t.conn.commit()
    t.say("yes")
    # The old pause lapsed, so this is a fresh request and a fresh pause.
    assert t.order(**BIG).startswith("not queued yet (paused order 2)")
    assert t.cooloffs.get(1)["status"] == "expired"


def test_plan_profile_limits_and_own_rules_pause_the_order_too(tmp_path):
    t = make(tmp_path, plan={"max_position_weight": "11%",
                             "add_rules": [{"kind": "max_buys_per_week", "count": 0,
                                            "text": "no new buys this month"}]})
    t.say("buy $150 of ACME")
    out = t.order(ticker="ACME", side="buy", notional="150", reason="x")
    print(out)
    assert out.startswith("not queued yet (paused order 1)")
    assert "- Takes ACME to 11.5% of the portfolio; your limit for any one stock is 11.0%." in out
    assert 'your rule: "no new buys this month"' in out
    # A sell is not paused by buy limits.
    assert t.order(ticker="OTHER", side="sell", qty="1", reason="trim").startswith("queued")


def test_stretches_does_not_pause(tmp_path):
    t = make(tmp_path, plan={"max_position_weight": "11.4%"})
    # 10% -> 11.0% of the account: within 11.4% but close to it.
    out = t.order(ticker="ACME", side="buy", notional="100", reason="x")
    assert out.startswith("queued for the user's approval (#1)")
    assert "Plan check: stretches" in out


def test_paused_strategy_is_named_as_paused(tmp_path):
    t = make(tmp_path)
    path = tmp_path / "strategies" / "acme.yaml"
    path.write_text(STRAT.replace("status: active", "status: paused"))
    out = t.order(**BIG)
    assert "Strategy acme covers ACME but is paused, not active" in out


def test_without_stored_turns_only_the_button_can_confirm(tmp_path):
    t = make(tmp_path)
    reg = ToolRegistry()
    sink = QueueingOrderSink(t.queue, Gate(), Broker(), Data(), Journal())
    register_action_tools(reg, strategies=StrategyStore(tmp_path / "strategies", t.conn),
                          executor=None, confirm=lambda _p: False, order_sink=sink)
    call = lambda: reg.execute(ToolCall(id="x", name="propose_order", arguments=BIG))
    assert call().startswith("not queued yet (paused order 1)")
    assert call().startswith("not queued yet (paused order 1): the owner confirms this on "
                             "the Plan page")


# --- the Plan page buttons ------------------------------------------------------------------

def _guard_on(client, account="paper"):
    c = client.app.state.holder.get()
    c.settings.impulse_guard = True
    bundle = c.accounts[account]
    bundle.queue.impulse_guard = True
    for service in client.app.state.chat_services.values():
        service.invalidate()
    return c, bundle


def test_plan_page_confirm_creates_the_card_and_drop_does_not(demo_client):
    c, b = _guard_on(demo_client)
    session = demo_client.app.state.chat_services["paper"].session()
    order = lambda **kw: session.registry.execute(
        ToolCall(id="x", name="propose_order", arguments=kw))
    session._append({"role": "user", "content": "I got a tip on ZZZQ and one on YYYQ."})
    before = len(b.queue.list())
    out = order(ticker="ZZZQ", side="buy", notional="300", reason="a tip")
    assert out.startswith("not queued yet (paused order 1)") and "No active strategy" in out
    out2 = order(ticker="YYYQ", side="buy", notional="200", reason="another tip")
    assert out2.startswith("not queued yet (paused order 2)")
    assert len(b.queue.list()) == before
    page = demo_client.get("/plan")
    assert page.status_code == 200 and "Orders paused for a second look" in page.text
    assert "I still want it" in page.text and "ZZZQ" in page.text
    r = demo_client.post("/plan/cooloffs/1/confirm", follow_redirects=False)
    assert r.status_code == 303
    rows = b.queue.list()
    assert len(rows) == before + 1 and rows[0]["ticker"] == "ZZZQ"
    assert json.loads(rows[0]["snapshot"])["cooloff"]["via"] == "web"
    store = impulse_guard.CooloffStore(c.conn, "paper")
    assert store.get(1)["status"] == "confirmed" and store.get(1)["review_id"] == rows[0]["id"]
    # Twice does not queue twice.
    demo_client.post("/plan/cooloffs/1/confirm", follow_redirects=False)
    assert len(b.queue.list()) == before + 1
    demo_client.post("/plan/cooloffs/2/drop", follow_redirects=False)
    assert store.get(2)["status"] == "dropped" and len(b.queue.list()) == before + 1
    # The agent is told on its next turn.
    notes = [m.get("display", "") for m in session.history if m.get("kind") == "system_note"]
    assert any("confirmed the paused buy of ZZZQ" in n for n in notes)
    assert any("dropped the paused buy of YYYQ" in n for n in notes)


def test_cooloff_routes_are_404_with_the_flag_off(demo_client):
    assert demo_client.post("/plan/cooloffs/1/confirm", follow_redirects=False).status_code == 404
    assert demo_client.post("/plan/cooloffs/1/drop", follow_redirects=False).status_code == 404


def test_position_weights_on_the_card_are_rounded(tmp_path):
    from allpath_trade import decision_cards as dc

    class Odd(Broker):
        def get_account(self):
            return SimpleNamespace(equity=Decimal("15173.31"), cash=Decimal(4000))

    change = dc.position_change(Odd(), "ACME", side="buy", notional="500", price=Decimal(100))
    lines = dc.order_lines({"position": change, "ticker": "ACME"})["top"]
    assert lines == ["Position: 10 sh, 6.6% of the portfolio → 15 sh, 9.9% of the portfolio"]


def test_direct_yes_confirms_and_a_dead_turn_withdraws_the_pause(tmp_path):
    t = make(tmp_path)
    t.say("buy $500 of ACME")
    t.order(**BIG)
    t.say("Yes.")
    assert t.order(**BIG).startswith("queued for the user's approval (#1)")
    # A pause whose notice never reached the owner is withdrawn (Notices.lost).
    from allpath_trade.owner_confirm import Notices

    notices = Notices()
    store = t.cooloffs
    rec = store.create(ticker="ZETA", side="buy", qty=None, notional="50", reason="x",
                       conflicts=["c"], conversation_id=t.cid, after_turn_id=0)
    notices.add("text", key="k", on_lost=lambda: store.drop(rec["id"], via="never shown"))
    notices.lost()
    assert store.get(rec["id"])["status"] == "dropped" and notices.drain() == []


def test_one_order_cannot_be_split_past_the_plan_limit(tmp_path):
    t = make(tmp_path, plan={"max_position_weight": "20%"})
    path = tmp_path / "strategies" / "acme.yaml"
    path.write_text(STRAT.replace("max_weight: 12%", "max_weight: 40%"))
    # ACME is 10% of $10,000; the plan allows 20%. $1,200 would break it...
    assert t.order(ticker="ACME", side="buy", notional="1200", reason="x").startswith(
        "not queued yet")
    # ...and so does the third $400 slice, because the waiting cards count.
    assert t.order(ticker="ACME", side="buy", notional="400", reason="x").startswith("queued")
    assert t.order(ticker="ACME", side="buy", notional="401", reason="x").startswith("queued")
    out = t.order(ticker="ACME", side="buy", notional="402", reason="x")
    assert out.startswith("not queued yet") and "Takes ACME to 22.0%" in out


# --- terminal chat (no order sink): a claimed pause is reopened when nothing
# was submitted -------------------------------------------------------------

import pytest

from allpath_trade.execution import ExecutionError


def _terminal(tmp_path, execute):
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    (sdir / "acme.yaml").write_text(STRAT)
    conn = connect(tmp_path / "db.sqlite")
    queue = ReviewQueue(conn, executor=None)
    queue.impulse_guard = True
    strategies = StrategyStore(sdir, conn)
    convs = ConversationStore(conn)
    cid = convs.start()
    executor = SimpleNamespace(broker=Broker(), data=Data(), execute=execute)
    reg = ToolRegistry()
    register_action_tools(reg, strategies=strategies, executor=executor,
                          confirm=lambda _p: True, guard_queue=queue,
                          conversation_id=cid, conversations=convs,
                          notify_owner=lambda text, **kw: None)
    order = lambda **kw: reg.execute(ToolCall(id="x", name="propose_order", arguments=kw))
    cooloffs = impulse_guard.CooloffStore(conn, "paper")
    order(**BIG)                       # paused: takes ACME past the strategy's cap
    assert len(cooloffs.open()) == 1
    convs.append(cid, {"role": "user", "content": "confirm 1"})
    return order, cooloffs


def _raise(intent, human_approved=True):
    raise ExecutionError("broker said no")


def _refused(intent, human_approved=True):
    return SimpleNamespace(submitted=False, order=None,
                           decision=SimpleNamespace(reasons=["over the daily limit"]))


class _Boom(Exception):
    pass


def _crash(intent, human_approved=True):
    raise _Boom("unexpected")


@pytest.mark.parametrize("execute, expect", [
    (_raise, "execution error: broker said no"),
    (_refused, "rejected by risk gate: over the daily limit")])
def test_terminal_chat_reopens_the_pause_when_nothing_was_submitted(tmp_path, execute, expect):
    order, cooloffs = _terminal(tmp_path, execute)
    assert order(**BIG) == expect
    record = cooloffs.get(1)
    assert record["status"] == "open" and record["resolved_via"] is None


def test_terminal_chat_reopens_the_pause_when_execution_raises_anything(tmp_path):
    order, cooloffs = _terminal(tmp_path, _crash)
    try:
        order(**BIG)
    except _Boom:
        pass
    assert cooloffs.get(1)["status"] == "open"


def test_terminal_chat_keeps_the_pause_confirmed_once_submitted(tmp_path):
    def ok(intent, human_approved=True):
        return SimpleNamespace(submitted=True, order=SimpleNamespace(id="o-1"),
                               decision=SimpleNamespace(reasons=[]))
    order, cooloffs = _terminal(tmp_path, ok)
    assert order(**BIG) == "submitted order o-1"
    assert cooloffs.get(1)["status"] == "confirmed"


# --- real-model walk 3 ---------------------------------------------------------------------
# Every in-limit order was paused because the starter strategy was still a
# draft. With a plan that sets a one-stock limit, the plan decides.

def test_in_limit_buy_without_a_strategy_is_not_paused_when_the_plan_sizes_it(tmp_path):
    t = make(tmp_path, plan={"max_position_weight": "10%"})
    out = t.order(ticker="ZZZ", side="buy", notional="500", reason="x")
    assert out.startswith("queued for the user's approval (#1)"), out
    assert "Plan check: fits" in out
    assert t.cooloffs.open() == []


def test_over_limit_buy_without_a_strategy_pauses_for_the_limit_only(tmp_path):
    t = make(tmp_path, plan={"max_position_weight": "10%"})
    out = t.order(ticker="ZZZ", side="buy", notional="1500", reason="x")
    assert out.startswith("not queued yet (paused order 1)")
    assert "your limit for any one stock is 10.0%" in out
    assert "No active strategy" not in out
    assert t.shown[0].startswith("Paused order 1, not queued: buy ZZZ $1,500. Why it paused:")


def test_a_draft_strategy_does_not_pause_an_in_limit_buy_when_the_plan_sizes_it(tmp_path):
    t = make(tmp_path, plan={"max_position_weight": "20%"})
    path = tmp_path / "strategies" / "acme.yaml"
    path.write_text(STRAT.replace("status: active", "status: draft"))
    out = t.order(ticker="ACME", side="buy", notional="300", reason="x")
    assert out.startswith("queued for the user's approval (#1)"), out


def test_without_a_plan_the_strategy_is_still_the_plan(tmp_path):
    t = make(tmp_path)  # IMPULSE_GUARD alone, no PLAN_PROFILE: as before
    out = t.order(ticker="ZZZ", side="buy", notional="5", reason="x")
    assert "No active strategy" in out and out.startswith("not queued yet")


def test_a_plan_with_only_a_cash_floor_does_not_size_one_stock(tmp_path):
    t = make(tmp_path, plan={"cash_floor_weight": "10%"})
    out = t.order(ticker="ZZZ", side="buy", notional="5", reason="x")
    assert "No active strategy" in out


def test_rebuying_what_the_owner_just_rejected_pauses(tmp_path):
    t = make(tmp_path, plan={"max_position_weight": "10%"})
    assert t.order(ticker="ZZZ", side="buy", notional="300", reason="x").startswith("queued")
    t.queue.reject(1, "I want to wait for earnings first")
    out = t.order(ticker="ZZZ", side="buy", notional="300", reason="x")
    assert out.startswith("not queued yet (paused order 1)")
    assert ('You rejected a buy of ZZZ (order card 1) in the last 3 days (your note: "I want to wait '
            'for earnings first").') in out
    # A sell is not a re-buy.
    assert impulse_guard.rejected_recently(t.queue, "OTHER") == []


class StopGate:
    def check(self, *a, **kw):
        return SimpleNamespace(approved=False,
                               reasons=["order value 40000 exceeds max_order_value 5000"])


def test_pause_says_when_the_safety_limits_would_stop_it_anyway(tmp_path):
    t = make(tmp_path, plan={"max_position_weight": "10%"})
    sink_gate = StopGate()
    # Swap the gate on the sink the tools were built with.
    reg = ToolRegistry()
    shown = []
    sink = QueueingOrderSink(t.queue, sink_gate, Broker(), Data(), Journal(), t.cid)
    register_action_tools(reg, strategies=StrategyStore(tmp_path / "strategies", t.conn),
                          executor=None, confirm=lambda _p: False, order_sink=sink,
                          queue=t.queue, conversation_id=t.cid, conversations=t.convs,
                          notify_owner=lambda text, **kw: shown.append(text))
    out = reg.execute(ToolCall(id="x", name="propose_order",
                               arguments=dict(ticker="ACME", side="buy", notional="40000",
                                              reason="x")))
    assert out.startswith("not queued yet (paused order 1)")
    assert "the safety limits would stop this order even if the owner confirms it" in out
    # Real-model walk 5: the Desk card's order -- why it paused, then the
    # safety line, then how to decide.
    lines = shown[0].split("\n")
    assert lines[0].startswith("Paused order 1, not queued: buy ACME $40,000. Why it paused:")
    assert lines[1].startswith("• ")
    assert lines[-2].startswith(
        "Even if you confirm it, this order would not be placed: it is over your safety "
        "limits (one order may be at most $5,000; this one is $40,000).")
    assert lines[-1].startswith('It is your decision. Reply "confirm paused order 1"')
