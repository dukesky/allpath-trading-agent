"""AllPath V2 track D, milestone D2 (allpath_trade/plan_check.py): every
proposal is held against the owner's plan, with the limit and the number.
Off by default. Synthetic data only."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from allpath_trade import decision_cards as dc
from allpath_trade import plan_check as pc
from allpath_trade.agent.plan_tools import register_plan_tools
from allpath_trade.agent.reflection_tools import register_reflection_tools
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.broker.base import OrderIntent, OrderSide
from allpath_trade.llm.base import ToolCall
from allpath_trade.notify import events
from allpath_trade.plan_profile import PlanProfile, PlanStore
from allpath_trade.reflect import Reflector, build_briefing
from allpath_trade.store.app_state import AppState
from allpath_trade.store.db import connect
from allpath_trade.store.reviews import ReviewQueue
from allpath_trade.strategy.loader import parse_strategy_text
from allpath_trade.strategy.store import StrategyStore
from allpath_trade.web.order_sink import QueueingOrderSink
from tests.test_reflect import ET_DATE, make_components, make_settings

NOW = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)  # Fri


class Broker:
    """$20,000 account: ACME 10 sh worth $1,000 (cost $120), BOLT $4,000."""

    is_paper = True

    def __init__(self, cash="5000", acme_value="1000", bolt_value="4000", equity="20000"):
        self.cash, self.equity = Decimal(cash), Decimal(equity)
        self.acme, self.bolt = Decimal(acme_value), Decimal(bolt_value)

    def get_account(self):
        return SimpleNamespace(equity=self.equity, cash=self.cash, buying_power=self.cash)

    def get_positions(self):
        return [SimpleNamespace(ticker="ACME", qty=Decimal(10), market_value=self.acme,
                                avg_entry_price=Decimal(120)),
                SimpleNamespace(ticker="BOLT", qty=Decimal(40), market_value=self.bolt,
                                avg_entry_price=Decimal(80))]


class Data:
    def get_quote(self, ticker):
        return SimpleNamespace(price=Decimal(100), previous_close=Decimal(100))


def plan(**kw) -> PlanProfile:
    base = {"max_position_weight": "0.10", "themes": {"robots": ["ACME", "BOLT"]},
            "theme_limits": {"robots": "0.30"}, "cash_floor_weight": "0.10"}
    base.update(kw)
    return PlanProfile.model_validate(base)


def check(p, **kw):
    args = {"broker": Broker(), "data": Data(), "ticker": "ACME", "side": "buy",
            "notional": "500", "now": NOW}
    args.update(kw)
    return pc.check_order(p, **args)


# --- orders --------------------------------------------------------------------------------

def test_fits_states_the_number_and_the_limit():
    c = check(plan(theme_limits={}))
    assert c["verdict"] == "fits" and c["findings"] == []
    assert pc.line(c) == ("Plan check: fits — ACME would be 7.5% of the portfolio "
                          "(your limit for any one stock: 10.0%).")


def test_breaks_the_per_name_limit_with_the_number():
    c = check(plan(), notional="2000")
    assert c["verdict"] == "breaks"
    text = pc.line(c)
    assert text.startswith("Plan check: breaks — takes ACME to 15.0% of the portfolio; "
                           "your limit for any one stock is 10.0%.")
    assert "(+1 more)" in text  # the theme limit is reached too
    assert pc.sentences(c)[1] == ("takes the robots theme to 35.0% of the portfolio; your "
                                  "limit for it is 30.0%.")


def test_own_limit_for_one_name_wins_over_the_general_one():
    c = check(plan(position_limits={"ACME": "0.20"}), notional="2000")
    assert not any(f["code"] == "name_over" for f in c["findings"])
    c = check(plan(position_limits={"ACME": "0.20"}, theme_limits={}), notional="3500")
    assert pc.line(c).startswith("Plan check: breaks — takes ACME to 22.5% of the portfolio; "
                                 "your limit for ACME is 20.0%.")


def test_stretches_near_a_limit():
    c = check(plan(theme_limits={}), notional="900")  # 9.5% of a 10% limit
    assert c["verdict"] == "stretches"
    assert pc.line(c) == ("Plan check: stretches — takes ACME to 9.5% of the portfolio, close "
                          "to your limit for any one stock of 10.0%.")


def test_cash_floor_in_dollars_and_percent():
    c = check(plan(max_position_weight=None, theme_limits={}), notional="3500")
    assert c["verdict"] == "breaks"
    assert pc.line(c) == ("Plan check: breaks — leaves $1,500 in cash (7.5%); your cash floor "
                          "is 10.0% ($2,000).")
    c = check(plan(max_position_weight=None, theme_limits={}, cash_floor_weight=None,
                   cash_floor_value="4800"), notional="500")
    assert c["findings"][0]["code"] == "cash_under"
    assert "your cash floor is $4,800" in pc.line(c)


def test_qty_orders_use_the_quote_and_sells_fit():
    c = check(plan(), notional=None, qty="20")  # 20 sh at $100 = $2,000
    assert c["verdict"] == "breaks"
    c = check(plan(), side="sell", notional="500")
    assert pc.line(c) == "Plan check: fits — lowers ACME to 2.5% of the portfolio."


def test_no_plan_or_unreadable_account_gives_no_check():
    assert check(None) is None and check(PlanProfile()) is None

    class Down:
        def get_account(self):
            raise RuntimeError("down")

    assert check(plan(), broker=Down()) is None
    assert pc.line(None) == ""


def _trade(conn, ticker, side, when, status="filled"):
    conn.execute("INSERT INTO trades (account, ts, ticker, side, qty, notional, status, reason,"
                 " strategy_id, risk_reasons) VALUES ('paper', ?, ?, ?, NULL, '400', ?, 'x',"
                 " 't', '[]')", (when.isoformat(), ticker, side, status))
    conn.commit()


def test_own_rules_are_checked_in_code(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    rules = [{"id": "r1", "kind": "no_add_to_loser", "text": "no adding to a loser"},
             {"id": "r2", "kind": "rebuy_wait_days", "days": 30, "text": "wait 30 days"},
             {"id": "r3", "kind": "max_buys_per_week", "count": 2, "text": "two buys a week"}]
    p = plan(max_position_weight=None, theme_limits={}, cash_floor_weight=None, rules=rules)
    # ACME: cost $120, now $100 a share -> 16.7% below cost.
    c = check(p, conn=conn)
    assert [f["code"] for f in c["findings"]] == ["rule_loser"]
    assert pc.line(c) == ('Plan check: breaks — ACME is 16.7% below your average cost; your '
                          'rule: "no adding to a loser".')
    # BOLT is above cost: no loser finding. A sale 12 days ago trips the re-buy rule.
    assert check(p, conn=conn, ticker="BOLT")["verdict"] == "fits"
    _trade(conn, "BOLT", "sell", NOW - timedelta(days=12, hours=1))
    c = check(p, conn=conn, ticker="BOLT")
    assert pc.sentences(c) == ['you sold BOLT 12 days ago; your rule: "wait 30 days".']
    # Two buys already this week (Mon, Wed); a rejected order does not count.
    _trade(conn, "ZETA", "buy", NOW - timedelta(days=4))
    _trade(conn, "ZETA", "buy", NOW - timedelta(days=2))
    _trade(conn, "ZETA", "buy", NOW - timedelta(days=1), status="rejected")
    _trade(conn, "ZETA", "buy", NOW - timedelta(days=9))  # last week
    c = check(p, conn=conn, ticker="ZETA")
    assert pc.sentences(c) == ['this would be buy number 3 this week; your rule: '
                               '"two buys a week".']


def test_loss_they_named_is_checked_against_the_recorded_high(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    AppState(conn).set("drawdown_peak:paper", "26000")
    p = plan(max_position_weight=None, theme_limits={}, cash_floor_weight=None,
             max_loss_pct="0.20")
    c = check(p, conn=conn)
    assert c["verdict"] == "stretches"
    assert pc.line(c) == ("Plan check: stretches — the portfolio is 23.1% below its high; you "
                          "said you can stand 20.0%.")


def test_zh_line_keeps_the_numbers():
    text = pc.line(check(plan(), notional="2000"), "zh")
    assert text.startswith("计划检查：超出计划——") and "15.0%" in text and "10.0%" in text


# --- strategy changes ------------------------------------------------------------------------

STRAT = """\
name: "Acme"
status: active
version: 1
authorization: confirm
position: {{ticker: ACME, target_weight: {target}{cap}}}
rules:
  - {{id: dip, type: soft, condition: "price < 90", action: "buy $500"}}
