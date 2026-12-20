"""V2 track C: the first conversation and the "Finish setting up" checklist
(allpath_trade/onboarding.py, web/api/onboarding.py), and `allpath-trade
start` with its one-time sign-in link."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from allpath_trade import cli, onboarding
from allpath_trade.app import build_components
from allpath_trade.config import Settings
from allpath_trade.data.base import DataSource, Quote
from allpath_trade.llm.base import LLMClient, LLMResponse, ToolCall
from allpath_trade.web.app import create_app


class FakeData(DataSource):
    def get_quote(self, ticker: str) -> Quote:
        return Quote(ticker=ticker, price=Decimal(50), as_of=datetime.now(UTC))

    def get_bars(self, ticker, days):
        return []


class ScriptedLLM(LLMClient):
    """Replays `replies` in order; records every system prompt and tool list."""

    model = "scripted"

    def __init__(self, replies: list[LLMResponse]) -> None:
        self.replies = list(replies)
        self.systems: list[str] = []
        self.tool_names: list[list[str]] = []

    def complete(self, messages, tools=None):
        self.systems.append(next((m["content"] for m in messages if m["role"] == "system"), ""))
        self.tool_names.append([t.name for t in tools or []])
        if self.replies:
            return self.replies.pop(0)
        return LLMResponse(text="ok", tool_calls=[], stop_reason="end")


def _say(text: str) -> LLMResponse:
    return LLMResponse(text=text, tool_calls=[], stop_reason="end")


def _call(name: str, **arguments) -> LLMResponse:
    return LLMResponse(text=None, stop_reason="tool_use",
                       tool_calls=[ToolCall(id=f"c-{name}", name=name, arguments=arguments)])


def _wait_idle(client, timeout: float = 5.0) -> None:
    service = client.app.state.chat_services["paper"]
    deadline = time.monotonic() + timeout
    time.sleep(0.05)
    while time.monotonic() < deadline:
        if service.in_flight() is None and not service._turn_lock.locked():
            return
        time.sleep(0.02)
    raise AssertionError("the chat turn did not finish")


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def make(llm: ScriptedLLM | None = None, *, first_run: bool = True,
             **settings_kwargs) -> TestClient:
        settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                            strategies_dir=tmp_path / "strategies",
                            memory_dir=tmp_path / "memory", web_token="tok",
                            **{"practice_mode": True, "openrouter_api_key": "k",
                               **settings_kwargs})

        def builder(s, b, c):
            return build_components(s, b, c, data=FakeData())

        llm_builder = (lambda s, tier="chat", usage_store=None: llm) if llm else None
        client = TestClient(create_app(settings, start_scheduler=False, builder=builder,
                                       llm_builder=llm_builder))
        client.post("/login", data={"token": "tok"})
        if first_run:
            # A new install that went through the wizard (the interview is
            # only ever offered after one: onboarding.interview_allowed).
            client.app.state.holder.get().app_state.set(onboarding.FIRST_RUN_KEY, "done")
        return client

    return make


def _state(client):
    return client.app.state.holder.get().app_state


# -- an install that never ran the new wizard is untouched -------------------


def test_nothing_shows_and_nothing_is_added_before_the_wizard(make_client):
    llm = ScriptedLLM([_say("hello")])
    with make_client(llm) as client:
        body = client.get("/api/v1/onboarding").json()
        assert body["show"] is False and body["interview"] is None
        client.post("/api/v1/chat", json={"text": "hi"})
        _wait_idle(client)
        assert "First conversation with a new user" not in llm.systems[0]
        assert "finish_first_session" not in llm.tool_names[0]
        assert _state(client).get(onboarding.INTERVIEW_KEY) is None
        assert _state(client).get(onboarding.CHECKLIST_KEY) is None


# -- the checklist -----------------------------------------------------------


def test_the_checklist_opens_when_the_wizard_is_left_and_can_be_hidden(make_client):
    with make_client() as client:
        client.post("/setup/skip")
        body = client.get("/api/v1/onboarding").json()
        assert body["show"] is True
        items = {i["id"]: i for i in body["items"]}
        assert items["model"]["done"] and items["account"]["done"]
        assert items["account"]["label"] == "Practice account ready"
        assert not items["interview"]["done"] and items["interview"]["action"] == "interview"
        assert not items["strategy"]["done"]
        assert [i["id"] for i in body["items"] if i["optional"]] == [
            "telegram", "alerts", "phone", "holdings"]
        assert (body["required_done"], body["required_total"]) == (2, 4)

        assert client.post("/api/v1/onboarding/dismiss").json() == {"dismissed": True}
        assert client.get("/api/v1/onboarding").json()["show"] is False
        # Leaving the wizard again does not bring a dismissed list back.
        client.post("/setup/skip")
        assert client.get("/api/v1/onboarding").json()["show"] is False


def test_the_checklist_names_what_is_missing(make_client):
    with make_client(practice_mode=False, openrouter_api_key="") as client:
        client.post("/setup/skip")
        items = {i["id"]: i for i in client.get("/api/v1/onboarding").json()["items"]}
        assert not items["model"]["done"] and items["model"]["href"] == "/setup?step=1"
        assert not items["account"]["done"]
        assert items["account"]["label"] == "Choose an account to trade on"


def test_the_desk_carries_the_checklist_slot(make_client):
    with make_client() as client:
        client.post("/setup/skip")
        assert 'id="setup-list"' in client.get("/").text


# -- the first conversation --------------------------------------------------


def test_the_interview_starts_once_and_carries_its_instructions(make_client):
    llm = ScriptedLLM([_say("Welcome! When might you need this money back?")])
    with make_client(llm) as client:
        client.post("/setup/meet")
        assert client.get("/api/v1/onboarding").json()["interview"] == "pending"
        r = client.post("/api/v1/onboarding/interview/start")
        assert r.status_code == 202 and r.json()["started"] is True
        _wait_idle(client)
        assert _state(client).get(onboarding.INTERVIEW_KEY) == "active"
        system = llm.systems[0]
        assert "First conversation with a new user" in system
        assert "ONE question per message" in system
        assert "PRACTICE account" in system and "the money is virtual" in system
        assert "finish_first_session" in llm.tool_names[0]
        history = client.get("/api/v1/chat/history").json()["messages"]
        assert history[0]["role"] == "user"
        assert history[0]["text"] == onboarding.KICKOFF_MESSAGE
        assert "When might you need this money back?" in history[-1]["text"]
        # A reload, or a second tab, does not start it again.
        again = client.post("/api/v1/onboarding/interview/start")
        assert again.status_code == 200 and again.json()["started"] is False
        assert len(llm.systems) == 1


def test_answers_are_saved_to_the_profile_and_the_tool_ends_the_interview(make_client):
    llm = ScriptedLLM([
        _say("When might you need this money back?"),
        _call("memory_update", layer="profile", action="add",
              text="Plan (horizon): ten years or more, for retirement"),
        _say("Got it. What do you hope this money does for you?"),
        _call("memory_update", layer="profile", action="add",
              text="Plan (goals): grow savings steadily"),
        _call("finish_first_session", outcome="completed"),
        _say("All set."),
        _say("Sure."),
    ])
    with make_client(llm) as client:
        client.post("/setup/meet")
        client.post("/api/v1/onboarding/interview/start")
        _wait_idle(client)
        client.post("/api/v1/chat", json={"text": "Ten years or more, retirement."})
        _wait_idle(client)
        client.post("/api/v1/chat", json={"text": "Grow my savings steadily."})
        _wait_idle(client)

        memory = client.app.state.holder.get().accounts["paper"].memory
        assert onboarding.plan_answers(memory) == {
            "horizon": "ten years or more, for retirement",
            "goals": "grow savings steadily"}
        assert "Plan (horizon)" in (client.app.state.holder.get().settings.memory_dir
                                    / "user_profile.md").read_text()
        assert _state(client).get(onboarding.INTERVIEW_KEY) == "done"
        items = {i["id"]: i for i in client.get("/api/v1/onboarding").json()["items"]}
        assert items["interview"]["done"]

        # The next turn is an ordinary one: no interview section, no tool.
        client.post("/api/v1/chat", json={"text": "Thanks."})
        _wait_idle(client)
        assert "First conversation with a new user" not in llm.systems[-1]
        assert "finish_first_session" not in llm.tool_names[-1]


def test_the_interview_can_be_skipped_and_started_later(make_client):
    llm = ScriptedLLM([_say("Welcome!")])
    with make_client(llm) as client:
        client.post("/setup/finish")
        assert client.get("/api/v1/onboarding").json()["interview"] == "skipped"
        assert client.post("/api/v1/onboarding/interview/skip").json() == {
            "interview": "skipped"}
        r = client.post("/api/v1/onboarding/interview/start")
        assert r.status_code == 202
        _wait_idle(client)
        assert _state(client).get(onboarding.INTERVIEW_KEY) == "active"


def test_the_agent_can_skip_the_interview_when_asked(make_client):
    llm = ScriptedLLM([_say("Welcome!"),
                       _call("finish_first_session", outcome="skipped"), _say("No problem.")])
    with make_client(llm) as client:
        client.post("/setup/meet")
        client.post("/api/v1/onboarding/interview/start")
        _wait_idle(client)
        client.post("/api/v1/chat", json={"text": "Skip the questions please."})
        _wait_idle(client)
        assert _state(client).get(onboarding.INTERVIEW_KEY) == "skipped"


def test_the_interview_does_not_start_without_a_model(make_client):
    with make_client(openrouter_api_key="") as client:
        client.post("/setup/meet")
        r = client.post("/api/v1/onboarding/interview/start")
        assert r.status_code == 409 and "Connect an AI model first" in r.json()["detail"]
        assert _state(client).get(onboarding.INTERVIEW_KEY) == "pending"


def test_the_interview_never_reaches_the_shadow_account(make_client):
    llm = ScriptedLLM([_say("Welcome!"), _say("shadow reply")])
    with make_client(llm) as client:
        client.post("/setup/meet")
        client.post("/api/v1/onboarding/interview/start")
        _wait_idle(client)
        client.post("/api/v1/chat?account=shadow", json={"text": "hi"})
        deadline = time.monotonic() + 5
        shadow = client.app.state.chat_services["shadow"]
        time.sleep(0.05)
        while shadow._turn_lock.locked() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert "First conversation with a new user" not in llm.systems[-1]
        assert "finish_first_session" not in llm.tool_names[-1]


# -- when the model does not answer (real first-run walk, 2026-12-19) --------

NO_CREDITS = ("Error code: 429 - {'error': {'message': 'You have no credits remaining. "
              "Add credits to continue using the API at https://platform.openai.com/"
              "settings/organization/billing/.', 'type': 'insufficient_quota', "
              "'param': None, 'code': 'credit_balance_exhausted'}}")


class FlakyLLM(ScriptedLLM):
    """A ScriptedLLM that raises LLMError while `failing` is set."""

    def __init__(self, replies, failing: bool = True) -> None:
        super().__init__(replies)
        self.failing = failing
        self.sent: list[list[dict]] = []

    def complete(self, messages, tools=None):
        from allpath_trade.llm.base import LLMError

        self.sent.append([dict(m) for m in messages])
        if self.failing:
            raise LLMError(f"llm request failed: {NO_CREDITS}")
        return super().complete(messages, tools)


def _turn_rows(client) -> list[str]:
    conn = client.app.state.holder.get().conn
    return [r["message"] for r in conn.execute(
        "SELECT message FROM conversation_turns ORDER BY id")]


def test_a_failed_kickoff_does_not_count_and_can_be_started_again(make_client):
    llm = FlakyLLM([_say("Welcome! When might you need this money back?")])
    with make_client(llm) as client:
        client.post("/setup/meet")
        r = client.post("/api/v1/onboarding/interview/start")
        assert r.status_code == 202
        _wait_idle(client)
        # Back to not started: nothing stored, nothing in the transcript.
        assert _state(client).get(onboarding.INTERVIEW_KEY) is None
        assert _state(client).get(onboarding.STARTED_KEY) is None
        assert _turn_rows(client) == []
        assert client.get("/api/v1/chat/history").json()["messages"] == []
        conn = client.app.state.holder.get().conn
        assert conn.execute("SELECT COUNT(*) AS n FROM search_index WHERE kind = 'turn'"
                            ).fetchone()["n"] == 0
        body = client.get("/api/v1/onboarding").json()
        assert body["interview"] is None
        items = {i["id"]: i for i in body["items"]}
        assert items["interview"]["action"] == "interview"
        assert "did not answer the first message" in items["interview"]["detail"]
        assert not items["model"]["done"]
        assert items["model"]["detail"] == (
            "The AI model is not answering yet: its account has run out of credit. "
            "Fix it in Settings \N{RIGHTWARDS ARROW} AI model.")
        assert items["model"]["href"] == "/settings#model"

        # Once the model works, the start item works, with a clean context.
        llm.failing = False
        r = client.post("/api/v1/onboarding/interview/start")
        assert r.status_code == 202 and r.json()["started"] is True
        _wait_idle(client)
        assert _state(client).get(onboarding.INTERVIEW_KEY) == "active"
        first_ok = llm.sent[-1]
        assert [m["role"] for m in first_ok] == ["system", "user"]
        assert first_ok[1]["content"] == onboarding.KICKOFF_MESSAGE
        assert not any("llm error" in str(m.get("content")) for m in first_ok)
        body = client.get("/api/v1/onboarding").json()
        items = {i["id"]: i for i in body["items"]}
        assert items["model"]["done"] and body["llm_problem"] is None
        assert _state(client).get(onboarding.INTERVIEW_FAILED_KEY) is None


def test_the_wizard_start_works_again_after_a_failed_kickoff(make_client):
    llm = FlakyLLM([_say("Welcome!")])
    with make_client(llm) as client:
        client.post("/setup/meet")
        client.post("/api/v1/onboarding/interview/start")
        _wait_idle(client)
        assert _state(client).get(onboarding.INTERVIEW_KEY) is None
        # The step-3 button offers it again (the Desk then opens it).
        client.post("/setup/meet")
        assert client.get("/api/v1/onboarding").json()["interview"] == "pending"


def test_a_failure_mid_interview_keeps_it_resumable_and_says_so(make_client):
    llm = FlakyLLM([_say("When might you need this money back?"), _say("Thanks! Next...")],
                   failing=False)
    with make_client(llm) as client:
        client.post("/setup/meet")
        client.post("/api/v1/onboarding/interview/start")
        _wait_idle(client)
        llm.failing = True
        client.post("/api/v1/chat", json={"text": "About ten years."})
        _wait_idle(client)
        assert _state(client).get(onboarding.INTERVIEW_KEY) == "active"
        history = client.get("/api/v1/chat/history").json()["messages"]
        assert history[-2]["text"] == "About ten years."  # the answer stays
        last = history[-1]
        assert last["failed"] == "credits"
        assert last["text"].startswith("The AI model did not answer: its account has run "
                                       "out of credit.")
        assert "insufficient_quota" not in last["html"] and "{" not in last["text"]
        items = {i["id"]: i for i in client.get("/api/v1/onboarding").json()["items"]}
        assert items["interview"]["action"] == "skip"
        assert items["interview"]["detail"].startswith("Paused: the AI model did not answer")

        llm.failing = False
        client.post("/api/v1/chat", json={"text": "About ten years."})
        _wait_idle(client)
        assert _state(client).get(onboarding.INTERVIEW_KEY) == "active"
        assert _state(client).get(onboarding.INTERVIEW_FAILED_KEY) is None
        items = {i["id"]: i for i in client.get("/api/v1/onboarding").json()["items"]}
        assert items["interview"]["detail"].startswith("In progress")


def test_on_an_existing_install_a_failed_turn_is_stored_and_resent_unchanged(make_client):
    """Flags off, no first run (the production paper account): the stored
    notice, what the model gets next turn and what the mirror sends are
    byte for byte what they were. Only the Desk/API/chat page show a plain
    line instead."""
    llm = FlakyLLM([_say("Hello.")])
    with make_client(llm, first_run=False) as client:
        mirrored: list[tuple[str, str, str]] = []
        client.app.state.chat_services["paper"].set_mirror(
            lambda source, text, reply: mirrored.append((source, text, reply)))
        client.post("/api/v1/chat", json={"text": "hi"})
        _wait_idle(client)
        notice = f"(llm error: llm request failed: {NO_CREDITS})"
        import json as _json

        rows = [_json.loads(r) for r in _turn_rows(client)]
        assert rows[-1] == {"role": "assistant", "content": notice}
        assert mirrored == [("web", "hi", notice)]
        state = _state(client)
        assert state.get(onboarding.LLM_PROBLEM_KEY) is None
        assert state.get(onboarding.INTERVIEW_FAILED_KEY) is None

        llm.failing = False
        client.post("/api/v1/chat", json={"text": "again"})
        _wait_idle(client)
        assert {"role": "assistant", "content": notice} in llm.sent[-1]

        history = client.get("/api/v1/chat/history").json()["messages"]
        assert history[1]["failed"] == "credits" and "Add credit" in history[1]["text"]
        page = client.get("/chat").text
        assert "insufficient_quota" not in page and "run out of credit" in page


def test_plan_answers_ignores_other_profile_entries(tmp_path):
    from allpath_trade.memory.store import MemoryStore
    from allpath_trade.store.db import connect

    memory = MemoryStore(tmp_path / "memory", connect(tmp_path / "t.db"), account="paper")
    memory.apply("profile", None, "add", text="Prefers short messages")
    memory.apply("profile", None, "add", text="Plan (max loss): about 20%")
    memory.apply("profile", None, "add", text="Plan (favourite colour): blue")
    assert onboarding.plan_answers(memory) == {"max loss": "about 20%"}


# -- `allpath-trade start` and the one-time sign-in link ---------------------


def _local_client(app) -> TestClient:
    return TestClient(app, client=("127.0.0.1", 50000), base_url="http://localhost:8731")


def _fresh_app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="tok")
    return create_app(settings, start_scheduler=False)


def test_the_start_link_signs_in_once_and_lands_on_the_wizard(tmp_path, monkeypatch):
    from allpath_trade.web.auth import issue_start_ticket

    app = _fresh_app(tmp_path, monkeypatch)
    ticket = issue_start_ticket(app)
    with _local_client(app) as client:
        r = client.get(f"/welcome?k={ticket}", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/"
        assert "allpath_session" in r.headers["set-cookie"]
        home = client.get("/", follow_redirects=False)
        assert home.status_code == 302 and home.headers["location"] == "/setup"
    with _local_client(app) as second:  # the ticket is spent
        r = second.get(f"/welcome?k={ticket}", follow_redirects=False)
        assert r.headers["location"] == "/login?link=used" and "set-cookie" not in r.headers


def test_the_start_link_refuses_a_wrong_or_remote_or_expired_ticket(tmp_path, monkeypatch):
    from allpath_trade.web.auth import issue_start_ticket

    app = _fresh_app(tmp_path, monkeypatch)
    ticket = issue_start_ticket(app)
    with _local_client(app) as client:
        assert client.get("/welcome?k=nope", follow_redirects=False).headers["location"] == "/login?link=used"
        assert client.get("/welcome", follow_redirects=False).headers["location"] == "/login"
    with TestClient(app, client=("192.168.1.50", 50000)) as remote:
        r = remote.get(f"/welcome?k={ticket}", follow_redirects=False)
        assert r.headers["location"] == "/login?link=used" and "set-cookie" not in r.headers
    app.state.start_ticket["expires"] = time.monotonic() - 1
    with _local_client(app) as client:
        r = client.get(f"/welcome?k={ticket}", follow_redirects=False)
        assert r.headers["location"] == "/login?link=used"


def test_serve_never_has_a_start_link(tmp_path, monkeypatch):
    app = _fresh_app(tmp_path, monkeypatch)
    with _local_client(app) as client:
        r = client.get("/welcome?k=anything", follow_redirects=False)
        assert r.headers["location"] == "/login?link=used" and "set-cookie" not in r.headers


def test_start_binds_to_this_computer_and_prints_a_sign_in_link(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    ran: dict = {}
    monkeypatch.setattr("allpath_trade.web.app._start_scheduler", lambda app, cls: None)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db", web_host="0.0.0.0",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory")

    def run(app, host, port, log_level):
        ran.update(app=app, host=host, port=port)

    assert cli.cmd_start(settings, 8642, open_browser=False, run=run) == 0
    assert ran["host"] == "127.0.0.1"
    out = capsys.readouterr().out
    ticket = ran["app"].state.start_ticket["value"]
    assert f"http://localhost:{ran['port']}/welcome?k={ticket}" in out
    assert settings.web_token and settings.web_token not in out


def test_start_moves_to_the_next_port_when_the_usual_one_is_taken():
    import socket

    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        taken = busy.getsockname()[1]
        assert cli._first_free_port("127.0.0.1", taken) != taken


def test_start_is_a_command(capsys):
    with pytest.raises(SystemExit):
        cli.main(["start", "--help"])
    assert "open it in" in capsys.readouterr().out


def test_the_strategy_item_follows_the_strategy_from_proposal_to_switched_on(make_client):
    yaml_text = ("id: acme-starter\nname: ACME starter\nstatus: draft\nversion: 1\n"
                 "authorization: confirm\nthesis: test\nposition:\n  ticker: ACME\n"
                 "  target_weight: '0.05'\nrules:\n- id: dip\n  type: soft\n"
                 "  condition: price < 40\n  action: buy $500\n  state: armed\n")
    llm = ScriptedLLM([_call("draft_strategy", strategy_id="acme-starter",
                             yaml_text=yaml_text, reason="starter"), _say("Drafted.")])

    def item(client):
        return {i["id"]: i for i in client.get("/api/v1/onboarding").json()["items"]}["strategy"]

    with make_client(llm) as client:
        client.post("/setup/skip")
        assert "Ask your advisor to draft one" in item(client)["detail"]
        client.post("/api/v1/chat", json={"text": "Draft a starter for ACME."})
        _wait_idle(client)
        waiting = item(client)
        assert not waiting["done"] and "Action needed" in waiting["detail"]
        review_id = client.get("/api/v1/reviews").json()["reviews"][0]["id"]
        client.post(f"/reviews/{review_id}/approve")
        saved = item(client)
        assert not saved["done"] and "press Activate" in saved["detail"]
        assert saved["href"] == "/strategies/acme-starter"
        client.post("/strategies/acme-starter/status", data={"to": "active"})
        assert item(client)["done"]


# -- plain words (web/glossary.py) -------------------------------------------


def test_the_word_list_page_names_every_term(make_client):
    from allpath_trade.web.glossary import TERMS
    from tests.helpers import assert_english_only

    with make_client() as client:
        client.post("/setup/skip")
        body = client.get("/help/words").text
        assert "What do these words mean?" in body
        for plain, precise, _meaning in TERMS.values():
            assert plain in body and precise in body
        assert_english_only(body)


def test_the_word_list_is_reachable_during_setup(make_client):
    with make_client(practice_mode=False, openrouter_api_key="") as client:
        assert client.get("/", follow_redirects=False).status_code == 302
        assert client.get("/help/words", follow_redirects=False).status_code == 200


def test_empty_pages_say_what_to_do_next(make_client):
    with make_client() as client:
        client.post("/setup/skip")
        strategies = client.get("/strategies").text
        assert "No strategies yet." in strategies and "Talk to the agent" in strategies
        pending = client.get("/reviews").text
        assert "Nothing is waiting for you." in pending
        assert "until you press Approve" in pending


# -- evaluator round 1 -------------------------------------------------------


def test_start_refuses_a_second_copy_in_the_same_folder(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_running_copy", lambda lock=cli.START_LOCK: 8653)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies", memory_dir=tmp_path / "memory")
    ran = []
    assert cli.cmd_start(settings, 8642, open_browser=False, run=lambda *a, **k: ran.append(1)) == 1
    assert ran == []
    out = capsys.readouterr().out
    assert "already running from this folder: http://localhost:8653" in out


def test_start_leaves_a_lock_while_running_and_removes_it(tmp_path, monkeypatch):
    import json

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("allpath_trade.web.app._start_scheduler", lambda app, cls: None)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies", memory_dir=tmp_path / "memory")
    seen = {}

    def run(app, host, port, log_level):
        seen.update(json.loads(cli.START_LOCK.read_text()))

    assert cli.cmd_start(settings, 8642, open_browser=False, run=run) == 0
    assert seen["port"] >= 8642 and not cli.START_LOCK.exists()
    assert cli._running_copy() is None  # no file, nothing listening


def test_a_stale_lock_does_not_block_start(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cli.START_LOCK.write_text('{"port": 1, "pid": 1}')
    assert cli._running_copy() is None


def test_a_used_start_link_says_so_on_the_login_page(tmp_path, monkeypatch):
    app = _fresh_app(tmp_path, monkeypatch)
    with _local_client(app) as client:
        r = client.get("/welcome?k=old", follow_redirects=False)
        assert r.headers["location"] == "/login?link=used"
        assert "already been used or has expired" in client.get("/login?link=used").text
        assert "already been used" not in client.get("/login").text


def test_an_interview_in_progress_can_be_stopped_from_the_checklist(make_client):
    llm = ScriptedLLM([_say("Welcome!"), _say("ok")])
    with make_client(llm) as client:
        client.post("/setup/meet")
        client.post("/api/v1/onboarding/interview/start")
        _wait_idle(client)
        item = {i["id"]: i for i in client.get("/api/v1/onboarding").json()["items"]}["interview"]
        assert item["action"] == "skip" and "In progress" in item["detail"]
        client.post("/api/v1/onboarding/interview/skip")
        client.post("/api/v1/chat", json={"text": "hello"})
        _wait_idle(client)
        assert "First conversation with a new user" not in llm.systems[-1]


def test_an_interview_nobody_finished_ends_by_itself(make_client):
    from datetime import timedelta

    llm = ScriptedLLM([_say("Welcome!")])
    with make_client(llm) as client:
        client.post("/setup/meet")
        client.post("/api/v1/onboarding/interview/start")
        _wait_idle(client)
        state = _state(client)
        old = datetime.now(UTC) - onboarding.INTERVIEW_MAX_AGE - timedelta(minutes=1)
        state.set(onboarding.STARTED_KEY, old.isoformat())
        assert onboarding.interview_state(state) == "skipped"


def test_no_start_button_for_the_interview_without_a_model(make_client):
    with make_client(openrouter_api_key="") as client:
        client.post("/setup/skip")
        item = {i["id"]: i for i in client.get("/api/v1/onboarding").json()["items"]}["interview"]
        assert item["action"] is None and "Connect an AI model first" in item["detail"]


def test_a_hidden_checklist_can_be_brought_back(make_client):
    with make_client() as client:
        client.post("/setup/skip")
        client.post("/api/v1/onboarding/dismiss")
        assert client.get("/api/v1/onboarding").json()["show"] is False
        r = client.post("/setup/checklist", follow_redirects=False)
        assert r.status_code == 303 and client.get("/api/v1/onboarding").json()["show"] is True
        assert 'action="/setup/checklist"' in client.get("/settings").text


def test_practice_fills_are_rounded_to_the_cent(tmp_path):
    from allpath_trade.broker.base import OrderIntent, OrderSide
    from allpath_trade.broker.practice import PracticeBroker

    class Noisy(FakeData):
        def get_quote(self, ticker):
            return Quote(ticker=ticker, price=Decimal("452.1499938964844"),
                         as_of=datetime.now(UTC))

    broker = PracticeBroker.open(tmp_path / "t.db", Noisy(), Decimal(10000))
    order = broker.submit_order(OrderIntent(ticker="MSFT", side=OrderSide.BUY,
                                            qty=Decimal(1), reason="t"))
    assert order.filled_avg_price == Decimal("452.15")


def test_the_checklist_and_the_interview_the_model_gets_agree_on_seven_questions(make_client):
    # Behavioural (replaces a source-text check): what the owner reads on the
    # checklist and the questions the model is actually given match the
    # seven plan topics.
    import re

    llm = ScriptedLLM([_say("Welcome!")])
    with make_client(llm) as client:
        client.post("/setup/meet")
        item = {i["id"]: i for i in client.get("/api/v1/onboarding").json()["items"]}["interview"]
        assert item["detail"].startswith("Seven short questions")
        client.post("/api/v1/onboarding/interview/start")
        _wait_idle(client)
        system = llm.systems[-1]
    numbered = re.findall(r"^(\d)\. ([a-z ]+):", system, re.MULTILINE)
    assert numbered == [(str(i + 1), t) for i, t in enumerate(onboarding.PLAN_TOPICS)]
    assert len(onboarding.PLAN_TOPICS) == 7
    assert "The seven questions" in system and "After question 7" in system


def test_the_phone_item_does_not_say_serve(make_client):
    with make_client() as client:
        client.post("/setup/skip")
        items = {i["id"]: i for i in client.get("/api/v1/onboarding").json()["items"]}
        assert "serve" not in items["phone"]["detail"]
        assert "Settings, Access" in items["phone"]["detail"]


def test_the_word_list_explains_keys_and_tools(make_client):
    with make_client() as client:
        client.post("/setup/skip")
        body = client.get("/help/words").text
        assert "API key" in body and "tool calling (function calling)" in body
        assert "paper trading" in body


def test_settings_folds_the_alpaca_keys_away_on_a_practice_install(make_client, monkeypatch):
    from allpath_trade.web import models_catalog

    monkeypatch.setattr(models_catalog, "list_models", lambda provider: [])
    with make_client() as client:
        client.post("/setup/skip")
        body = client.get("/settings").text
        brokerage = body[body.index('<section data-panel="brokerage"'):
                         body.index('<section data-panel="email"')]
        folded = brokerage[brokerage.index('<details id="alpaca-keys">'):]
        assert "Paper Trading" in folded and 'name="alpaca_api_key"' in folded


REJECTED_KEY = ("Error code: 401 - {'error': {'message': 'No auth credentials found', "
                "'code': 401}}")


class RejectedKeyLLM(FlakyLLM):
    """Answers with a 401 (a rejected key) while `failing` is set."""

    def complete(self, messages, tools=None):
        from allpath_trade.llm.base import LLMError

        self.sent.append([dict(m) for m in messages])
        if self.failing:
            raise LLMError(f"llm request failed: {REJECTED_KEY}")
        return ScriptedLLM.complete(self, messages, tools)


def _turn_events(client, sub, turn_id: str, timeout: float = 5.0) -> list[dict]:
    seen: list[dict] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not any(
            e["type"] == "chat.done" and e.get("turn_id") == turn_id for e in seen):
        seen += sub.drain()
        time.sleep(0.02)
    _wait_idle(client)
    return [e for e in seen if e.get("turn_id") == turn_id]


def test_the_live_feed_shows_the_plain_line_and_telegram_and_store_keep_the_raw_notice(
        make_client):
    """Real walk with a rejected key: `chat.done` carried the raw provider
    error to every stream client. Now the web event says it plainly (and
    `failed`); the POST answer never had the reply; the stored turn, the
    Telegram mirror and `send()`'s return value stay byte for byte."""
    import json as _json

    from allpath_trade.llm.health import FAILURE_WORDS

    llm = RejectedKeyLLM([_say("Hello again.")])
    with make_client(llm, first_run=False) as client:
        service = client.app.state.chat_services["paper"]
        mirrored: list[tuple[str, str, str]] = []
        service.set_mirror(lambda source, text, reply: mirrored.append((source, text, reply)))
        sub = client.app.state.bus.subscribe("paper")
        r = client.post("/api/v1/chat", json={"text": "hi"})
        assert r.status_code == 202
        assert set(r.json()) == {"account", "turn_id", "accepted"}  # no reply text
        events = _turn_events(client, sub, r.json()["turn_id"])

        notice = f"(llm error: llm request failed: {REJECTED_KEY})"
        done = [e for e in events if e["type"] == "chat.done"]
        assert len(done) == 1
        assert done[0]["reply"] == FAILURE_WORDS["auth"]
        assert done[0]["failed"] == "auth"
        for e in events:  # no event of the turn carries the provider's words
            assert "Error code" not in _json.dumps(e) and "auth credentials" not in _json.dumps(e)
        # The same shape the history gives.
        last = client.get("/api/v1/chat/history").json()["messages"][-1]
        assert (last["text"], last["failed"]) == (done[0]["reply"], done[0]["failed"])
        # Unchanged: what is stored and what Telegram gets.
        rows = [_json.loads(row) for row in _turn_rows(client)]
        assert rows[-1] == {"role": "assistant", "content": notice}
        assert mirrored == [("web", "hi", notice)]

        # send() itself (what the Telegram poller replies with) is unchanged.
        assert service.send("again", source="telegram") == notice
        assert mirrored[-1] == ("telegram", "again", notice)

        # An answered turn: the reply as it was, and no `failed`.
        llm.failing = False
        r = client.post("/api/v1/chat", json={"text": "and now?"})
        events = _turn_events(client, sub, r.json()["turn_id"])
        done = next(e for e in events if e["type"] == "chat.done")
        assert done["reply"] == "Hello again." and "failed" not in done
        client.app.state.bus.unsubscribe(sub)


