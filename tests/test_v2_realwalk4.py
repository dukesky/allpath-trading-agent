"""Real-model walk 4 leftovers. Synthetic data only, no network, no real
model. What an existing install (all V2 flags off) stores, sends to its
model and sends to Telegram is pinned unchanged here; the golden test
(test_v2_existing_install_golden.py) pins the model input itself."""

from __future__ import annotations

import json
from decimal import Decimal

from allpath_trade import impulse_guard, onboarding, owner_confirm, plan_check, plan_profile
from allpath_trade.agent.plan_tools import register_plan_tools
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.broker.base import OrderIntent, OrderSide
from allpath_trade.llm.base import ToolCall
from allpath_trade.plan_profile import PlanStore
from allpath_trade.risk.gate import RiskLimits
from allpath_trade.store.db import connect
from allpath_trade.store.reviews import ReviewQueue
from allpath_trade.web import timeline
from allpath_trade.web.note_words import note_display
from tests.test_onboarding import make_client  # noqa: F401 -- fixture
from tests.test_v2_plan_check import Broker, Data

GATE = ("order value 40000 exceeds max_order_value 5000; resulting position weight 40.00% "
        "exceeds max_position_weight 25%")
BLOCKED_NOTE = f"You resolved #2. Result: blocked by the risk gate ({GATE})"


def _prompt(client, account="paper") -> str:
    return client.app.state.chat_services[account].session().system_prompt


# -- 1: the model learns that a plan edit was accepted or declined ------------------

def test_plan_status_is_in_the_prompt_and_web_accept_is_told_to_the_chat(make_client):
    with make_client(plan_profile=True) as client:
        c = client.app.state.holder.get()
        store = PlanStore(c.conn, "paper")
        edit = store.propose_edit({"horizon": "about ten years"}, source="interview")
        client.app.state.chat_services["paper"].invalidate()
        prompt = _prompt(client)
        assert ("Plan status now: nothing saved yet. Plan edits waiting for the owner's "
                f"confirmation: plan edit {edit['id']} (from the first conversation).") in prompt
        assert "Never say from memory whether a plan edit is waiting" in prompt
        r = client.post(f"/plan/edits/{edit['id']}/accept", follow_redirects=False)
        assert r.status_code == 303
        last = client.app.state.chat_services["paper"].messages()[-1]
        assert last["kind"] == "system_note"
        assert last["display"] == (f"You accepted plan edit {edit['id']} on the Plan page. It "
                                   "is saved now (plan version 1); it is no longer waiting.")
        assert "<external-content>" in last["content"]  # fenced like every system note
        prompt = _prompt(client)
        assert "Plan status now: saved as version 1" in prompt
        assert "Plan edits waiting for the owner's confirmation: none." in prompt
        # Declined (from the API): told too, the plan unchanged.
        e2 = store.propose_edit({"horizon": "five years"}, source="chat")
        assert client.post(f"/api/v1/plan/edits/{e2['id']}/decline").status_code == 200
        last = client.app.state.chat_services["paper"].messages()[-1]
        assert last["display"] == (f"You declined plan edit {e2['id']} in the app. The plan is "
                                   "unchanged; the edit is no longer waiting.")
        assert "waiting for the owner's confirmation: none." in _prompt(client)


