"""Regression tests for the independent V2 review's findings (one section
per finding). Each test failed before its fix."""

from __future__ import annotations

import os
import socket
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from allpath_trade import cli, instance_lock, onboarding
from allpath_trade.app import build_components
from allpath_trade.broker.base import OrderIntent, OrderSide
from allpath_trade.config import Settings, SettingsStore
from allpath_trade.execution import ExecutionError
from allpath_trade.store.db import connect
from allpath_trade.store.reviews import ReviewError, ReviewQueue
from allpath_trade.web.app import create_app
from tests.test_onboarding import FakeData, ScriptedLLM, _say, _wait_idle
from tests.test_sentinel import FakeBroker


def _client(tmp_path, monkeypatch, llm=None, *, broker=None, **kw) -> TestClient:
    """An install in `tmp_path`, signed in. WEB_TOKEN is on disk so a save
    (which rebuilds from `.env`) keeps the session."""
    monkeypatch.chdir(tmp_path)
    env = SettingsStore(tmp_path / ".env")
    env.set("WEB_TOKEN", "tok")
    # Paths on disk too: a save rebuilds Settings from `.env`, and without
    # them the rebuilt app would open a different database.
    env.set("DB_PATH", str(tmp_path / "t.db"))
    env.set("STRATEGIES_DIR", str(tmp_path / "strategies"))
    env.set("MEMORY_DIR", str(tmp_path / "memory"))
    for key, value in kw.items():
        if isinstance(value, str) and value:
            env.set(key.upper(), value)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="tok", **kw)

    def builder(s, b, c):
        return build_components(s, b, c, data=FakeData())

    llm_builder = (lambda s, tier="chat", usage_store=None: llm) if llm else None
    client = TestClient(create_app(settings, broker=broker, start_scheduler=False,
                                   builder=builder, llm_builder=llm_builder))
    client.post("/login", data={"token": "tok"})
    return client


# -- 1. one running copy per data folder -------------------------------------


def test_the_instance_lock_is_held_once_and_released_on_close(tmp_path):
    db = tmp_path / "t.db"
    first = instance_lock.try_acquire(db)
    assert first is not None
    assert instance_lock.try_acquire(db) is None  # a second holder is refused
    first.release()
    again = instance_lock.try_acquire(db)
    assert again is not None
    again.release()


def test_a_dropped_lock_reference_does_not_release_the_lock(tmp_path):
    # Review 2: the lock used to go with the object on garbage collection.
    import gc

    db = tmp_path / "t.db"
    assert instance_lock.try_acquire(db) is not None   # reference dropped at once
    gc.collect()
    assert instance_lock.try_acquire(db) is None
    [held] = [lock for lock in instance_lock._HELD if lock.path == instance_lock.lock_path(db)]
    held.close()
    assert held not in instance_lock._HELD
    again = instance_lock.try_acquire(db)
    assert again is not None
    again.close()


_LOCK_HOLDER = """
import sys
from allpath_trade import instance_lock
lock = instance_lock.try_acquire(sys.argv[1])
print("held" if lock is not None else "busy", flush=True)
sys.stdin.read()          # hold until the parent closes our stdin
"""


