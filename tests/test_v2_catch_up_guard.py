"""AllPath V2 track B, milestone B4: catch-up (allpath_trade/catch_up.py) and
the impulse guard (allpath_trade/impulse_guard.py). Off by default.
Synthetic data only."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from allpath_trade import catch_up, impulse_guard
from allpath_trade.agent.action_tools import register_action_tools
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.llm.base import ToolCall
from allpath_trade.store.app_state import AppState
from allpath_trade.store.db import connect
from allpath_trade.store.reviews import ReviewQueue
from allpath_trade.strategy.store import StrategyStore
from tests.test_reflect import make_components

NOW = datetime(2026, 12, 18, 23, 0, tzinfo=UTC)  # Fri 18:00 ET


def test_record_only_with_flag(tmp_path):
    app_state = AppState(connect(tmp_path / "db.sqlite"))
    catch_up.record(app_state, SimpleNamespace(), "shadow", NOW)
    assert app_state.get("last_seen:shadow") is None
    catch_up.record(app_state, SimpleNamespace(shadow_catch_up=True), "shadow", NOW)
    assert app_state.get("last_seen:shadow") == NOW.isoformat()


def test_away_since_threshold(tmp_path):
    app_state = AppState(connect(tmp_path / "db.sqlite"))
    on = SimpleNamespace(catch_up=True)
    assert catch_up.away_since(app_state, on, "paper", NOW) is None  # never recorded
    catch_up.record(app_state, on, "paper", NOW - timedelta(hours=30))
    assert catch_up.away_since(app_state, on, "paper", NOW) is None
    catch_up.record(app_state, on, "paper", NOW - timedelta(hours=80))
    assert catch_up.away_since(app_state, on, "paper", NOW) is not None
    assert catch_up.away_since(app_state, SimpleNamespace(), "paper", NOW) is None


def _seed_days(c):
    for day, ticker in (("2026-12-16T17:00:00+00:00", "ACME"),
                        ("2026-12-17T17:00:00+00:00", "BOLT")):
        c.conn.execute("INSERT INTO rule_fires (account, strategy_id, rule_id, ts) VALUES"
                       " ('paper', 't', 'dip', ?)", (day,))
        c.conn.execute("INSERT INTO trades (account, ts, ticker, side, qty, notional,"
                       " status, reason, strategy_id, risk_reasons) VALUES ('paper', ?, ?,"
                       " 'buy', NULL, '400', 'filled', 'dip', 't', '[]')", (day, ticker))
    c.conn.commit()


def test_summary_and_brief_prefix(tmp_path):
    c = make_components(tmp_path)
    _seed_days(c)
    app_state = AppState(c.conn)
    settings = SimpleNamespace(catch_up=True)
    catch_up.record(app_state, settings, "paper", NOW - timedelta(days=3))
    comps = SimpleNamespace(app_state=app_state, settings=settings, accounts={"paper": c})
    text = catch_up.prefix_brief(comps, "paper", {}, "BRIEF", now=NOW)[0]
    print(text)
    assert text.startswith("Since you last looked (3 days): 2 rules fired; "
                           "2 trades (buy BOLT $400, buy ACME $400).")
    assert "Nothing is waiting for you now." in text and text.endswith("\n\nBRIEF")
    assert catch_up.prefix_brief(
        SimpleNamespace(app_state=app_state, settings=SimpleNamespace(),
                        accounts={"paper": c}), "paper", {}, "BRIEF", now=NOW)[0] == "BRIEF"


def test_telegram_first_message_after_absence_gets_catch_up(tmp_path):
    import threading

    from allpath_trade.telegram import TelegramPoller
    from tests.test_telegram_poller import FakeChatService, FakeTelegramAPI, pair

    c = make_components(tmp_path)
    _seed_days(c)
    app_state = AppState(c.conn)
    pair(app_state, "111")
    app_state.set("telegram_account", "paper")
    settings = SimpleNamespace(web_token="t", catch_up=True)
    app_state.set("last_seen:paper", (datetime.now(UTC) - timedelta(days=4)).isoformat())

    class Holder:
        def get(self):
            return SimpleNamespace(app_state=app_state, settings=settings, queue=c.queue,
                                   accounts={"paper": c}, conn=c.conn)

    msg = {"update_id": 1, "message": {"message_id": 5, "chat": {"id": 111, "type": "private"},
                                       "from": {"id": 111}, "text": "hi"}}
    api = FakeTelegramAPI(batches=[[msg], [{**msg, "update_id": 2}]])
    chat = FakeChatService()
    poller = TelegramPoller(api, chat, Holder(), threading.Event())
    poller.poll_once()
    assert api.sent_messages[0][1].startswith("[Paper] Since you last looked (4 days)")
    assert len(chat.calls) == 1
    poller.poll_once()  # engagement recorded: no second catch-up
    assert sum("Since you last looked" in h for _c, h in api.sent_messages) == 1


# --- impulse guard ----------------------------------------------------------------------

STRAT = """\
name: "Acme"
status: active
version: 1
bias: bullish
position: {ticker: ACME, target_weight: 10%, max_weight: 12%}
rules:
  - {id: dip-buy, type: soft, condition: "price < 90", action: "buy $500"}
