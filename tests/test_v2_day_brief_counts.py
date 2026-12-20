"""AllPath V2 track D7: track B's last fix (commit ec76009: the daily
brief's counts after the agent applies a change itself) went out without an
evaluator pass. These are track D's own checks of it. Synthetic data only."""

from __future__ import annotations

import pytest

from allpath_trade import day_brief as db
from allpath_trade.broker.base import OrderIntent, OrderSide
from tests.test_reflect import make_components

DAY = "2026-12-18"
NOON = "2026-12-18T17:00:00+00:00"
YESTERDAY = "2026-12-17T17:00:00+00:00"


def _revision(c, *, ts=NOON, status="pending", resolved=None, by=None, sid="t"):
    rid = int(c.queue.add_strategy_revision(strategy_id=sid, ticker="ACME", old_yaml="a",
                                            new_yaml="b", diff="", rationale="r"))
    c.conn.execute("UPDATE pending_reviews SET ts=?, status=?, resolved_ts=?, resolved_by=?"
                   " WHERE id=?", (ts, status, resolved, by, rid))
    c.conn.commit()
    return rid


def _order(c, *, ts=NOON, status="pending", resolved=None, by=None, side=OrderSide.BUY):
    rid = int(c.queue.add(strategy_id="t", rule_id="r", ticker="ACME", rule_type="soft",
                          condition="c", action="a", snapshot={},
                          intent=OrderIntent(ticker="ACME", side=side, notional="200",
                                             reason="x")))
    c.conn.execute("UPDATE pending_reviews SET ts=?, status=?, resolved_ts=?, resolved_by=?"
                   " WHERE id=?", (ts, status, resolved, by, rid))
    c.conn.commit()
    return rid


def brief(c, lang=None):
    return db.day_brief(c, DAY, lang=lang)


def test_mixed_day_every_count_is_right(tmp_path):
    c = make_components(tmp_path)
    _revision(c, status="approved", resolved=NOON, by="agent")      # applied by the agent
    _revision(c, sid="u")                                           # waits for the owner
    _order(c, status="approved", resolved=NOON, by="agent")         # auto strategy
    _order(c, status="rejected", resolved=NOON, by="agent")         # the agent passed
    _order(c)                                                       # waits for the owner
    owner = _order(c, status="rejected", resolved=NOON)             # the owner said no
    d = brief(c)
    assert d["revisions_proposed"] == 1 and len(d["queued"]) == 3
    assert (d["approved"], d["rejected"]) == (0, 1)
    assert [a["status"] for a in d["agent_decided"]] == ["approved", "approved", "rejected"]
    p1 = d["paragraphs"][0]
    assert p1 == (f"Today (Fri Dec 18): no trades; you rejected #{owner} buy ACME $200; the "
                  "agent applied 1 strategy change itself; the agent acted on 1 by itself "
                  "(auto strategy); the agent passed on 1 by itself. The agent queued 2 items "
                  "for you and proposed 1 strategy change.")


def test_only_an_auto_applied_change_is_not_a_quiet_day_and_queues_nothing(tmp_path):
    c = make_components(tmp_path)
    _revision(c, status="approved", resolved=NOON, by="agent")
    d = brief(c)
    assert d["quiet"] is False and d["queued"] == [] and d["revisions_proposed"] == 0
    assert d["paragraphs"][0] == ("Today (Fri Dec 18): no trades; the agent applied 1 strategy "
                                  "change itself. The agent did not queue anything.")
    assert d["paragraphs"][1] == "Nothing is waiting for you."


def test_two_auto_applied_changes_are_plural_and_never_negative(tmp_path):
    c = make_components(tmp_path)
    _revision(c, status="approved", resolved=NOON, by="agent")
    _revision(c, status="approved", resolved=NOON, by="agent", sid="u")
    d = brief(c)
    assert "the agent applied 2 strategy changes itself" in d["paragraphs"][0]
    assert d["revisions_proposed"] == 0 and len(d["queued"]) - d["revisions_proposed"] == 0
    assert "queued -" not in d["text"] and "proposed -" not in d["text"]


def test_a_change_queued_yesterday_and_applied_today(tmp_path):
    c = make_components(tmp_path)
    _revision(c, ts=YESTERDAY, status="approved", resolved=NOON, by="agent")
    d = brief(c)
    assert d["queued"] == [] and d["revisions_proposed"] == 0
    assert "the agent applied 1 strategy change itself" in d["paragraphs"][0]


def test_a_change_the_owner_approved_is_the_owners(tmp_path):
    c = make_components(tmp_path)
    rid = _revision(c, status="approved", resolved=NOON)
    d = brief(c)
    assert d["approved"] == 1 and d["agent_decided"] == []
    assert f"you approved #{rid} strategy change to t" in d["paragraphs"][0]
    assert "The agent proposed 1 strategy change." in d["paragraphs"][0]


@pytest.mark.parametrize("n", [1, 2])
def test_zh_counts_match(tmp_path, n):
    c = make_components(tmp_path)
    for i in range(n):
        _revision(c, status="approved", resolved=NOON, by="agent", sid=f"s{i}")
    _order(c, status="approved", resolved=NOON, by="agent")
    p1 = brief(c, lang="zh")["paragraphs"][0]
    assert f"代理自行应用了 {n} 项策略修改" in p1
    assert "代理按自动策略自行执行了 1 项" in p1
    assert "代理没有新增待处理事项" in p1
