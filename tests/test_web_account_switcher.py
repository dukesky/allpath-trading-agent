"""Tests for shadow-dual-active Task 5: the web account switcher
(`web/account_ctx.py`, `base.html`) and the "every page shows only the
current account's data" isolation it exists to guarantee.

The interleaved fixture below seeds BOTH accounts with their own strategy,
trade, memory dossier, report, and pending review -- each carrying a unique,
grep-able marker token -- then asserts every account-aware page shows ONLY
the current cookie's account's tokens and never the other's, under both
cookie values. This is the adversarial "cross-account leakage" check the
plan's Task 5 test list calls for.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from allpath_trade.broker.base import Order, OrderIntent, OrderSide, OrderStatus
from allpath_trade.config import Settings
from allpath_trade.risk.gate import RiskDecision
from allpath_trade.web.account_ctx import ACCOUNT_COOKIE
from allpath_trade.web.app import create_app
from allpath_trade.web.routes import dashboard as dashboard_route
from tests.helpers import CONFIGURED_KEYS, assert_english_only
from tests.test_sentinel import FakeBroker
from tests.test_web_dashboard import FakeDataSource

PAPER_STRAT = """
name: "Paper Semis PAPRSTRATMARK"
status: active
position: {ticker: AAPL, target_weight: 15%}
rules:
  - {id: r1, type: hard, condition: "price < 100", action: "sell all"}
"""
SHADOW_STRAT = """
name: "Shadow Financials SHDWSTRATMARK"
status: active
position: {ticker: JPM, target_weight: 10%}
rules:
  - {id: r1, type: hard, condition: "price < 50", action: "sell all"}
"""


@pytest.fixture(autouse=True)
def _clear_caches():
    dashboard_route._quote_cache.clear()
    dashboard_route._equity_history_cache.clear()
    yield
    dashboard_route._quote_cache.clear()
    dashboard_route._equity_history_cache.clear()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    strategies_dir = tmp_path / "strategies"
    (strategies_dir / "paper").mkdir(parents=True)
    (strategies_dir / "shadow").mkdir(parents=True)
    (strategies_dir / "paper" / "paper-semis.yaml").write_text(PAPER_STRAT)
    (strategies_dir / "shadow" / "shadow-financials.yaml").write_text(SHADOW_STRAT)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=strategies_dir,
                        memory_dir=tmp_path / "memory", web_token="secret",
                        **CONFIGURED_KEYS)
    with TestClient(create_app(settings, broker=FakeBroker())) as c:
        monkeypatch.setattr(c.app.state.holder.get(), "data", FakeDataSource())
        c.post("/login", data={"token": "secret"})
        yield c


def _seed(client) -> None:
    """Writes one distinctly-markered trade, memory dossier entry, report,
    and pending review into EACH account's own bundle."""
    comp = client.app.state.holder.get()
    for account, marker in (("paper", "PAPR"), ("shadow", "SHDW")):
        b = comp.accounts[account]
        intent = OrderIntent(ticker="AAPL", side=OrderSide.BUY, qty=Decimal(1),
                             reason=f"{marker}TRADEMARK")
        order = Order(id=f"{marker}-o1", ticker="AAPL", side=OrderSide.BUY,
                     qty=Decimal(1), notional=None, status=OrderStatus.FILLED,
                     filled_qty=Decimal(1), filled_avg_price=Decimal(200),
                     submitted_at=datetime.now(UTC), filled_at=datetime.now(UTC))
        b.journal.record(intent, RiskDecision(approved=True), order)

        b.memory.apply("stock", "AAPL", "add", text=f"{marker}STOCKMARK dossier note")

        b.reports.add(date="2026-08-10", body=f"{marker}REPORTBODYMARK",
                      summary=f"{marker}REPORTSUMMARYMARK", conversation_id=None,
                      model="opus", tokens_used=10)

        b.queue.add(strategy_id="s1", rule_id="r1", ticker="AAPL", rule_type="soft",
                   condition=f"{marker}REVIEWMARK < 100", action="sell all",
                   snapshot={"price": "99"}, intent=None, source="sentinel")


