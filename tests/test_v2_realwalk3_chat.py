"""Real-model walk 3 (chat side): the trade-request note for accounts with
IMPULSE_GUARD / PLAN_PROFILE, a paused-order notice the model copied is not
shown twice, plan_size gets the safety limits, and AGENT_LANGUAGE=auto."""

from __future__ import annotations

from allpath_trade.impulse_guard import TRADE_REQUEST_NOTE
from allpath_trade.web.chat_service import _already_in
from tests.test_onboarding import _call, _say, _wait_idle, make_client  # noqa: F401
from tests.test_onboarding import ScriptedLLM


def _prompt(client, account="paper") -> str:
    return client.app.state.chat_services[account].session().system_prompt


def test_trade_request_note_only_with_the_flags(make_client):
    with make_client() as client:
        assert TRADE_REQUEST_NOTE not in _prompt(client)
    with make_client(impulse_guard=True) as client:
        assert TRADE_REQUEST_NOTE in _prompt(client)
    with make_client(plan_profile=True) as client:
        prompt = _prompt(client)
        assert TRADE_REQUEST_NOTE in prompt
        assert 'Never "Owner wants ...".' in prompt
        assert 'always say "Action\n  needed".' in prompt


def test_a_notice_already_in_the_reply_counts_as_shown():
    notice = ("Paused order 3, not queued: buy AAPL $3,000. Why it paused:\n"
              "• You rejected a buy of AAPL (#4) in the last 3 days.\n"
              "It is your decision.")
    reply = ("Same flag as before.\nPaused order 3, not queued: buy AAPL $3,000. Why it paused:\n"
             "- You rejected a buy of AAPL (#4) in the last 3 days.\n\nIt is your decision.")
    assert _already_in(reply, notice)
    assert not _already_in("Paused order 3, not queued: buy AAPL $3,000.", notice)
    assert not _already_in(None, notice) and not _already_in("x", "")


def test_a_copied_pause_notice_is_not_appended_again(make_client):
    big = dict(ticker="ZZZ", side="buy", notional="40000", reason="You asked for it.")
    llm = ScriptedLLM([_call("propose_order", **big), _say("PLACEHOLDER")])
    with make_client(llm, impulse_guard=True) as client:
        service = client.app.state.chat_services["paper"]
        # The model copies whatever notice code recorded: patch the scripted
        # reply once the tool has run (the notice text is known then).
        session = service.session()
        real_execute = session.registry.execute

        def execute(call):
            out = real_execute(call)
            if call.name == "propose_order":
                text = next(iter(service.notices._items.values()))[0]
                llm.replies[0] = _say("Here it is:\n" + text)
            return out
        session.registry.execute = execute
        client.post("/api/v1/chat", json={"text": "Buy $40,000 of ZZZ now."})
        _wait_idle(client)
        last = client.get("/api/v1/chat/history").json()["messages"][-1]["text"]
        assert last.count("Paused order 1, not queued") == 1
        assert last.startswith("Here it is:\nPaused order 1, not queued: buy ZZZ $40,000.")
        assert ("Even if you confirm it, this order would not be placed: it is over your "
                "safety limits (one order may be at most $5,000; this one is $40,000") in last


def test_plan_size_in_chat_reports_the_safety_limit(make_client):
    from allpath_trade.plan_profile import PlanStore

    llm = ScriptedLLM([_call("plan_size", ticker="NVDA"), _say("ok")])
    with make_client(llm, plan_profile=True) as client:
        c = client.app.state.holder.get()
        store = PlanStore(c.conn, "paper")
        store.accept_edit(store.propose_edit({"max_position_weight": "10%"})["id"], via="web")
        session = client.app.state.chat_services["paper"].session()
        from allpath_trade.llm.base import ToolCall

        out = session.registry.execute(ToolCall(id="p", name="plan_size",
                                                arguments={"ticker": "NVDA"}))
        assert out.startswith("Largest buy of NVDA that would go through now: up to $5,000")
        assert "Why: the safety limit for one order is $5,000." in out


# --- AGENT_LANGUAGE=auto -----------------------------------------------------------------

def test_auto_language_is_opt_in_and_chat_only(make_client):
    from allpath_trade.agent.context import AUTO_LANGUAGE_NOTE, OUTPUT_LANGUAGE_NOTE
    from allpath_trade.config import Settings
    from allpath_trade.i18n import account_language

    assert Settings(_env_file=None, agent_language="AUTO").agent_language == "auto"
    assert account_language(Settings(_env_file=None, agent_language="auto"), "paper") == "en"
    with make_client() as client:
        assert OUTPUT_LANGUAGE_NOTE in _prompt(client)
        assert "Reply language" not in client.get("/settings").text
    with make_client(agent_language="auto") as client:
        prompt = _prompt(client)
        assert AUTO_LANGUAGE_NOTE in prompt and OUTPUT_LANGUAGE_NOTE not in prompt
        assert "the advisor answers in the language you write in" in client.get("/settings").text
        # The queue's language (cards, digests) stays English.
        assert client.app.state.holder.get().accounts["paper"].queue.language == "en"