def test_an_edit_proposed_in_chat_rebuilds_the_plan_status_after_the_turn(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    store = PlanStore(conn, "paper")
    rebuilt = []
    reg = ToolRegistry()
    register_plan_tools(reg, plans=store, conversations=None, conversation_id=None,
                        on_edits_changed=lambda: rebuilt.append(1),
                        notify_owner=lambda *a, **k: None)
    reg.execute(ToolCall(id="1", name="propose_plan_edit",
                         arguments={"changes": {"horizon": "ten years"}}))
    reg.execute(ToolCall(id="2", name="decline_plan_edit", arguments={"edit_id": 1}))
    assert rebuilt == [1, 1]
    assert plan_profile.status_line(store) == (
        "Plan status now: nothing saved yet. Plan edits waiting for the owner's confirmation: "
        "none.")


def test_without_the_flag_there_is_no_plan_status_and_no_note(make_client):
    with make_client() as client:
        assert "Plan status now" not in _prompt(client)
        assert client.post("/plan/edits/1/accept", follow_redirects=False).status_code == 404


def test_the_first_run_draft_note_points_at_the_plan_status():
    note = onboarding.PLAN_DRAFT_TOOL_NOTE
    assert "say from memory that it is still waiting" in note
    assert "a note in the conversation says when they accept or decline it" in note


# -- 2: the blocked-order note in plain words, stored and sent unchanged ------------

def test_blocked_note_is_shown_in_plain_words():
    assert note_display(BLOCKED_NOTE) == (
        "You approved order card 2, but it was not placed: stopped by the safety limits (one "
        "order may be at most $5,000; this one is $40,000; one stock may be at most 25% of the "
        "account; this would make it 40%).")
    # Walk 6: the common results read plainly (tests/test_v2_realwalk6.py).
    assert note_display("You resolved #3. Result: order submitted") == (
        "You approved order card 3. It was placed.")
    assert note_display("You resolved #4. Result: rejected (wait)",
                        lambda _id: "strategy_revision") == (
        "You rejected strategy draft 4. Your note: wait")
    assert note_display("You resolved #4. Result: rejected (wait)") == (
        "You resolved #4. Result: rejected (wait)")
    assert note_display("something else") == "something else"


def test_blocked_order_note_stored_and_mirrored_unchanged_shown_plainly(make_client):
    with make_client() as client:  # an existing install: every V2 flag off
        q = client.app.state.holder.get().accounts["paper"].queue
        rid = q.add(strategy_id="", rule_id="", ticker="NVDA", rule_type="chat",
                    condition="proposed in conversation", action="buy", snapshot={},
                    intent=OrderIntent(ticker="NVDA", side=OrderSide.BUY, notional="40000",
                                       reason="You asked to buy NVDA."),
                    source="chat", risk_preview="passes")
        service = client.app.state.chat_services["paper"]
        mirrored = []
        service.set_mirror(lambda source, text, reply: mirrored.append(text))
        client.post(f"/reviews/{rid}/approve")
        stored = service.messages()[-1]
        line = stored["display"]
        assert line.startswith(f"You resolved #{rid}. Result: blocked by the risk gate (order "
                               "value 40000 exceeds max_order_value 5000")
        assert line in stored["content"] and stored["kind"] == "system_note"
        assert mirrored == [line]  # Telegram gets the stored text
        # The web shows plain words.
        history = client.get("/api/v1/chat/history").json()["messages"]
        shown = [m for m in history if m["role"] == "system"][-1]["text"]
        assert shown.startswith(f"You approved order card {rid}, but it was not placed: "
                                "stopped by the safety limits (one order may be at most $5,000")
        page = client.get("/chat").text
        assert f"You approved order card {rid}, but it was not placed" in page
        assert "max_order_value" not in page


# -- 3, 4: timeline titles ----------------------------------------------------------------

def test_timeline_says_stopped_not_rejected_and_titles_are_short(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    q = ReviewQueue(conn, None)
    reason = "You asked to buy $40,000 of NVDA right now because it's going up fast."
    rid = q.add(strategy_id="", rule_id="", ticker="NVDA", rule_type="chat",
                condition="proposed in conversation", action=reason, snapshot={},
                intent=OrderIntent(ticker="NVDA", side=OrderSide.BUY, notional="40000",
                                   reason=reason), source="chat")
    conn.execute(
        "INSERT INTO trades (account, ts, ticker, side, qty, notional, status, risk_reasons,"
        " reason) VALUES ('paper', '2026-12-19T23:57:08+00:00', 'NVDA', 'buy', NULL, '40000',"
        " 'rejected', ?, ?)", (json.dumps(GATE.split("; ")), reason))
    conn.commit()
    evts = timeline.events(conn, "paper")
    order = next(e for e in evts if e["kind"] == "order")
    assert order["title"] == "Buy $40,000 NVDA — stopped by the safety limits, not placed"
    assert "rejected" not in order["title"]
    created = next(e for e in evts if e["kind"] == "review_created")
    assert created["title"] == "Order proposed: Buy $40,000 NVDA"
    assert created["detail"].startswith(reason)
    assert rid == created["review_id"]


def test_memory_entries_show_only_what_changed():
    assert timeline.memory_change("", "- a\n") == "a"
    assert timeline.memory_change("- a\n", "- a\n\n- b\n") == "b"
    assert timeline.memory_change("- a\n- b\n", "- a\n") == "Removed: b"
    assert timeline.memory_change("- a\n", "- c\n") == "c"


# -- 5: the paused card: reasons first, the safety line, one link --------------------

def test_paused_card_payload_and_desk_order():
    assert impulse_guard.safety_head(GATE.split("; ")) == (
        "Even if you confirm it, this order would not be placed: it is over your safety limits "
        "(one order may be at most $5,000; this one is $40,000; one stock may be at most 25% of "
        "the account; this would make it 40%).")
    assert impulse_guard.safety_head([]) == ""
    from pathlib import Path

    js = Path("allpath_trade/web/static/desk.js").read_text()
    card = js[js.index("function cooloffCard"):js.index("function card(r)")]
    assert card.index('"cooloff-why"') < card.index("k.safety_head")
    assert card.count("see your safety limits in Settings") == 1
    assert '"Safety limits"' not in card


# -- 6, 8: plan_size says it is a ceiling; a strategy that buys the same ticker ---------

def test_plan_size_ends_with_the_ceiling_sentence_and_names_a_buying_strategy(tmp_path):
    conn = connect(tmp_path / "db.sqlite")
    store = PlanStore(conn, "paper")
    store.accept_edit(store.propose_edit({"max_position_weight": "50%"})["id"], via="web")
    queue = ReviewQueue(conn, None)
    new_yaml = ("id: zeta-starter\nname: ZETA starter\nstatus: draft\nposition:\n  ticker: ZETA\n"
                "  target_weight: '0.03'\nrules:\n- id: dip-buy\n  type: soft\n"
                "  condition: price < 90\n  action: buy $2000\n")
    rid = queue.add_strategy_revision(strategy_id="zeta-starter", ticker="ZETA", old_yaml="",
                                      new_yaml=new_yaml, diff="d", rationale="r", source="chat")
    reg = ToolRegistry()
    register_plan_tools(reg, plans=store, conversations=None, conversation_id=None,
                        broker=Broker(), data=Data(), conn=conn, queue=queue,
                        limits=RiskLimits(max_order_value=Decimal(3000)))
    out = reg.execute(ToolCall(id="1", name="plan_size", arguments={"ticker": "ZETA"}))
    assert "This is the most the limits allow, not a suggested size." in out
    assert "do not offer this maximum as the default order" in out
    assert "ask what size they have in mind" in out
    assert (f"Note: a strategy can also buy ZETA: strategy draft {rid} (zeta-starter, waiting "
            "for the owner's approval) has a rule that buys ZETA.") in out
    assert plan_check.strategy_buys("ACME", queue=queue) == ""


def test_trade_request_note_says_ceiling_double_buy_and_numbering():
    note = impulse_guard.TRADE_REQUEST_NOTE
    assert "ceiling, not a" in note and "ask what size" in note
    assert "a strategy can also buy the same stock" in note
    assert '"order card 4", "paused order 2", "plan edit 1"' in note


# -- 7, 9: the first conversation -----------------------------------------------------------

def test_interview_note_one_question_at_a_time_and_says_what_the_strategy_does():
    note = " ".join(onboarding.INTERVIEW_NOTE.split())
    assert "ask only whether it is right. Stop there and wait." in note
    assert "In your next message, once they have confirmed" in note
    assert "Nothing is bought now, and nothing is bought when you approve it." in note
    assert 'never list it as a "starting position"' in note
    assert "offer once to propose a first buy now through the normal order flow" in note


# -- 10: numbering words; "confirm N" still works ----------------------------------------

def test_notices_name_paused_orders_and_plan_edits():
    text = impulse_guard.notice({"id": 2, "side": "buy", "ticker": "AAPL", "size_label": "$3,000",
                                 "conflicts": ["x"]})
    assert text.startswith("Paused order 2, not queued: buy AAPL $3,000. Why it paused:")
    assert 'Reply "confirm paused order 2" in a new message if you still want it' in text
    draft = onboarding.plan_draft_notice({"id": 1, "summary": ["Horizon: not set → x"]})
    assert draft.startswith("Your answers, written up as a draft plan (plan edit 1).")
    assert 'reply "confirm 1" here' in draft


def test_confirm_with_the_kind_words_the_notices_use(tmp_path):
    from allpath_trade.store.conversations import ConversationStore

    conn = connect(tmp_path / "db.sqlite")
    convs = ConversationStore(conn)
    cid = convs.start()
    convs.append(cid, {"role": "user", "content": "buy"})
    mark = owner_confirm.mark(convs, cid)
    for text, kind in (("confirm paused order 2", "order"), ("confirm 2", "order"),
                       ("confirm plan edit 2", "plan"), ("confirm order 2", "order")):
        convs.append(cid, {"role": "user", "content": text})
        ok, _why = owner_confirm.confirmed_later(convs, cid, mark, ref="2", kind=kind,
                                                 need_ref=True)
        assert ok, text
        mark = owner_confirm.mark(convs, cid)
    convs.append(cid, {"role": "user", "content": "confirm plan edit 2"})
    ok, _why = owner_confirm.confirmed_later(convs, cid, mark, ref="2", kind="order",
                                             need_ref=True)
    assert not ok


# -- 11: "Action needed" on the web ---------------------------------------------------------

def test_action_needed_everywhere_on_the_web(make_client):
    with make_client() as client:
        reviews = client.get("/reviews").text
        assert "<h1>Action needed" in reviews and "<title>Action needed" in reviews
        desk = client.get("/").text
        assert "Pending page" not in desk and ">Full page</a>" in desk
        words = client.get("/help/words").text
        assert "action needed" in words and "order card 4, paused order 2, plan edit 1" in words
        assert "Pending page" not in words


# -- 12: the Plan page ------------------------------------------------------------------------

def test_plan_page_quotes_horizon_and_goal_and_says_hands_on_plainly(make_client):
    with make_client(plan_profile=True) as client:
        store = PlanStore(client.app.state.holder.get().conn, "paper")
        edit = store.propose_edit({"horizon": "About ten years.", "horizon_years": 10,
                                   "add_goals": ["Grow my savings."],
                                   "involvement": "hands_on"}, source="interview")
        page = client.get("/plan").text
        assert "How hands-on: not set → you approve every trade yourself" in page
        assert f"Plan edit {edit['id']}" in page
        store.accept_edit(edit["id"], via="web")
        lines = plan_profile.plan_lines(store.get(), voice="owner")
        assert lines[0] == "Horizon: 10 years (you said: \u201cAbout ten years\u201d)"
        assert lines[1] == "Goal: you said: \u201cGrow my savings\u201d"
        # The model's own wording is unchanged.
        assert plan_profile.plan_lines(store.get())[:2] == [
            "Horizon: About ten years. (10 years)", "Goal: Grow my savings."]


def test_an_old_stored_hands_on_line_reads_plainly():
    assert plan_profile.owner_summary(["How hands-on: not set → hands-on", "x"]) == [
        "How hands-on: not set → you approve every trade yourself", "x"]
