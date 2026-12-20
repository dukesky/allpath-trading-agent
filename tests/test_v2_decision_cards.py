"""AllPath V2 track B, milestone B2 (allpath_trade/decision_cards.py):
richer compact cards. Off by default; only with COMPACT_CARDS on too.
Synthetic data only."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from allpath_trade import decision_cards as dc
from allpath_trade.agent.review import ReviewAgent
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.broker.base import OrderIntent, OrderSide
from allpath_trade.llm.base import LLMResponse
from allpath_trade.notify import events
from allpath_trade.order_threads import threads_on
from allpath_trade.store.db import connect
from allpath_trade.store.reviews import ReviewQueue


class Broker:
    def __init__(self, qty="10", value="1000", equity="20000"):
        self.qty, self.value, self.equity = Decimal(qty), Decimal(value), Decimal(equity)

    def get_account(self):
        return SimpleNamespace(equity=self.equity, cash=Decimal(5000))

    def get_positions(self):
        return [SimpleNamespace(ticker="ACME", qty=self.qty, market_value=self.value,
                                avg_entry_price=Decimal(90))]


def _queue(tmp_path, account="paper"):
    q = ReviewQueue(connect(tmp_path / "db.sqlite"), executor=None, account=account)
    q.compact_cards = True
    q.decision_cards = True
    return q


def _order(q, *, side=OrderSide.BUY, notional="500", price="100"):
    return q.add(strategy_id="acme-ladder", rule_id="dip-1", ticker="ACME",
                 rule_type="soft", condition="price < 101", action=f"{side.value} $500",
                 snapshot={"price": price},
                 intent=OrderIntent(ticker="ACME", side=side, notional=notional,
                                    reason="dip"))


DOC = SimpleNamespace(id="acme-ladder", thesis=(
    "Acme's cloud unit keeps compounding while the hardware business shrinks, "
    "so dips are adds. Second sentence ignored."))


def test_order_card_renders_every_decision_line(tmp_path):
    q = _queue(tmp_path)
    earlier = _order(q, price="110")
    q.reject(int(earlier), note="wait for earnings")
    rid = _order(q)
    decision = dc.order_decision(q, broker=Broker(), doc=DOC, ticker="ACME",
                                 review_id=int(rid), side="buy", notional="500",
                                 price=Decimal(100), confidence="Medium")
    _subject, body = events.review_queued(
        account="paper", review_id=rid, ticker="ACME", action="buy $500",
        strategy_id="acme-ladder", recommendation="execute — dip inside the plan",
        brief={"why": "The dip is inside the plan's add zone.",
               "risk": "Earnings are in five days."},
        compact={"side": "buy", "notional": "500", "price": Decimal(100),
                 "decision": decision})
    text = str(body)
    print(text)
    assert "Thesis: Acme's cloud unit keeps compounding" in text
    assert "Position: 10 sh, 5% of the portfolio → 15 sh, 7.5% of the portfolio" in text
    assert "Since your last decision (" in text and "you rejected buy $500" in text
    assert "price $100 vs $110 on that card (−9.1%)" in text
    assert "Agent: EXECUTE · confidence medium" in text
    assert "If you do nothing: no order is placed; the card stays open" in text
    assert body.decision is True


def test_shadow_and_sell_if_ignored_lines(tmp_path):
    q = _queue(tmp_path, account="shadow")
    rid = _order(q)
    d = dc.order_decision(q, broker=Broker(), doc=None, ticker="ACME", review_id=int(rid),
                          side="buy", notional="500", price=Decimal(100))
    assert "nothing is recorded" in dc.order_lines(d)["bottom"][0]
    assert "since" not in d and "confidence" not in d
    q2 = _queue(tmp_path / "p", account="paper") if (tmp_path / "p").mkdir() is None else None
    rid2 = _order(q2, side=OrderSide.SELL)
    d2 = dc.order_decision(q2, broker=Broker(), doc=None, ticker="ACME",
                           review_id=int(rid2), side="sell", notional="500",
                           price=Decimal(100))
    assert dc.order_lines(d2)["bottom"] == ["If you do nothing: nothing is sold; you keep 10 sh, and the card stays open until you decide."]


def test_broken_broker_drops_only_the_position_line(tmp_path):
    class Down:
        def get_account(self):
            raise RuntimeError("down")

    q = _queue(tmp_path)
    rid = _order(q)
    d = dc.order_decision(q, broker=Down(), doc=DOC, ticker="ACME", review_id=int(rid),
                          side="buy", notional="500", price=Decimal(100))
    assert "position" not in d and d["thesis"]


def test_revision_card_shows_evidence_last_reason_and_expiry(tmp_path):
    q = _queue(tmp_path)
    old = q.add_strategy_revision(strategy_id="acme-ladder", ticker="ACME", old_yaml="a",
                                  new_yaml="b", diff="", rationale="r")
    q.reject(int(old))
    q.record_reject_reason(int(old), "too_big", "half the size")
    rid = q.add_strategy_revision(strategy_id="acme-ladder", ticker="ACME", old_yaml="a",
                                  new_yaml="c", diff="", rationale="r",
                                  new_evidence="Two closes below the stop line since.")
    q.set_expiry(int(rid), "2026-12-23T21:00:00+00:00")
    d = dc.revision_decision(q, q.get(int(rid)))
    lines = dc.revision_lines(d)
    assert lines == ["Back again — the agent says: Two closes below the stop line since.",
                     'Last time you said: too big — "half the size"',
                     "If you do nothing: it expires Wed Dec 23, 16:00 ET and the "
                     "strategy stays as it is."]


def test_without_decision_compact_card_is_unchanged(tmp_path):
    kw = dict(account="paper", review_id=5, ticker="ACME", action="buy $500",
              strategy_id="s", recommendation="skip — no",
              compact={"side": "buy", "notional": "500", "price": Decimal(100)})
    a = events.review_queued(**kw)
    b = events.review_queued(**{**kw, "compact": {**kw["compact"], "decision": None}})
    assert str(a[1]) == str(b[1]) and a[0] == b[0]
    assert getattr(a[1], "decision", False) is False


def test_review_agent_asks_for_confidence_only_with_flag():
    seen = []

    class LLM:
        def complete(self, messages, tools=None):
            seen.append(messages[0]["content"])
            return LLMResponse(text=json.dumps({"recommendation": "skip", "reasoning": "x",
                                                "confidence": "high"}))

    review = {"strategy_id": "s", "rule_id": "r", "rule_type": "soft", "ticker": "ACME",
              "condition": "c", "action": "a", "snapshot": "{}"}
    off = ReviewAgent(LLM(), ToolRegistry()).analyze(review)
    on = ReviewAgent(LLM(), ToolRegistry(), confidence=True).analyze(review)
    assert "confidence" not in seen[0] and '"confidence"' in seen[1]
    assert on.confidence == "high"
    assert "confidence" not in off.model_dump_json()


def test_threads_on_needs_both_flags():
    s = SimpleNamespace(decision_cards=True, compact_cards=False)
    assert not threads_on(s, "paper")
    assert threads_on(SimpleNamespace(shadow_decision_cards=True, shadow_compact_cards=True),
                      "shadow")
    assert not threads_on(SimpleNamespace(), "paper")


def test_app_wiring_flags_off_and_on(tmp_path, monkeypatch):
    from allpath_trade.app import build_components
    from allpath_trade.config import Settings
    from tests.helpers import CONFIGURED_KEYS
    from tests.test_sentinel import FakeBroker

    monkeypatch.chdir(tmp_path)
    (tmp_path / "strategies").mkdir()

    def build(**flags):
        s = Settings(_env_file=None, db_path=tmp_path / f"{len(flags)}.db",
                     strategies_dir=tmp_path / "strategies", memory_dir=tmp_path / "m",
                     **CONFIGURED_KEYS, **flags)
        return build_components(s, broker=FakeBroker())

    off = build()
    assert not getattr(off.accounts["paper"].queue, "decision_cards", False)
    assert off.accounts["paper"].queue.telegram_card_recorder is None
    on = build(shadow_compact_cards=True, shadow_decision_cards=True)
    assert on.accounts["shadow"].queue.decision_cards is True
    assert on.accounts["shadow"].queue.telegram_card_recorder is not None
    assert not getattr(on.accounts["paper"].queue, "decision_cards", False)


def test_since_line_counts_cards_after_the_decision(tmp_path):
    q = _queue(tmp_path)
    first = _order(q, price="120")
    q.reject(int(first))
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    q._conn.execute("UPDATE pending_reviews SET resolved_ts=? WHERE id=?", (past, int(first)))
    q._conn.commit()
    _order(q)
    rid = _order(q)
    since = dc.since_last_decision(q, "ACME", exclude_id=int(rid), price=Decimal(100))
    assert since["cards_since"] == 1 and since["price_then"] == Decimal(120)


def test_telegram_decision_card_invites_a_reply_and_is_recorded(tmp_path, monkeypatch):
    from allpath_trade.notify import dispatch
    from allpath_trade.store.app_state import TELEGRAM_CHAT_ID_KEY, AppState

    sent = []

    class API:
        def __init__(self, token):
            pass

        def send_message_id(self, chat_id, html, reply_markup=None):
            sent.append(html)
            return 4242

    monkeypatch.setattr(dispatch, "TelegramAPI", API)
    q = _queue(tmp_path, account="shadow")
    recorded = []
    q.set_telegram_card_recorder(lambda rid, chat, mid: recorded.append((rid, mid)))
    app_state = AppState(q._conn)
    app_state.set(TELEGRAM_CHAT_ID_KEY, "1")
    rid = _order(q)
    d = dc.order_decision(q, broker=Broker(), doc=DOC, ticker="ACME", review_id=int(rid),
                          side="buy", notional="500", price=Decimal(100))
    _s, body = events.review_queued(account="shadow", review_id=rid, ticker="ACME",
                                    action="buy $500", strategy_id="acme-ladder",
                                    compact={"side": "buy", "notional": "500",
                                             "price": Decimal(100), "decision": d})
    assert dispatch.push_telegram_review_queued(queue=q, app_state=app_state,
                                                telegram_bot_token="t", review_id=rid,
                                                body=body, account="shadow")
    assert "Reply to discuss this with the agent" in sent[0]
    assert recorded == [(rid, 4242)]
