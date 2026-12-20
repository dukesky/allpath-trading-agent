"""V2 track C: the practice account -- a simulated broker with virtual cash
in the `paper` slot, on when PRACTICE_MODE is set and only then."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from allpath_trade.app import build_components
from allpath_trade.broker.base import OrderIntent, OrderSide, OrderStatus
from allpath_trade.broker.practice import (
    PracticeBroker,
    parse_practice_cash,
    practice_db_path,
)
from allpath_trade.broker.unconfigured import UnconfiguredBroker
from allpath_trade.config import Settings
from allpath_trade.data.base import DataSource, Quote
from allpath_trade.web.app import create_app
from allpath_trade.web.setup_status import account_missing, setup_missing


class FakeData(DataSource):
    def __init__(self, prices: dict[str, Decimal] | None = None) -> None:
        self.prices = prices or {"ACME": Decimal(50)}

    def get_quote(self, ticker: str) -> Quote:
        if ticker not in self.prices:
            raise LookupError(ticker)
        return Quote(ticker=ticker, price=self.prices[ticker], as_of=datetime.now(UTC))

    def get_bars(self, ticker, days):
        return []


def _settings(tmp_path, **kwargs) -> Settings:
    return Settings(_env_file=None, db_path=tmp_path / "t.db",
                    strategies_dir=tmp_path / "strategies",
                    memory_dir=tmp_path / "memory", web_token="tok", **kwargs)


def test_practice_book_lives_in_its_own_file(tmp_path):
    assert practice_db_path(tmp_path / "allpath-trade.db") == tmp_path / "allpath-trade-practice.db"


def test_open_funds_once_and_fills_at_the_quote(tmp_path):
    broker = PracticeBroker.open(tmp_path / "t.db", FakeData(), Decimal(10000))
    assert broker.name == "practice" and broker.is_paper
    assert broker.get_account().cash == Decimal(10000)
    order = broker.submit_order(OrderIntent(ticker="ACME", side=OrderSide.BUY,
                                            notional=Decimal(1000), reason="test"))
    assert order.status == OrderStatus.FILLED and order.filled_avg_price == Decimal(50)
    account = broker.get_account()
    assert account.cash == Decimal(9000) and account.equity == Decimal(10000)
    # Opening it again (a settings save rebuilds the components) keeps the book.
    again = PracticeBroker.open(tmp_path / "t.db", FakeData(), Decimal(99999))
    assert again.get_account().cash == Decimal(9000)
    assert [p.ticker for p in again.get_positions()] == ["ACME"]


def test_reset_starts_over(tmp_path):
    broker = PracticeBroker.open(tmp_path / "t.db", FakeData(), Decimal(10000))
    assert broker.is_untouched()
    broker.submit_order(OrderIntent(ticker="ACME", side=OrderSide.BUY,
                                    qty=Decimal(2), reason="test"))
    assert not broker.is_untouched()
    broker.reset(Decimal(25000))
    assert broker.get_positions() == []
    assert broker.get_account().cash == Decimal(25000)


@pytest.mark.parametrize("raw, expected", [
    ("25000", Decimal("25000.00")), ("$10,000", Decimal("10000.00")),
    (" 100 ", Decimal("100.00"))])
def test_parse_practice_cash(raw, expected):
    assert parse_practice_cash(raw) == expected


@pytest.mark.parametrize("raw", ["", "lots", "50", "-5", "1e12", "NaN", "Infinity"])
def test_parse_practice_cash_refuses(raw):
    with pytest.raises(ValueError):
        parse_practice_cash(raw)


def test_practice_mode_off_builds_what_it_always_built(tmp_path):
    # The default: no keys -> the placeholder, never a practice book.
    c = build_components(_settings(tmp_path), data=FakeData())
    assert isinstance(c.broker, UnconfiguredBroker)
    assert not practice_db_path(tmp_path / "t.db").exists()
    assert setup_missing(_settings(tmp_path)) == ["LLM key", "Alpaca keys"]


def test_practice_mode_puts_the_practice_broker_in_the_paper_slot(tmp_path):
    settings = _settings(tmp_path, practice_mode=True,
                         practice_starting_cash=Decimal(25000))
    c = build_components(settings, data=FakeData())
    assert isinstance(c.broker, PracticeBroker)
    assert c.accounts["paper"].broker is c.broker
    assert c.broker.get_account().cash == Decimal(25000)
    # Shadow keeps its own ledger in the main database.
    assert c.accounts["shadow"].broker.name == "shadow"
    assert c.accounts["shadow"].broker.get_account().cash == Decimal(0)
    assert not account_missing(settings)
    assert setup_missing(settings) == ["LLM key"]


def test_practice_and_shadow_never_share_rows(tmp_path):
    c = build_components(_settings(tmp_path, practice_mode=True), data=FakeData())
    c.broker.submit_order(OrderIntent(ticker="ACME", side=OrderSide.BUY,
                                      qty=Decimal(1), reason="test"))
    assert c.accounts["shadow"].broker.get_positions() == []
    assert c.conn.execute("SELECT COUNT(*) FROM shadow_orders").fetchone()[0] == 0


def test_agent_prompt_says_practice_only_for_the_practice_broker(tmp_path):
    from allpath_trade.agent.context import _account_section

    practice = build_components(_settings(tmp_path, practice_mode=True), data=FakeData())
    assert "PRACTICE account" in _account_section("paper", practice.broker)
    assert "Alpaca paper sandbox" in _account_section("paper")
    assert "Alpaca paper sandbox" in _account_section("paper", UnconfiguredBroker())
    assert "LOCAL LEDGER" in _account_section("shadow", practice.accounts["shadow"].broker)


@pytest.fixture
def practice_client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = _settings(tmp_path, practice_mode=True, openrouter_api_key="k")

    def builder(s, b, c):
        return build_components(s, b, c, data=FakeData())

    with TestClient(create_app(settings, start_scheduler=False, builder=builder)) as client:
        client.post("/login", data={"token": "tok"})
        yield client


def test_every_page_labels_practice_money(practice_client):
    for path in ("/", "/dashboard", "/reviews", "/strategies", "/settings"):
        html = practice_client.get(path).text
        assert "Practice money" in html, path
        assert ">Practice<" in html, path
    assert "Practice equity" in practice_client.get("/dashboard").text


def test_portfolio_api_marks_practice(practice_client):
    body = practice_client.get("/api/v1/portfolio").json()
    assert body["practice"] is True
    assert body["equity"] == 100000.0
    # The shadow view of the same install is not practice money.
    assert "practice" not in practice_client.get("/api/v1/portfolio?account=shadow").json()


def test_cli_status_runs_on_the_practice_account(tmp_path, monkeypatch, capsys):
    from allpath_trade import cli

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text('PRACTICE_MODE="true"\nPRACTICE_STARTING_CASH="10000"\n')
    monkeypatch.setattr("allpath_trade.data.yf.YFinanceSource", FakeData)
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "[practice / paper]" in out and "10000" in out


# -- Settings -> Account: switching between practice and Alpaca paper --------


@pytest.fixture
def fresh_client(tmp_path, monkeypatch):
    """A fresh `serve`: settings come from `.env` (so a rebuild re-reads
    what the routes wrote), no broker override."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text('WEB_TOKEN="tok"\nOPENROUTER_API_KEY="k"\n')
    monkeypatch.setattr("allpath_trade.app.YFinanceSource", FakeData)
    from allpath_trade.config import SettingsStore

    with TestClient(create_app(SettingsStore().load(), start_scheduler=False)) as client:
        client.post("/login", data={"token": "tok"})
        client.post("/setup/skip")
        yield client


