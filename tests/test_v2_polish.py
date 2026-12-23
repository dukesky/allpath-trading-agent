"""V2 polish round: small wording, layout and safety fixes on the V2 pages.
Every flag stays off by default; the tests that turn one on say so."""

from __future__ import annotations

from pathlib import Path

from allpath_trade import impulse_guard, plan_profile
from tests.test_onboarding import make_client  # noqa: F401 -- shared fixture

STATIC = Path(__file__).resolve().parents[1] / "allpath_trade" / "web" / "static"


def _paused(client, ticker="ACME"):
    conn = client.app.state.holder.get().conn
    return impulse_guard.CooloffStore(conn, "paper").create(
        ticker=ticker, side="buy", qty=None, notional="900", reason="dip",
        conflicts=[f"This takes {ticker} to 15.0% of the portfolio; the owner's limit is 10%."],
        conversation_id=None, after_turn_id=None)


def _notes(client):
    return [m["text"] for m in client.get("/api/v1/chat/history").json()["messages"]]


# -- 1: the chat note says where the owner pressed the button ------------------


def test_a_paused_order_confirmed_on_the_desk_says_desk(make_client):
    with make_client(plan_profile=True, impulse_guard=True) as client:
        k = _paused(client)
        r = client.post(f"/plan/cooloffs/{k['id']}/confirm?from=desk")
        assert r.status_code == 200
        note = _notes(client)[-1]
        assert "You confirmed the paused buy of ACME on the Desk." in note
        assert "Plan page" not in note


def test_a_paused_order_dropped_on_the_desk_says_desk(make_client):
    with make_client(impulse_guard=True) as client:
        k = _paused(client)
        client.post(f"/plan/cooloffs/{k['id']}/drop?from=desk")
        assert "You dropped the paused buy of ACME on the Desk." in _notes(client)[-1]


def test_the_plan_page_button_still_says_plan_page(make_client):
    with make_client(impulse_guard=True) as client:
        k = _paused(client)
        client.post(f"/plan/cooloffs/{k['id']}/drop")
        assert "on the Plan page" in _notes(client)[-1]
        k2 = _paused(client, "BETA")
        client.post(f"/plan/cooloffs/{k2['id']}/drop?from=<b>anything</b>")
        note = _notes(client)[-1]
        assert "on the Plan page" in note and "anything" not in note


def test_the_desk_sends_where_it_was_pressed():
    js = (STATIC / "desk.js").read_text()
    assert 'k.actions.confirm.url + "?from=desk"' in js
    assert 'k.actions.drop.url + "?from=desk"' in js


# -- 2: the Shadow line matches what the top bar shows --------------------------


def test_the_shadow_line_matches_the_switch(make_client):
    with make_client() as client:
        settings = client.get("/settings").text
        assert 'value="shadow"' not in client.get("/").text
        assert 'Switch to it with "Shadow" at the top right.' not in settings
        assert 'add a "Shadow" switch at the top right' in settings
        client.post("/settings/shadow/track")
        settings = client.get("/settings").text
        assert 'Switch to it with "Shadow" at the top right.' in settings
        assert 'add a "Shadow" switch' not in settings


def test_an_alpaca_install_keeps_the_old_shadow_line(make_client):
    with make_client(practice_mode=False, alpaca_api_key="k", alpaca_secret_key="s") as client:
        settings = client.get("/settings").text
        assert 'Switch to it with "Shadow" at the top right.' in settings


# -- 3: the Desk's plan fragment follows the plan --------------------------------


def _events(client):
    return client.app.state.bus.subscribe("paper")