def test_the_chat_page_says_when_the_model_is_not_answering_and_clears_it(make_client):
    llm = RejectedKeyLLM([_say("Hello.")], failing=False)
    with make_client(llm) as client:
        line = ("The AI model is not answering yet: it did not accept the key. "
                "Fix it in Settings \N{RIGHTWARDS ARROW} AI model.")
        assert line not in client.get("/chat").text
        onboarding.note_llm_problem(_state(client), "auth")
        page = client.get("/chat").text
        assert line in page and 'href="/settings#model"' in page
        # A turn the model answers clears it, in the fragment the turn returns.
        fragment = client.post("/chat/send", data={"message": "hi"}).text
        assert "Hello." in fragment and line not in fragment
        assert _state(client).get(onboarding.LLM_PROBLEM_KEY) is None
        assert line not in client.get("/chat").text


def test_the_chat_page_notice_follows_a_failed_turn_on_a_new_install(make_client):
    llm = RejectedKeyLLM([])
    with make_client(llm) as client:
        fragment = client.post("/chat/send", data={"message": "hi"}).text
        assert "The AI model is not answering yet: it did not accept the key." in fragment
        assert "auth credentials" not in fragment


def test_no_notice_on_the_chat_page_without_a_key(make_client):
    with make_client(openrouter_api_key="") as client:
        onboarding.note_llm_problem(_state(client), "auth")
        assert "not answering yet" not in client.get("/chat").text