def test_settings_turns_the_practice_account_on_with_the_chosen_cash(fresh_client, tmp_path):
    assert "Not in use" in fresh_client.get("/settings").text
    r = fresh_client.post("/settings/account/practice", data={"practice_cash": "25,000"},
                          follow_redirects=False)
    assert r.status_code == 303 and "notice=" in r.headers["location"]
    env = dotenv_values(tmp_path / ".env")
    assert env["PRACTICE_MODE"] == "true" and env["PRACTICE_STARTING_CASH"] == "25000.00"
    assert fresh_client.get("/api/v1/portfolio").json()["cash"] == 25000.0
    page = fresh_client.get("/settings").text
    assert "In use." in page and "Practice money" in page


def test_settings_refuses_a_bad_practice_amount(fresh_client, tmp_path):
    r = fresh_client.post("/settings/account/practice", data={"practice_cash": "lots"},
                          follow_redirects=False)
    assert "error=" in r.headers["location"]
    assert "PRACTICE_MODE" not in (tmp_path / ".env").read_text()


def test_switching_to_alpaca_needs_saved_keys_and_keeps_the_practice_book(fresh_client, tmp_path):
    fresh_client.post("/settings/account/practice", data={"practice_cash": "10000"})
    r = fresh_client.post("/settings/account/alpaca", follow_redirects=False)
    assert "error=" in r.headers["location"]
    assert dotenv_values(tmp_path / ".env")["PRACTICE_MODE"] == "true"

    with (tmp_path / ".env").open("a") as fh:
        fh.write('ALPACA_API_KEY="a"\nALPACA_SECRET_KEY="s"\n')
    fresh_client.app.state.holder.rebuild()
    r = fresh_client.post("/settings/account/alpaca", follow_redirects=False)
    assert "notice=" in r.headers["location"]
    assert dotenv_values(tmp_path / ".env")["PRACTICE_MODE"] == "false"
    assert fresh_client.app.state.holder.get().broker.name == "alpaca"
    # Back again: the practice book is as it was left.
    fresh_client.post("/settings/account/practice", data={"practice_cash": "99999"})
    assert fresh_client.app.state.holder.get().broker.get_account().cash == Decimal(99999)