def test_accepting_a_plan_edit_tells_open_desks(make_client):
    with make_client(plan_profile=True) as client:
        store = plan_profile.PlanStore(client.app.state.holder.get().conn, "paper")
        e1 = store.propose_edit({"horizon": "ten years"}, source="chat")
        sub = _events(client)
        client.post(f"/plan/edits/{e1['id']}/accept")
        assert any({"type": "plan", "account": "paper"}.items() <= ev.items()
                   for ev in sub.drain())
        e2 = store.propose_edit({"horizon": "five years"}, source="chat")
        client.post(f"/api/v1/plan/edits/{e2['id']}/decline")
        assert any(ev["type"] == "plan" for ev in sub.drain())
        assert "Horizon: 10 years (you said: \u201cten years\u201d)" in client.get("/partials/plan").text


def test_a_paused_order_resolved_tells_open_desks(make_client):
    with make_client(impulse_guard=True) as client:
        k = _paused(client)
        sub = _events(client)
        client.post(f"/plan/cooloffs/{k['id']}/drop?from=desk")
        assert any(ev["type"] == "plan" for ev in sub.drain())


def test_a_plan_change_reaches_only_that_accounts_open_desks(make_client):
    # Behavioural (replaces a source-text check): the server publishes the
    # `plan` event to the stream of the account whose plan changed -- the
    # same subscription `/api/v1/stream` makes -- and not to the other's.
    with make_client(plan_profile=True) as client:
        conn = client.app.state.holder.get().conn
        bus = client.app.state.bus
        paper, shadow = bus.subscribe("paper"), bus.subscribe("shadow")
        edit = plan_profile.PlanStore(conn, "paper").propose_edit({"horizon": "ten years"},
                                                                  source="chat")
        client.post(f"/plan/edits/{edit['id']}/accept")
        assert [e["account"] for e in paper.drain() if e["type"] == "plan"] == ["paper"]
        assert [e for e in shadow.drain() if e["type"] == "plan"] == []
        client.post("/account/switch", data={"account": "shadow"})
        edit = plan_profile.PlanStore(conn, "shadow").propose_edit({"horizon": "five years"},
                                                                   source="chat")
        client.post(f"/api/v1/plan/edits/{edit['id']}/accept")
        assert [e["account"] for e in shadow.drain() if e["type"] == "plan"] == ["shadow"]
        assert [e for e in paper.drain() if e["type"] == "plan"] == []
        # What the Desk refetches on that event shows the account's own plan.
        assert "Horizon: 5 years (you said: \u201cfive years\u201d)" in client.get("/partials/plan").text
        client.post("/account/switch", data={"account": "paper"})
        assert "Horizon: 10 years (you said: \u201cten years\u201d)" in client.get("/partials/plan").text
    # The page's stream subscription asks for the event by name.
    assert '"plan"' in (STATIC / "v2.js").read_text()


def test_review_links_jump_to_their_section(make_client):
    with make_client(plan_profile=True, impulse_guard=True, lessons=True) as client:
        conn = client.app.state.holder.get().conn
        plan_profile.PlanStore(conn, "paper").propose_edit({"horizon": "ten years"})
        _paused(client)
        frag = client.get("/partials/plan").text
        assert 'href="/plan#plan-edits"' in frag and 'href="/plan#plan-cooloffs"' in frag
        page = client.get("/plan").text
        assert 'id="plan-edits"' in page and 'id="plan-cooloffs"' in page


# -- 5: the wizard checks Alpaca keys before saving them --------------------------


def _alpaca_client(tmp_path, monkeypatch, probe):
    from allpath_trade.web.routes import setup as setup_route
    from tests.test_web_setup import _make_client

    monkeypatch.chdir(tmp_path)
    # probe None: what the real check does (read the account through the
    # module's AlpacaBroker, which the test replaces); conftest stubs the
    # real function for every test.
    monkeypatch.setattr(setup_route, "check_alpaca_keys", probe or (
        lambda key, secret, paper: setup_route._probe_account(key, secret, paper)))
    client = _make_client(tmp_path, openrouter_api_key="k")
    client.__enter__()
    client.post("/login", data={"token": "secret"})
    return client


def _step2(client):
    return client.post("/setup/step/2", data={"account_kind": "alpaca",
                                              "alpaca_api_key": "AK-typed",
                                              "alpaca_secret_key": "AS-typed"},
                       follow_redirects=False)


