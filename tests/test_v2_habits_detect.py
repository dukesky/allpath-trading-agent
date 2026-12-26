"""HABITS, the detectors: what counts as a moment, kept or slipped, and
everything that must be left out. Invented tickers and prices only."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from allpath_trade import habits
from allpath_trade.habit_facts import history, live_trade
from allpath_trade.habits import (
    KEPT,
    NOT_A_MOMENT,
    SLIPPED,
    Count,
    Held,
    PlansAt,
    StopOut,
    Trade,
)
from allpath_trade.strategy.loader import parse_strategy_text
from tests.habit_world import NOW, World, et, plan

DAY = date(2026, 11, 10)  # a Tuesday
DOC = parse_strategy_text("aaaa-plan", plan())


def buy(**kw):
    base = {"ticker": "AAAA", "side": "buy", "day": DAY, "price": D(100),
            "previous_close": D(100), "held": Held(D(0), None, D(0)), "plans": PlansAt((DOC,))}
    return Trade(**{**base, **kw})


def out(verdict):
    return None if verdict is None else verdict.outcome


# --- the judges -------------------------------------------------------------

@pytest.mark.parametrize("price, close, outcome", [
    ("105", "100", SLIPPED), ("104.99", "100", KEPT), ("90", "100", KEPT),
    ("105", None, None), (None, "100", None)])
def test_chase(price, close, outcome):
    t = buy(price=D(price) if price else None, previous_close=D(close) if close else None)
    assert out(habits.judge_chase(t)) == outcome


def test_chase_never_rounds_a_move_up():
    v = habits.judge_chase(buy(price=D("104.99")))
    assert v.facts["move_pct"] == "4.9"


@pytest.mark.parametrize("price, held, plans, outcome", [
    ("95", Held(D(5), D(100), D(5)), PlansAt((DOC,)), SLIPPED),    # no buy rule at 95
    ("91", Held(D(5), D(100), D(5)), PlansAt((DOC,)), KEPT),       # `price < 92` holds
    ("92", Held(D(5), D(100), D(5)), PlansAt((DOC,)), SLIPPED),    # not below 92
    ("95", Held(D(5), D(100), D(5)), PlansAt(()), SLIPPED),        # no strategy at all
    ("100", Held(D(5), D(100), D(5)), PlansAt(()), ""),            # at the average cost
    ("95", Held(D(0), None, D(0)), PlansAt(()), ""),               # nothing held
    ("95", Held(D(5), D(100), D(0)), PlansAt(()), ""),             # all of it bought today
    ("95", Held(D(5), None, D(5)), PlansAt(()), None),             # cost not known
    ("95", None, PlansAt(()), None),
    ("95", Held(D(5), D(100), D(5)), PlansAt((), complete=False), None),
    ("91", Held(D(5), D(100), D(5)), PlansAt((DOC,), complete=False), KEPT)])
def test_average_down(price, held, plans, outcome):
    assert out(habits.judge_average_down(buy(price=D(price), held=held, plans=plans))) == outcome


def test_average_down_is_silent_when_a_rule_turns_on_an_unknown_value():
    doc = parse_strategy_text("p", plan(dip="price < 97 and position_weight < 0.05"))
    held = Held(D(5), D(100), D(5))
    assert habits.judge_average_down(buy(price=D(95), held=held, plans=PlansAt((doc,)))) is None
    # at 98 the price alone settles it
    assert out(habits.judge_average_down(
        buy(price=D(98), held=held, plans=PlansAt((doc,))))) == SLIPPED


def test_no_plan():
    assert out(habits.judge_no_plan(buy())) == KEPT
    assert out(habits.judge_no_plan(buy(plans=PlansAt(())))) == SLIPPED
    assert habits.judge_no_plan(buy(plans=PlansAt((), complete=False))) is None
    assert habits.judge_no_plan(buy(plans=None)) is None
    assert out(habits.judge_no_plan(buy(plans=None, from_rule=("aaaa-plan", "dip")))) == KEPT


@pytest.mark.parametrize("days, outcome", [(0, SLIPPED), (5, SLIPPED), (6, KEPT), (30, KEPT),
                                           (31, "")])
def test_quick_rebuy(days, outcome):
    stop = StopOut(DAY - timedelta(days=days), "aaaa-plan", "stop")
    assert out(habits.judge_quick_rebuy(buy(stop_out=stop))) == outcome


def test_quick_rebuy_needs_a_stop_out_and_only_the_first_buy_back():
    assert habits.judge_quick_rebuy(buy()) is NOT_A_MOMENT
    stop = StopOut(DAY, "aaaa-plan", "stop", bought_since=True)
    assert habits.judge_quick_rebuy(buy(stop_out=stop)) is NOT_A_MOMENT


@pytest.mark.parametrize("price, avg, plans, outcome", [
    ("120", "100", PlansAt((DOC,)), SLIPPED), ("140", "100", PlansAt((DOC,)), KEPT),
    ("139.99", "100", PlansAt((DOC,)), SLIPPED),
    ("100", "100", PlansAt((DOC,)), ""),                  # not at a gain
    ("120", None, PlansAt((DOC,)), None), ("120", "100", None, None),
    ("120", "100", PlansAt(()), ""),                      # no target to hold to
    ("120", "100", PlansAt((), complete=False), None)])
def test_sell_early(price, avg, plans, outcome):
    t = buy(side="sell", price=D(price), plans=plans,
            held=Held(D(5), D(avg) if avg else None, D(5)))
    assert out(habits.judge_sell_early(t)) == outcome


def test_sell_early_is_kept_when_another_sell_rule_held():
    doc = parse_strategy_text("p", plan(stop="price < 125"))
    t = buy(side="sell", price=D(120), held=Held(D(5), D(100), D(5)), plans=PlansAt((doc,)))
    v = habits.judge_sell_early(t)
    assert v.outcome == KEPT and v.facts["by_rule"] == "1"


@pytest.mark.parametrize("status, outcome", [("approved", KEPT), ("rejected", SLIPPED),
                                             ("expired", ""), ("superseded", "")])
def test_skip_stop(status, outcome):
    v = habits.judge_skip_stop(condition="price < 80", action="sell all", status=status)
    assert out(v) == outcome


def test_skip_stop_only_for_stops():
    for condition, action in (("price > 140", "sell 50%"), ("price < 92", "buy $500")):
        assert habits.judge_skip_stop(condition=condition, action=action,
                                      status="rejected") is NOT_A_MOMENT
    assert habits.judge_skip_stop(condition="price < 80", action="sell all", status="rejected",
                                  sold_anyway=True) is None


def test_no_comparison_on_thin_evidence():
    assert habits.compare(Count(4, 0), Count(0, 9)) == "few"
    assert habits.compare(Count(9, 0), Count(0, 4)) == "few"
    assert habits.compare(Count(3, 2), Count(1, 4)) == "less"
    assert habits.compare(Count(1, 4), Count(3, 2)) == "more"
    assert habits.compare(Count(3, 2), Count(4, 2)) == "same"
    assert habits.compare(Count(4, 1), Count(3, 2)) == "same"      # one slip fewer
    assert habits.compare(Count(14, 6), Count(1, 4)) == "same"     # more slips, smaller share
    assert habits.compare(Count(5, 0), Count(3, 2)) == "less"


# --- from the tables --------------------------------------------------------

def test_the_previous_close_is_the_one_before_the_new_york_day_of_the_fill(tmp_path):
    w = World(tmp_path)
    monday = date(2026, 11, 9)
    w.data.closes[("AAAA", date(2026, 11, 6))] = 90    # Friday
    w.data.closes[("AAAA", monday)] = 120              # that day's own close: not used
    ref = w.order(et(monday, 15, 59), "AAAA", "buy", 1, 95)
    assert w.outcomes("chase") == [(ref, SLIPPED)]
    facts = w.found("chase")[0].verdict.facts
    assert facts == {"price": "95", "close": "90", "move_pct": "5.5"}


def test_an_evening_utc_timestamp_belongs_to_the_new_york_day(tmp_path):
    w = World(tmp_path)
    w.data.closes[("AAAA", DAY)] = 50  # would make it a jump if the UTC day were used
    at = et(DAY, 19, 30)               # already the 11th in UTC
    assert at.date() == DAY + timedelta(days=1)
    w.real(at, "AAAA", "buy", 1, 100, day=DAY)
    assert [m.verdict.outcome for m in w.found("chase")] == [KEPT]


def test_missing_prices_are_skipped_and_a_split_is_no_jump(tmp_path):
    w = World(tmp_path)
    w.order(et(DAY), "AAAA", "buy", 1, 100)
    w.data.ranges[("AAAA", DAY)] = (24, 26)  # the bars were split-adjusted since
    assert w.found("chase") == []
    w.data.broken = True
    assert w.found("chase") == []
    assert [m.habit for m in w.found()] == ["no_plan"]  # the other facts still stand


def test_an_order_placed_before_the_price_moved_is_not_a_chase(tmp_path):
    w = World(tmp_path)
    w.order(et(DAY, 9, 31), "AAAA", "buy", 1, 110, placed=et(DAY - timedelta(days=1), 18))
    w.order(et(DAY, 9, 31), "BBBB", "buy", 1, 110, placed=et(DAY, 8))
    assert w.found("chase") == []


def test_average_cost_is_the_one_at_the_time(tmp_path):
    w = World(tmp_path)
    w.order(et(DAY), "AAAA", "buy", 10, 100)
    low = w.order(et(DAY + timedelta(days=1)), "AAAA", "buy", 10, 95)    # average 97.5 after
    above = w.order(et(DAY + timedelta(days=2)), "AAAA", "buy", 10, 98)  # above 97.5
    w.order(et(DAY + timedelta(days=3)), "AAAA", "buy", 10, 60)          # today's average: 88.25
    refs = [m.ref for m in w.found("average_down")]
    assert low in refs and above not in refs and len(refs) == 2
    assert w.found("average_down")[0].verdict.facts["avg"] == "100"


def test_a_position_the_records_do_not_explain_is_skipped(tmp_path):
    w = World(tmp_path)
    w.order(et(DAY), "AAAA", "buy", 10, 100)
    w.order(et(DAY + timedelta(days=1)), "AAAA", "buy", 10, 95)
    w.conn.execute("UPDATE shadow_positions SET qty='33'")
    assert w.found("average_down") == []


def test_the_strategy_version_in_force_at_the_time_decides(tmp_path):
    w = World(tmp_path)
    w.strategy("aaaa-plan", plan(dip="price < 97"))
    w.strategy("aaaa-plan", plan(dip="price < 60"), et(DAY + timedelta(days=2), 9))
    w.order(et(DAY), "AAAA", "buy", 10, 100)
    a = w.order(et(DAY + timedelta(days=1)), "AAAA", "buy", 1, 95)
    b = w.order(et(DAY + timedelta(days=3)), "AAAA", "buy", 1, 95)
    assert w.outcomes("average_down") == [(a, KEPT), (b, SLIPPED)]


def test_no_plan_reads_the_status_at_the_time(tmp_path):
    w = World(tmp_path)
    w.strategy("aaaa-plan", plan())
    w.strategy("aaaa-plan", plan(status="archived"), et(DAY + timedelta(days=2), 9))
    a = w.order(et(DAY), "AAAA", "buy", 1, 100)
    b = w.order(et(DAY + timedelta(days=3)), "AAAA", "buy", 1, 100)
    assert w.outcomes("no_plan") == [(a, KEPT), (b, SLIPPED)]


def test_a_strategy_file_with_no_history_is_not_guessed_about(tmp_path):
    w = World(tmp_path)
    (w.dir / "aaaa-plan.yaml").write_text(plan())
    w.order(et(DAY), "AAAA", "buy", 1, 100)
    w.order(et(DAY), "BBBB", "buy", 1, 100)
    assert [(m.ticker, m.verdict.outcome) for m in w.found("no_plan")] == [("BBBB", SLIPPED)]


def test_a_strategy_edited_by_hand_is_not_guessed_about(tmp_path):
    w = World(tmp_path)
    w.strategy("aaaa-plan", plan())
    (w.dir / "aaaa-plan.yaml").write_text(plan(dip="price < 10"))
    w.order(et(DAY), "AAAA", "buy", 1, 100)
    assert w.found("no_plan") == []


def test_only_the_owners_own_decisions_count(tmp_path):
    w = World(tmp_path)
    w.data.closes[("AAAA", DAY - timedelta(days=1))] = 80
    w.strategy("aaaa-plan", plan(auth="auto"))
    w.auto(et(DAY), "AAAA", "buy", 1, 91, sid="aaaa-plan")
    w.order(et(DAY, 12), "AAAA", "buy", 1, 91, by="agent", sid="aaaa-plan", rule="dip",
            rule_type="soft", condition="price < 92", action="buy $500")
    # nothing recorded who resolved it, and the agent could have
    w.order(et(DAY, 13), "AAAA", "buy", 1, 91, by=None, sid="aaaa-plan", rule="dip",
            rule_type="soft", condition="price < 92", action="buy $500")
    w.review(et(DAY), "AAAA", sid="aaaa-plan", rule="stop", rule_type="hard",
             condition="price < 80", action="sell all", status="rejected", by="agent",
             source="sentinel")
    assert w.found() == []


def test_syncs_and_opening_balances_are_not_trades(tmp_path):
    w = World(tmp_path)
    w.ledger.set_cash(D(1000))
    w.ledger.set_position("AAAA", D(10), D(200))
    w.ledger.set_position("AAAA", D(20), D(150))
    assert w.found(now=NOW) == []
    # and a buy after the hand entry still knows the cost
    w._ledger(NOW + timedelta(days=30), "AAAA", "buy", 1, 100)
    h = history(conn=w.conn, account="shadow", broker=w.ledger, strategies=w.strategies)
    assert "AAAA" not in h.book.bad


def test_one_real_trade_in_three_tables_is_one_moment_at_the_owners_price(tmp_path):
    w = World(tmp_path)
    w.order(et(DAY), "AAAA", "buy", 10, 100)                      # approved in the app
    ref = w.real(et(DAY + timedelta(days=1)), "AAAA", "buy", 10, 106,
                 day=DAY + timedelta(days=1))  # done at the broker
    assert w.outcomes("chase") == [(ref, SLIPPED)]
    assert w.outcomes("no_plan") == [(ref, SLIPPED)]


def test_two_different_real_trades_are_two(tmp_path):
    w = World(tmp_path)
    a = w.real(et(DAY), "AAAA", "buy", 10, 100)
    b = w.real(et(DAY + timedelta(days=1)), "AAAA", "buy", 3, 100)
    assert [m.ref for m in w.found("no_plan")] == [a, b]


def test_several_buys_of_one_stock_in_a_day_are_one_moment(tmp_path):
    w = World(tmp_path)
    w.order(et(DAY, 10), "AAAA", "buy", 1, 101)
    ref = w.order(et(DAY, 11), "AAAA", "buy", 1, 107)
    w.order(et(DAY, 12), "AAAA", "buy", 1, 108)
    assert w.outcomes("chase") == [(ref, SLIPPED)]


def test_a_partial_fill_counts_once_with_what_filled(tmp_path):
    w = World(tmp_path)
    oid = w._ledger(et(DAY), "AAAA", "buy", 3, 100)
    n = w._trade(et(DAY), "AAAA", "buy", 3, 100, oid, status="partially_filled")
    w._trade(et(DAY), "BBBB", "buy", 0, 100, 99, status="canceled")
    w.conn.commit()
    assert w.outcomes("no_plan") == [(f"trade:{n}", SLIPPED)]


def test_stop_cards(tmp_path):
    w = World(tmp_path)
    kw = {"sid": "aaaa-plan", "rule": "stop", "rule_type": "hard", "condition": "price < 80",
          "action": "sell all", "source": "sentinel"}
    a = w.review(et(DAY), "AAAA", status="rejected", **kw)
    w.review(et(DAY, 14), "AAAA", status="rejected", **kw)  # asked again the same day
    b = w.review(et(DAY + timedelta(days=1)), "AAAA", status="rejected", **kw)
    done = {"submitted": True, "order": {"id": "9", "status": "filled"}}
    c = w.review(et(DAY + timedelta(days=2)), "AAAA", status="approved", result=done, **kw)
    # approved, but nothing was sold: refused by the limits, failed, or cut off
    for i, result in enumerate(({"submitted": False, "order": None}, {"error": "no broker"}, None,
                                {"submitted": True, "order": {"id": "9", "status": "rejected"}})):
        w.review(et(DAY + timedelta(days=6 + i)), "AAAA", status="approved", result=result, **kw)
    assert w.outcomes("skip_stop") == [(f"review:{a}", SLIPPED), (f"review:{b}", SLIPPED),
                                       (f"review:{c}", KEPT)]


def test_a_rejected_stop_with_an_own_sale_is_left_out(tmp_path):
    w = World(tmp_path)
    w.order(et(DAY - timedelta(days=9)), "AAAA", "buy", 10, 100)
    w.review(et(DAY), "AAAA", status="rejected", sid="aaaa-plan", rule="stop", rule_type="hard",
             condition="price < 80", action="sell all", source="sentinel")
    w.order(et(DAY, 14), "AAAA", "sell", 10, 78)
    assert w.found("skip_stop") == []


def test_buying_back_after_an_automatic_stop_is_the_owners_moment(tmp_path):
    w = World(tmp_path)
    w.order(et(DAY - timedelta(days=9)), "AAAA", "buy", 10, 100)
    w.auto(et(DAY), "AAAA", "sell", 10, 79, sid="aaaa-plan", rule="stop",
           condition="price < 80", action="sell all")
    ref = w.order(et(DAY + timedelta(days=3)), "AAAA", "buy", 10, 85)
    w.order(et(DAY + timedelta(days=4)), "AAAA", "buy", 10, 85)  # adding, not buying back
    assert w.outcomes("quick_rebuy") == [(ref, SLIPPED)]


def test_sell_early_from_the_tables(tmp_path):
    w = World(tmp_path)
    w.strategy("aaaa-plan", plan(target="140"))
    w.order(et(DAY), "AAAA", "buy", 10, 100)
    ref = w.order(et(DAY + timedelta(days=3)), "AAAA", "sell", 5, 120)
    assert w.outcomes("sell_early") == [(ref, SLIPPED)]


def test_nothing_older_than_the_look_back(tmp_path):
    w = World(tmp_path)
    w.order(NOW - timedelta(days=95), "AAAA", "buy", 1, 100)
    assert w.found() == []


def test_known_prices_are_not_fetched_again(tmp_path):
    w = World(tmp_path)
    ref = w.order(et(DAY), "AAAA", "buy", 1, 100)
    assert w.outcomes("chase") == [(ref, KEPT)]
    w.data.calls = 0
    w.found("chase", known_close={ref: "100"})
    assert w.data.calls == 0


# --- a trade not made yet ---------------------------------------------------

def _live(w, **kw):
    return live_trade(conn=w.conn, account=w.account, broker=w.ledger, strategies=w.strategies,
                      data=w.data, ticker="AAAA", side="buy", **{"now": NOW, **kw})


def test_a_live_trade_reads_the_same_facts(tmp_path):
    w = World(tmp_path)
    w.data.quotes["AAAA"] = ("106", "100")
    assert habits.judge_chase(_live(w)).outcome == SLIPPED
    assert habits.judge_no_plan(_live(w)).outcome == SLIPPED
    w.strategy("aaaa-plan", plan())
    assert habits.judge_no_plan(_live(w)).outcome == KEPT


def test_a_live_trade_says_nothing_about_a_jump_it_cannot_see(tmp_path):
    w = World(tmp_path)
    w.data.quotes["AAAA"] = ("106", "100")
    assert habits.judge_chase(_live(w, now=NOW + timedelta(days=1))) is None  # a Saturday
    assert habits.judge_chase(_live(w, price="1060")) is None                 # a typing slip
    w.data.quotes["AAAA"] = ("106", None)
    assert habits.judge_chase(_live(w)) is None


# --- a trade the owner reports: which day was it? ---------------------------

FRI, MON = date(2026, 11, 6), date(2026, 11, 9)


def test_a_report_is_no_proof_of_the_day(tmp_path):
    w = World(tmp_path)
    w.data.closes[("AAAA", FRI)] = 100     # bought Friday at 106, one percent above Thursday
    w.data.closes[("AAAA", FRI - timedelta(days=1))] = 105
    ref = w.real(et(MON, 10), "AAAA", "buy", 10, 106)
    assert w.found("chase") == []
    [m] = w.found("no_plan")
    assert (m.ref, m.verdict.outcome, m.verdict.facts["reported"]) == (ref, SLIPPED, "1")


def test_the_day_the_owner_gave_decides(tmp_path):
    w = World(tmp_path)
    w.data.closes[("AAAA", FRI)] = 100
    w.data.closes[("AAAA", FRI - timedelta(days=1))] = 105
    w.real(et(MON, 10), "AAAA", "buy", 10, 106, day=FRI)
    [m] = w.found("chase")
    assert m.verdict.outcome == KEPT and m.verdict.facts["close"] == "105"
    assert m.at.date() == FRI and "reported" not in m.verdict.facts


@pytest.mark.parametrize("evidence", ["check", "card", "range"])
def test_something_else_from_that_day_dates_a_report(tmp_path, evidence):
    w = World(tmp_path)
    if evidence == "check":
        w.consult(et(MON, 9, 40), "AAAA", "buy")
    elif evidence == "card":
        rid = w.review(et(MON, 9, 40), "AAAA", status="rejected")
        w.conn.execute("UPDATE pending_reviews SET intent=? WHERE id=?",
                       ('{"ticker": "AAAA", "side": "buy"}', rid))
    else:
        w.data.ranges[("AAAA", MON)] = (104, 108)
        for back in (3, 4, 5):
            w.data.ranges[("AAAA", MON - timedelta(days=back))] = (98, 102)
    w.real(et(MON, 10), "AAAA", "buy", 10, 106)
    assert [m.verdict.outcome for m in w.found("chase")] == [SLIPPED]


@pytest.mark.parametrize("evidence", ["other side", "other day", "one day traded there too",
                                      "before the open", "no prices"])
def test_weak_evidence_does_not_date_a_report(tmp_path, evidence):
    w, at = World(tmp_path), et(MON, 10)
    if evidence == "other side":
        w.consult(et(MON, 9, 40), "AAAA", "sell")
    elif evidence == "other day":
        w.consult(et(FRI), "AAAA", "buy")
    elif evidence == "before the open":
        at = et(MON, 8)
        w.consult(et(MON, 7), "AAAA", "buy")
    else:
        w.data.ranges[("AAAA", MON)] = (104, 108)
        for back, day in ((3, (98, 102)), (4, (98, 107)), (5, (98, 102))):
            w.data.ranges[("AAAA", MON - timedelta(days=back))] = day
        w.data.broken = evidence == "no prices"
    w.real(at, "AAAA", "buy", 10, 106)
    assert w.found("chase") == []
    assert w.found("no_plan")[0].verdict.facts["reported"] == "1"


def test_an_undated_report_counts_only_if_every_possible_day_agrees(tmp_path):
    w = World(tmp_path)
    w.strategy("aaaa-plan", plan(), et(FRI, 15))          # written inside the five days
    w.strategy("bbbb-plan", plan("BBBB"), et(FRI - timedelta(days=30)))
    w.conn.execute("INSERT INTO pending_reviews (account, ts, strategy_id, rule_id, ticker,"
                   " rule_type, condition, action, snapshot, status, resolved_ts, kind) VALUES"
                   " ('shadow', ?, 'aaaa-plan', '', 'AAAA', '', '', '', '{\"is_new\": true}',"
                   " 'approved', ?, 'strategy_revision')", (et(FRI, 14).isoformat(),
                                                           et(FRI, 15).isoformat()))
    w.real(et(MON, 10), "AAAA", "buy", 1, 100)
    w.real(et(MON, 11), "BBBB", "buy", 1, 100)
    assert [(m.ticker, m.verdict.outcome) for m in w.found("no_plan")] == [("BBBB", KEPT)]


def test_an_undated_buy_below_cost_needs_the_same_cost_all_week(tmp_path):
    w = World(tmp_path)
    for t in ("AAAA", "BBBB"):
        w.order(et(FRI - timedelta(days=14)), t, "buy", 10, 100)
    w.order(et(FRI), "BBBB", "sell", 1, 90)  # the position changed inside the window
    w.order(et(FRI), "BBBB", "buy", 5, 80)
    w.real(et(MON, 10), "AAAA", "buy", 10, 95)
    w.real(et(MON, 10), "BBBB", "buy", 40, 95)
    found = {m.ticker: m.verdict.outcome for m in w.found("average_down") if "review" in m.ref}
    assert found == {"AAAA": SLIPPED}


def test_a_dated_trade_is_not_judged_on_the_hour_nobody_knows(tmp_path):
    w = World(tmp_path)
    w.strategy("aaaa-plan", plan(), et(FRI - timedelta(days=60)))
    w.strategy("aaaa-plan", plan(status="archived"), et(FRI, 12))
    w.real(et(MON, 10), "AAAA", "buy", 1, 100, day=FRI)
    assert w.found("no_plan") == []


def test_quick_rebuy_needs_both_days(tmp_path):
    w = World(tmp_path)
    stop = {"sid": "p", "rule": "stop", "condition": "price < 80", "action": "sell all"}
    for t in ("AAAA", "BBBB", "CCCC"):
        w.order(et(FRI - timedelta(days=20)), t, "buy", 10, 100)
        w.auto(et(FRI), t, "sell", 10, 79, **stop)
    w.real(et(MON, 10), "AAAA", "buy", 1, 85)                 # no day
    w.real(et(MON, 10), "BBBB", "buy", 1, 85, day=FRI)        # same day: before or after?
    ref = w.real(et(MON, 10), "CCCC", "buy", 1, 85, day=MON)
    assert w.outcomes("quick_rebuy") == [(ref, SLIPPED)]


# --- a trade the owner reports: which order was it? -------------------------

@pytest.mark.parametrize("days, qty", [(5, 10), (7, 10), (-3, 10), (2, 11), (1, 6), (1, 25)])
def test_a_report_and_its_order_are_one_decision(tmp_path, days, qty):
    w = World(tmp_path)
    w.order(et(FRI), "AAAA", "buy", 10, 106)
    at = et(FRI + timedelta(days=days), 14)
    ref = w.real(at, "AAAA", "buy", qty, 106.2)
    assert [m.ref for m in w.found("no_plan")] == [ref]
    assert "trade" not in str(w.outcomes("chase"))


def test_a_report_far_from_the_order_is_its_own_decision(tmp_path):
    w = World(tmp_path)
    a = w.order(et(FRI), "AAAA", "buy", 10, 100)
    b = w.real(et(FRI + timedelta(days=11)), "AAAA", "buy", 10, 100)
    assert [m.ref for m in w.found("no_plan")] == [a, b]


def test_one_order_filled_in_parts_is_one_decision_and_a_new_buy_is_another(tmp_path):
    w = World(tmp_path)
    w.order(et(FRI), "AAAA", "buy", 10, 100)
    a = w.real(et(MON, 10), "AAAA", "buy", 6, 100)
    w.real(et(MON + timedelta(days=1)), "AAAA", "buy", 4, 100)
    b = w.real(et(MON + timedelta(days=2)), "AAAA", "buy", 7, 100)  # the order is used up
    assert [m.ref for m in w.found("no_plan")] == [a, b]


def test_the_report_of_its_size_takes_the_order(tmp_path):
    w = World(tmp_path)
    w.order(et(FRI), "AAAA", "buy", 10, 100)
    small = w.real(et(MON, 10), "AAAA", "buy", 2, 100)
    same = w.real(et(MON + timedelta(days=1)), "AAAA", "buy", 10, 100)
    assert [m.ref for m in w.found("no_plan")] == [small, same]


def test_a_matched_report_does_not_average_down_on_its_own_order(tmp_path):
    w = World(tmp_path)
    w.order(et(FRI), "AAAA", "buy", 10, 106)
    w.real(et(MON, 10), "AAAA", "buy", 10, 100)
    assert w.found("average_down") == []


def test_a_turned_down_stop_sold_by_hand_and_told_later_is_left_out(tmp_path):
    w = World(tmp_path)
    w.order(et(FRI - timedelta(days=20)), "AAAA", "buy", 10, 100)
    w.review(et(FRI), "AAAA", status="rejected", sid="aaaa-plan", rule="stop", rule_type="hard",
             condition="price < 80", action="sell all", source="sentinel")
    w.real(et(FRI + timedelta(days=5)), "AAAA", "sell", 10, 78)
    assert w.found("skip_stop") == []


def test_a_sale_made_before_the_stop_card_and_reported_after_it_is_no_rejection(tmp_path):
    w = World(tmp_path)
    w.strategy("s1", plan("AAAA"))
    w._ledger(et(date(2026, 10, 1)), "AAAA", "buy", 100, 100)
    fri = date(2026, 11, 13)
    w.review(et(fri, 10), "AAAA", sid="s1", rule="stop", rule_type="hard",
             condition="price < 80", action="sell all", status="rejected",
             answered=et(fri, 10, 5), source="sentinel")
    assert [o for _r, o in w.outcomes("skip_stop")] == [SLIPPED]
    w.real(et(fri, 10, 30), "AAAA", "sell", 100, 79, day=date(2026, 11, 12))
    assert w.found("skip_stop") == []
