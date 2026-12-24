"""`allpath-trade demo`: seeded sample data, a static broker, offline quotes,
and a working directory that is sealed off from a real install."""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from allpath_trade import cli
from allpath_trade.broker.base import BrokerError, OrderIntent, OrderSide, OrderStatus
from allpath_trade.demo import (
    DEMO_CASH,
    DEMO_PRICES,
    DEMO_TOKEN,
    OUTBOUND_ENV,
    STRATEGY_FILES,
    DemoBroker,
    DemoData,
    demo_token,
    is_loopback,
    scrub_outbound_env,
    seed_demo,
)
from allpath_trade.store.db import connect
from allpath_trade.strategy.loader import load_strategy
from allpath_trade.web.setup_status import SETUP_DISMISSED_KEY
from tests.helpers import assert_english_only

# -- environment scrubbing and the token --


def test_scrub_removes_outbound_keys_case_insensitively_and_keeps_llm_keys():
    env = {"ALPACA_API_KEY": "a", "alpaca_secret_key": "s",
           "TELEGRAM_BOT_TOKEN": "t", "SMTP_PASSWORD": "p", "NTFY_URL": "n",
           "AGENT_WEBHOOK_URL": "w", "PUBLISH_TOKEN": "x", "WEB_TOKEN": "old",
           "OPENROUTER_API_KEY": "llm", "ANTHROPIC_API_KEY": "llm2", "PATH": "/bin"}
    removed = scrub_outbound_env(env)
    assert set(removed) == {"ALPACA_API_KEY", "alpaca_secret_key",
                            "TELEGRAM_BOT_TOKEN", "SMTP_PASSWORD", "NTFY_URL",
                            "AGENT_WEBHOOK_URL", "PUBLISH_TOKEN", "WEB_TOKEN"}
    assert env == {"OPENROUTER_API_KEY": "llm", "ANTHROPIC_API_KEY": "llm2",
                   "PATH": "/bin"}


@pytest.mark.parametrize("host,expected", [
    ("127.0.0.1", True), ("localhost", True), ("::1", True),
    ("0.0.0.0", False), ("192.168.1.5", False), ("my-box", False)])
def test_is_loopback(host, expected):
    assert is_loopback(host) is expected


def test_well_known_token_only_on_loopback():
    assert demo_token("127.0.0.1") == DEMO_TOKEN
    remote = demo_token("0.0.0.0")
    assert remote != DEMO_TOKEN and len(remote) >= 16


# -- DemoBroker / DemoData --


def test_demo_broker_account_adds_up():
    b = DemoBroker()
    positions = b.get_positions()
    assert {p.ticker for p in positions} == {"NVDA", "AAPL"}
    acct = b.get_account()
    assert acct.cash == DEMO_CASH
    assert acct.equity == DEMO_CASH + sum(p.market_value for p in positions)
    for p in positions:
        assert p.market_value == p.qty * DEMO_PRICES[p.ticker]
        assert p.unrealized_pl == p.market_value - p.qty * p.avg_entry_price


def test_demo_broker_simulates_fills_in_memory():
    b = DemoBroker()
    order = b.submit_order(OrderIntent(ticker="NVDA", side=OrderSide.BUY,
                                       notional=Decimal(2000), reason="t"))
    assert order.status == OrderStatus.FILLED
    assert order.filled_avg_price == DEMO_PRICES["NVDA"]
    assert order.filled_qty == (Decimal(2000) / DEMO_PRICES["NVDA"]).quantize(
        Decimal("0.0001"))
    assert b.get_order(order.id) == order
    assert b.get_orders(open_only=True) == []
    assert b.get_orders(open_only=False) == [order]
    # The fill moves this broker's own shares (tests/test_usability_bugs.py).
    assert next(p for p in b.get_positions() if p.ticker == "NVDA").qty == 40 + order.filled_qty


