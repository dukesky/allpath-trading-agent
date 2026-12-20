"""V2 integration (the seams between tracks C and D): the first-run
interview becomes a proposed plan, fresh practice installs get the advisor
flags, navigation to the Plan and weekly pages, the Desk's plan lines, and
the wizard's reduced chrome. Existing installs with every flag off must not
change."""

from __future__ import annotations

import markupsafe

from allpath_trade import onboarding, plan_profile
from tests.test_onboarding import (  # noqa: F401 -- shared fixture and doubles
    ScriptedLLM,
    _call,
    _say,
    _state,
    _wait_idle,
    make_client,
)

INTERVIEW = [
    _say("When might you need this money back?"),
    _call("memory_update", layer="profile", action="add",
          text="Plan (horizon): ten years or more, for retirement"),
    _call("memory_update", layer="profile", action="add",
          text="Plan (goals): grow my savings and learn how investing works"),
    _call("memory_update", layer="profile", action="add",
          text="Plan (max loss): I could sit through a 20% drop without selling"),
    _call("memory_update", layer="profile", action="add",
          text="Plan (holdings and interests): I own a little AAPL"),
    _call("memory_update", layer="profile", action="add",
          text="Plan (involvement): I want to approve every trade"),
    _call("finish_first_session", outcome="completed"),
    _say("All set. Your starter strategy is waiting under Action needed."),
]


def _walk(client, llm) -> str:
    client.post("/setup/meet")
    client.post("/api/v1/onboarding/interview/start")
    _wait_idle(client)
    client.post("/api/v1/chat", json={"text": "Ten years, retirement. Everything else too."})
    _wait_idle(client)
    return client.get("/api/v1/chat/history").json()["messages"][-1]["text"]


# -- task 1: interview -> plan ------------------------------------------------


def test_the_importer_reads_the_interview_shape():
    changes, used = plan_profile.import_from_profile([
        "- Plan (horizon): ten years or more",
        "- Plan (goals): grow my savings",
        "- Plan (max loss): a 20% drop is fine",
        "- Plan (holdings and interests): some AAPL",
        "- Plan (involvement): I want to approve every trade",
    ])
    assert changes["horizon"] == "ten years or more"
    assert changes["add_goals"] == ["grow my savings"]
    assert changes["max_loss"] == "a 20% drop is fine"
    assert changes["max_loss_pct"] == "20%"
    assert changes["involvement"] == "hands_on"
    assert changes["involvement_note"] == "I want to approve every trade"
    assert not any("holdings" in u for u in used)
    assert "AAPL" not in str(changes)


def test_unanswered_interview_topics_are_not_imported():
    changes, used = plan_profile.import_from_profile([
        "- Plan (horizon): not sure yet", "- Plan (max loss): Not sure yet.",
        "- Plan (involvement): I do not need to approve every trade"])
    assert "horizon" not in changes and "max_loss" not in changes
    assert "involvement" not in changes  # a negation keeps only their words
    assert changes["involvement_note"] == "I do not need to approve every trade"
    assert used == ["Plan (involvement): I do not need to approve every trade"]


def test_track_d_labels_are_read_as_before():
    changes, _used = plan_profile.import_from_profile(
        ["- Horizon: not sure yet", "- Involvement: hands-off"])
    assert changes == {"horizon": "not sure yet", "involvement": "hands_off",
                       "involvement_note": "hands-off"}


def test_a_finished_interview_proposes_the_plan_for_the_owner(make_client):
    llm = ScriptedLLM(list(INTERVIEW))
    with make_client(llm, plan_profile=True) as client:
        reply = _walk(client, llm)
        c = client.app.state.holder.get()
        store = plan_profile.PlanStore(c.conn, "paper")
        assert store.get() is None  # nothing saved on the model's word
        [edit] = store.edits("proposed")
        assert edit["source"] == "interview"
        # Code shows the exact draft under the closing reply, pointing at /plan.
        assert f"draft plan (plan edit {edit['id']})" in reply
        assert 'Open "Plan" at the top' in reply and "press Accept" in reply
        for line in edit["summary"]:
            assert line in reply
        # The model is told it is a draft, not saved.
        conv = c.accounts["paper"].conversations
        tool_turns = [m for m in conv.history(conv.latest()) if m.get("role") == "tool"]
        assert any("NOT saved" in str(m.get("content")) for m in tool_turns)
        # The Desk checklist points to the Plan page.
        items = {i["id"]: i for i in client.get("/api/v1/onboarding").json()["items"]}
        assert items["interview"]["href"] == "/plan"
        assert "draft plan" in items["interview"]["detail"]
        # The owner's button saves it.
        r = client.post(f"/plan/edits/{edit['id']}/accept", follow_redirects=False)
        assert r.status_code == 303
        saved = store.get()
        assert saved.horizon == "ten years or more, for retirement"
        assert saved.involvement == "hands_on"
        assert str(saved.max_loss_pct) in ("0.2", "0.20", "0.200")