def _env(tmp_path):
    path = tmp_path / ".env"
    return path.read_text() if path.exists() else ""


def test_rejected_keys_are_not_saved(tmp_path, monkeypatch):
    from allpath_trade.web.routes import setup as setup_route

    seen = {}

    class Rejecting:
        def __init__(self, key, secret, paper=True):
            seen.update(key=key, secret=secret, paper=paper)

        def get_account(self):
            raise RuntimeError('{"code": 40110000, "message": "request is not authorized"} AS-typed')

    monkeypatch.setattr(setup_route, "AlpacaBroker", Rejecting)
    client = _alpaca_client(tmp_path, monkeypatch, None)  # the real check, fake broker
    try:
        r = _step2(client)
        assert r.status_code == 400
        assert "Alpaca rejected these keys." in r.text and "Nothing was saved." in r.text
        assert "AS-typed" not in r.text
        assert seen == {"key": "AK-typed", "secret": "AS-typed", "paper": True}
        assert "AK-typed" not in _env(tmp_path)
    finally:
        client.__exit__(None, None, None)


def test_keys_saved_unchecked_when_alpaca_cannot_be_reached(tmp_path, monkeypatch):
    def offline(key, secret, paper):
        raise ConnectionError("Max retries exceeded: Failed to establish a new connection")

    client = _alpaca_client(tmp_path, monkeypatch, offline)
    try:
        r = _step2(client)
        assert r.status_code == 303 and r.headers["location"] == "/setup?step=3&keys=unchecked"
        assert "ALPACA_API_KEY='AK-typed'" in _env(tmp_path)
        body = client.get(r.headers["location"]).text
        assert "saved but not checked" in body
        assert "saved but not checked" not in client.get("/setup?step=3").text
    finally:
        client.__exit__(None, None, None)


def test_good_keys_are_saved_as_before(tmp_path, monkeypatch):
    calls = []
    client = _alpaca_client(tmp_path, monkeypatch, lambda k, s, p: calls.append((k, s, p)))
    try:
        r = _step2(client)
        assert r.status_code == 303 and r.headers["location"] == "/setup?step=3"
        assert calls == [("AK-typed", "AS-typed", True)]
        assert "ALPACA_SECRET_KEY='AS-typed'" in _env(tmp_path)
    finally:
        client.__exit__(None, None, None)


def test_an_unclear_failure_is_refused_with_its_detail(tmp_path, monkeypatch):
    def odd(key, secret, paper):
        raise ValueError(f"account blocked for {secret}")

    client = _alpaca_client(tmp_path, monkeypatch, odd)
    try:
        r = _step2(client)
        assert r.status_code == 400 and "Alpaca did not accept the connection." in r.text
        assert "account blocked for ***" in r.text and "AS-typed" not in r.text
        assert "AK-typed" not in _env(tmp_path)
    finally:
        client.__exit__(None, None, None)


# -- 7: the daily brief says it needs Telegram ---------------------------------------


def test_the_daily_brief_switch_says_it_needs_telegram(tmp_path, monkeypatch):
    from allpath_trade.config import SettingsStore
    from allpath_trade.store.app_state import TELEGRAM_CHAT_ID_KEY

    SettingsStore(tmp_path / ".env").set("DAILY_BRIEF", "true")
    from tests.test_web_setup import _make_client

    monkeypatch.chdir(tmp_path)
    with _make_client(tmp_path, practice_mode=True, daily_brief=True,
                      openrouter_api_key="k") as client:
        client.post("/login", data={"token": "secret"})
        body = client.get("/settings").text
        assert 'id="advisor-card"' in body and 'id="brief-needs-telegram"' in body
        assert 'Set it up under <a href="#telegram">Telegram</a>' in body
    with _make_client(tmp_path, practice_mode=True, daily_brief=True,
                      openrouter_api_key="k", telegram_bot_token="123:abc") as client:
        client.post("/login", data={"token": "secret"})
        client.app.state.holder.get().app_state.set(TELEGRAM_CHAT_ID_KEY, "4242")
        assert 'id="brief-needs-telegram"' not in client.get("/settings").text