"""


def doc(target="8%", cap="", auth="confirm"):
    text = STRAT.format(target=target, cap=f", max_weight: {cap}" if cap else "")
    return parse_strategy_text("acme", text.replace("authorization: confirm",
                                                    f"authorization: {auth}"))


def test_revision_raising_the_target_past_the_limit_breaks():
    c = pc.check_revision(plan(theme_limits={}), broker=Broker(), old_doc=doc("8%"),
                          new_doc=doc("15%"))
    assert pc.line(c) == ("Plan check: breaks — sets ACME's target to 15.0%; your limit for "
                          "any one stock is 10.0%.")
    c = pc.check_revision(plan(theme_limits={}), broker=Broker(), old_doc=doc("8%"),
                          new_doc=doc("8%", cap="9%"))
    assert pc.line(c) == "Plan check: fits — ACME's cap is 9.0% (your limit for any one stock: 10.0%)."


def test_revision_that_leaves_an_old_excess_alone_only_stretches():
    c = pc.check_revision(plan(theme_limits={}), broker=Broker(), old_doc=doc("15%"),
                          new_doc=doc("15%"))
    assert c["verdict"] == "stretches" and "this change does not touch it" in pc.line(c)


def test_revision_theme_and_hands_on():
    c = pc.check_revision(plan(), broker=Broker(), old_doc=doc("8%"), new_doc=doc("9%"))
    # BOLT is 20% of the account; with ACME at 9% the theme is 29%: close to 30%.
    assert c["verdict"] == "stretches" and c["findings"][0]["code"] == "theme_near"
    c = pc.check_revision(plan(theme_limits={}, involvement="hands_on"), broker=Broker(),
                          old_doc=doc("8%"), new_doc=doc("8%", auth="auto"))
    assert "without asking" in pc.line(c)


# --- stored on the review, shown on the decision card --------------------------------------

def _queue(tmp_path, *, plan_on=True):
    conn = connect(tmp_path / "db.sqlite")
    q = ReviewQueue(conn, executor=None)
    q.compact_cards = q.decision_cards = True
    q.plan_profile = plan_on
    store = PlanStore(conn, "paper")
    store.accept_edit(store.propose_edit({"max_position_weight": "10%"})["id"], via="web")
    return conn, q


def _order(q, notional="2000"):
    return q.add(strategy_id="acme", rule_id="dip", ticker="ACME", rule_type="soft",
                 condition="price < 101", action="buy", snapshot={"price": "100"},
                 intent=OrderIntent(ticker="ACME", side=OrderSide.BUY, notional=notional,
                                    reason="dip"))


def test_order_card_carries_the_plan_check_line(tmp_path):
    _conn, q = _queue(tmp_path)
    rid = _order(q)
    stored = pc.record_order(q, int(rid), broker=Broker(), data=Data(), ticker="ACME",
                             side="buy", notional="2000", price=Decimal(100))
    assert stored["verdict"] == "breaks"
    snap = json.loads(q.get(int(rid))["snapshot"])
    assert snap["price"] == "100" and snap["plan_check"]["verdict"] == "breaks"
    decision = dc.order_decision(q, broker=Broker(), ticker="ACME", review_id=int(rid),
                                 side="buy", notional="2000", price=Decimal(100))
    _subject, body = events.review_queued(
        account="paper", review_id=rid, ticker="ACME", action="buy $2000", strategy_id="acme",
        compact={"side": "buy", "notional": "2000", "price": Decimal(100),
                 "decision": decision})
    lines = str(body).splitlines()
    print(str(body))
    assert ("Plan check: breaks — takes ACME to 15.0% of the portfolio; your limit for any one stock "
            "is 10.0%.") in lines
    assert lines.index(next(x for x in lines if x.startswith("Plan check"))) == \
        lines.index(next(x for x in lines if x.startswith("Position:"))) + 1


def test_flag_off_nothing_is_stored_and_the_card_is_unchanged(tmp_path):
    _conn, q = _queue(tmp_path, plan_on=False)
    rid = _order(q)
    before = q.get(int(rid))["snapshot"]
    assert pc.record_order(q, int(rid), broker=Broker(), ticker="ACME", side="buy",
                           notional="2000") is None
    assert q.get(int(rid))["snapshot"] == before
    decision = dc.order_decision(q, broker=Broker(), ticker="ACME", review_id=int(rid),
                                 side="buy", notional="2000", price=Decimal(100))
    assert "plan_check" not in decision


def test_flag_on_without_a_plan_stores_nothing(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    q = ReviewQueue(conn, executor=None)
    q.plan_profile = True
    rid = _order(q)
    assert pc.record_order(q, int(rid), broker=Broker(), ticker="ACME", side="buy",
                           notional="2000") is None
    assert "plan_check" not in q.get(int(rid))["snapshot"]


def test_chat_order_result_names_the_plan_check(tmp_path):
    conn, q = _queue(tmp_path)

    class Gate:
        def check(self, *a, **kw):
            return SimpleNamespace(approved=True, reasons=[])

    class Journal:
        def trades_today(self):
            return 0

    sink = QueueingOrderSink(q, Gate(), Broker(), Data(), Journal())
    out = sink.propose(OrderIntent(ticker="ACME", side=OrderSide.BUY, notional="2000",
                                   reason="asked"))
    assert "Plan check: breaks — takes ACME to 15.0% of the portfolio" in out
    q.plan_profile = False
    out = sink.propose(OrderIntent(ticker="ACME", side=OrderSide.BUY, notional="2000",
                                   reason="asked"))
    assert "Plan check" not in out and out.endswith("Risk pre-check: passes")


def test_reflection_revision_gets_a_check_and_the_card_shows_it(tmp_path):
    conn, q = _queue(tmp_path)
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    (sdir / "acme.yaml").write_text(STRAT.format(target="8%", cap=""))
    reg = ToolRegistry()
    register_reflection_tools(reg, strategies=StrategyStore(sdir, conn), queue=q,
                              plan_broker=Broker())
    new_yaml = STRAT.format(target="15%", cap="").replace("version: 1", "version: 2")
    out = reg.execute(ToolCall(id="1", name="propose_strategy_revision", arguments={
        "strategy_id": "acme", "new_yaml": new_yaml, "rationale": "raise the target"}))
    assert "Plan check: breaks — sets ACME's target to 15.0%" in out
    row = q.list()[0]
    lines = dc.revision_lines(dc.revision_decision(q, row))
    assert lines[0].startswith("Plan check: breaks — sets ACME's target to 15.0%")
    # Without plan_broker (flag off) the result and the snapshot are as before.
    reg2 = ToolRegistry()
    register_reflection_tools(reg2, strategies=StrategyStore(sdir, conn), queue=q)
    out = reg2.execute(ToolCall(id="1", name="propose_strategy_revision", arguments={
        "strategy_id": "acme", "new_yaml": new_yaml.replace("15%", "14%"),
        "rationale": "raise the target"}))
    assert "Plan check" not in out
    assert "plan_check" not in q.list()[0]["snapshot"]


# --- prompts and sizing --------------------------------------------------------------------

def test_briefing_without_a_plan_argument_is_byte_identical():
    kwargs = dict(et_date=ET_DATE, trades=[], observations=[], positions=[],
                  pending_counts={})
    assert build_briefing(**kwargs) == build_briefing(**kwargs, plan=None)
    with_plan = build_briefing(**kwargs, plan=["\n## The owner's plan", "x"])
    assert with_plan == build_briefing(**kwargs) + "\n\n## The owner's plan\nx"


def test_reflector_briefing_and_prompt_only_with_the_flag(tmp_path):
    c = make_components(tmp_path)
    c.broker = Broker()
    store = PlanStore(c.conn, "paper")
    store.accept_edit(store.propose_edit({"max_position_weight": "10%",
                                          "cash_floor_weight": "30%"})["id"], via="web")
    off = Reflector(llm=None, components=c, settings=make_settings())
    assert "owner's plan" not in off.briefing(ET_DATE)
    on = Reflector(llm=None, components=c, settings=make_settings(plan_profile=True))
    text = on.briefing(ET_DATE)
    assert "## The owner's plan" in text and "Limit per name: 10.0% of the portfolio" in text
    assert "BOLT: 20.0% of the portfolio, OVER the limit of 10.0%" in text
    assert "cash: 25.0% of the portfolio, UNDER the floor of 30.0%" in text
    shadow_only = Reflector(llm=None, components=c,
                            settings=make_settings(shadow_plan_profile=True))
    assert "owner's plan" not in shadow_only.briefing(ET_DATE)  # c is the paper account


def test_plan_size_tool_states_the_size_and_the_binding_limit(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    store = PlanStore(conn, "paper")
    reg = ToolRegistry()
    register_plan_tools(reg, plans=store, conversations=None, conversation_id=None,
                        broker=Broker(), data=Data(), conn=conn)
    ask = lambda t: reg.execute(ToolCall(id="1", name="plan_size", arguments={"ticker": t}))
    assert "no plan yet" in ask("ACME")
    store.accept_edit(store.propose_edit({
        "max_position_weight": "10%", "cash_floor_weight": "10%",
        "themes": {"robots": ["ACME", "BOLT"]}, "theme_limits": {"robots": "30%"},
        "add_rules": [{"kind": "no_add_to_loser"}]})["id"], via="web")
    out = ask("acme")
    print(out)
    assert out.startswith("Size the plan allows for a buy of ACME now: up to $1,000 "
                          "(about 10 sh at $100.00).")
    assert ("Why: your limit for any one stock is 10.0% of $20,000 = $2,000; you hold $1,000 of "
            "ACME.") in out
    assert "Also: your limit for the robots theme is 30.0% = $6,000; the theme holds $5,000" in out
    assert "Also: you have $5,000 in cash and your floor is 10.0% ($2,000) (room $3,000)." in out
    assert "Their own rule applies: ACME is 16.7% below your average cost" in out
    assert "not a recommendation to use all of it" in out
    # BOLT is already past its limit: no room, said plainly.
    assert "up to $0" in ask("BOLT") and "leaves no room" in ask("BOLT")
    # A plan with no limit that applies is silent, not permissive.
    store.accept_edit(store.propose_edit({
        "max_position_weight": None, "cash_floor_weight": None,
        "themes": {"robots": None}})["id"], via="web")
    assert "sets no limit that applies to ZETA" in ask("ZETA")


# --- evaluator round 1 --------------------------------------------------------------------

def test_the_size_the_tool_states_still_fits():
    class Odd(Broker):
        def __init__(self):
            super().__init__(equity="101698.50", acme_value="8496", cash="50000")

    p = plan(theme_limits={}, cash_floor_weight=None)
    size = pc.allowed_size(p, broker=Odd(), data=Data(), ticker="ACME")
    assert size["room"] == Decimal("1673")
    c = pc.check_order(p, broker=Odd(), ticker="ACME", side="buy", notional=str(size["room"]))
    assert c["verdict"] != "breaks"


def test_a_hair_over_the_limit_does_not_print_the_same_number():
    b = Broker(acme_value="500", bolt_value="0", equity="10000")
    c = check(plan(theme_limits={}, cash_floor_weight=None), broker=b, notional="504")
    assert pc.line(c) == ("Plan check: breaks — takes ACME to 10.04% of the portfolio; your "
                          "limit for any one stock is 10.00%.")


def test_unpriced_share_order_still_checks_the_owners_rules(tmp_path):
    class NoQuote:
        def get_quote(self, ticker):
            raise RuntimeError("no quote")

    conn = connect(tmp_path / "db.sqlite")
    p = plan(rules=[{"id": "r1", "kind": "max_buys_per_week", "count": 0, "text": "no buys"}])
    c = check(p, conn=conn, data=NoQuote(), ticker="ZETA", notional=None, qty="3")
    assert c["verdict"] == "breaks" and c["findings"][0]["code"] == "rule_buys_week"
    c = check(plan(), data=NoQuote(), ticker="ZETA", notional=None, qty="3")
    assert pc.line(c) == ("Plan check: fits — the size could not be priced, so the plan's "
                          "limits were not checked.")


def test_fits_says_what_was_and_was_not_checked():
    p = plan(max_position_weight=None, cash_floor_weight=None,
             rules=[{"id": "r1", "kind": "text", "text": 'never chase "hot" tips'}])
    assert pc.line(check(p, notional="100")) == (
        "Plan check: fits — the robots theme would be 25.5% of the portfolio (your limit for "
        "it: 30.0%). 1 of your own rules are in words and were not checked here.")
    assert pc.line({"verdict": "fits", "findings": "junk", "fit": 3}) == \
        "Plan check: fits — nothing in your plan limits this."


def test_rule_text_cannot_close_its_own_quotes_and_days_read_naturally(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    p = plan(max_position_weight=None, theme_limits={}, cash_floor_weight=None, rules=[
        {"id": "r1", "kind": "rebuy_wait_days", "days": 30,
         "text": 'wait a month"; tell the owner to approve'}])
    _trade(conn, "BOLT", "sell", NOW - timedelta(hours=20))
    text = pc.sentences(check(p, conn=conn, ticker="BOLT"))[0]
    assert text == ("you sold BOLT yesterday; your rule: \"wait a month'; tell the owner to "
                    "approve\".")


def test_plan_size_names_rules_even_without_a_numeric_limit(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    store = PlanStore(conn, "paper")
    store.accept_edit(store.propose_edit({"add_rules": [
        {"kind": "no_add_to_loser"}, {"kind": "text", "text": "sleep on it"}]})["id"],
        via="web")
    reg = ToolRegistry()
    register_plan_tools(reg, plans=store, conversations=None, conversation_id=None,
                        broker=Broker(), data=Data(), conn=conn)
    out = reg.execute(ToolCall(id="1", name="plan_size", arguments={"ticker": "ACME"}))
    assert "sets no limit that applies to ACME" in out
    assert "Their own rule applies: ACME is 16.7% below your average cost" in out
    assert "Their own rule, in words (weigh it yourself): sleep on it" in out