def test_a_finished_interview_with_plan_profile_off_is_unchanged(make_client):
    llm = ScriptedLLM(list(INTERVIEW))
    with make_client(llm) as client:
        reply = _walk(client, llm)
        c = client.app.state.holder.get()
        assert reply == "All set. Your starter strategy is waiting under Action needed."
        assert c.conn.execute("SELECT COUNT(*) FROM plan_edits").fetchone()[0] == 0
        conv = c.accounts["paper"].conversations
        results = [str(m.get("content")) for m in conv.history(conv.latest())
                   if m.get("role") == "tool"]
        assert "noted: the first session is complete; carry on normally from here" in results
        items = {i["id"]: i for i in client.get("/api/v1/onboarding").json()["items"]}
        assert items["interview"]["href"] == "/#tab=chat"
        assert _state(client).get(onboarding.INTERVIEW_KEY) == "done"


# -- task 2: a new practice install gets the advisor ---------------------------

from tests.test_web_setup import _make_client, env_keys, stored  # noqa: E402

from allpath_trade import advisor_features  # noqa: E402
from allpath_trade.config import SettingsStore  # noqa: E402


def _fresh(tmp_path, monkeypatch, **kw):
    monkeypatch.chdir(tmp_path)
    client = _make_client(tmp_path, **kw)
    client.__enter__()
    client.post("/login", data={"token": "secret"})
    return client


def _practice(client):
    return client.post("/setup/step/2", data={"account_kind": "practice",
                                              "practice_cash_choice": "10000",
                                              "confirm_switch": "yes"},
                       follow_redirects=False)


def test_a_new_practice_install_starts_with_the_advisor_features(tmp_path, monkeypatch):
    client = _fresh(tmp_path, monkeypatch)
    try:
        assert _practice(client).status_code == 303
        for field in advisor_features.FIELDS:
            assert stored(tmp_path, field.upper()) == "true", field
        assert not any(k.startswith("SHADOW_") for k in env_keys(tmp_path))
        settings = client.app.state.holder.get().settings
        assert settings.plan_profile and settings.decision_cards and settings.compact_cards
        body = client.get("/settings").text
        assert "Advisor features" in body
        for _f, label, line in advisor_features.FEATURES:
            assert label in body and str(markupsafe.escape(line)) in body
        # Each one can be switched off.
        r = client.post("/settings/advisor", data={"plan_profile": "true"},
                        follow_redirects=False)
        assert r.status_code == 303
        assert stored(tmp_path, "PLAN_PROFILE") == "true"
        assert stored(tmp_path, "DAILY_BRIEF") == "false"
        assert client.app.state.holder.get().settings.daily_brief is False
        # Going through step 2 again never overwrites the owner's choice.
        _practice(client)
        assert stored(tmp_path, "DAILY_BRIEF") == "false"
    finally:
        client.__exit__(None, None, None)


def test_an_install_with_alpaca_keys_gets_no_flags(tmp_path, monkeypatch):
    client = _fresh(tmp_path, monkeypatch, alpaca_api_key="k", alpaca_secret_key="s")
    try:
        assert _practice(client).status_code == 303
        assert stored(tmp_path, "PRACTICE_MODE") == "true"
        keys = env_keys(tmp_path)
        assert not any(f.upper() in keys for f in advisor_features.FIELDS)
        # A practice install shows the group (every switch off), so the
        # owner can turn them on; nothing was written for them.
        assert "Advisor features" in client.get("/settings").text
    finally:
        client.__exit__(None, None, None)


def test_a_flag_already_set_by_hand_means_none_are_written(tmp_path, monkeypatch):
    SettingsStore(tmp_path / ".env").set("SHADOW_LESSONS", "false")
    client = _fresh(tmp_path, monkeypatch)
    try:
        _practice(client)
        keys = env_keys(tmp_path)
        assert not any(f.upper() in keys for f in advisor_features.FIELDS)
        assert keys >= {"PRACTICE_MODE", "SHADOW_LESSONS"}
    finally:
        client.__exit__(None, None, None)


def test_settings_on_an_existing_install_has_no_advisor_group(tmp_path, monkeypatch):
    client = _fresh(tmp_path, monkeypatch, openrouter_api_key="k",
                    alpaca_api_key="k", alpaca_secret_key="s")
    try:
        before = set(env_keys(tmp_path))
        assert "Advisor features" not in client.get("/settings").text
        assert 'action="/settings/advisor"' not in client.get("/settings").text
        r = client.post("/settings/advisor", data={"plan_profile": "true"},
                        follow_redirects=False)
        assert r.status_code == 303
        assert set(env_keys(tmp_path)) == before
    finally:
        client.__exit__(None, None, None)