def test_demo_broker_refuses_unknown_tickers_and_orders():
    b = DemoBroker()
    with pytest.raises(BrokerError):
        b.submit_order(OrderIntent(ticker="TSLA", side=OrderSide.BUY,
                                   qty=Decimal(1), reason="t"))
    with pytest.raises(BrokerError):
        b.get_order("nope")


def test_demo_equity_history_ends_at_current_equity():
    b = DemoBroker()
    hist = b.get_equity_history(30)
    assert len(hist) == 31
    assert hist[-1][1] == b.get_account().equity
    assert [t for t, _ in hist] == sorted(t for t, _ in hist)
    assert len(b.get_equity_history(10_000)) == 201


def test_demo_data_is_offline_and_deterministic():
    d = DemoData()
    q = d.get_quote("nvda")
    assert q.ticker == "NVDA" and q.price == DEMO_PRICES["NVDA"]
    assert q.previous_close is not None
    with pytest.raises(LookupError):
        d.get_quote("TSLA")
    bars = d.get_bars("AAPL", days=20)
    assert len(bars) == 20
    assert [b.close for b in bars] == [b.close for b in d.get_bars("AAPL", days=20)]


# -- seed data --


@pytest.mark.parametrize("sid", sorted(STRATEGY_FILES))
def test_seed_strategies_are_valid(tmp_path, sid):
    path = tmp_path / f"{sid}.yaml"
    path.write_text(STRATEGY_FILES[sid])
    assert load_strategy(path).id == sid


def test_seed_demo_populates_every_page_source_and_is_idempotent(tmp_path):
    conn = connect(tmp_path / "demo.db")
    assert seed_demo(conn, tmp_path / "strategies", tmp_path / "memory") is True
    assert seed_demo(conn, tmp_path / "strategies", tmp_path / "memory") is False

    def count(sql):
        return conn.execute(sql).fetchone()[0]

    assert count("SELECT COUNT(*) FROM trades WHERE account='paper'") == 3
    assert count("SELECT COUNT(*) FROM pending_reviews WHERE status='pending'") == 2
    assert count("SELECT COUNT(*) FROM reports") == 1
    assert count("SELECT COUNT(*) FROM memory_log") == 4
    assert sorted(p.stem for p in (tmp_path / "strategies" / "paper").glob("*.yaml")) \
        == sorted(STRATEGY_FILES)
    assert (tmp_path / "memory" / "user_profile.md").exists()
    dismissed = conn.execute("SELECT value FROM app_state WHERE key = ?",
                             (SETUP_DISMISSED_KEY,)).fetchone()
    assert dismissed is not None


# -- the whole demo app --


@pytest.fixture
def demo(tmp_path, monkeypatch):
    """A demo started from a 'real install' directory whose .env and shell
    environment both carry live-looking credentials."""
    for key in OUTBOUND_ENV:
        monkeypatch.delenv(key.upper(), raising=False)
    monkeypatch.setenv("ALPACA_API_KEY", "real-key")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "real-bot")
    real = tmp_path / "real-install"
    real.mkdir()
    (real / ".env").write_text("ALPACA_API_KEY='real-key'\nWEB_TOKEN='real-token'\n")
    monkeypatch.chdir(real)  # restored at teardown, after prepare_demo's chdir
    workdir = tmp_path / "demo"
    app, token = cli.prepare_demo(workdir, "127.0.0.1")
    with TestClient(app) as client:
        client.post("/login", data={"token": token})
        yield client, real, workdir, token


def test_demo_never_touches_the_starting_directory(demo):
    _client, real, workdir, token = demo
    assert token == DEMO_TOKEN
    assert sorted(p.name for p in real.iterdir()) == [".env"]
    assert "real-token" in (real / ".env").read_text()
    assert (workdir / "allpath-trade.db").exists()
    assert (workdir / "strategies" / "paper" / "nvda-ai-infra.yaml").exists()