def _get(client, path: str, account: str) -> str:
    client.cookies.set(ACCOUNT_COOKIE, account)
    return client.get(path).text


# --- switcher mechanics ------------------------------------------------------

def test_default_account_with_no_cookie_is_paper(client):
    # No account cookie has been set anywhere in this fixture yet -- the
    # very first request is the "fresh browser" case.
    body = client.get("/").text
    assert 'class="acct-paper on"' in body
    assert 'class="acct-shadow on"' not in body


def test_switch_sets_cookie_and_redirects_to_referer(client):
    r = client.post("/account/switch", data={"account": "shadow"},
                    headers={"referer": "http://testserver/strategies"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/strategies"
    assert r.cookies.get(ACCOUNT_COOKIE) == "shadow"


def test_switch_cookie_is_httponly_and_samesite_lax(client):
    # V2 Track A: Lax, matching the session cookie (deep links).
    r = client.post("/account/switch", data={"account": "shadow"},
                    follow_redirects=False)
    set_cookie = r.headers["set-cookie"]
    assert "HttpOnly" in set_cookie
    assert "samesite=lax" in set_cookie.lower()


def test_switch_with_no_referer_redirects_to_dashboard(client):
    r = client.post("/account/switch", data={"account": "paper"},
                    follow_redirects=False)
    assert r.headers["location"] == "/"


def test_switch_with_cross_origin_referer_redirects_to_dashboard_not_the_foreign_url(client):
    r = client.post("/account/switch", data={"account": "paper"},
                    headers={"referer": "https://evil.example.com/steal"},
                    follow_redirects=False)
    assert r.headers["location"] == "/"


def test_switch_with_same_origin_double_slash_referer_path_redirects_to_dashboard(client):
    # shadow-dual-active T5 review Minor: `http://testserver//evil.example/x`
    # passes the same-origin (scheme, netloc) check just above -- urlparse
    # stops the netloc at the first single `/`, so `netloc == "testserver"`
    # here -- but its PATH, `//evil.example/x`, is itself protocol-relative.
    # Handed back as a `Location` header unmodified, a browser interprets a
    # leading `//` as "same scheme, different host" and follows it off this
    # app entirely, defeating the same-origin check's whole purpose.
    r = client.post("/account/switch", data={"account": "paper"},
                    headers={"referer": "http://testserver//evil.example/steal"},
                    follow_redirects=False)
    assert r.headers["location"] == "/"


def test_switch_with_invalid_account_value_falls_back_to_paper(client):
    r = client.post("/account/switch", data={"account": "admin"},
                    follow_redirects=False)
    assert r.cookies.get(ACCOUNT_COOKIE) == "paper"


def test_garbled_account_cookie_reads_as_paper(client):
    client.cookies.set(ACCOUNT_COOKIE, "not-a-real-account")
    body = client.get("/").text
    assert 'class="acct-paper on"' in body
    assert 'class="acct-shadow on"' not in body


def test_switcher_visible_on_every_page(client):
    # V2 Track A: the Desk and the timeline joined the list; the switcher
    # form now carries the V2 class too.
    for path in ("/", "/dashboard", "/timeline", "/chat", "/reviews", "/strategies",
                 "/memory", "/reports", "/settings"):
        body = client.get(path).text
        assert 'class="v-acct account-switcher"' in body, path


# --- per-page cross-account isolation ---------------------------------------

def test_dashboard_shows_only_current_account_strategy(client):
    body = _get(client, "/dashboard", "paper")
    assert "PAPRSTRATMARK" in body
    assert "SHDWSTRATMARK" not in body

    body = _get(client, "/dashboard", "shadow")
    assert "SHDWSTRATMARK" in body
    assert "PAPRSTRATMARK" not in body


def test_dashboard_shows_only_current_account_trades(client):
    _seed(client)
    body = _get(client, "/dashboard", "paper")
    assert "PAPRTRADEMARK" in body
    assert "SHDWTRADEMARK" not in body

    body = _get(client, "/dashboard", "shadow")
    assert "SHDWTRADEMARK" in body
    assert "PAPRTRADEMARK" not in body


def test_strategies_page_shows_only_current_account_strategy(client):
    body = _get(client, "/strategies", "paper")
    assert "PAPRSTRATMARK" in body
    assert "SHDWSTRATMARK" not in body

    body = _get(client, "/strategies", "shadow")
    assert "SHDWSTRATMARK" in body
    assert "PAPRSTRATMARK" not in body


def test_memory_page_shows_only_current_account_dossier(client):
    _seed(client)
    body = _get(client, "/memory?tab=stock", "paper")
    assert "PAPRSTOCKMARK" in body
    assert "SHDWSTOCKMARK" not in body

    body = _get(client, "/memory?tab=stock", "shadow")
    assert "SHDWSTOCKMARK" in body
    assert "PAPRSTOCKMARK" not in body


def test_memory_changes_tab_shows_only_current_account_edits(client):
    # T6 review C1: `memory_log` had no account column, so the Changes tab
    # rendered the other account's note text (the `after` column carries
    # the full note body) to whichever account was being viewed.
    _seed(client)
    body = _get(client, "/memory?tab=changes", "paper")
    assert "PAPRSTOCKMARK" in body
    assert "SHDWSTOCKMARK" not in body

    body = _get(client, "/memory?tab=changes", "shadow")
    assert "SHDWSTOCKMARK" in body
    assert "PAPRSTOCKMARK" not in body


def test_reports_page_shows_only_current_account_report(client):
    _seed(client)
    body = _get(client, "/reports", "paper")
    assert "PAPRREPORTSUMMARYMARK" in body
    assert "SHDWREPORTSUMMARYMARK" not in body

    body = _get(client, "/reports", "shadow")
    assert "SHDWREPORTSUMMARYMARK" in body
    assert "PAPRREPORTSUMMARYMARK" not in body

    body = _get(client, "/reports/2026-08-10", "paper")
    assert "PAPRREPORTBODYMARK" in body
    assert "SHDWREPORTBODYMARK" not in body


def test_reviews_page_shows_only_current_account_pending_row(client):
    _seed(client)
    body = _get(client, "/reviews", "paper")
    assert "PAPRREVIEWMARK" in body
    assert "SHDWREVIEWMARK" not in body

    body = _get(client, "/reviews", "shadow")
    assert "SHDWREVIEWMARK" in body
    assert "PAPRREVIEWMARK" not in body


def test_other_account_pending_dot_shows_on_the_switcher(client):
    _seed(client)
    # Both accounts have exactly one pending row each -- viewed from paper,
    # the switcher's shadow button should carry the "other account has
    # pending" dot (and vice versa).
    body = _get(client, "/", "paper")
    assert '<span class="dot"></span>' in body.split("acct-shadow")[1].split("</button>")[0]

    body = _get(client, "/", "shadow")
    assert '<span class="dot"></span>' in body.split("acct-paper")[1].split("</button>")[0]


def test_pending_badge_counts_only_current_account(client):
    _seed(client)
    # V2 Track A: the count rides the Desk nav item (Pending lives there).
    body = _get(client, "/", "paper")
    assert '<span class="count" data-pending-count title="1 need your action">1</span>' in body


def test_account_chip_next_to_page_heading_reflects_current_account(client):
    body = _get(client, "/strategies", "shadow")
    assert 'class="chip account-chip chip-shadow"' in body
    assert ">Shadow<" in body


# --- English-only on the new/changed surfaces --------------------------------

def test_switcher_and_chips_are_english_only(client):
    _seed(client)
    for path in ("/", "/chat", "/reviews", "/strategies", "/memory", "/reports", "/settings"):
        assert_english_only(_get(client, path, "shadow"))
