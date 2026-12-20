"""Real-model walk 5 leftovers (PLAN_PROFILE / IMPULSE_GUARD / first run, plus
web display): what is waiting and what was decided, read by code each turn;
the paused-order notice in the Desk card's order; propose a named size at
once; sizes and practice equity in cents; the starter strategy's second step;
plain plan-edit reasons; local dates; plan edits on the timeline; horizon
years from words; timeline money and notes; "Action needed" wording."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from allpath_trade import (
    decision_cards,
    demo_chat,
    impulse_guard,
    onboarding,
    owner_status,
    plan_check,
    plan_profile,
)
from allpath_trade.agent.plan_tools import register_plan_tools
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.broker.base import OrderIntent, OrderSide
from allpath_trade.broker.practice import PracticeBroker
from allpath_trade.llm.base import ToolCall
from allpath_trade.plan_profile import PlanProfile, PlanStore
from allpath_trade.store.db import connect
from allpath_trade.store.reviews import ReviewQueue
from allpath_trade.web import timeline
from allpath_trade.web.templating import templates
from tests.test_onboarding import ScriptedLLM, _say, _wait_idle, make_client  # noqa: F401
from tests.test_practice_account import FakeData

GATE_6000 = "order value 6000 exceeds max_order_value 5000"


def _order(q: ReviewQueue, ticker: str, notional: str) -> int:
    reason = f"You asked to buy ${notional} of {ticker}."
    return q.add(strategy_id="", rule_id="", ticker=ticker, rule_type="chat",
                 condition="proposed in conversation", action=reason, snapshot={},
                 intent=OrderIntent(ticker=ticker, side=OrderSide.BUY, notional=notional,
                                    reason=reason), source="chat")


def _resolve(conn, rid: int, status: str, *, note: str | None = None,
             result: dict | None = None, ts: str = "2026-12-20T00:31:00+00:00") -> None:
    conn.execute("UPDATE pending_reviews SET status=?, resolved_ts=?, resolution_note=?,"
                 " execution_result=? WHERE id=?",
                 (status, ts, note, json.dumps(result) if result else None, rid))
    conn.commit()


# -- 1: what is waiting and what was decided ----------------------------------------------

def test_status_section_says_who_decided_and_what_is_waiting(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    q = ReviewQueue(conn, None)
    draft = q.add_strategy_revision(strategy_id="aapl-starter", ticker="AAPL", old_yaml="",
                                    new_yaml="id: aapl-starter\n", diff="d", rationale="r",
                                    source="chat")
    filled = _order(q, "AAPL", "2000")
    rejected = _order(q, "NVDA", "40000")
    stopped = _order(q, "NVDA", "6000")
    _resolve(conn, filled, "approved", ts="2026-12-20T00:31:01+00:00",
             result={"submitted": True, "order": {"status": "filled"}})
    _resolve(conn, rejected, "rejected", note="too big", ts="2026-12-20T00:31:02+00:00")
    _resolve(conn, stopped, "approved", ts="2026-12-20T00:31:03+00:00",
             result={"submitted": False, "order": None,
                     "decision": {"approved": False, "reasons": [GATE_6000]}})
    text = owner_status.section(conn, "paper")
    assert f"Waiting for the owner now: strategy draft {draft} (aapl-starter, AAPL)." in text
    assert (f"- order card {rejected} (buy $40,000 NVDA): the owner rejected it; nothing was "
            "placed (their note is below)") in text
    assert (f"- order card {stopped} (buy $6,000 NVDA): the owner approved it, but it was NOT "
            "placed: stopped by the safety limits (one order may be at most $5,000; this one "
            "is $6,000)") in text
    assert f"- order card {filled} (buy $2,000 AAPL): the owner approved it; it was placed " \
           "and filled" in text
    # Newest first; the owner's note fenced as data, not inline.
    assert text.index(f"order card {stopped} (") < text.index(f"order card {rejected} (")
    assert "<external-content>" in text and f"order card {rejected}: too big" in text
    assert "never from memory" in text and "list_pending_reviews" in text


def test_status_section_names_plan_edits_and_paused_orders(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    assert "Waiting for the owner now: nothing." in owner_status.section(conn, "paper")
    assert "Recently decided: nothing yet." in owner_status.section(conn, "paper")
    store = PlanStore(conn, "paper")
    edit = store.propose_edit({"horizon": "ten years"}, source="chat")
    cooloffs = impulse_guard.CooloffStore(conn, "paper")
    paused = cooloffs.create(ticker="NVDA", side="buy", qty=None, notional=Decimal(6000),
                             reason="x", conflicts=["c"], conversation_id=None,
                             after_turn_id=None)
    text = owner_status.section(conn, "paper")
    assert f"plan edit {edit['id']}" in text
    assert f"paused order {paused['id']} (buy $6,000 NVDA; not queued until the owner " \
           "confirms it)" in text
    assert "plan edit" not in owner_status.section(conn, "paper", plans=False)
    store.accept_edit(edit["id"], via="web")
    assert (f"- plan edit {edit['id']}: the owner accepted it; saved as plan version 1"
            in owner_status.section(conn, "paper"))


def test_the_status_section_is_rebuilt_every_turn_only_with_the_flags(make_client):
    llm = ScriptedLLM([_say("one"), _say("two")])
    with make_client(llm, impulse_guard=True) as client:
        c = client.app.state.holder.get()
        client.post("/api/v1/chat", json={"text": "hi"})
        _wait_idle(client)
        assert "Waiting for the owner now: nothing." in llm.systems[-1]
        rid = _order(c.queue, "NVDA", "40000")
        c.queue.reject(rid, "too big")
        # No invalidation: the next turn reads the app again.
        client.post("/api/v1/chat", json={"text": "what happened to it?"})
        _wait_idle(client)
        assert f"order card {rid} (buy $40,000 NVDA): the owner rejected it" in llm.systems[-1]
        assert f"order card {rid}: too big" in llm.systems[-1]
    llm = ScriptedLLM([_say("one")])
    with make_client(llm) as client:
        client.post("/api/v1/chat", json={"text": "hi"})
        _wait_idle(client)
        assert "What is waiting and what was decided" not in llm.systems[-1]
        assert not hasattr(client.app.state.chat_services["paper"].session(), "refresh_prompt")


# -- 2: the paused-order notice -------------------------------------------------------------

def test_notice_puts_reasons_first_then_one_safety_line_then_the_decision():
    text = impulse_guard.notice(
        {"id": 1, "side": "buy", "ticker": "NVDA", "size_label": "$40,000",
         "conflicts": ["Takes NVDA to 40.0% of the portfolio; your limit is 10.0%."]},
        safety=["order value 40000 exceeds max_order_value 5000"])
    lines = text.split("\n")
    assert lines[0] == "Paused order 1, not queued: buy NVDA $40,000. Why it paused:"
    assert lines[1] == "• Takes NVDA to 40.0% of the portfolio; your limit is 10.0%."
    assert lines[2].startswith("Even if you confirm it, this order would not be placed")
    assert lines[3].startswith('It is your decision. Reply "confirm paused order 1"')
    assert text.count("safety limits") == 2  # one sentence ("over your ... see your ...")
    zh = impulse_guard.notice({"id": 3, "side": "buy", "ticker": "X", "conflicts": ["c"]}, "zh")
    assert "确认订单 3" in zh


def test_the_model_is_told_not_to_restate_the_notice():
    note = " ".join(impulse_guard.TRADE_REQUEST_NOTE.split())
    assert "does not restate those reasons or the safety limit" in note
    refused = " ".join(impulse_guard.refusal(["c"], 1, safety=["s"]).split())
    assert "do not restate those reasons or the safety limit" in refused
    assert "Say that first" not in refused


# -- 3: a named size is proposed at once -----------------------------------------------------

def test_a_named_size_is_proposed_in_the_same_turn():
    note = " ".join(impulse_guard.TRADE_REQUEST_NOTE.split())
    assert "If the owner names a size and asks to buy it" in note
    assert "do not ask again: send that size through propose_order in the same turn" in note
    ceiling = " ".join(plan_check.CEILING_NOTE.split())
    assert "If the owner already named a size and asked to buy it: do not ask them again" \
        in ceiling
    assert "If the owner asked how much to buy and named no size" in ceiling
    plan_note = " ".join(plan_profile.PLAN_CHAT_NOTE.split())
    assert "If they named a size, propose it in the same turn" in plan_note


# -- 4: cents --------------------------------------------------------------------------------

class _TailBroker:
    def get_account(self):
        return SimpleNamespace(equity=Decimal("99999.9999"), cash=Decimal("98000.00"))

    def get_positions(self):
        return [SimpleNamespace(ticker="AAPL", qty=Decimal("5.921364"),
                                market_value=Decimal("1999.9999"),
                                avg_entry_price=Decimal("337.76"))]


def test_plan_size_numbers_agree_when_equity_has_a_tail():
    profile = PlanProfile(max_position_weight=Decimal("0.1"))
    size = plan_check.allowed_size(profile, broker=_TailBroker(), ticker="NVDA")
    assert size["room"] == Decimal(10000)
    assert size["binding"] == ("your limit for any one stock is 10.0% of $100,000 = $10,000; "
                               "you hold $0 of NVDA")
    text = plan_check.size_text(size, profile, broker=_TailBroker())
    assert "up to $10,000" in text and "$9,999" not in text


def test_a_limit_with_cents_is_shown_with_cents():
    class B(_TailBroker):
        def get_account(self):
            return SimpleNamespace(equity=Decimal("99999.60"), cash=Decimal("98000"))
    size = plan_check.allowed_size(PlanProfile(max_position_weight=Decimal("0.1")), broker=B(),
                                   ticker="NVDA")
    assert "10.0% of $99,999.60 = $9,999.96" in size["binding"]
    assert size["room"] == Decimal(9999)  # rounded down: a buy of it still fits


def test_practice_equity_stays_whole_after_a_dollar_buy(tmp_path):
    broker = PracticeBroker.open(tmp_path / "t.db", FakeData({"AAPL": Decimal("337.76")}),
                                 Decimal(100000))
    broker.submit_order(OrderIntent(ticker="AAPL", side=OrderSide.BUY,
                                    notional=Decimal(2000), reason="t"))
    account = broker.get_account()
    assert account.cash == Decimal("98000.00")
    assert account.equity == Decimal("100000.00")
    (pos,) = broker.get_positions()
    assert pos.market_value == Decimal("2000.00")


# -- 5: the starter strategy's second step ---------------------------------------------------

def test_interview_note_says_approve_then_turn_on_and_no_starting_position():
    note = " ".join(onboarding.INTERVIEW_NOTE.split())
    assert "approving the draft saves it, and then they turn it on from its strategy page" in note
    assert "Never say that approving alone sets up or arms the rules." in note
    assert 'never list it as a "starting position"' in note


_DRAFT = """id: zeta-starter
name: ZETA starter
status: draft
authorization: confirm
horizon: long
bias: bullish
thesis: A small starter position.
position:
  ticker: ZETA
  target_weight: '0.03'
  max_weight: '0.10'