def test_demo_scrubs_outbound_credentials(demo):
    client, *_ = demo
    import os

    assert "ALPACA_API_KEY" not in os.environ
    assert "TELEGRAM_BOT_TOKEN" not in os.environ
    c = client.app.state.holder.get()
    assert c.settings.alpaca_api_key == ""
    assert c.settings.telegram_bot_token == ""
    assert c.broker.name == "demo"
    assert isinstance(c.data, DemoData)
    assert getattr(client.app.state, "telegram_thread", None) is None
    assert getattr(client.app.state, "scheduler", None) is None


@pytest.mark.parametrize("path,needle", [
    ("/dashboard", "NVDA"),
    ("/", "Desk"),
    ("/strategies", "AI infrastructure core position"),
    ("/reviews", "Agent recommends"),
    ("/reports", "one confirm order"),
    ("/memory", "long-term investor"),
])
def test_demo_pages_render_the_sample_data(demo, path, needle):
    client, *_ = demo
    r = client.get(path, follow_redirects=False)
    assert r.status_code == 200, (path, r.status_code, r.headers.get("location"))
    assert needle in r.text
    assert_english_only(r.text)


def test_demo_rerun_on_same_dir_keeps_token_and_does_not_reseed(tmp_path, monkeypatch):
    for key in OUTBOUND_ENV:
        monkeypatch.delenv(key.upper(), raising=False)
    monkeypatch.chdir(tmp_path)
    workdir = tmp_path / "demo"
    _, first = cli.prepare_demo(workdir, "0.0.0.0")
    _, second = cli.prepare_demo(workdir, "0.0.0.0")
    assert first == second != DEMO_TOKEN
    conn = connect(workdir / "allpath-trade.db")
    assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 3


def test_main_dispatches_demo_before_reading_the_local_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # An .env that every other command would reject with exit 2.
    (tmp_path / ".env").write_text("SENTINEL_INTERVAL_MINUTES=0\n")
    seen = {}

    def fake(workdir, host, port, *, open_browser):
        seen.update(workdir=workdir, host=host, port=port, open_browser=open_browser)
        return 0

    monkeypatch.setattr(cli, "cmd_demo", fake)
    assert cli.main(["demo", "--port", "8799"]) == 0
    assert seen == {"workdir": None, "host": "127.0.0.1", "port": 8799,
                    "open_browser": True}
    assert cli.main(["demo", "--no-browser"]) == 0
    assert seen["open_browser"] is False
    assert cli.main(["status"]) == 2  # sanity: the .env really is invalid


def test_approving_demo_reviews_fills_in_the_sandbox(demo):
    client, real, workdir, _ = demo
    c = client.app.state.holder.get()
    pending = {r["kind"]: r["id"] for r in c.queue.list()}
    assert set(pending) == {"order", "strategy_revision"}

    result = c.queue.approve(pending["order"])
    assert result.order is not None and result.order.status == OrderStatus.FILLED
    assert result.order.id.startswith("demo-")
    row = c.journal.recent(limit=1)[0]
    assert row["ticker"] == "NVDA" and row["status"] == "filled"

    c.queue.approve(pending["strategy_revision"])
    text = (workdir / "strategies" / "paper" / "aapl-services.yaml").read_text()
    assert "price < 245" in text
    assert sorted(p.name for p in real.iterdir()) == [".env"]


def test_demo_banner_replaces_the_setup_banner(demo):
    client, *_ = demo
    html = client.get("/strategies").text
    assert "Demo mode" in html
    assert "Setup is not finished" not in html


def _run_demo(tmp_path, monkeypatch, capsys, host, **kw):
    for key in OUTBOUND_ENV:
        monkeypatch.delenv(key.upper(), raising=False)
    monkeypatch.chdir(tmp_path)
    got = {}
    assert cli.cmd_demo(str(tmp_path / "demo"), host, 8797, open_browser=False,
                        run=lambda app, **k: got.update(app=app, **k), **kw) == 0
    return got, capsys.readouterr().out