"""


class Broker:
    def get_account(self):
        return SimpleNamespace(equity=Decimal(10000))

    def get_positions(self):
        return [SimpleNamespace(ticker="ACME", qty=Decimal(10), market_value=Decimal(1000))]


class Data:
    def get_quote(self, ticker):
        return SimpleNamespace(price=Decimal(100))


class Sink:
    def __init__(self, queue):
        self.queue, self.broker, self.data, self.proposed = queue, Broker(), Data(), []

    def propose(self, intent, *a):
        self.proposed.append(intent)
        return "queued #1"


def _registry(tmp_path, guard):
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    (sdir / "acme.yaml").write_text(STRAT)
    conn = connect(tmp_path / "db.sqlite")
    queue = ReviewQueue(conn, executor=None)
    if guard:
        queue.impulse_guard = True
    sink = Sink(queue)
    reg = ToolRegistry()
    register_action_tools(reg, strategies=StrategyStore(sdir, conn), executor=None,
                          confirm=lambda _p: False, order_sink=sink)
    return reg, sink


def order(reg, **kw):
    return reg.execute(ToolCall(id="x", name="propose_order", arguments=kw))


def test_guard_off_schema_and_behaviour_unchanged(tmp_path):
    reg, sink = _registry(tmp_path, guard=False)
    spec = next(s for s in reg.specs() if s.name == "propose_order")
    assert "plan_confirmed" not in json.dumps(spec.parameters)
    assert order(reg, ticker="ACME", side="buy", notional="500", reason="x") == "queued #1"


def test_guard_names_conflicts_and_a_model_flag_cannot_confirm(tmp_path):
    # Track D3 moved the confirmation into code (tests/test_v2_cooloff.py has
    # the full flow); here: the conflicts track B names, and that the old
    # model-set `plan_confirmed` no longer queues anything.
    reg, sink = _registry(tmp_path, guard=True)
    out = order(reg, ticker="ACME", side="buy", notional="500", reason="fomo")
    print(out)
    assert out.startswith("not queued yet")
    assert "None of acme's own buy rules applies at $100 now (dip-buy: price < $90)" in out
    assert "takes ACME to 15.0% of the portfolio; acme caps it at 12.0%" in out
    assert sink.proposed == []
    assert order(reg, ticker="ACME", side="buy", notional="500", reason="fomo",
                 plan_confirmed=True).startswith("not queued yet")
    assert sink.proposed == []
    assert "No active strategy" in order(reg, ticker="ZZZ", side="buy", notional="5",
                                         reason="x")
    sell = order(reg, ticker="ACME", side="sell", qty="5", reason="x")
    assert "bullish" in sell and "below acme's target of 10.0%" in sell
    assert order(reg, ticker="OTHER", side="sell", qty="1", reason="x") == "queued #1"
    # A small buy still meets the price rule conflict.
    assert order(reg, ticker="ACME", side="buy", notional="100", reason="x") != "queued #1"
    assert impulse_guard.conflicts(strategies=None, broker=None, data=None, ticker="A",
                                   side="buy") == []


def test_catch_up_shown_once_and_a_tap_does_not_swallow_it(tmp_path):
    c = make_components(tmp_path)
    _seed_days(c)
    app_state = AppState(c.conn)
    settings = SimpleNamespace(catch_up=True)
    catch_up.record(app_state, settings, "paper", NOW - timedelta(days=3))
    catch_up.record(app_state, settings, "paper", NOW)  # a card tap on return
    comps = SimpleNamespace(app_state=app_state, settings=settings, accounts={"paper": c})
    first = catch_up.prefix_brief(comps, "paper", {}, "B", now=NOW)[0]
    assert first.startswith("Since you last looked (3 days)")
    catch_up.mark_shown(app_state, "paper", NOW - timedelta(days=3))
    assert catch_up.prefix_brief(comps, "paper", {}, "B", now=NOW + timedelta(hours=5))[0] == "B"
    # Activity before last_seen is not counted.
    catch_up.record(app_state, settings, "paper", datetime(2026, 12, 17, 23, 0, tzinfo=UTC))
    later = datetime(2026, 12, 19, 23, 0, tzinfo=UTC)
    assert "no trades" in catch_up.prefix_brief(comps, "paper", {}, "B", now=later)[0]


def test_iso_and_z_timestamps_parse_and_epoch_does_not():
    assert catch_up._parse("1766100000") is None   # ISO only, like the web side
    assert catch_up._parse("2026-12-18T10:00:00Z").tzinfo is not None
    assert catch_up._parse("garbage") is None


def test_guard_respects_the_strategys_own_sell_rule():
    doc = SimpleNamespace(id="acme", bias=SimpleNamespace(value="bullish"),
                          position=SimpleNamespace(ticker="ACME", target_weight=Decimal("0.10"),
                                                   target_value=None, max_weight=None,
                                                   max_value=None),
                          rules=[SimpleNamespace(id="stop", condition="price < 120",
                                                 action="sell all"),
                                 SimpleNamespace(id="dip", condition="price < 90",
                                                 action="buy $500"),
                                 SimpleNamespace(id="breakout", condition="price > 95",
                                                 action="buy $500")])
    strategies = SimpleNamespace(load_all=lambda: [doc])
    kw = dict(strategies=strategies, broker=Broker(), data=Data(), ticker="ACME")
    assert impulse_guard.conflicts(side="sell", qty="10", **kw) == []   # own stop applies
    assert impulse_guard.conflicts(side="buy", notional="100", **kw) == []  # breakout applies


def test_a_second_absence_is_caught_up_again(tmp_path):
    c = make_components(tmp_path)
    app_state = AppState(c.conn)
    settings = SimpleNamespace(catch_up=True)
    comps = SimpleNamespace(app_state=app_state, settings=settings, accounts={"paper": c})
    catch_up.record(app_state, settings, "paper", NOW - timedelta(days=3))
    text, since = catch_up.prefix_brief(comps, "paper", {}, "B", now=NOW)
    catch_up.mark_shown(app_state, "paper", since)
    catch_up.record(app_state, settings, "paper", NOW)          # back
    later = NOW + timedelta(days=5)
    text, since = catch_up.prefix_brief(comps, "paper", {}, "B", now=later)
    assert text.startswith("Since you last looked (5 days)")
