"""V2 leftover fixes (round after 41a7b83)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from allpath_trade.broker.base import OrderIntent, OrderSide

# -- 1. a confirmed pause whose propose made no card is opened again ----------


class _RefusingSink:
    last_review_id = None


def test_propose_confirmed_reopens_when_no_card_was_made(tmp_path):
    from allpath_trade import impulse_guard
    from allpath_trade.store.db import connect

    store = impulse_guard.CooloffStore(connect(tmp_path / "t.db"), "paper")
    item = store.create(ticker="ACME", side="buy", qty=None, notional="300", reason="r",
                        conflicts=["x"], conversation_id=None, after_turn_id=None)
    sink = _RefusingSink()
    claimed, result, review_id = store.propose_confirmed(
        item["id"], sink, lambda: "refused: the broker said no", via="web")
    assert claimed and review_id is None and result == "refused: the broker said no"
    assert store.get(item["id"])["status"] == "open"  # can be confirmed again


def test_a_refused_queue_on_the_plan_page_leaves_the_pause_open(demo_client, monkeypatch):
    from allpath_trade import impulse_guard
    from allpath_trade.web.order_sink import QueueingOrderSink
    from allpath_trade.web.routes import plan as plan_route
    from tests.test_v2_cooloff import _guard_on

    c, b = _guard_on(demo_client)
    store = impulse_guard.CooloffStore(c.conn, "paper")
    item = store.create(ticker="ZZZQ", side="buy", qty=None, notional="300", reason="tip",
                        conflicts=["No active strategy"], conversation_id=None,
                        after_turn_id=None)
    before = len(b.queue.list())
    said = []
    monkeypatch.setattr(QueueingOrderSink, "propose",
                        lambda self, *a, **k: "refused: the market is closed for this stock")
    monkeypatch.setattr(plan_route, "_tell_chat", lambda req, acct, line: said.append(line))
    r = demo_client.post(f"/plan/cooloffs/{item['id']}/confirm", follow_redirects=False)
    assert "notice=not_queued" in r.headers["location"]
    assert store.get(item["id"])["status"] == "open" and len(b.queue.list()) == before
    assert said and "no order card was made: refused: the market is closed" in said[0]
    page = demo_client.get(r.headers["location"]).text
    assert "No order card was made: the order was refused" in page


def test_a_refused_queue_in_chat_leaves_the_pause_open(tmp_path, monkeypatch):
    from allpath_trade.web.order_sink import QueueingOrderSink
    from tests.test_v2_cooloff import BIG, make

    t = make(tmp_path, plan={"max_position_weight": "10%"})
    t.say("buy $500 of ACME")
    t.order(**BIG)
    t.say("confirm 1")
    monkeypatch.setattr(QueueingOrderSink, "propose", lambda self, *a, **k: "refused: no")
    out = t.order(**BIG)
    assert out.startswith("not queued: refused: no") and "still open" in out
    assert t.cooloffs.get(1)["status"] == "open" and t.queue.list() == []


# -- 2. the broker check runs before the approve link / buttons are spent -----


def _mismatched(queue, review_id, queued="practice"):
    queue._conn.execute("UPDATE pending_reviews SET queued_broker=? WHERE id=?",
                        (queued, int(review_id)))
    queue._conn.commit()


def test_the_approve_link_is_not_spent_on_a_broker_refusal(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from allpath_trade.config import Settings
    from allpath_trade.web.app import create_app
    from tests.helpers import CONFIGURED_KEYS
    from tests.test_sentinel import FakeBroker

    monkeypatch.chdir(tmp_path)
    (tmp_path / "strategies").mkdir()
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="secret",
                        **CONFIGURED_KEYS)
    with TestClient(create_app(settings, broker=FakeBroker())) as client:
        q = client.app.state.holder.get().queue
        handle = q.add(strategy_id="s1", rule_id="r1", ticker="AAPL", rule_type="soft",
                       condition="price < 100", action="sell all", snapshot={},
                       intent=OrderIntent(ticker="AAPL", side=OrderSide.SELL, qty="1",
                                          reason="rule r1"))
        assert q.get(int(handle))["queued_broker"] == "fake"
        _mismatched(q, handle)
        r = client.post(f"/a/{int(handle)}/approve", data={"k": handle.token})
        assert "prepared for the practice account" in r.text
        assert "this link is still active" in r.text
        row = q.get(int(handle))
        assert row["status"] == "pending" and row["approval_token_hash"]
        # The same link still rejects it.
        r = client.post(f"/a/{int(handle)}/reject", data={"k": handle.token})
        assert q.get(int(handle))["status"] == "rejected"


def test_the_approve_link_is_unchanged_when_the_broker_matches(tmp_path, monkeypatch):
    from allpath_trade.store.db import connect
    from allpath_trade.store.reviews import ReviewQueue

    conn = connect(tmp_path / "t.db")
    q = ReviewQueue(conn, SimpleNamespace(broker=SimpleNamespace(name="practice")))
    rid = int(q.add(strategy_id="", rule_id="", ticker="ACME", rule_type="chat",
                    condition="", action="buy", snapshot={},
                    intent=OrderIntent(ticker="ACME", side=OrderSide.BUY, notional="5",
                                       reason="t")))
    assert q.broker_mismatch(q.get(rid)) is None
    _mismatched(q, rid, queued=None)
    assert q.broker_mismatch(q.get(rid)) is None  # NULL: as before


def test_telegram_approve_keeps_its_buttons_on_a_broker_refusal(tmp_path):
    from allpath_trade.store.db import connect
    from allpath_trade.store.reviews import ReviewQueue
    from tests.test_sentinel import SpyExecutor
    from tests.test_telegram_poller import (
        FakeChatService,
        FakeTelegramAPI,
        _callback_update,
        make_app_state,
        make_review_poller,
        nonce_for,
        pair,
        queue_order_review,
    )

    app_state = make_app_state(tmp_path)
    pair(app_state, "111")
    executor = SpyExecutor()
    executor.broker = SimpleNamespace(name="alpaca", is_paper=True)
    queue = ReviewQueue(connect(tmp_path / "reviews.db"), executor)
    review_id = queue_order_review(queue)
    _mismatched(queue, review_id)
    nonce = nonce_for(queue, review_id)
    api = FakeTelegramAPI(batches=[[
        _callback_update(1, 111, 111, f"rv:approve:{review_id}:{nonce}", message_id=42)]])
    poller = make_review_poller(api, FakeChatService(), app_state, queue)
    poller.poll_once()
    assert queue.get(review_id)["status"] == "pending" and executor.calls == []
    assert api.edited_markups == []  # Reject is still there
    assert any("prepared for the practice account" in html for _c, html in api.sent_messages)
    assert nonce_for(queue, review_id) == nonce


# -- 3. the labelled import forms take one clear number, or the words only ----


@pytest.mark.parametrize("entry, key", [
    ("- Max position: 10 or 20%", "max_position_weight"),
    ("- Max position: not sure, maybe 15%", "max_position_weight"),
    ("- Max position: 10% of $50,000", "max_position_weight"),
    ("- Position limit ACME: 10 or 15%", "position_limits"),
    ("- Max loss: 10 or 20%", "max_loss_pct"),
    ("- Max loss: not sure, 20% maybe", "max_loss_pct"),
    ("- Plan (max loss): 10 or 20%", "max_loss_pct"),
])
def test_a_labelled_limit_with_more_than_one_number_imports_no_number(entry, key):
    from allpath_trade import plan_profile

    changes, _used = plan_profile.import_from_profile([entry])
    assert key not in changes
    if "loss" in entry:  # the owner's words are still kept, as written
        assert changes["max_loss"] == entry.split(":", 1)[1].strip()


@pytest.mark.parametrize("entry, key, value", [
    ("- Max position: 10%", "max_position_weight", "10%"),
    ("- Max position: about fifteen percent", "max_position_weight", "15%"),
    ("- Position limit ACME: 15%", "position_limits", {"ACME": "15%"}),
    ("- Max loss: 20% and I would lose sleep past that", "max_loss_pct", "20%"),
])
def test_a_labelled_limit_with_one_clear_number_still_imports(entry, key, value):
    from allpath_trade import plan_profile

    changes, _used = plan_profile.import_from_profile([entry])
    assert changes[key] == value


# -- 4. a one-year horizon ----------------------------------------------------


@pytest.mark.parametrize("entry", ["- Horizon: one year", "- Horizon: 1 year",
                                   "- Plan (horizon): 一年", "- Plan (horizon): about one year"])
def test_a_one_year_horizon_sets_horizon_years(entry):
    from allpath_trade import plan_profile

    changes, _used = plan_profile.import_from_profile([entry])
    assert changes["horizon_years"] == 1
    assert changes["horizon"] == entry.split(":", 1)[1].strip()


def test_ones_stay_words_outside_the_horizon():
    from allpath_trade.number_words import with_digits

    assert with_digits("one of my picks, ten years") == "one of my picks, 10 years"
    assert with_digits("one year", ones=True) == "1 year"
    assert with_digits("一些 一年", ones=True) == "一些 1年"


# -- 5. rule conditions in plain words on cards (display only) ----------------


@pytest.mark.parametrize("cond, words", [
    ("price < 215 and position_weight < 0.12",
     "the price is below $215 and your position is under 12% of the portfolio"),
    ("price >= 130.5", "the price is at or above $130.50"),
    ("price <= 20 or price > 40", "the price is at or below $20 or the price is above $40"),
    ("position_weight > 0.125", "your position is over 12.5% of the portfolio"),
    ("price < 90 and position_weight > 0", "the price is below $90 and you hold shares"),
])
def test_common_rule_shapes_read_as_plain_words(cond, words):
    from allpath_trade.rule_words import rule_words

    assert rule_words(cond) == words


@pytest.mark.parametrize("cond", [
    "price < 100 and (position_weight < 0.1 or pnl_pct < -5)",  # mixed and/or
    "price < avg_entry_price", "price < avg_entry_price", "100 > price", "10 < price < 20",
    "not price < 5", "position_weight < 1.5", "price < -1", "proposed in conversation", "",
])
def test_anything_else_is_left_to_the_exact_rule(cond):
    from allpath_trade.rule_words import rule_words

    assert rule_words(cond) is None


def test_pending_card_shows_plain_words_and_the_exact_rule(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from allpath_trade.config import Settings
    from allpath_trade.web.app import create_app
    from tests.helpers import CONFIGURED_KEYS
    from tests.test_sentinel import FakeBroker
    from tests.test_web_dashboard import FakeDataSource

    monkeypatch.chdir(tmp_path)
    (tmp_path / "strategies").mkdir()
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="secret",
                        **CONFIGURED_KEYS)
    with TestClient(create_app(settings, broker=FakeBroker())) as client:
        monkeypatch.setattr(client.app.state.holder.get(), "data", FakeDataSource())
        client.post("/login", data={"token": "secret"})
        q = client.app.state.holder.get().queue
        cond = "price < 215 and position_weight < 0.12"
        for c in (cond, "price < avg_entry_price"):
            q.add(strategy_id="s1", rule_id="r1", ticker="AAPL", rule_type="soft",
                  condition=c, action="buy", snapshot={},
                  intent=OrderIntent(ticker="AAPL", side=OrderSide.BUY, qty="1",
                                     reason="rule r1"))
        page = client.get("/reviews").text
        assert ("Your rule: when the price is below $215 and your position is under 12% of "
                "the portfolio.") in page
        assert f"Exact rule: <code>{cond.replace('<', '&lt;')}</code>" in page
        assert "Your rule: <code>price &lt; avg_entry_price</code>" in page
        api = client.get("/api/v1/reviews").json()["reviews"]
        by_cond = {i["condition"]: i for i in api}
        assert by_cond[cond]["condition_words"].startswith("the price is below $215")
        assert "condition_words" not in by_cond["price < avg_entry_price"]
        stored = [r["condition"] for r in q.list(None)]
        assert cond in stored  # the stored rule is unchanged


# -- 6. the phone nav wraps; nothing hides past the edge ----------------------


def test_the_phone_nav_never_scrolls_sideways():
    import re
    from pathlib import Path

    import allpath_trade

    css = (Path(allpath_trade.__file__).parent / "web" / "static" / "v2.css").read_text()
    phone = css[css.index("nav.v-nav { position:fixed") - 1:]
    rule = re.search(r"nav\.v-nav \{([^}]*)\}", phone).group(1)
    # One bottom bar of equal columns: every page is on it, none scrolls away.
    assert "grid-auto-columns:minmax(0,1fr)" in rule and "overflow-x" not in rule


# -- 7. strategy files or agent memory on disk mean the install is in use -----


@pytest.mark.parametrize("path, text", [
    ("strategies/paper/acme.yaml", "name: ACME\n"),
    ("strategies/old.yml", "name: OLD\n"),  # the layout from before per-account folders
    ("memory/user_profile.md", "- Prefers plain language.\n"),
    ("memory/paper/lessons/x.md", "a note"),
])
def test_files_on_disk_make_the_install_not_empty(tmp_path, monkeypatch, path, text):
    from allpath_trade.config import SettingsStore
    from tests.test_v2_eval_fixes import _client, _practice_step

    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    with _client(tmp_path, monkeypatch) as c:
        settings = c.app.state.holder.get().settings
        assert not onboarding_empty(c, settings)
        assert _practice_step(c).status_code == 303
        env = SettingsStore(tmp_path / ".env")
        assert env.get("PRACTICE_MODE") == "true" and env.get("PLAN_PROFILE") is None


def onboarding_empty(c, settings) -> bool:
    from allpath_trade import onboarding

    return onboarding.install_is_empty(c.app.state.holder.get().conn, settings)


def test_what_a_new_start_creates_still_counts_as_empty(tmp_path, monkeypatch):
    from allpath_trade.config import SettingsStore
    from tests.test_v2_eval_fixes import _client, _practice_step

    (tmp_path / "strategies" / "paper").mkdir(parents=True)
    (tmp_path / "strategies" / "shadow").mkdir(parents=True)
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "user_profile.md").write_text("  \n")  # empty file
    with _client(tmp_path, monkeypatch) as c:
        assert onboarding_empty(c, c.app.state.holder.get().settings)
        assert _practice_step(c).status_code == 303
        assert SettingsStore(tmp_path / ".env").get("PLAN_PROFILE") == "true"


def test_an_install_with_strategy_files_is_not_marked_as_a_first_run(tmp_path, monkeypatch):
    from allpath_trade import onboarding
    from tests.test_v2_eval_fixes import _client

    (tmp_path / "strategies" / "paper").mkdir(parents=True)
    (tmp_path / "strategies" / "paper" / "acme.yaml").write_text("name: ACME\n")
    with _client(tmp_path, monkeypatch) as c:
        c.post("/setup/step/1", data={"llm_provider": "openrouter",
                                      "openrouter_api_key": "test-key"})
        assert c.app.state.holder.get().app_state.get(onboarding.FIRST_RUN_KEY) is None


# -- 9. wording ---------------------------------------------------------------


def test_your_plan_names_the_practice_account_as_the_switcher_does(tmp_path, monkeypatch):
    from tests.test_v2_eval_fixes import _client, _practice_step

    with _client(tmp_path, monkeypatch) as c:
        assert _practice_step(c).status_code == 303
        body = c.get("/partials/plan").text
        assert "Your plan <span class=\"s mute\">Practice</span>" in body


def test_paused_order_notices_say_no_order_card_was_made(demo_client):
    from allpath_trade.web.routes.plan import NOTICES

    for key in ("order_failed", "queue_failed", "not_queued", "dropped"):
        assert "queued" not in NOTICES[key].lower()
    assert "Action needed" in NOTICES["order_made"]