def test_demo_link_signs_the_visitor_in_once(tmp_path, monkeypatch, capsys):
    import re

    got, out = _run_demo(tmp_path, monkeypatch, capsys, "127.0.0.1")
    link = re.search(r"http://localhost:(\d+)(/welcome\?k=\S+)", out)
    assert link and int(link[1]) == got["port"]
    base = f"http://localhost:{got['port']}"
    with TestClient(got["app"], base_url=base, client=("127.0.0.1", 5000)) as client:
        r = client.get(link[2], follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (303, "/")
        assert client.get("/", follow_redirects=False).status_code == 200
        client.cookies.clear()
        r = client.get(link[2], follow_redirects=False)
        assert r.headers["location"] == "/login?link=used"


def test_demo_reachable_from_other_machines_offers_no_link(tmp_path, monkeypatch, capsys):
    got, out = _run_demo(tmp_path, monkeypatch, capsys, "0.0.0.0")
    assert "/welcome" not in out
    assert getattr(got["app"].state, "start_ticket", None) is None
    token = out.split("sign in with: ")[1].split()[0]
    with TestClient(got["app"]) as client:
        assert token not in client.get("/login").text


def test_demo_sign_in_page_names_its_token_and_a_real_one_does_not(demo):
    client, *_ = demo
    client.cookies.clear()
    html = client.get("/login").text
    assert "The access token is <code>demo</code>" in html
    r = client.post("/login", data={"token": "wrong"})
    assert r.status_code == 401
    assert "The access token is <code>demo</code>" in r.text and "WEB_TOKEN=" not in r.text
    client.app.state.demo_token = None
    html = client.get("/login").text
    assert "<code>demo</code>" not in html and "WEB_TOKEN=" in html


@pytest.mark.parametrize("ticker", sorted(DEMO_PRICES))
def test_sample_prices_end_at_the_quote_and_do_not_depend_on_the_range(ticker):
    data = DemoData()
    quote = data.get_quote(ticker)
    long, short = data.get_bars(ticker, days=365), data.get_bars(ticker, days=30)
    assert (len(long), len(short)) == (365, 30)
    assert [b.close for b in long[-30:]] == [b.close for b in short]
    assert long[-1].close == float(quote.price)
    assert long[-2].close == float(quote.previous_close)
    assert all(b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high for b in long)


def test_seeded_fills_sit_on_the_sample_price_line(demo):
    client, *_ = demo
    for ticker, count in (("NVDA", 2), ("AAPL", 1)):
        body = client.get(f"/api/v1/chart/{ticker}?days=180").json()
        closes = {b["t"][:10]: b["c"] for b in body["bars"]}
        assert len(body["fills"]) == count
        for fill in body["fills"]:
            assert closes[fill["t"][:10]] == fill["price"]


def test_a_reused_demo_folder_never_shows_its_token_to_other_machines(tmp_path, monkeypatch):
    for key in OUTBOUND_ENV:
        monkeypatch.delenv(key.upper(), raising=False)
    monkeypatch.chdir(tmp_path)
    cli.prepare_demo(tmp_path / "demo", "127.0.0.1")
    app, token = cli.prepare_demo(tmp_path / "demo", "0.0.0.0")
    assert token == DEMO_TOKEN  # kept from the first run
    with TestClient(app) as client:
        assert "<code>demo</code>" not in client.get("/login").text
        assert "<code>demo</code>" not in client.post("/login", data={"token": "x"}).text


def test_sample_prices_carry_new_yorks_date_in_the_evening():
    from datetime import UTC, datetime

    from allpath_trade.demo import _last_close

    evening = datetime(2026, 12, 24, 0, 23, tzinfo=UTC)  # 19:23 on Dec 23 in New York
    assert _last_close(evening) == datetime(2026, 12, 23, 20, tzinfo=UTC)
    assert _last_close(datetime(2026, 7, 2, 3, 59, tzinfo=UTC)).day == 1  # summer time
    assert _last_close(datetime(2026, 12, 23, 15, tzinfo=UTC)).day == 23
