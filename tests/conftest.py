"""Shared fixtures. V2 Track A: the keyless demo app, signed in (`demo_client`), or not (`anon_demo`)."""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from allpath_trade import cli
from allpath_trade.config import Settings


@pytest.fixture(autouse=True)
def _no_settings_from_the_shell(monkeypatch):
    """V2 track C: `Settings(_env_file=None, ...)` still reads the process
    environment, so a provider key exported in the developer's shell (say
    OPENAI_API_KEY) used to change what "nothing configured" meant and fail
    tests such as tests/test_setup_status.py. Every test starts with no
    Settings field set from the environment; a test that wants one sets it
    with `monkeypatch.setenv` as before."""
    fields = set(Settings.model_fields)
    for name in list(os.environ):
        if name.lower() in fields:
            monkeypatch.delenv(name, raising=False)


_KEYS = ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ALPACA_API_KEY",
         "ALPACA_SECRET_KEY", "TELEGRAM_BOT_TOKEN", "SMTP_HOST", "NTFY_TOPIC")


def _demo(tmp_path, monkeypatch, login=True):
    for key in _KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    app, token = cli.prepare_demo(tmp_path / "demo", "127.0.0.1")
    client = TestClient(app)
    if login:
        client.post("/login", data={"token": token})
    return client, token


@pytest.fixture
def demo_client(tmp_path, monkeypatch):
    client, _token = _demo(tmp_path, monkeypatch)
    with client:
        yield client


@pytest.fixture
def anon_demo(tmp_path, monkeypatch):
    client, token = _demo(tmp_path, monkeypatch, login=False)
    with client:
        yield client, token


@pytest.fixture(autouse=True)
def _no_alpaca_key_check(monkeypatch):
    """The wizard's step 2 reads the Alpaca account before saving keys
    (web/routes/setup.py::check_alpaca_keys). No test may reach the network:
    the check passes unless a test replaces it."""
    from allpath_trade.web.routes import setup as setup_route

    monkeypatch.setattr(setup_route, "check_alpaca_keys", lambda key, secret, paper: None)


@pytest.fixture(autouse=True)
def _fresh_market_caches():
    """The web layer keeps prices for a minute or so, by ticker, for the
    whole process. One test's AAPL must not be the next test's."""
    from allpath_trade.web.api import market, portfolio
    from allpath_trade.web.routes import dashboard

    for cache in (market._bars_cache, portfolio._snapshot_cache, dashboard._quote_cache):
        cache.clear()
