"""AllPath V2 track B, milestone B3 (allpath_trade/day_brief.py): the daily
brief. Off by default. Synthetic data only."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

from allpath_trade import day_brief as db
from allpath_trade.broker.base import OrderIntent, OrderSide
from allpath_trade.store.app_state import TELEGRAM_CHAT_ID_KEY, TELEGRAM_USER_ID_KEY, AppState
from tests.test_reflect import make_components

DAY = "2026-12-18"           # a Friday
NOON = "2026-12-18T17:00:00+00:00"  # 12:00 ET


def seed(c):
    conn = c.conn
    conn.execute("INSERT INTO rule_fires (account, strategy_id, rule_id, ts) VALUES"
                 " ('paper', 't', 'dip', ?)", (NOON,))
    conn.execute("INSERT INTO trades (account, ts, ticker, side, qty, notional, status,"
                 " reason, strategy_id, risk_reasons) VALUES ('paper', ?, 'ACME', 'buy',"
                 " NULL, '500', 'filled', 'dip', 't', '[]')", (NOON,))
    conn.execute("INSERT INTO trades (account, ts, ticker, side, qty, notional, status,"
                 " reason, strategy_id, risk_reasons) VALUES ('paper', ?, 'ACME', 'buy',"
                 " NULL, '900', 'rejected', 'too big', 't', '[]')", (NOON,))
    rid = c.queue.add_strategy_revision(strategy_id="t", ticker="ACME", old_yaml="a",
                                        new_yaml="b", diff="", rationale="r")
    c.queue.set_expiry(int(rid), "2026-12-23T21:00:00+00:00")
    old = c.queue.add(strategy_id="t", rule_id="r", ticker="ACME", rule_type="soft",
                      condition="c", action="sell", snapshot={},
                      intent=OrderIntent(ticker="ACME", side=OrderSide.SELL, qty="3",
                                         reason="x"))
    c.queue.reject(int(old))
    c.queue.record_reject_reason(int(old), "too_big")
    for row_id in (int(rid), int(old)):
        conn.execute("UPDATE pending_reviews SET ts=? WHERE id=?", (NOON, row_id))
    conn.execute("UPDATE pending_reviews SET resolved_ts=? WHERE id=?", (NOON, int(old)))
    c.reports.add(date=DAY, body="b", summary=(
        "The dip buy fits your plan to build Acme slowly. Cash stays above your floor. "
        "Nothing else needs you. A fourth sentence is cut."),
        conversation_id=None, model="m", tokens_used=0, status="ok")
    conn.execute("INSERT INTO memory_log (account, ts, layer, key, action, before, after)"
                 " VALUES ('paper', ?, 'lesson', 'acme', 'add', '- old one',"
                 " '- old one\n\n- Dips after earnings recovered within a week.')", (NOON,))
    conn.commit()
    return int(rid), int(old)


def test_full_brief_text(tmp_path):
    c = make_components(tmp_path)
    rid, _ = seed(c)
    brief = db.day_brief(c, DAY, web_base_url="https://x.test")
    print(brief["text"])
    assert brief["quiet"] is False
    assert brief["paragraphs"][0] == (
        "Today (Fri Dec 18): 1 rule fired; 1 trade (buy ACME $500); "
        "you rejected #2 sell ACME 3 sh (too big). "
        "The agent queued 1 item for you and proposed 1 strategy change.")
    assert brief["paragraphs"][1] == (
        "The dip buy fits your plan to build Acme slowly. Cash stays above your floor. "
        f"Nothing else needs you. Waiting for you: #{rid} strategy change to t "
        "(expires Wed Dec 23, 16:00 ET).")
    assert brief["text"].endswith(
        "Lesson: Dips after earnings recovered within a week.\n"
        f"More: https://x.test/day/{DAY}?account=paper\n↩️ Reply to discuss.")
    json.dumps({k: v for k, v in brief.items()})  # plain data for the day page


def test_quiet_day_is_one_line_without_link(tmp_path):
    c = make_components(tmp_path)
    brief = db.day_brief(c, DAY)
    assert brief["quiet"] and brief["text"] == (
        "Quiet day (Fri Dec 18): nothing fired, nothing traded, nothing waiting for you."
        "\n\n↩️ Reply to discuss.")


def test_failed_reflection_says_so(tmp_path):
    c = make_components(tmp_path)
    seed(c)
    c.reports.add(date=DAY, body="x", summary="", conversation_id=None, model="m",
                  tokens_used=0, status="failed")
    assert "did not finish tonight" in db.day_brief(c, DAY)["paragraphs"][1]


def test_day_brief_is_read_only(tmp_path):
    c = make_components(tmp_path)
    seed(c)
    before = list(c.conn.execute("SELECT * FROM pending_reviews"))
    db.day_brief(c, DAY)
    assert [tuple(r) for r in c.conn.execute("SELECT * FROM pending_reviews")] == \
        [tuple(r) for r in before]


class API:
    sent: list = []

    def __init__(self, token):
        pass

    def send_message_id(self, chat_id, html, reply_markup=None):
        API.sent.append((chat_id, html))
        return 555


def _components(tmp_path, **flags):
    c = make_components(tmp_path)
    c.reflector = None
    app_state = AppState(c.conn)
    app_state.set(TELEGRAM_CHAT_ID_KEY, "9")
    app_state.set(TELEGRAM_USER_ID_KEY, "9")
    settings = SimpleNamespace(telegram_bot_token="t", web_base_url="", **flags)
    return SimpleNamespace(settings=settings, app_state=app_state, accounts={"paper": c},
                           conn=c.conn), c


def test_send_flag_off_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr("allpath_trade.scheduler._is_unconfigured", lambda acc: False)
    API.sent = []
    comps, _ = _components(tmp_path)
    assert db.send_day_briefs(comps, api_factory=API, today=DAY)
    assert API.sent == []


def test_send_once_and_reply_routes_to_agent(tmp_path, monkeypatch):
    monkeypatch.setattr("allpath_trade.scheduler._is_unconfigured", lambda acc: False)
    API.sent = []
    comps, _ = _components(tmp_path, daily_brief=True)
    assert db.send_day_briefs(comps, api_factory=API, today=DAY)
    assert db.send_day_briefs(comps, api_factory=API, today=DAY)
    assert len(API.sent) == 1 and API.sent[0][1].startswith("[Paper] Quiet day")
    msg = {"message_id": 6, "text": "why so quiet?",
           "reply_to_message": {"message_id": 555, "text": "[Paper] Quiet day ..."}}
    account, framed = db.reply_turn(comps, msg, "why so quiet?", chat_id="9")
    assert account == "paper"
    assert framed.startswith(f"[Daily brief reply: {DAY} (paper)]")
    assert "why so quiet?" in framed
    assert db.reply_turn(comps, {**msg, "reply_to_message": {"message_id": 1}}, "x",
                         chat_id="9") is None


def test_brief_waits_for_tonights_reflection(tmp_path, monkeypatch):
    monkeypatch.setattr("allpath_trade.scheduler._is_unconfigured", lambda acc: False)
    API.sent = []
    comps, c = _components(tmp_path, daily_brief=True, daily_reflection=True)
    c.reflector = object()
    assert db.send_day_briefs(comps, api_factory=API, today=DAY) is False
    assert API.sent == []
    c.reports.add(date=DAY, body="b", summary="s.", conversation_id=None, model="m",
                  tokens_used=0, status="ok")
    assert db.send_day_briefs(comps, api_factory=API, today=DAY)
    assert len(API.sent) == 1


def test_reflection_prompt_note_only_with_flag(tmp_path):
    from allpath_trade.llm.base import LLMResponse
    from allpath_trade.reflect import Reflector
    from tests.test_reflect import REPORT_TEXT, make_settings

    prompts = []

    class LLM:
        model = "m"

        def complete(self, messages, tools=None):
            prompts.append(messages[0]["content"])
            return LLMResponse(text=REPORT_TEXT)

    for i, flags in enumerate(({}, {"daily_brief": True})):
        (tmp_path / str(i)).mkdir()
        c = make_components(tmp_path / str(i))
        Reflector(llm=LLM(), components=c, settings=make_settings(**flags)).run_daily(
            now=datetime(2024, 1, 10, 22, 0, tzinfo=UTC))
    assert "daily Telegram brief" not in prompts[0]
    assert "daily Telegram brief" in prompts[1]


def test_agent_decisions_and_unfilled_trades_are_not_the_owners(tmp_path):
    c = make_components(tmp_path)
    c.queue.record_resolver = True
    rid = c.queue.add(strategy_id="t", rule_id="r", ticker="ACME", rule_type="soft",
                      condition="c", action="buy", snapshot={},
                      intent=OrderIntent(ticker="ACME", side=OrderSide.BUY, notional="500",
                                         reason="x"))
    c.queue.reject(int(rid), note="agent skip")
    c.queue.mark_resolved_by(int(rid), "agent")
    c.conn.execute("UPDATE pending_reviews SET ts=?, resolved_ts=? WHERE id=?",
                   (NOON, NOON, int(rid)))
    c.conn.execute("INSERT INTO trades (account, ts, ticker, side, qty, notional, status,"
                   " reason, strategy_id, risk_reasons) VALUES ('paper', ?, 'ACME', 'buy',"
                   " NULL, '500', 'submitted', 'x', 't', '[]')", (NOON,))
    c.conn.commit()
    p1 = db.day_brief(c, DAY)["paragraphs"][0]
    assert p1 == ("Today (Fri Dec 18): no trades; the agent passed on 1 by itself. "
                  "The agent did not queue anything.")


def test_auto_applied_revision_is_the_agents_and_counts_never_go_negative(tmp_path):
    c = make_components(tmp_path)
    c.queue.record_resolver = True
    rid = int(c.queue.add_strategy_revision(strategy_id="t", ticker="ACME", old_yaml="a",
                                            new_yaml="b", diff="", rationale="r"))
    c.conn.execute("UPDATE pending_reviews SET status='approved', ts=?, resolved_ts=?"
                   " WHERE id=?", (NOON, NOON, rid))
    c.conn.commit()
    c.queue.mark_resolved_by(rid, "agent")
    order = int(c.queue.add(strategy_id="t", rule_id="r", ticker="ACME", rule_type="soft",
                            condition="c", action="buy", snapshot={},
                            intent=OrderIntent(ticker="ACME", side=OrderSide.BUY,
                                               notional="200", reason="x")))
    c.conn.execute("UPDATE pending_reviews SET ts=? WHERE id=?", (NOON, order))
    c.conn.commit()
    p1 = db.day_brief(c, DAY)["paragraphs"][0]
    assert p1 == ("Today (Fri Dec 18): no trades; the agent applied 1 strategy change itself. "
                  "The agent queued 1 item for you.")