def test_an_existing_install_shows_no_brief_note(make_client):
    with make_client(practice_mode=False, alpaca_api_key="k", alpaca_secret_key="s") as client:
        assert 'id="brief-needs-telegram"' not in client.get("/settings").text


# -- 8: a paused order is confirmed in chat only by an explicit confirm ---------------

import pytest  # noqa: E402


@pytest.mark.parametrize("reply", [
    "confirm 1", "Confirm 1", "confirm 1.", "confirm #1", "confirm order 1", "CONFIRM 1!",
    "确认 1", "确认1", "确认 #1"])
def test_confirm_with_the_number_queues_a_paused_order(tmp_path, reply):
    from tests.test_v2_cooloff import BIG, make

    t = make(tmp_path)
    t.say("buy $500 of ACME")
    assert t.order(**BIG).startswith("not queued yet (paused order 1)")
    t.say("what does my plan say?")  # not the direct answer: the number is needed
    t.say(reply)
    assert t.order(**BIG).startswith("queued for the user's approval (#1)"), reply


@pytest.mark.parametrize("reply", [
    "confirm 2", "confirm 1 but only $200", "confirm 1?", "maybe confirm 1",
    "confirm 1 and 12", "ok 1 thanks", "sounds good 1", "可以 1", "I guess 1", "1"])
def test_anything_short_of_an_explicit_confirm_keeps_it_paused(tmp_path, reply):
    from tests.test_v2_cooloff import BIG, make

    t = make(tmp_path)
    t.say("buy $500 of ACME")
    t.order(**BIG)
    t.say("what does my plan say?")
    t.say(reply)
    assert t.order(**BIG).startswith("not queued yet (paused order 1)"), reply
    assert t.queue.list() == []


# -- 9: option orders say the plan check does not cover them -------------------------


def _option(client):
    import json as _json

    from tests.test_reviews import BUY_INSTR, OPT_PICK

    q = client.app.state.holder.get().accounts["paper"].queue
    return q.add_option_order(
        strategy_id="s1", rule_id="entry-call", ticker="NVDA", rule_type="hard",
        condition="price < 212", action="buy_call $1000 dte>=30 otm=5%",
        snapshot={"price": "210", "preview": _json.loads(OPT_PICK.model_dump_json())},
        instruction=BUY_INSTR)


def test_an_option_card_says_the_plan_check_skips_it(make_client):
    with make_client(plan_profile=True) as client:
        _option(client)
        [item] = client.get("/api/v1/reviews").json()["reviews"]
        assert item["plan_check_line"] == "Plan check: not done. It does not cover options yet."
        assert item["plan_check_verdict"] == "none"


def test_an_option_card_is_unchanged_with_the_plan_off(make_client):
    with make_client() as client:
        _option(client)
        [item] = client.get("/api/v1/reviews").json()["reviews"]
        assert "plan_check_line" not in item and "plan_check_verdict" not in item


def test_the_telegram_option_card_line(tmp_path):
    from allpath_trade import decision_cards
    from allpath_trade.store.db import connect
    from allpath_trade.store.reviews import ReviewQueue
    from tests.test_reviews import BUY_INSTR

    q = ReviewQueue(connect(tmp_path / "t.db"), executor=None)
    rid = int(q.add_option_order(strategy_id="s1", rule_id="r", ticker="NVDA",
                                 rule_type="hard", condition="price < 212",
                                 action="buy_call $1000", snapshot={"price": "210"},
                                 instruction=BUY_INSTR))
    off = decision_cards.order_decision(q, broker=None, ticker="NVDA", review_id=rid)
    assert "plan_check_options" not in off
    q.plan_profile = True
    on = decision_cards.order_decision(q, broker=None, ticker="NVDA", review_id=rid)
    assert on["plan_check_options"] is True
    assert "Plan check: not done. It does not cover options yet." in \
        decision_cards.order_lines(on)["top"]
    assert "计划检查：未进行。目前还不覆盖期权。" in decision_cards.order_lines(on, lang="zh")["top"]


