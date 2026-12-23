"""AllPath V2 track B, milestone B1 (allpath_trade/decision_memory.py):
veto memory, the revision lifecycle and reject reasons. Every flag is off by
default; the "off" tests pin that the paper path is exactly as before.
All data here is synthetic."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from allpath_trade import decision_memory as dm
from allpath_trade.agent.reflection_tools import register_reflection_tools
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.broker.base import OrderIntent, OrderSide
from allpath_trade.llm.base import ToolCall
from allpath_trade.reflect import Reflector, build_briefing
from allpath_trade.store.db import connect
from allpath_trade.store.reviews import ReviewQueue
from allpath_trade.strategy.store import StrategyStore
from allpath_trade.telegram import TelegramPoller
from tests.test_reflect import ET_DATE, make_components, make_settings
from tests.test_telegram_poller import (
    FakeChatService,
    FakeHolder,
    FakeStrategies,
    FakeTelegramAPI,
    _callback_update,
    make_app_state,
    make_order_queue,
    nonce_for,
    pair,
    queue_order_review,
)

CURRENT = """\
name: "S1"
status: active
version: 1
thesis: "Synthetic thesis."
position: {ticker: AAPL, target_weight: 15%}
rules:
  - {id: r1, type: hard, condition: "price < 100", action: "sell all"}
"""

PROPOSED = """\
name: "S1"
status: active
version: 2
thesis: "Synthetic thesis."
position: {ticker: AAPL, target_weight: 15%}
rules:
  - {id: r1, type: hard, condition: "price < 90", action: "sell all"}
"""

# Same behaviour as PROPOSED, reworded thesis, quoted differently, version 3.
PROPOSED_REWORDED = """\
name: "S1 renamed"
status: active
version: 3
thesis: "Completely different words for the same idea."
position:
  ticker: aapl
  target_weight: 0.15
rules:
  - id: r1
    type: hard
    condition: 'price < 90'
    action: sell all