# -- task 3: navigation, Desk plan lines and the plan fragment -----------------

from allpath_trade.broker.base import OrderIntent, OrderSide  # noqa: E402


def _order(client, snapshot):
    q = client.app.state.holder.get().accounts["paper"].queue
    return q.add(strategy_id="acme", rule_id="dip", ticker="ACME", rule_type="soft",
                 condition="price < 101", action="buy", snapshot=snapshot,
                 intent=OrderIntent(ticker="ACME", side=OrderSide.BUY, notional="500",
                                    reason="dip"))


def test_plan_nav_and_desk_fragment_only_with_the_flag(make_client):
    with make_client() as client:
        desk = client.get("/").text
        assert 'href="/plan"' not in desk and 'id="desk-plan"' not in desk
        assert 'id="tl-weekly"' not in client.get("/timeline").text
    with make_client(plan_profile=True, weekly_review=True) as client:
        desk = client.get("/").text
        assert '<a href="/plan" class="">Plan</a>' in desk
        assert 'id="desk-plan"' in desk and 'id="your-plan"' in desk
        assert "Your first weekly review comes after Friday" in client.get("/timeline").text
        assert 'class="on">Plan</a>' in client.get("/plan").text


def test_the_timeline_links_the_latest_weekly_review(make_client):
    with make_client(weekly_review=True) as client:
        conn = client.app.state.holder.get().conn
        conn.execute("INSERT INTO weekly_reviews (account, week_end, ts, facts, text)"
                     " VALUES ('paper', '2026-12-18', '2026-12-18', '{}', 'Week text')")
        conn.commit()
        body = client.get("/timeline").text
        assert 'href="/review/week/2026-12-18"' in body


def test_reviews_carry_the_plan_line_only_when_the_snapshot_has_it(make_client):
    with make_client() as client:
        _order(client, {"price": "100"})
        body = client.get("/api/v1/reviews").json()
        assert "cooloffs" not in body
        assert "plan_check_line" not in body["reviews"][0]
        assert "cooloff_note" not in body["reviews"][0]
    with make_client(plan_profile=True, impulse_guard=True) as client:
        _order(client, {"price": "100", "plan_check": {
            "verdict": "stretches", "findings": [], "fit": {"code": "fit_none"}},
            "cooloff": {"id": 1, "conflicts": [], "asked_ts": "x", "confirmed_ts": "y",
                        "via": "web"}})
        body = client.get("/api/v1/reviews").json()
        item = body["reviews"][0]
        assert item["plan_check_line"].startswith("Plan check: stretches")
        assert item["plan_check_verdict"] == "stretches"
        assert "second look" in item["cooloff_note"]
        assert body["cooloffs"] == []


def test_a_paused_order_shows_on_the_desk_queue_with_its_actions(make_client):
    from allpath_trade import impulse_guard

    with make_client(plan_profile=True, impulse_guard=True) as client:
        conn = client.app.state.holder.get().conn
        k = impulse_guard.CooloffStore(conn, "paper").create(
            ticker="ACME", side="buy", qty=None, notional="900", reason="dip",
            conflicts=["This takes ACME to 15.0% of the portfolio; the owner's limit is 10%."],
            conversation_id=None, after_turn_id=None)
        [item] = client.get("/api/v1/reviews").json()["cooloffs"]
        assert item["ticker"] == "ACME" and item["size_label"] == "$900"
        assert item["shown"] == ["This takes ACME to 15.0% of the portfolio; your limit is 10%."]
        assert item["actions"]["confirm"]["url"] == f"/plan/cooloffs/{k['id']}/confirm"
        r = client.post(item["actions"]["drop"]["url"])
        assert r.status_code == 200 and "notice=dropped" in str(r.url)
        assert client.get("/api/v1/reviews").json()["cooloffs"] == []


# -- task 4: the wizard's chrome and the Shadow switch -------------------------


def test_the_wizard_hides_the_nav_while_a_first_setup_is_unfinished(tmp_path, monkeypatch):
    client = _fresh(tmp_path, monkeypatch)
    try:
        body = client.get("/setup").text
        assert 'class="v-brand"' in body
        assert 'aria-label="Main"' not in body and "account-switcher" not in body
        client.post("/setup/step/1", data={"llm_provider": "openrouter", "llm_api_key": "k"})
        _practice(client)
        assert client.get("/setup?step=3").status_code == 200
        assert 'aria-label="Main"' not in client.get("/setup?step=3").text
        client.post("/setup/meet")
        desk = client.get("/").text
        assert 'aria-label="Main"' in desk and "account-switcher" in desk
        assert 'aria-label="Main"' in client.get("/setup").text  # re-run later: full nav
    finally:
        client.__exit__(None, None, None)


