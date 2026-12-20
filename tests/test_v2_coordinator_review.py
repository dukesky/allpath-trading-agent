"""AllPath V2: six findings from the coordinator's review of merged `v2`,
fixed on the track D branch. Each stays behind its existing flag; with the
flag off the old behaviour is pinned here too. Synthetic data only."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from allpath_trade import catch_up
from allpath_trade import day_brief as db
from allpath_trade.agent.reflection_tools import apply_revision_factory
from allpath_trade.reflect import Reflector
from allpath_trade.store.app_state import AppState
from allpath_trade.store.reviews import ReviewError
from allpath_trade.web import last_seen
from tests.test_reflect import (
    NOW as REFLECT_NOW,
)
from tests.test_reflect import (
    _scripted_propose_then_report,
    make_components,
    make_settings,
)

NOW = datetime(2026, 12, 18, 23, 0, tzinfo=UTC)
ON = SimpleNamespace(catch_up=True)
OFF = SimpleNamespace()


def _state(tmp_path):
    c = make_components(tmp_path)
    return c, AppState(c.conn)


# --- 1. one catch-up per absence across web, Telegram and the brief --------------------------

def test_flag_off_web_view_is_exactly_the_old_behaviour(tmp_path):
    _c, app_state = _state(tmp_path)
    app_state.set("last_seen:paper", (NOW - timedelta(days=3)).isoformat())
    last_seen.record_view(app_state, "paper", NOW, settings=OFF)
    assert json.loads(app_state.get("catchup:paper"))["since"] == (
        NOW - timedelta(days=3)).isoformat()
    assert app_state.get("last_seen:paper") == NOW.isoformat()
    assert app_state.get("catch_up_since:paper") is None
    assert app_state.get("catch_up_shown:paper") is None


def test_web_first_shows_the_panel_and_telegram_does_not_repeat_it(tmp_path):
    c, app_state = _state(tmp_path)
    comps = SimpleNamespace(app_state=app_state, settings=ON, accounts={"paper": c})
    catch_up.record(app_state, ON, "paper", NOW - timedelta(days=3))
    last_seen.record_view(app_state, "paper", NOW, settings=ON)
    panel = last_seen.current_catchup(app_state, "paper", NOW)
    assert panel["since"] == NOW - timedelta(days=3)
    # The brief that night and the next Telegram message say nothing again.
    assert catch_up.prefix_brief(comps, "paper", {}, "B", now=NOW + timedelta(hours=2))[0] == "B"
    assert catch_up.away_since(app_state, ON, "paper", NOW + timedelta(hours=2)) is None


def test_brief_first_means_no_web_panel_for_the_same_absence(tmp_path):
    c, app_state = _state(tmp_path)
    comps = SimpleNamespace(app_state=app_state, settings=ON, accounts={"paper": c})
    catch_up.record(app_state, ON, "paper", NOW - timedelta(days=3))
    text, since = catch_up.prefix_brief(comps, "paper", {}, "B", now=NOW)
    assert text.startswith("Since you last looked (3 days)")
    catch_up.mark_shown(app_state, "paper", since)
    last_seen.record_view(app_state, "paper", NOW + timedelta(hours=10), settings=ON)
    assert last_seen.current_catchup(app_state, "paper", NOW + timedelta(hours=10)) is None


def test_a_card_tap_keeps_the_absence_for_the_web(tmp_path):
    _c, app_state = _state(tmp_path)
    catch_up.record(app_state, ON, "paper", NOW - timedelta(days=3))
    catch_up.record(app_state, ON, "paper", NOW)               # a tap: engaged, not told
    last_seen.record_view(app_state, "paper", NOW + timedelta(minutes=5), settings=ON)
    panel = last_seen.current_catchup(app_state, "paper", NOW + timedelta(minutes=5))
    assert panel is not None and panel["since"] == NOW - timedelta(days=3)


# --- 2. the brief's link names the account ----------------------------------------------------

def test_brief_link_pins_the_account(tmp_path):
    c = make_components(tmp_path, account="paper")
    assert db.day_brief(c, "2026-12-18", web_base_url="https://x.test")["link"] == \
        "https://x.test/day/2026-12-18?account=paper"
    assert db.day_brief(c, "2026-12-18")["link"] == ""


# --- 3. a reject on the Desk records the reason -----------------------------------------------

def _pending_order(client):
    c = client.app.state.holder.get()
    b = c.accounts["paper"]
    row = next(r for r in b.queue.list() if r["kind"] == "order")
    return c, b, int(row["id"])


def test_desk_reject_note_is_the_reason_only_with_the_flag(demo_client):
    c, b, rid = _pending_order(demo_client)
    demo_client.post(f"/reviews/{rid}/reject", data={"note": "too close to earnings",
                                                     "reason": "not_now"},
                     follow_redirects=False)
    row = b.queue.get(rid)
    assert row["status"] == "rejected" and row["resolution_note"] == "too close to earnings"
    assert row["reject_reason"] is None and row["reject_reason_text"] is None


def test_desk_reject_with_reject_reasons_on(demo_client):
    c, b, rid = _pending_order(demo_client)
    c.settings.reject_reasons = True
    demo_client.post(f"/reviews/{rid}/reject", data={"note": "too  close to earnings",
                                                     "reason": "not_now"},
                     follow_redirects=False)
    row = dict(b.queue.get(rid))
    assert row["reject_reason"] == "not_now"
    assert row["reject_reason_text"] == "too close to earnings"
    assert db._owner_reason(row) == 'not now — "too close to earnings"'
    other = next(int(r["id"]) for r in b.queue.list())
    demo_client.post(f"/reviews/{other}/reject", data={"reason": "<script>"},
                     follow_redirects=False)
    assert b.queue.get(other)["reject_reason"] is None


# --- 4. a replaced proposal is not counted twice ----------------------------------------------

def test_superseded_proposal_is_not_a_second_proposal(tmp_path):
    c = make_components(tmp_path)
    noon = "2026-12-18T17:00:00+00:00"
    ids = [int(c.queue.add_strategy_revision(strategy_id="t", ticker="ACME", old_yaml="a",
                                             new_yaml=f"b{i}", diff="", rationale="r"))
           for i in range(2)]
    c.conn.execute("UPDATE pending_reviews SET ts=?", (noon,))
    c.conn.execute("UPDATE pending_reviews SET status='superseded', resolved_ts=? WHERE id=?",
                   (noon, ids[0]))
    c.conn.commit()
    d = db.day_brief(c, "2026-12-18")
    assert d["revisions_proposed"] == 1
    assert "The agent proposed 1 strategy change." in d["paragraphs"][0]
    text = catch_up.summary(c, datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
                            now=datetime(2026, 12, 19, 12, 0, tzinfo=UTC))
    assert "1 strategy change proposed" in text


# --- 5. the auto-apply count, end to end through the reflection -------------------------------

def test_auto_applied_revision_through_the_reflection_is_the_agents(tmp_path):
    c = make_components(tmp_path)
    c.queue.set_revision_applier(apply_revision_factory(c.strategies))
    c.queue.record_resolver = True     # what app.py sets for an account with DAILY_BRIEF on
    settings = make_settings(experiment_auto_apply_revisions=True, daily_brief=True)
    out = Reflector(llm=_scripted_propose_then_report(), components=c, settings=settings,
                    notifier=None).run_daily(REFLECT_NOW)
    assert out.startswith("ok:")
    row = c.queue.list(status=None)[0]
    assert row["status"] == "approved" and row["resolved_by"] == "agent"
    day = datetime.now(UTC).astimezone(db.ET).date().isoformat()   # the rows are stamped now
    for lang, phrase in (("en", "the agent applied 1 strategy change itself"),
                         ("zh", "代理自行应用了 1 项策略修改")):
        d = db.day_brief(c, day, lang=lang)
        assert d["approved"] == 0 and d["queued"] == [] and d["revisions_proposed"] == 0
        assert d["agent_decided"][0]["kind"] == "strategy_revision"
        assert phrase in d["paragraphs"][0]
        assert "you approved" not in d["paragraphs"][0] and "你批准" not in d["paragraphs"][0]


@pytest.mark.parametrize("flag", ["revision_lifecycle", "reject_reasons", "weekly_review"])
def test_resolver_is_recorded_for_every_flag_that_reads_it(tmp_path, monkeypatch, flag):
    from allpath_trade.app import build_components
    from allpath_trade.config import Settings

    monkeypatch.chdir(tmp_path)
    off = build_components(Settings(_env_file=None, db_path=tmp_path / "a.db"))
    assert off.accounts["shadow"].queue.record_resolver is False
    on = build_components(Settings(_env_file=None, db_path=tmp_path / "b.db",
                                   **{f"shadow_{flag}": True}))
    assert on.accounts["shadow"].queue.record_resolver is True
    assert on.accounts["paper"].queue.record_resolver is False


# --- 6. a lapsed proposal cannot be approved between sweeps -----------------------------------

def test_expired_by_the_clock_cannot_be_approved(tmp_path):
    c = make_components(tmp_path)
    applied = []
    c.queue.set_revision_applier(lambda *a: applied.append(a))
    rid = int(c.queue.add_strategy_revision(strategy_id="t", ticker="ACME", old_yaml="a",
                                            new_yaml="b", diff="", rationale="r"))
    c.queue.set_expiry(rid, (datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    with pytest.raises(ReviewError, match="expired unanswered"):
        c.queue.approve(rid)
    row = c.queue.get(rid)
    assert row["status"] == "expired" and applied == []
    # Not yet due, or no expiry at all (the flag off): approved as before.
    for expiry in ((datetime.now(UTC) + timedelta(days=1)).isoformat(), None):
        rid = int(c.queue.add_strategy_revision(strategy_id="t", ticker="ACME", old_yaml="a",
                                                new_yaml="b", diff="", rationale="r"))
        if expiry:
            c.queue.set_expiry(rid, expiry)
        c.queue.approve(rid)
        assert c.queue.get(rid)["status"] == "approved"
    assert len(applied) == 2