"""

# Touches the same setting (r1's condition) with another value.
PROPOSED_OTHER_VALUE = PROPOSED.replace("price < 90", "price < 88")
# A different setting entirely.
PROPOSED_ELSEWHERE = PROPOSED.replace("price < 90", "price < 100").replace(
    "target_weight: 15%", "target_weight: 12%")

EVIDENCE = "The stock broke below its 200-day line on volume twice since the rejection."


def make(tmp_path, *, history=True, lifecycle=None, account="paper"):
    sdir = tmp_path / "strategies"
    sdir.mkdir(exist_ok=True, parents=True)
    (sdir / "s1.yaml").write_text(CURRENT)
    conn = connect(tmp_path / "db.sqlite")
    store = StrategyStore(sdir, conn)
    queue = ReviewQueue(conn, executor=None, account=account)
    reg = ToolRegistry()
    register_reflection_tools(reg, strategies=store, queue=queue,
                              **({"decision_history": True} if history else {}),
                              **({"lifecycle_days": lifecycle} if lifecycle else {}))
    return reg, queue, conn


def call(reg, **kw):
    return reg.execute(ToolCall(id="x", name="propose_strategy_revision", arguments=kw))


def propose(reg, yaml=PROPOSED, **kw):
    return call(reg, strategy_id="s1", new_yaml=yaml, rationale="stop too loose", **kw)


def reject_last(queue, note=""):
    rid = int(queue.list()[0]["id"])
    queue.reject(rid, note=note)
    return rid


# --- flags off ---------------------------------------------------------------

def test_flags_off_schema_and_repeat_proposals_unchanged(tmp_path):
    reg, queue, _ = make(tmp_path, history=False)
    spec = next(s for s in reg.specs() if s.name == "propose_strategy_revision")
    assert "new_evidence" not in json.dumps(spec.parameters)
    propose(reg)
    reject_last(queue)
    out = propose(reg)  # the old behaviour: a rejected proposal passes again
    assert out.startswith("Revision queued")
    row = queue.list()[0]
    assert row["expires_ts"] is None
    assert "new_evidence" not in json.loads(row["snapshot"])
    # Snapshot keys are exactly the pre-V2 set, in the same order.
    assert list(json.loads(row["snapshot"])) == ["old_yaml", "new_yaml", "diff",
                                                 "rationale", "is_new"]


def test_briefing_without_decisions_is_byte_identical():
    kw = dict(et_date=ET_DATE, trades=[], observations=[], positions=[],
              pending_counts={"order": 1})
    assert build_briefing(**kw) == build_briefing(**kw, decisions=None)


def test_reflector_flags_off_briefing_has_no_decision_section(tmp_path):
    c = make_components(tmp_path)
    r = Reflector(llm=None, components=c, settings=make_settings())
    assert "Recent decisions" not in r.briefing(ET_DATE)
    assert r._decisions() is None


# --- veto ----------------------------------------------------------------------

def test_rejected_proposal_is_refused_with_reason_in_message(tmp_path):
    reg, queue, _ = make(tmp_path)
    propose(reg)
    rid = reject_last(queue)
    queue.record_reject_reason(rid, "thesis", "I still believe in the floor")
    out = propose(reg)
    assert out.startswith("error: not queued")
    assert f"#{rid}" in out and "disagree with thesis" in out
    assert "I still believe in the floor" in out
    assert len(queue.list()) == 0


def test_rewording_does_not_evade_the_veto(tmp_path):
    reg, queue, _ = make(tmp_path)
    propose(reg)
    reject_last(queue)
    assert propose(reg, PROPOSED_REWORDED).startswith("error: not queued")


def test_same_setting_other_value_needs_evidence(tmp_path):
    reg, queue, _ = make(tmp_path)
    propose(reg)
    reject_last(queue)
    out = propose(reg, PROPOSED_OTHER_VALUE)
    assert "a change to the same settings" in out
    assert propose(reg, PROPOSED_ELSEWHERE).startswith("Revision queued")


def test_evidence_lets_it_through_and_is_stored(tmp_path):
    reg, queue, _ = make(tmp_path)
    propose(reg)
    reject_last(queue)
    assert "too short" in propose(reg, new_evidence="new data")
    assert "repeats the rationale" in call(
        reg, strategy_id="s1", new_yaml=PROPOSED,
        rationale=f"stop too loose. {EVIDENCE}", new_evidence=EVIDENCE)
    out = propose(reg, new_evidence=EVIDENCE)
    assert out.startswith("Revision queued")
    assert json.loads(queue.list()[0]["snapshot"])["new_evidence"] == EVIDENCE
    # The same evidence cannot be reused for the next try.
    reject_last(queue)
    assert "one re-try per 30 days" in propose(
        reg, new_evidence="A third, different fact: 4 analyst cuts.")


def test_pending_and_expired_duplicates_are_refused(tmp_path):
    reg, queue, _ = make(tmp_path)
    propose(reg)
    assert "still waiting" in propose(reg)
    rid = int(queue.list()[0]["id"])
    queue.set_expiry(rid, (datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    assert queue.expire_due(datetime.now(UTC)) == [rid]
    assert "expired unanswered" in propose(reg)


def test_old_rejection_outside_window_does_not_block(tmp_path):
    reg, queue, conn = make(tmp_path)
    propose(reg)
    rid = reject_last(queue)
    old = (datetime.now(UTC) - timedelta(days=dm.VETO_DAYS + 1)).isoformat()
    conn.execute("UPDATE pending_reviews SET ts=?, resolved_ts=? WHERE id=?", (old, old, rid))
    conn.commit()
    assert propose(reg).startswith("Revision queued")


def test_other_accounts_rejection_does_not_count(tmp_path):
    reg, queue, conn = make(tmp_path, account="shadow")
    other = ReviewQueue(conn, executor=None, account="paper")
    rid = other.add_strategy_revision(strategy_id="s1", ticker="AAPL", old_yaml=CURRENT,
                                      new_yaml=PROPOSED, diff="", rationale="x")
    other.reject(rid)
    assert propose(reg).startswith("Revision queued")


# --- briefing section ------------------------------------------------------------

def test_decisions_section_lists_outcomes_reasons_and_counts(tmp_path):
    reg, queue, _ = make(tmp_path)
    propose(reg)
    rid = reject_last(queue)
    queue.record_reject_reason(rid, "too_big")
    propose(reg, new_evidence=EVIDENCE)
    order = queue.add(strategy_id="s1", rule_id="dip", ticker="AAPL", rule_type="soft",
                      condition="price < 95", action="buy $500", snapshot={},
                      intent=OrderIntent(ticker="AAPL", side=OrderSide.BUY,
                                         notional="500", reason="dip"))
    queue.reject(int(order), note="not with earnings next week")
    resolved, waiting = dm.decisions(queue)
    text = "\n".join(dm.decisions_section(resolved, waiting))
    assert "## Recent decisions (last 14 days)" in text
    assert f"#{rid} revision of s1: REJECTED (owner's reason: too big)" in text
    assert "order buy AAPL $500 (rule dip): REJECTED" in text
    assert "not with earnings next week" in text
    assert "Still waiting for the owner:" in text
    assert "same proposal made 2x" in text


def test_reflector_flag_on_adds_section_and_note(tmp_path):
    c = make_components(tmp_path)
    settings = make_settings(reflection_decision_history=True)
    r = Reflector(llm=None, components=c, settings=settings)
    assert "## Recent decisions (last 14 days)" in r.briefing(ET_DATE)
    shadow_only = make_settings(shadow_reflection_decision_history=True)
    assert Reflector(llm=None, components=c, settings=shadow_only)._decisions() is None


# --- lifecycle ---------------------------------------------------------------------

def test_new_reflection_proposal_supersedes_and_gets_expiry(tmp_path):
    reg, queue, _ = make(tmp_path, history=False, lifecycle=3)
    propose(reg)
    first = int(queue.list()[0]["id"])
    chat = queue.add_strategy_revision(strategy_id="s1", ticker="AAPL", old_yaml=CURRENT,
                                       new_yaml=PROPOSED, diff="", rationale="c",
                                       source="chat")
    out = propose(reg, PROPOSED_ELSEWHERE)
    assert out.endswith(f"It replaces #{first}.")
    row = queue.get(first)
    assert row["status"] == "superseded" and row["approval_token_hash"] is None
    assert queue.get(int(chat))["status"] == "pending"  # chat untouched
    newest = queue.list()[0]
    assert newest["expires_ts"] is not None


def test_expiry_is_close_of_third_trading_day():
    fri = datetime(2026, 12, 18, 21, 30, tzinfo=UTC)  # Fri 16:30 ET
    exp = dm.expiry_after(fri, 3)
    assert exp.isoformat().startswith("2026-12-23T16:00")  # Wed
    assert dm.expiry_label(exp.isoformat()) == "Wed Dec 23, 16:00 ET"


def test_sweep_expires_due_and_legacy_rows_only(tmp_path):
    _, queue, conn = make(tmp_path, history=False)
    now = datetime(2026, 12, 18, 21, 30, tzinfo=UTC)

    def add(ts, source="reflection"):
        rid = int(queue.add_strategy_revision(strategy_id="s1", ticker="AAPL",
                                              old_yaml=CURRENT, new_yaml=PROPOSED,
                                              diff="", rationale="r", source=source))
        conn.execute("UPDATE pending_reviews SET ts=? WHERE id=?", (ts.isoformat(), rid))
        conn.commit()
        return rid

    old_legacy = add(now - timedelta(days=6))
    fresh_legacy = add(now - timedelta(days=1))
    old_chat = add(now - timedelta(days=9), source="chat")
    due = add(now)
    queue.set_expiry(due, (now - timedelta(seconds=1)).isoformat())
    expired = dm.sweep(queue, trading_days=3, now=now)
    assert sorted(expired) == sorted([old_legacy, due])
    assert queue.get(fresh_legacy)["status"] == "pending"
    assert queue.get(old_chat)["status"] == "pending"
    assert queue.get(due)["status"] == "expired"
    assert "expired unanswered" in queue.get(due)["resolution_note"]


def test_reflector_sweep_expires_legacy_rows(tmp_path):
    c = make_components(tmp_path)
    rid = int(c.queue.add_strategy_revision(strategy_id="t", ticker="AAPL", old_yaml="",
                                            new_yaml="x", diff="", rationale="r"))
    old = (datetime.now(UTC) - timedelta(days=10)).isoformat()
    c.conn.execute("UPDATE pending_reviews SET ts=? WHERE id=?", (old, rid))
    c.conn.commit()
    Reflector(llm=None, components=c,
              settings=make_settings(revision_lifecycle=True))._sweep_expired()
    assert c.queue.get(rid)["status"] == "expired"


# --- reject reasons: Telegram ---------------------------------------------------------

class FlagHolder(FakeHolder):
    def __init__(self, *a, flags=None, **kw):
        super().__init__(*a, **kw)
        self._flags = flags or {}

    def get(self):
        c = super().get()
        c.settings = SimpleNamespace(web_token="t", **self._flags)
        return c


class IdAPI(FakeTelegramAPI):
    def send_message_id(self, chat_id, html, reply_markup=None):
        self.send_message(chat_id, html, reply_markup)
        return 777


def _poller(tmp_path, api, flags=None):
    app_state = make_app_state(tmp_path)
    pair(app_state, "111")
    queue = make_order_queue(tmp_path)
    holder = FlagHolder(app_state, "t", queue=queue, strategies=FakeStrategies(),
                        flags=flags)
    return TelegramPoller(api, FakeChatService(), holder, threading.Event()), queue, app_state


def test_telegram_reject_flag_off_outcome_unchanged(tmp_path):
    api = FakeTelegramAPI()
    poller, queue, _ = _poller(tmp_path, api)
    rid = queue_order_review(queue)
    api._batches = [[_callback_update(1, 111, 111, f"rv:reject:{rid}:{nonce_for(queue, rid)}")]]
    poller.poll_once()
    assert api.sent_messages[-1][1] == "[Paper] ❌ Rejected #%d." % rid
    assert api.sent_markups[-1] is None


def test_telegram_reject_reasons_tap_and_other_reply(tmp_path):
    api = IdAPI()
    poller, queue, app_state = _poller(tmp_path, api, flags={"reject_reasons": True})
    rid = queue_order_review(queue)
    api._batches = [[_callback_update(1, 111, 111, f"rv:reject:{rid}:{nonce_for(queue, rid)}")]]
    poller.poll_once()
    assert queue.get(rid)["status"] == "rejected"
    assert "Why? (optional)" in api.sent_messages[-1][1]
    buttons = [b for row in api.sent_markups[-1]["inline_keyboard"] for b in row]
    assert [b["text"] for b in buttons] == ["Not now", "Disagree with thesis", "Too big",
                                           "Other"]
    too_big = buttons[2]["callback_data"]
    assert len(too_big) <= 64
    api._batches = [[_callback_update(2, 111, 111, too_big, message_id=50)]]
    poller.poll_once()
    assert queue.get(rid)["reject_reason"] == "too_big"
    assert ("111", 50, None) in api.edited_markups
    # A forged nonce is ignored.
    api._batches = [[_callback_update(3, 111, 111, f"rr:thesis:{rid}:{'0' * 16}")]]
    poller.poll_once()
    assert queue.get(rid)["reject_reason"] == "too_big"
    # Other -> prompt -> reply text stored, not sent to the agent.
    api._batches = [[_callback_update(4, 111, 111, buttons[3]["callback_data"])]]
    poller.poll_once()
    assert "Reply to this message" in api.sent_messages[-1][1]
    reply = {"update_id": 5, "message": {
        "message_id": 900, "chat": {"id": 111, "type": "private"}, "from": {"id": 111},
        "text": "Earnings are next week", "reply_to_message": {"message_id": 777}}}
    api._batches = [[reply]]
    poller.poll_once()
    row = queue.get(rid)
    assert row["reject_reason"] == "other"
    assert row["reject_reason_text"] == "Earnings are next week"
    assert poller.chat_service.calls == []


def test_stranger_cannot_tap_a_reason(tmp_path):
    api = FakeTelegramAPI()
    poller, queue, _ = _poller(tmp_path, api, flags={"reject_reasons": True})
    rid = queue_order_review(queue)
    queue.reject(rid, note="rejected via Telegram")
    n = dm_nonce(queue, rid)
    api._batches = [[_callback_update(1, 222, 222, f"rr:thesis:{rid}:{n}")]]
    poller.poll_once()
    assert queue.get(rid)["reject_reason"] is None


def dm_nonce(queue, rid):
    from allpath_trade import reject_reasons

    return reject_reasons.nonce(rid, queue.get(rid)["resolved_ts"])


def test_record_reject_reason_only_on_rejected_rows(tmp_path):
    _, queue, _ = make(tmp_path)
    rid = queue_order_review(queue)
    assert queue.record_reject_reason(rid, "thesis") is False
    queue.reject(rid)
    assert queue.record_reject_reason(rid, "thesis") is True


# --- reject reasons: approve link --------------------------------------------------------

def _approve_client(tmp_path, monkeypatch, **flags):
    from fastapi.testclient import TestClient

    from allpath_trade.config import Settings
    from allpath_trade.web.app import create_app
    from tests.helpers import CONFIGURED_KEYS
    from tests.test_sentinel import FakeBroker

    monkeypatch.chdir(tmp_path)
    (tmp_path / "strategies").mkdir(exist_ok=True)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="secret",
                        **CONFIGURED_KEYS, **flags)
    return TestClient(create_app(settings, broker=FakeBroker()))


def _queue(client):
    q = client.app.state.holder.get().queue
    return q, q.add(strategy_id="s1", rule_id="r1", ticker="AAPL", rule_type="soft",
                    condition="price < 100", action="sell all", snapshot={"price": "99"},
                    intent=OrderIntent(ticker="AAPL", side=OrderSide.SELL, qty="1",
                                       reason="rule r1"))


def test_approve_link_flag_off_ignores_reason_and_note(tmp_path, monkeypatch):
    with _approve_client(tmp_path, monkeypatch) as client:
        q, rid = _queue(client)
        page = client.get(f"/a/{rid}", params={"k": rid.token})
        assert "Why reject?" not in page.text
        client.post(f"/a/{rid}/reject", data={"k": rid.token, "reason": "thesis",
                                              "note": "x"})
        row = q.get(rid)
        assert row["status"] == "rejected"
        assert row["resolution_note"] == "" and row["reject_reason"] is None


def test_approve_link_flag_on_stores_reason_and_note(tmp_path, monkeypatch):
    with _approve_client(tmp_path, monkeypatch, reject_reasons=True) as client:
        q, rid = _queue(client)
        page = client.get(f"/a/{rid}", params={"k": rid.token})
        assert "Add a reason for rejecting" in page.text and "Disagree with thesis" in page.text
        client.post(f"/a/{rid}/reject", data={"k": rid.token, "reason": "too_big",
                                              "note": "  half   would do  "})
        row = q.get(rid)
        assert row["resolution_note"] == "half would do"
        assert row["reject_reason"] == "too_big"
        assert row["reject_reason_text"] == "half would do"


# --- evaluator round 1 cases ------------------------------------------------------------

TWO_CHANGES = PROPOSED.replace("target_weight: 15%", "target_weight: 12%")
ONLY_WEIGHT = CURRENT.replace("version: 1", "version: 2").replace(
    "target_weight: 15%", "target_weight: 12%")


def test_splitting_a_rejected_change_is_refused(tmp_path):
    reg, queue, _ = make(tmp_path)
    propose(reg, TWO_CHANGES)
    reject_last(queue)
    assert propose(reg, PROPOSED).startswith("error: not queued")
    assert propose(reg, ONLY_WEIGHT).startswith("error: not queued")


def test_rejection_counts_by_decision_date_not_queue_date(tmp_path):
    reg, queue, conn = make(tmp_path)
    propose(reg)
    rid = int(queue.list()[0]["id"])
    old = (datetime.now(UTC) - timedelta(days=20)).isoformat()
    conn.execute("UPDATE pending_reviews SET ts=? WHERE id=?", (old, rid))
    conn.commit()
    queue.reject(rid)
    assert propose(reg).startswith("error: not queued")


def test_no_nightly_ping_pong_on_the_same_setting(tmp_path):
    reg, queue, _ = make(tmp_path, lifecycle=3)
    propose(reg)
    assert "still waiting" in propose(reg, PROPOSED_OTHER_VALUE)
    rid = int(queue.list()[0]["id"])
    queue.set_expiry(rid, (datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    queue.expire_due(datetime.now(UTC))
    assert "expired unanswered" in propose(reg, PROPOSED_OTHER_VALUE)


def test_superseded_reflection_rows_block_tweaks(tmp_path):
    reg, queue, _ = make(tmp_path, lifecycle=3)
    propose(reg)
    ok = propose(reg, PROPOSED_OTHER_VALUE, new_evidence="Two closes under $95 on 3x volume.")
    assert ok.startswith("Revision queued")
    # Back to the first value, no evidence: blocked by the pending and the superseded row.
    assert "replaced without an answer" in propose(reg)


def test_padded_evidence_is_refused(tmp_path):
    reg, queue, _ = make(tmp_path)
    propose(reg)
    reject_last(queue)
    assert "concrete" in propose(reg, new_evidence="Market conditions have evolved since then.")


def test_prose_only_rejection_blocks_only_the_same_prose(tmp_path):
    reg, queue, _ = make(tmp_path)
    prose1 = CURRENT.replace("version: 1", "version: 2").replace("Synthetic thesis.", "A.")
    prose2 = CURRENT.replace("version: 1", "version: 2").replace("Synthetic thesis.", "B.")
    propose(reg, prose1)
    reject_last(queue)
    assert propose(reg, prose1).startswith("error: not queued")
    assert propose(reg, prose2).startswith("Revision queued")


def test_revision_reject_offers_no_too_big(tmp_path):
    from allpath_trade import reject_reasons

    api = FakeTelegramAPI()
    poller, queue, _ = _poller(tmp_path, api, flags={"reject_reasons": True})
    rid = queue.add_strategy_revision(strategy_id="s1", ticker="AAPL", old_yaml="a",
                                      new_yaml="b", diff="", rationale="r")
    queue.reject(int(rid), note=reject_reasons.TELEGRAM_NOTE)
    _line, markup = reject_reasons.after_reject(poller.holder.get(), int(rid))
    texts = [b["text"] for row in markup["inline_keyboard"] for b in row]
    assert texts == ["Not now", "Disagree with thesis", "Other"]


def test_reused_evidence_and_date_only_evidence_are_refused(tmp_path):
    reg, queue, _ = make(tmp_path, lifecycle=3)
    propose(reg)
    assert "concrete" in propose(reg, PROPOSED_OTHER_VALUE,
                                 new_evidence="As of 2026-12-18 the setup still looks attractive.")
    assert "repeats the rationale" in call(
        reg, strategy_id="s1", new_yaml=PROPOSED_OTHER_VALUE,
        rationale="stop too loose because volume rose 3x on Dec 14",
        new_evidence="stop too loose because volume rose 3x on Dec 14 really")
    first = "Two closes under $95 on 3x volume since the proposal."
    assert propose(reg, PROPOSED_OTHER_VALUE, new_evidence=first).startswith("Revision queued")
    assert "same as an earlier" in propose(
        reg, new_evidence="Two closes under $93 on 4x volume since the proposal.")


def test_one_evidence_backed_retry_per_rejected_change(tmp_path):
    reg, queue, _ = make(tmp_path, lifecycle=3)
    propose(reg)
    reject_last(queue)
    assert propose(reg, new_evidence=EVIDENCE).startswith("Revision queued")
    # The owner says nothing; the next night's fresh evidence is not enough.
    out = propose(reg, PROPOSED_OTHER_VALUE, new_evidence="Price fell another 6% to $84 today.")
    assert "one re-try per 30 days" in out


def test_evidence_on_the_first_proposal_does_not_use_up_the_retry(tmp_path):
    reg, queue, _ = make(tmp_path)
    propose(reg, new_evidence="Volume tripled on Dec 14 and price fell 8% to $92.")
    reject_last(queue)
    assert propose(reg, new_evidence="Two more closes under $86 since the owner said no."
                   ).startswith("Revision queued")


# --- V2 track D4: the bypasses track B listed as open ---------------------------------------

NEW_EVIDENCE = "Two closes under $93 on 3x volume since the owner's decision."


def _reject_first(tmp_path, yaml=PROPOSED, reason=None):
    reg, queue, conn = make(tmp_path)
    assert propose(reg, yaml).startswith("Revision queued")
    reject_last(queue)
    if reason:
        queue.record_reject_reason(int(queue.list(None)[0]["id"]), reason)
    return reg, queue, conn


def test_bypass_same_change_under_a_new_rule_id(tmp_path):
    reg, _queue, _ = _reject_first(tmp_path)
    renamed = PROPOSED.replace("id: r1", "id: stop-v2")
    out = propose(reg, renamed)
    assert out.startswith("error: not queued") and "the same change" in out
    # Disabling the old rule and adding the new level beside it is the same change too.
    beside = CURRENT.replace("version: 1", "version: 2").replace(
        'action: "sell all"}', 'action: "sell all", state: disabled}\n'
        '  - {id: r2, type: hard, condition: "price < 90", action: "sell all"}')
    assert propose(reg, beside).startswith("error: not queued")


def _sibling(tmp_path, reg_queue_conn):
    """A second strategy for the same ticker, with its own registry."""
    _reg, queue, conn = reg_queue_conn
    sdir = tmp_path / "strategies"
    (sdir / "s2.yaml").write_text(CURRENT.replace('"S1"', '"S2"'))
    reg2 = ToolRegistry()
    register_reflection_tools(reg2, strategies=StrategyStore(sdir, conn), queue=queue,
                              decision_history=True)
    return reg2


def test_bypass_same_change_through_another_strategy_for_the_ticker(tmp_path):
    made = _reject_first(tmp_path)
    reg2 = _sibling(tmp_path, made)
    out = call(reg2, strategy_id="s2", new_yaml=PROPOSED.replace('"S1"', '"S2"'),
               rationale="tighten the stop")
    assert out.startswith("error: not queued") and "on strategy s1" in out
    # A different ticker's strategy is not touched by AAPL's history.
    other = CURRENT.replace("AAPL", "MSFT").replace('"S1"', '"S3"')
    (tmp_path / "strategies" / "s3.yaml").write_text(other)
    ok = call(reg2, strategy_id="s3", rationale="tighten",
              new_yaml=other.replace("version: 1", "version: 2").replace("< 100", "< 90"))
    assert ok.startswith("Revision queued")


def test_bypass_split_in_halves_gets_one_retry_in_total(tmp_path):
    reg, _queue, _ = _reject_first(tmp_path, TWO_CHANGES)
    # First half, with real evidence: this is the one re-try.
    assert propose(reg, PROPOSED, new_evidence=NEW_EVIDENCE).startswith("Revision queued")
    # Second half, with other evidence: the re-try is used up.
    out = propose(reg, ONLY_WEIGHT,
                  new_evidence="Position drifted to 17.4% after the rally to $131.")
    assert "one re-try per 30 days" in out


def test_bypass_thesis_reworded_with_the_same_numbers(tmp_path):
    thesis = lambda text: CURRENT.replace("version: 1", "version: 2").replace(
        "Synthetic thesis.", text)
    reg, _queue, _ = _reject_first(
        tmp_path, thesis("Margins reach 45% by 2028 and the stock re-rates to $180."))
    out = propose(reg, thesis("By 2028 the re-rating to $180 follows once margins hit 45%."))
    assert out.startswith("error: not queued") and "the same change" in out
    # Mostly the same words, no numbers: still the same proposal.
    reg2, _q2, _ = _reject_first(tmp_path / "b", thesis(
        "Services keep compounding and the hardware cycle no longer matters much."))
    assert propose(reg2, thesis(
        "Services keep compounding; the hardware cycle no longer matters much at all."
    )).startswith("error: not queued")
    # A thesis that says something else is a new proposal.
    assert propose(reg2, thesis("Buybacks shrink the float faster than revenue grows.")
                   ).startswith("Revision queued")


def test_bypass_revert_of_a_change_the_owner_approved(tmp_path):
    reg, queue, conn = make(tmp_path)
    queue.set_revision_applier(lambda sid, new, old, source, is_new: (
        tmp_path / "strategies" / f"{sid}.yaml").write_text(new))
    propose(reg)                       # stop 100 -> 90
    queue.approve(int(queue.list()[0]["id"]))
    back = CURRENT.replace("version: 1", "version: 3")   # stop back to 100
    out = propose(reg, back)
    assert out.startswith("error: not queued")
    assert "was approved by the owner" in out and "puts back" in out
    assert "Do not undo a change the owner approved" in out
    # With something concrete and new it may be raised once more.
    assert propose(reg, back, new_evidence=NEW_EVIDENCE).startswith("Revision queued")
    # A change the AGENT applied by itself is not the owner's decision.
    reg2, queue2, conn2 = make(tmp_path / "b")
    queue2.record_resolver = True
    queue2.set_revision_applier(lambda sid, new, old, source, is_new: (
        tmp_path / "b" / "strategies" / f"{sid}.yaml").write_text(new))
    propose(reg2)
    rid = int(queue2.list()[0]["id"])
    queue2.approve(rid)
    queue2.mark_resolved_by(rid, "agent")
    assert propose(reg2, back).startswith("Revision queued")


def test_evidence_must_carry_a_real_figure_that_is_new(tmp_path):
    reg, _queue, _ = _reject_first(tmp_path)
    # A count is not a figure.
    assert "concrete" in propose(reg, new_evidence="It dropped 2 more times since they said no.")
    # A figure that was already in the rationale of this proposal is not new.
    out = call(reg, strategy_id="s1", new_yaml=PROPOSED,
               rationale="The stop sits 12% under the price, too loose for this name.",
               new_evidence="Still 12% under the price as of the close, which is too far.")
    assert "already in the rationale" in out
    assert propose(reg, new_evidence=NEW_EVIDENCE).startswith("Revision queued")


def test_too_big_needs_a_smaller_proposal_and_not_now_needs_time(tmp_path):
    bigger = CURRENT.replace("version: 1", "version: 2").replace("15%", "25%")
    reg, _queue, _ = _reject_first(tmp_path, bigger, reason="too_big")
    same_size = bigger.replace("id: r1", "id: r9")
    out = propose(reg, same_size, new_evidence=NEW_EVIDENCE)
    assert "not smaller" in out
    smaller = bigger.replace("25%", "20%")
    assert propose(reg, smaller, new_evidence=NEW_EVIDENCE).startswith("Revision queued")

    reg2, queue2, conn2 = _reject_first(tmp_path / "b", reason="not_now")
    assert "not now" in propose(reg2, new_evidence=NEW_EVIDENCE)
    old = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    conn2.execute("UPDATE pending_reviews SET resolved_ts=?", (old,))
    conn2.commit()
    assert propose(reg2, new_evidence=NEW_EVIDENCE).startswith("Revision queued")


def test_effects_ignore_ids_spelling_and_prose():
    a = dm.effects("s1", CURRENT, PROPOSED)
    b = dm.effects("s1", CURRENT, PROPOSED_REWORDED.replace("id: r1", "id: zzz"))
    assert a["adds"] == b["adds"] and a["ticker"] == "AAPL"
    assert {atom[0] for atom in a["adds"]} == {"rule", "rule_level", "rule_type"}


# --- evaluator round 1 on D4 ----------------------------------------------------------------

BUY = '  - {id: r2, type: soft, condition: "price < 90", action: "buy $500"}\n'
WITH_BUY = CURRENT.replace("version: 1", "version: 2") + BUY


def _variant(cond='"price < 90"', action='"buy $500"', rid="r7"):
    rule = "  - {id: %s, type: soft, condition: %s, action: %s}\n" % (rid, cond, action)
    return CURRENT.replace("version: 1", "version: 2") + rule


def test_respelled_and_near_equal_levels_are_the_same_change(tmp_path):
    reg, _queue, _ = _reject_first(tmp_path, WITH_BUY)
    for cond, action in [('"price<90"', '"buy $500"'), ('"(price < 90)"', '"buy $500"'),
                         ('"90 > price"', '"buy $500"'),
                         ('"price > 0 and price < 90"', '"buy $500"'),
                         ('"price < 90"', '"buy $5,0,0"'), ('"price <= 89.99"', '"buy $500"'),
                         ('"price < 90"', '"buy $499"')]:
        out = propose(reg, _variant(cond, action))
        assert out.startswith("error: not queued"), (cond, action, out)
    # A really different level is a new proposal.
    assert propose(reg, _variant('"price < 70"', '"buy $200"')).startswith("Revision queued")


def test_sell_all_and_sell_100_percent_are_the_same(tmp_path):
    reg, _queue, _ = _reject_first(tmp_path)
    out = propose(reg, PROPOSED.replace("sell all", "sell 100%").replace("id: r1", "id: r5"))
    assert out.startswith("error: not queued")


def _second_strategy(tmp_path, made, text):
    (tmp_path / "strategies" / "s2.yaml").write_text(text)
    reg2 = ToolRegistry()
    register_reflection_tools(reg2, strategies=StrategyStore(tmp_path / "strategies", made[2]),
                              queue=made[1], decision_history=True)
    return reg2


def test_a_revert_shape_cannot_hide_a_rejected_change(tmp_path):
    # s1's rejected change: target 15% -> 20% plus a new buy rule. s2 (target
    # 10%) then proposes target 10% -> 15% plus the same buy rule: its new
    # target equals what s1 dropped, which must not mask the rejected rule.
    made = _reject_first(tmp_path, WITH_BUY.replace("target_weight: 15%", "target_weight: 20%"))
    s2 = CURRENT.replace('"S1"', '"S2"').replace("15%", "10%")
    reg2 = _second_strategy(tmp_path, made, s2)
    out = call(reg2, strategy_id="s2", rationale="add a dip buy",
               new_yaml=s2.replace("version: 1", "version: 2").replace("10%", "15%") + BUY)
    assert out.startswith("error: not queued")


def test_a_sibling_may_change_its_own_levels(tmp_path):
    made = _reject_first(tmp_path, CURRENT.replace("version: 1", "version: 2").replace(
        "15%", "25%"))
    s2 = CURRENT.replace('"S1"', '"S2"')
    reg2 = _second_strategy(tmp_path, made, s2)
    lower = s2.replace("version: 1", "version: 2").replace("15%", "10%")
    assert call(reg2, strategy_id="s2", new_yaml=lower, rationale="smaller").startswith(
        "Revision queued")


def test_adjusting_an_approved_change_further_is_not_undoing_it(tmp_path):
    reg, queue, _ = make(tmp_path)
    queue.set_revision_applier(lambda sid, new, old, source, is_new: (
        tmp_path / "strategies" / f"{sid}.yaml").write_text(new))
    propose(reg)                       # stop 100 -> 90, approved
    queue.approve(int(queue.list()[0]["id"]))
    further = PROPOSED.replace("version: 2", "version: 3").replace("< 90", "< 80")
    assert propose(reg, further).startswith("Revision queued")


def test_moving_the_strategy_to_another_ticker_keeps_its_history(tmp_path):
    reg, _queue, _ = _reject_first(tmp_path)
    assert propose(reg, PROPOSED.replace("AAPL", "MSFT")).startswith("error: not queued")


def test_too_big_compares_like_with_like(tmp_path):
    big = _variant(action='"buy $800"', rid="r2")
    reg, _queue, _ = _reject_first(tmp_path, big, reason="too_big")
    ev = dict(new_evidence=NEW_EVIDENCE)
    assert "not smaller" in propose(reg, big.replace("$800", "$1,000"), **ev)
    assert "not smaller" in propose(
        reg, big.replace("$800", "$700").replace("15%", "40%"), **ev)   # bigger elsewhere
    assert "not smaller" in propose(reg, big.replace("buy $800", "buy to target_weight"), **ev)
    assert propose(reg, big.replace("$800", "$400"), **ev).startswith("Revision queued")


def test_evidence_figures_from_the_yaml_or_the_owner_are_not_new(tmp_path):
    reg, queue, _ = _reject_first(tmp_path)
    queue.record_reject_reason(int(queue.list(None)[0]["id"]), "other", "not below 87.5 for me")
    assert "already in" in propose(
        reg, new_evidence="The stop at 100 against the proposed 90 is the whole point here.")
    assert "already in" in propose(
        reg, new_evidence="The owner mentioned 87.5 and the price is near that level now.")
    assert "concrete" in propose(reg, new_evidence="As of 20261218 nothing else has changed.")
    assert propose(reg, new_evidence="成交量放大到 3.4倍，并且收盘价已经跌到 $83.20 了。").startswith(
        "Revision queued")


def test_reworded_thesis_with_a_small_setting_riding_along(tmp_path):
    def thesis(text, extra=""):
        return CURRENT.replace("version: 1", "version: 2").replace(
            "Synthetic thesis.", text) + extra

    reg, _queue, _ = _reject_first(
        tmp_path, thesis("Margins reach 45% by 2028 and the stock re-rates to $180."))
    out = propose(reg, thesis("By 2028 the stock re-rates to $180 once margins reach 45%.",
                              "notify_email: false\n"))
    assert out.startswith("error: not queued")
    # The same figures in an unrelated sentence are not the same thesis.
    assert propose(reg, thesis("Buybacks retire 45% of the 2028 converts near $180.")
                   ).startswith("Revision queued")


def test_unreadable_current_file_does_not_crash_the_veto(tmp_path):
    reg, _queue, _ = make(tmp_path)
    (tmp_path / "strategies" / "s1.yaml").write_text("name: x\nrules: 5\n")
    assert "is not iterable" not in propose(reg)