@pytest.mark.skipif(os.name != "posix", reason="flock is POSIX-only")
def test_the_lock_is_one_per_folder_across_two_real_processes(tmp_path):
    import subprocess
    import sys

    db = tmp_path / "t.db"
    child = subprocess.Popen([sys.executable, "-c", _LOCK_HOLDER, str(db)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "held"
        assert instance_lock.try_acquire(db) is None      # the other process holds it
    finally:
        child.stdin.close()
        child.wait(timeout=20)
    mine = instance_lock.try_acquire(db)                  # freed when the child exited
    assert mine is not None
    mine.close()
    # And the other way round: while this process holds it, a child cannot.
    mine = instance_lock.try_acquire(db)
    try:
        out = subprocess.run([sys.executable, "-c", _LOCK_HOLDER, str(db)], input="",
                             capture_output=True, text=True, timeout=20, check=False)
        assert out.stdout.strip() == "busy"
    finally:
        mine.close()


def test_run_takes_the_lock_before_building_anything(tmp_path, monkeypatch, capsys):
    # Review 2: `allpath-trade run` built the components (database, sentinel,
    # migrations) before it took the lock; `serve` takes it first.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(cli, "SERVE_LOCK_WAIT_SECONDS", 0.2)
    built = []
    monkeypatch.setattr("allpath_trade.app.build_components",
                        lambda settings, broker=None: built.append(1))
    held = instance_lock.try_acquire(tmp_path / "t.db")
    try:
        assert cli.main(["run"], broker_factory=lambda s: FakeBroker()) == 1
    finally:
        held.close()
    assert built == []
    assert "another copy of AllPath Trade is already running" in capsys.readouterr().err


def test_run_lets_the_lock_go_when_building_fails(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))

    def boom(settings, broker=None):
        raise RuntimeError("cannot build")

    monkeypatch.setattr("allpath_trade.app.build_components", boom)
    with pytest.raises(RuntimeError):
        cli.main(["run"], broker_factory=lambda s: FakeBroker())
    lock = instance_lock.try_acquire(tmp_path / "t.db")
    assert lock is not None
    lock.close()


def test_serve_gives_up_with_a_clear_line_when_another_copy_holds_the_lock(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "SERVE_LOCK_WAIT_SECONDS", 0.3)
    called = []
    monkeypatch.setattr(cli, "_serve", lambda *a: called.append(1) or 0)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db")
    held = instance_lock.try_acquire(settings.db_path)
    try:
        assert cli.cmd_serve(settings, None, None) == 1
    finally:
        held.release()
    assert called == []
    assert "another copy of AllPath Trade is already running" in capsys.readouterr().err
    # Free again: serve runs, and lets the lock go when it returns.
    assert cli.cmd_serve(settings, None, None) == 0 and called == [1]
    assert instance_lock.try_acquire(settings.db_path) is not None


def test_serve_waits_for_a_restart_overlap(tmp_path, monkeypatch):
    """launchd's restart can overlap the old process shutting down."""
    import threading

    monkeypatch.setattr(cli, "SERVE_LOCK_WAIT_SECONDS", 10)
    monkeypatch.setattr(cli, "_serve", lambda *a: 0)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db")
    held = instance_lock.try_acquire(settings.db_path)
    threading.Timer(0.6, held.release).start()
    assert cli.cmd_serve(settings, None, None) == 0


def test_start_refuses_when_serve_already_runs_in_the_folder(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies", memory_dir=tmp_path / "memory")
    held = instance_lock.try_acquire(settings.db_path)  # what a running `serve` holds
    ran = []
    try:
        assert cli.cmd_start(settings, 8732, open_browser=False,
                             run=lambda *a, **k: ran.append(1)) == 1
    finally:
        held.release()
    assert ran == []
    assert "already running in this folder" in capsys.readouterr().out


def test_start_holds_the_lock_while_it_runs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("allpath_trade.web.app._start_scheduler", lambda app, cls: None)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies", memory_dir=tmp_path / "memory")
    seen = []

    def run(app, host, port, log_level):
        seen.append(instance_lock.try_acquire(settings.db_path))

    assert cli.cmd_start(settings, 8733, open_browser=False, run=run) == 0
    assert seen == [None]
    assert instance_lock.try_acquire(settings.db_path) is not None


def test_the_port_probe_sees_a_port_bound_on_all_interfaces():
    with socket.socket() as busy:
        busy.bind(("0.0.0.0", 0))
        busy.listen(1)
        taken = busy.getsockname()[1]
        assert cli._first_free_port("127.0.0.1", taken) != taken


# -- 2. the first conversation only on a genuine first run -------------------


def test_rerun_setup_on_an_existing_install_never_starts_the_interview(tmp_path, monkeypatch):
    llm = ScriptedLLM([_say("hello"), _say("again")])
    with _client(tmp_path, monkeypatch, llm, broker=FakeBroker(), openrouter_api_key="k",
                 alpaca_api_key="a", alpaca_secret_key="b") as c:
        page = c.get("/setup").text  # Settings -> "Re-run setup" lands on step 3
        assert "Step 3" in page
        assert "Start the conversation" not in page and 'action="/setup/meet"' not in page
        assert "Go to the Desk" in page
        c.post("/setup/meet")  # a stale form or a hand-made post
        state = c.app.state.holder.get().app_state
        assert state.get(onboarding.INTERVIEW_KEY) is None
        r = c.post("/api/v1/onboarding/interview/start")
        assert r.status_code == 409 and r.json()["started"] is False
        # Even an interview marked active by hand is not told to the agent.
        onboarding.begin_interview(state)
        c.post("/api/v1/chat", json={"text": "hi"})
        _wait_idle(c)
        assert not any("First conversation with a new user" in s for s in llm.systems)
        assert all("finish_first_session" not in names for names in llm.tool_names)
        items = {i["id"] for i in c.get("/api/v1/onboarding").json()["items"]}
        assert "interview" not in items


def test_a_new_user_who_picks_alpaca_still_gets_the_interview(tmp_path, monkeypatch):
    llm = ScriptedLLM([_say("Hi! First question.")])
    with _client(tmp_path, monkeypatch, llm, broker=FakeBroker()) as c:
        assert c.get("/", follow_redirects=False).headers["location"] == "/setup"
        c.post("/setup/step/1", data={"llm_provider": "openrouter", "llm_api_key": "k"})
        r = c.post("/setup/step/2", data={"account_kind": "alpaca", "alpaca_api_key": "a",
                                           "alpaca_secret_key": "b"}, follow_redirects=False)
        assert r.headers["location"].startswith("/setup?step=3")
        assert "Start the conversation" in c.get("/setup?step=3").text
        c.post("/setup/meet")
        r = c.post("/api/v1/onboarding/interview/start")
        assert r.status_code == 202
        _wait_idle(c)
        assert any("First conversation with a new user" in s for s in llm.systems)


def test_a_used_install_entering_the_wizard_is_not_a_first_run(tmp_path, monkeypatch):
    """Something missing is not enough: a shadow-only install that has been
    in use (no Alpaca keys, practice off) is not a new user."""
    seed = connect(tmp_path / "t.db")  # in use before this release: one holding
    seed.execute("INSERT INTO shadow_positions (ticker, qty, avg_cost, updated_ts)"
                 " VALUES ('ACME', '1', '10', '2026-01-01')")
    seed.commit()
    seed.close()
    with _client(tmp_path, monkeypatch, openrouter_api_key="k") as c:
        c.get("/setup")
        c.post("/setup/step/2", data={"account_kind": "practice",
                                      "practice_cash_choice": "10000"})
        assert c.app.state.holder.get().app_state.get(onboarding.FIRST_RUN_KEY) is None


# -- 3. an order card stays with the broker it was prepared for ---------------

class _Executor:
    def __init__(self, name: str, paper: bool = True) -> None:
        self.broker = SimpleNamespace(name=name, is_paper=paper)
        self.calls = 0

    def execute(self, intent, human_approved=True):
        self.calls += 1
        raise ExecutionError("stub: the broker was reached")


def _queue_order(queue: ReviewQueue) -> int:
    return int(queue.add(strategy_id="", rule_id="", ticker="ACME", rule_type="chat",
                         condition="proposed in conversation", action="buy", snapshot={},
                         intent=OrderIntent(ticker="ACME", side=OrderSide.BUY,
                                            notional="500", reason="test"),
                         source="chat"))


@pytest.mark.parametrize("queued_on, approved_on, words", [
    (("practice",), ("alpaca",), "prepared for the practice account"),
    (("alpaca",), ("practice",), "prepared for the Alpaca paper account"),
    (("alpaca",), ("alpaca", False), "prepared for the Alpaca paper account"),
])
def test_a_card_queued_on_one_broker_is_not_placed_on_another(tmp_path, queued_on,
                                                             approved_on, words):
    conn = connect(tmp_path / "t.db")
    review_id = _queue_order(ReviewQueue(conn, _Executor(*queued_on)))
    after = _Executor(*approved_on)
    with pytest.raises(ReviewError) as exc:
        ReviewQueue(conn, after).approve(review_id)
    assert words in str(exc.value)
    assert after.calls == 0
    assert ReviewQueue(conn, after).get(review_id)["status"] == "pending"  # can be rejected


def test_the_same_broker_and_old_rows_are_not_restricted(tmp_path):
    conn = connect(tmp_path / "t.db")
    same = _Executor("alpaca")
    review_id = _queue_order(ReviewQueue(conn, same))
    with pytest.raises(ExecutionError):  # reached the broker: no refusal
        ReviewQueue(conn, same).approve(review_id)
    old = _queue_order(ReviewQueue(conn, _Executor("practice")))
    conn.execute("UPDATE pending_reviews SET queued_broker=NULL WHERE id=?", (old,))
    conn.commit()
    other = _Executor("alpaca")
    with pytest.raises(ExecutionError):  # NULL (a row from before): as today
        ReviewQueue(conn, other).approve(old)
    assert other.calls == 1


def test_step_two_asks_before_moving_an_alpaca_install_to_practice(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch, broker=FakeBroker(), openrouter_api_key="k",
                 alpaca_api_key="a", alpaca_secret_key="b") as c:
        assert 'name="confirm_switch"' in c.get("/setup?step=2").text
        r = c.post("/setup/step/2", data={"account_kind": "practice",
                                           "practice_cash_choice": "10000"},
                   follow_redirects=False)
        assert r.status_code == 400 and "Yes, switch to the practice account" in r.text
        assert SettingsStore(tmp_path / ".env").get("PRACTICE_MODE") is None
        r = c.post("/setup/step/2", data={"account_kind": "practice",
                                           "practice_cash_choice": "10000",
                                           "confirm_switch": "yes"},
                   follow_redirects=False)
        assert r.status_code == 303
        assert SettingsStore(tmp_path / ".env").get("PRACTICE_MODE") == "true"


def test_step_two_tells_the_truth_when_alpaca_is_live(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch, broker=FakeBroker(), openrouter_api_key="k",
                 alpaca_paper=False) as c:
        page = c.get("/setup?step=2").text
        assert "Nothing here uses real money" not in page
        assert "Both choices are simulations" not in page
        assert "uses real money" in page and "ALPACA_PAPER is false" in page


def test_step_two_on_a_paper_install_still_says_simulations(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch, broker=FakeBroker(), openrouter_api_key="k") as c:
        assert "Nothing here uses real money" in c.get("/setup?step=2").text


# -- 4. advisor features only on a genuinely new install ----------------------


def _practice_step(c):
    return c.post("/setup/step/2", data={"account_kind": "practice",
                                         "practice_cash_choice": "10000"},
                  follow_redirects=False)


@pytest.mark.parametrize("sql", [
    ("INSERT INTO shadow_positions (ticker, qty, avg_cost, updated_ts)"
     " VALUES ('ACME', '1', '10', '2026-01-01')"),
    "INSERT INTO shadow_cash (id, cash, updated_ts) VALUES (1, '500', '2026-01-01')",
    ("INSERT INTO pending_reviews (account, ts, strategy_id, rule_id, ticker, rule_type,"
     " condition, action, snapshot) VALUES ('shadow', '2026-01-01', '', '', 'ACME', 'chat',"
     " '', '', '{}')"),
])
def test_a_shadow_only_install_in_use_gets_no_advisor_flags(tmp_path, monkeypatch, sql):
    with _client(tmp_path, monkeypatch) as c:
        conn = c.app.state.holder.get().conn
        conn.execute(sql)
        conn.commit()
        assert _practice_step(c).status_code == 303
        env = SettingsStore(tmp_path / ".env")
        assert env.get("PRACTICE_MODE") == "true" and env.get("PLAN_PROFILE") is None


def test_a_new_empty_install_still_gets_the_advisor_flags(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as c:
        assert _practice_step(c).status_code == 303
        assert SettingsStore(tmp_path / ".env").get("PLAN_PROFILE") == "true"


# -- 5. plan_size counts the buys already waiting -----------------------------


def test_plan_size_counts_waiting_buys_so_that_size_passes_the_plan_check(tmp_path):
    from allpath_trade import plan_check
    from allpath_trade.agent.plan_tools import register_plan_tools
    from allpath_trade.agent.tools import ToolRegistry
    from allpath_trade.llm.base import ToolCall
    from allpath_trade.plan_profile import PlanStore
    from tests.test_v2_cooloff import Broker, Data, make

    t = make(tmp_path, guard=False, plan={"max_position_weight": "20%"})
    t.order(ticker="ACME", side="buy", notional="500", reason="first")  # waits for approval
    plan = PlanStore(t.conn, "paper").get()
    waiting = plan_check.waiting_buys(t.queue, data=Data())
    size = plan_check.allowed_size(plan, broker=Broker(), data=Data(), ticker="ACME",
                                   waiting=waiting)
    assert size["room"] == 500  # 20% of $10,000, less $1,000 held and $500 waiting
    assert "$500 more is waiting for approval" in size["binding"]
    check = plan_check.check_order(plan, broker=Broker(), data=Data(), conn=t.conn,
                                   account="paper", ticker="ACME", side="buy",
                                   notional=size["room"], waiting=waiting)
    assert not [f for f in check["findings"] if f["severity"] == "breaks"]
    # The tool the agent calls says the same.
    reg = ToolRegistry()
    register_plan_tools(reg, plans=PlanStore(t.conn, "paper"), conversations=t.convs,
                        conversation_id=t.cid, broker=Broker(), data=Data(), conn=t.conn,
                        queue=t.queue)
    out = reg.execute(ToolCall(id="x", name="plan_size", arguments={"ticker": "ACME"}))
    assert "up to $500" in out and "more is waiting for approval" in out


# -- 6. a confirmed pause is neither lost nor doubled -------------------------


def test_a_failed_queue_on_the_plan_page_leaves_the_pause_open(demo_client, monkeypatch):
    from allpath_trade import impulse_guard
    from allpath_trade.web.order_sink import QueueingOrderSink
    from tests.test_v2_cooloff import _guard_on

    c, b = _guard_on(demo_client)
    store = impulse_guard.CooloffStore(c.conn, "paper")
    item = store.create(ticker="ZZZQ", side="buy", qty=None, notional="300", reason="tip",
                        conflicts=["No active strategy"], conversation_id=None,
                        after_turn_id=None)
    before = len(b.queue.list())

    def boom(self, *a, **k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(QueueingOrderSink, "propose", boom)
    r = demo_client.post(f"/plan/cooloffs/{item['id']}/confirm", follow_redirects=False)
    assert "notice=queue_failed" in r.headers["location"]
    assert store.get(item["id"])["status"] == "open" and len(b.queue.list()) == before
    monkeypatch.undo()
    demo_client.post(f"/plan/cooloffs/{item['id']}/confirm", follow_redirects=False)
    assert store.get(item["id"])["status"] == "confirmed"
    assert len(b.queue.list()) == before + 1


def test_a_chat_confirm_that_loses_the_race_queues_nothing(tmp_path, monkeypatch):
    from allpath_trade import owner_confirm
    from tests.test_v2_cooloff import BIG, make

    t = make(tmp_path, plan={"max_position_weight": "10%"})
    t.say("buy $500 of ACME")
    assert t.order(**BIG).startswith("not queued yet (paused order 1)")
    t.say("confirm 1")
    real = owner_confirm.confirmed_later

    def page_wins(*a, **k):
        t.cooloffs.confirm(1, via="web")  # the Plan page button, a moment earlier
        return real(*a, **k)

    monkeypatch.setattr(owner_confirm, "confirmed_later", page_wins)
    out = t.order(**BIG)
    assert out.startswith("not queued again") and t.queue.list() == []


def test_a_failed_queue_in_chat_leaves_the_pause_open(tmp_path, monkeypatch):
    from allpath_trade.web.order_sink import QueueingOrderSink
    from tests.test_v2_cooloff import BIG, make

    t = make(tmp_path, plan={"max_position_weight": "10%"})
    t.say("buy $500 of ACME")
    t.order(**BIG)
    t.say("confirm 1")
    monkeypatch.setattr(QueueingOrderSink, "propose",
                        lambda self, *a, **k: (_ for _ in ()).throw(RuntimeError("locked")))
    t.order(**BIG)
    assert t.cooloffs.get(1)["status"] == "open" and t.queue.list() == []
    monkeypatch.undo()
    assert t.order(**BIG).startswith("queued for the user's approval")
    assert t.cooloffs.get(1)["status"] == "confirmed"


# -- 7. the terminal chat pauses too, when the flag is on ---------------------


def test_the_terminal_chat_pauses_an_order_against_the_plan(tmp_path, monkeypatch):
    from allpath_trade.llm.base import LLMResponse
    from tests.test_agent_loop import ScriptedLLM as Script
    from tests.test_agent_loop import tool_response

    monkeypatch.chdir(tmp_path)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies", memory_dir=tmp_path / "memory",
                        openrouter_api_key="k", impulse_guard=True)
    settings.strategies_dir.mkdir()
    order = {"ticker": "ZZZQ", "side": "buy", "notional": "300", "reason": "a tip"}
    llm = Script([tool_response("propose_order", order), LLMResponse(text="Paused."),
                  tool_response("propose_order", order, id_="c2"),
                  LLMResponse(text="Asked.")])
    monkeypatch.setattr("allpath_trade.llm.factory.build_llm",
                        lambda settings, tier="chat", usage_store=None: llm)
    components = build_components(settings, broker=FakeBroker(), data=FakeData())
    prompts = []
    inputs = iter(["buy $300 of ZZZQ", "confirm 1", "n", "/exit"])

    def answer(prompt=""):
        prompts.append(prompt)
        return next(inputs)

    assert cli.cmd_chat(components, llm, new=True, input_fn=answer) == 0
    from allpath_trade import impulse_guard

    store = impulse_guard.CooloffStore(components.conn, "paper")
    # The first request was paused without a y/N question; after "confirm 1"
    # the order was put to the owner once; "n" leaves the pause open.
    assert sum("Confirm?" in p for p in prompts) == 1
    assert store.get(1)["status"] == "open"


# -- 8. the Advisor features panel only where its switches mean something ----


def test_a_shadow_override_alone_does_not_show_the_advisor_panel(tmp_path, monkeypatch):
    """Production's case: Alpaca keys and SHADOW_COMPACT_CARDS, no bare key."""
    SettingsStore(tmp_path / ".env").set("SHADOW_COMPACT_CARDS", "true")
    with _client(tmp_path, monkeypatch, broker=FakeBroker(), openrouter_api_key="k",
                 alpaca_api_key="a", alpaca_secret_key="b") as c:
        assert "Advisor features" not in c.get("/settings").text
        before = (tmp_path / ".env").read_text()
        c.post("/settings/advisor", data={"compact_cards": "true"})
        assert (tmp_path / ".env").read_text() == before


def test_the_panel_says_when_the_shadow_account_has_its_own_setting(tmp_path, monkeypatch):
    env = SettingsStore(tmp_path / ".env")
    env.set("COMPACT_CARDS", "true")
    env.set("SHADOW_COMPACT_CARDS", "false")
    with _client(tmp_path, monkeypatch, broker=FakeBroker(), openrouter_api_key="k",
                 alpaca_api_key="a", alpaca_secret_key="b") as c:
        page = c.get("/settings").text
        assert "Advisor features" in page
        assert page.count("The Shadow account has its own setting") == 1
        assert "SHADOW_COMPACT_CARDS in .env" in page


def test_a_practice_install_shows_the_panel(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch, openrouter_api_key="k", practice_mode=True) as c:
        assert "Advisor features" in c.get("/settings").text


# -- 9. the one-time sign-in link refuses a forwarded request -----------------


@pytest.mark.parametrize("header", [("X-Forwarded-For", "100.64.0.9"),
                                    ("Forwarded", "for=100.64.0.9"),
                                    ("Tailscale-User-Login", "someone@example.com"),
                                    ("X-Real-IP", "100.64.0.9")])
def test_the_start_link_is_refused_behind_a_proxy(tmp_path, monkeypatch, header):
    from allpath_trade.web.auth import issue_start_ticket
    from tests.test_onboarding import _fresh_app, _local_client

    app = _fresh_app(tmp_path, monkeypatch)
    ticket = issue_start_ticket(app)
    with _local_client(app) as client:
        r = client.get(f"/welcome?k={ticket}", headers=dict([header]),
                       follow_redirects=False)
        assert r.headers["location"] == "/login?link=used" and "set-cookie" not in r.headers
        # The same link, straight from this computer, still works.
        r = client.get(f"/welcome?k={ticket}", follow_redirects=False)
        assert r.headers["location"] == "/" and "set-cookie" in r.headers


# -- review 2: the one-time sign-in link also needs a local Host header ------


@pytest.mark.parametrize("host", ["host.example.ts.net", "100.64.0.9:8731",
                                  "192.168.1.20", "evil.example", "localhost.evil.example",
                                  "127.0.0.1.nip.io", ""])
def test_the_start_link_is_refused_under_a_non_local_host_name(tmp_path, monkeypatch, host):
    from allpath_trade.web.auth import issue_start_ticket
    from tests.test_onboarding import _fresh_app, _local_client

    app = _fresh_app(tmp_path, monkeypatch)
    ticket = issue_start_ticket(app)
    with _local_client(app) as client:
        r = client.get(f"/welcome?k={ticket}", headers={"host": host}, follow_redirects=False)
        assert r.headers["location"] == "/login?link=used" and "set-cookie" not in r.headers


@pytest.mark.parametrize("host", ["localhost", "localhost:8653", "LOCALHOST:8731", "127.0.0.1",
                                  "127.0.0.1:8731", "[::1]", "[::1]:8731"])
def test_the_start_link_works_under_a_local_host_name(tmp_path, monkeypatch, host):
    from allpath_trade.web.auth import issue_start_ticket
    from tests.test_onboarding import _fresh_app, _local_client

    app = _fresh_app(tmp_path, monkeypatch)
    ticket = issue_start_ticket(app)
    with _local_client(app) as client:
        r = client.get(f"/welcome?k={ticket}", headers={"host": host}, follow_redirects=False)
        assert r.headers["location"] == "/" and "set-cookie" in r.headers