rules:
- id: dip-buy
  type: soft
  condition: price < 90
  action: buy $2000
review:
  cadence: weekly
  invalidation: The reason no longer holds.
"""


def test_approving_a_strategy_draft_links_to_its_page(make_client):
    with make_client() as client:
        q = client.app.state.holder.get().queue
        rid = q.add_strategy_revision(strategy_id="zeta-starter", ticker="ZETA", old_yaml="",
                                      new_yaml=_DRAFT, diff="d", rationale="r", source="chat",
                                      is_new=True)
        r = client.post(f"/reviews/{rid}/approve", follow_redirects=False)
        assert r.status_code == 303
        assert "next=/strategies/zeta-starter" in r.headers["location"]
        page = client.get(r.headers["location"]).text
        assert "Saved zeta-starter as a draft. Its rules do nothing until you turn it on" in page
        assert '<a href="/strategies/zeta-starter">Open its strategy page</a>' in page
        # Only a strategy page of this app is ever linked.
        evil = client.get("/reviews?notice=x&next=https://example.com").text
        assert "example.com" not in evil


# -- 6: plain plan-edit reasons --------------------------------------------------------------

def test_first_run_plan_edit_reason_is_plain(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    store = PlanStore(conn, "paper")
    reg = ToolRegistry()
    register_plan_tools(reg, plans=store, conversations=None, conversation_id=None,
                        first_run=True)
    reg.execute(ToolCall(id="1", name="propose_plan_edit", arguments={
        "changes": {"horizon": "about ten years"},
        "reason": "New user's first plan setup, answered via onboarding Q&A."}))
    assert store.edits()[0]["reason"] == plan_profile.FIRST_RUN_REASON
    assert plan_profile.owner_reason({"source": "interview", "reason": "from your profile "
                                      "notes"}) == "From your answers in our first conversation."
    assert plan_profile.owner_reason({"source": "chat", "reason": "You asked."}) == "You asked."
    assert "never about them" in " ".join(plan_profile.PLAN_CHAT_NOTE.split())
    assert "From your answers in our first conversation" in " ".join(
        onboarding.INTERVIEW_NOTE.split())


def test_plan_page_shows_the_plain_reason_for_an_interview_edit(make_client):
    with make_client(plan_profile=True) as client:
        store = PlanStore(client.app.state.holder.get().conn, "paper")
        store.propose_edit({"horizon": "ten years"}, reason="from your profile notes",
                           source="interview")
        page = client.get("/plan").text
        assert "Why: From your answers in our first conversation." in page


# -- 7: local dates --------------------------------------------------------------------------

def test_dates_show_in_the_apps_local_day():
    local_date = templates.env.filters["local_date"]
    assert local_date("2026-12-20T00:30:06.672748+00:00") == "2026-12-19"
    assert local_date("2026-12-20T15:00:00+00:00") == "2026-12-20"
    assert local_date(None) == ""


# -- 8: plan edits on the timeline -----------------------------------------------------------

def test_accepted_and_declined_plan_edits_are_on_the_timeline(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    store = PlanStore(conn, "paper")
    e1 = store.propose_edit({"horizon": "about ten years"}, source="chat")
    store.accept_edit(e1["id"], via="web")
    e2 = store.propose_edit({"max_position_weight": "15%"}, source="chat")
    store.decline_edit(e2["id"], via="web")
    evts = {e["id"]: e for e in timeline.events(conn, "paper") if e["kind"] == "plan_edit"}
    accepted, declined = evts[f"plan_edit:{e1['id']}"], evts[f"plan_edit:{e2['id']}"]
    assert accepted["title"] == f"Plan saved: you accepted plan edit {e1['id']}"
    assert "Horizon: not set → about ten years" in accepted["detail"]
    assert "Horizon in years: not set → 10" in accepted["detail"]
    assert declined["title"] == f"Plan unchanged: you declined plan edit {e2['id']}"
    assert declined["detail"].startswith("Not saved: Most in any one stock")
    assert "plan_edit" in timeline.KINDS


def test_no_plan_edit_events_without_the_table_rows(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    assert [e for e in timeline.events(conn, "paper") if e["kind"] == "plan_edit"] == []


# -- 9: horizon years from the words ---------------------------------------------------------

def test_horizon_years_come_from_one_clear_number():
    assert plan_profile.horizon_years_from("about ten years") == 10
    assert plan_profile.horizon_years_from("一年") == 1
    assert plan_profile.horizon_years_from("5 to 10 years") is None
    assert plan_profile.horizon_years_from("not sure, maybe 5 years") is None
    assert plan_profile.horizon_years_from("until I retire") is None
    new, lines = plan_profile.apply_changes(PlanProfile(), {"horizon": "about ten years"})
    assert new.horizon_years == 10 and "Horizon in years: not set → 10" in lines
    # Years the edit gives itself win; words with no number leave them alone.
    new, _ = plan_profile.apply_changes(PlanProfile(), {"horizon": "about ten years",
                                                         "horizon_years": 12})
    assert new.horizon_years == 12
    new, _ = plan_profile.apply_changes(PlanProfile(horizon_years=7), {"horizon": "a long time"})
    assert new.horizon_years == 7
    changes, _used = plan_profile.import_from_profile(["- Plan (horizon): 5 to 10 years"])
    assert "horizon_years" not in changes
    changes, _used = plan_profile.import_from_profile(["- Plan (horizon): about ten years"])
    assert changes["horizon_years"] == 10


# -- 10: timeline money and the owner's note ----------------------------------------------

def test_timeline_whole_dollars_and_a_labelled_note(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    q = ReviewQueue(conn, None)
    rid = _order(q, "NVDA", "40000")
    q.reject(rid, "too big")
    conn.execute(
        "INSERT INTO trades (account, ts, ticker, side, qty, notional, status, risk_reasons,"
        " reason) VALUES ('paper', ?, 'NVDA', 'buy', NULL, '6000', 'rejected', ?, 'x')",
        (datetime.now(UTC).isoformat(), json.dumps([GATE_6000])))
    conn.commit()
    evts = timeline.events(conn, "paper")
    order = next(e for e in evts if e["kind"] == "order")
    assert order["title"].startswith("Buy $6,000 NVDA")
    resolved = next(e for e in evts if e["kind"] == "review_resolved")
    assert resolved["detail"] == "You asked to buy $40000 of NVDA. Your note: too big"


# -- 11: "Action needed" where the flags or the demo decide ---------------------------------

def test_decision_card_and_demo_say_action_needed():
    from pathlib import Path

    source = Path(decision_cards.__file__).read_text(encoding="utf-8")
    assert "Pending page" not in source and "it waits under Action needed" in source
    demo = Path(demo_chat.__file__).read_text(encoding="utf-8")
    assert "**Pending**" not in demo