def test_reset_practice_account(fresh_client):
    fresh_client.post("/settings/account/practice", data={"practice_cash": "10000"})
    broker = fresh_client.app.state.holder.get().broker
    broker.submit_order(OrderIntent(ticker="ACME", side=OrderSide.BUY,
                                    qty=Decimal(3), reason="test"))
    fresh_client.post("/settings/account/practice-reset", data={"practice_cash": "5000"})
    broker = fresh_client.app.state.holder.get().broker
    assert broker.get_positions() == [] and broker.get_account().cash == Decimal(5000)


def test_reset_is_refused_when_practice_is_not_in_use(fresh_client):
    r = fresh_client.post("/settings/account/practice-reset", data={"practice_cash": "5000"},
                          follow_redirects=False)
    assert "error=" in r.headers["location"]


def test_practice_cash_stays_in_whole_cents(tmp_path):
    broker = PracticeBroker.open(tmp_path / "t.db", FakeData({"ACME": Decimal("359.80")}),
                                 Decimal(25000))
    broker.submit_order(OrderIntent(ticker="ACME", side=OrderSide.BUY,
                                    notional=Decimal(1000), reason="t"))
    cash = broker.get_account().cash
    assert cash == cash.quantize(Decimal("0.01")) and abs(cash - Decimal(24000)) < Decimal("0.02")


# Real-model walk 3: a practice buy at the current price showed +$73.29
# for the day at once (the day change counted from yesterday's close).

def test_practice_day_change_counts_todays_buys_from_their_price():
    from allpath_trade.broker.practice import day_change

    # 10 held from before (prev close 40), 5 bought today at 48; price 50.
    assert day_change(Decimal(15), Decimal(50), Decimal(40),
                      (Decimal(5), Decimal(240))) == Decimal(10) * 10 + Decimal(5) * 2
    # Bought today at the current price: no change for the day.
    assert day_change(Decimal(5), Decimal(50), Decimal(40),
                      (Decimal(5), Decimal(250))) == 0
    # Nothing bought today: the previous-close basis as before.
    assert day_change(Decimal(5), Decimal(50), Decimal(40), None) == Decimal(50)


def test_bought_today_reads_todays_fills_only(tmp_path):
    broker = PracticeBroker.open(tmp_path / "t.db", FakeData(), Decimal(10000))
    broker.submit_order(OrderIntent(ticker="ACME", side=OrderSide.BUY,
                                    notional=Decimal(1000), reason="test"))
    assert broker.bought_today() == {"ACME": (Decimal(20), Decimal(1000))}
    from datetime import timedelta

    assert broker.bought_today(datetime.now(UTC) + timedelta(days=2)) == {}


class _QuoteWithClose(FakeData):
    def get_quote(self, ticker: str) -> Quote:
        return Quote(ticker=ticker, price=self.prices[ticker], as_of=datetime.now(UTC),
                     previous_close=Decimal(45))


def test_portfolio_day_pl_is_zero_right_after_a_practice_buy(tmp_path):
    from allpath_trade.web.api.portfolio import portfolio_snapshot

    broker = PracticeBroker.open(tmp_path / "t.db", _QuoteWithClose(), Decimal(10000))
    broker.submit_order(OrderIntent(ticker="ACME", side=OrderSide.BUY,
                                    notional=Decimal(1000), reason="test"))

    class B:
        account = "paper"
        strategies = type("S", (), {"load_all": lambda self, **kw: []})()

    B.broker = broker

    class C:
        data = _QuoteWithClose()
        settings = Settings(_env_file=None)
        app_state = type("A", (), {"get": lambda self, k: None})()

    snap = portfolio_snapshot(C(), B(), use_cache=False)
    assert snap["day_pl"] == 0.0
    assert snap["positions"][0]["day_change"] == 0.0