def test_a_configured_alpaca_install_keeps_its_whole_nav(tmp_path, monkeypatch):
    client = _fresh(tmp_path, monkeypatch, openrouter_api_key="k",
                    alpaca_api_key="k", alpaca_secret_key="s")
    try:
        for page in ("/", "/setup", "/settings", "/timeline"):
            body = client.get(page).text
            assert 'aria-label="Main"' in body, page
            assert 'value="shadow"' in body and 'value="paper"' in body, page
            assert 'href="/plan"' not in body, page
        assert 'action="/settings/shadow/track"' not in client.get("/settings").text
        state = client.app.state.holder.get().app_state
        assert state.get(onboarding.FIRST_RUN_KEY) is None
    finally:
        client.__exit__(None, None, None)


def test_a_practice_install_shows_shadow_only_once_asked(make_client):
    with make_client() as client:
        desk = client.get("/").text
        assert "account-switcher" in desk and 'value="paper"' in desk
        assert 'value="shadow"' not in desk
        settings = client.get("/settings").text
        assert 'action="/settings/shadow/track"' in settings
        assert 'hx-post="/settings/shadow/csv-preview"' not in settings
        client.post("/settings/shadow/track")
        assert 'value="shadow"' in client.get("/").text
        settings = client.get("/settings").text
        assert 'action="/settings/shadow/track"' not in settings
        assert 'hx-post="/settings/shadow/csv-preview"' in settings


def test_a_history_read_while_the_interview_ends_keeps_the_closing_reply(make_client):
    """Found in the browser walk: the interview's end dropped the cached
    session mid-turn, so a history poll in between rebuilt one without the
    closing reply (and, with PLAN_PROFILE, without the plan notice)."""
    holder = {}

    class PollingLLM(ScriptedLLM):
        def complete(self, messages, tools=None):
            if any(m.get("role") == "tool" and "first session is complete" in str(
                    m.get("content")) for m in messages[-1:]):
                holder["client"].app.state.chat_services["paper"].messages()
            return super().complete(messages, tools)

    llm = PollingLLM(list(INTERVIEW))
    with make_client(llm, plan_profile=True) as client:
        holder["client"] = client
        reply = _walk(client, llm)
        assert reply.startswith("All set.")
        assert "draft plan (plan edit 1)" in reply


def test_reading_track_d_items_leaves_no_transaction_open(tmp_path):
    """Found in the browser walk: the lapse sweeps ran an UPDATE and
    committed only when a row changed, so a plain read (the Desk's plan
    fragment) left a transaction open and every other connection's write
    failed with "database is locked"."""
    import sqlite3

    from allpath_trade import impulse_guard, lessons
    from allpath_trade.store.db import connect

    conn = connect(tmp_path / "t.db")
    other = sqlite3.connect(tmp_path / "t.db", timeout=0)
    reads = [lambda: plan_profile.PlanStore(conn, "paper").edits("proposed"),
             lambda: impulse_guard.CooloffStore(conn, "paper").open(),
             lambda: lessons.LessonStore(conn, "paper").expire_stale()]
    for i, read in enumerate(reads):
        read()
        other.execute("INSERT INTO app_state (key, value) VALUES (?, '1')", (f"probe{i}",))
        other.commit()


# -- real-model walk 3: AGENT_LANGUAGE=auto on a genuinely new install only ------

def test_a_new_practice_install_replies_in_the_owners_language(tmp_path, monkeypatch):
    client = _fresh(tmp_path, monkeypatch)
    try:
        assert _practice(client).status_code == 303
        assert stored(tmp_path, "AGENT_LANGUAGE") == "auto"
        assert client.app.state.holder.get().settings.agent_language == "auto"
    finally:
        client.__exit__(None, None, None)


def test_no_language_is_written_for_an_install_with_alpaca_keys(tmp_path, monkeypatch):
    client = _fresh(tmp_path, monkeypatch, alpaca_api_key="k", alpaca_secret_key="s")
    try:
        _practice(client)
        assert "AGENT_LANGUAGE" not in env_keys(tmp_path)
    finally:
        client.__exit__(None, None, None)


def test_a_language_already_chosen_is_kept(tmp_path, monkeypatch):
    SettingsStore(tmp_path / ".env").set("AGENT_LANGUAGE", "en")
    client = _fresh(tmp_path, monkeypatch)
    try:
        _practice(client)
        assert stored(tmp_path, "AGENT_LANGUAGE") == "en"
    finally:
        client.__exit__(None, None, None)