# -- 10: numbers written as words are checked like digits ---------------------------

WEEK_FACTS = ("you approved buy ACME $500 at $100.00, now $92.00 (−8.0%). "
              "ACME 14.2% (limit 10.0%). 2 decisions this week.")


@pytest.mark.parametrize("text", [
    "ACME fell twelve percent since you approved it.", "You made three decisions.",
    "ACME is twenty-five dollars lower.", "ACME 跌了百分之十二。", "你这周做了三个决定。",
    "仓位到了二十万。"])
def test_word_numbers_not_in_the_facts_drop_the_reading(text):
    from allpath_trade import weekly_review

    assert weekly_review.check_prose(text, WEEK_FACTS).startswith("numbers not in the facts")


@pytest.mark.parametrize("text", [
    "ACME fell eight percent since you approved it, one of two decisions this week.",
    "ACME 跌了百分之八，这是你这周两个决定之一。",
    "你这周做了一些决定，十分谨慎，万一市场变化也能应对。",
    "No one decision tells the whole story; each one is information."])
def test_ordinary_words_and_matching_word_numbers_pass(text):
    from allpath_trade import weekly_review

    assert weekly_review.check_prose(text, WEEK_FACTS) == ""


# -- 6: plain words on the older pages ----------------------------------------------


def test_new_words_are_on_the_word_list(make_client):
    with make_client() as client:
        body = client.get("/help/words").text
        for key in ("tokens", "equity", "buying-power", "fill", "stop-loss", "yaml"):
            assert f'id="{key}"' in body, key


def test_settings_reads_plainly(make_client):
    with make_client() as client:
        client.post("/settings/shadow/track")
        body = client.get("/settings").text
        for old in ("Consolidate memory after the close", "No LLM calls recorded yet.",
                    "Last audit:", ">Reset ledger<", "Base URL for approval links</label>"):
            assert old not in body, old
        assert 'href="/help/words#tokens"' in body and "Clear all holdings" in body


def test_a_practice_order_card_does_not_promise_the_next_open(make_client):
    from allpath_trade.broker.base import OrderIntent, OrderSide

    with make_client() as client:  # a practice install
        q = client.app.state.holder.get().accounts["paper"].queue
        q.add(strategy_id="acme", rule_id="dip", ticker="ACME", rule_type="soft",
              condition="price < 101", action="buy", snapshot={"price": "100"},
              intent=OrderIntent(ticker="ACME", side=OrderSide.BUY, notional="500",
                                 reason="dip"))
        body = client.get("/reviews").text
        assert "fills at next open" not in body
        assert "Practice account — fills at once at the latest price" in body
        assert 'href="/help/words"' in body


def test_review_sources_and_timeline_titles_are_plain(make_client):
    from allpath_trade.web import timeline

    assert timeline.review_title({"kind": "strategy_revision", "strategy_id": "s1"}) == \
        "Strategy change proposed for s1"
    assert timeline._RESOLVED_WORD["superseded"] == "Replaced by a newer proposal"
    js = (STATIC / "desk.js").read_text()
    assert 'reflection: "Nightly review"' in js and '"Last triggered"' in js


def test_phone_settings_tabs_wrap_and_word_anchors_clear_the_top_bar():
    # Checked in a 375px browser: no sideways scroll on the Settings
    # sections, and /help/words#<word> starts below the sticky top bar.
    css = (STATIC / "v2.css").read_text()
    phone = css.split("#settings-tabs { flex-wrap:wrap;")[0].rsplit("@media", 1)[1]
    assert "max-width:860px" in phone.replace(": ", ":")
    assert "overflow-x:visible" in css.split("#settings-tabs { flex-wrap:wrap;")[1][:60]
    assert ".glossary tr[id] { scroll-margin-top:72px; }" in css
