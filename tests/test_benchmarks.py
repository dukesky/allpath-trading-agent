"""Dashboard index comparison: the normalization math (web/benchmarks.py),
`GET /api/v1/portfolio/benchmarks` for each account type with fake data
sources, fail-soft, symbol validation, caching, and the dashboard page
staying exactly as before while no comparison is switched on."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from allpath_trade.broker.shadow import ShadowLedger
from allpath_trade.config import Settings
from allpath_trade.data.base import Bar, DataSource, Quote
from allpath_trade.web import benchmarks as bm
from allpath_trade.web.account_ctx import bundle_for
from allpath_trade.web.api import benchmarks as api_bm
from allpath_trade.web.charts import equity_svg
from allpath_trade.web.routes import dashboard as dashboard_route
from tests.helpers import CONFIGURED_KEYS, assert_english_only
from tests.test_sentinel import FakeBroker


@pytest.fixture(autouse=True)
def _clear_caches():
    for cache in (api_bm._closes_cache, dashboard_route._equity_history_cache,
                  dashboard_route._quote_cache):
        cache.clear()
    yield
    for cache in (api_bm._closes_cache, dashboard_route._equity_history_cache,
                  dashboard_route._quote_cache):
        cache.clear()


def _et_close(d: date) -> datetime:
    """A point stamped like Alpaca/Yahoo daily data: midnight New York."""
    return datetime(d.year, d.month, d.day, 5, 0, tzinfo=UTC)


def _acct(pairs):
    return [(_et_close(d), Decimal(str(v))) for d, v in pairs]


D = date(2026, 3, 2)  # a Monday


def _days(*offsets):
    return [D + timedelta(days=o) for o in offsets]


# -- normalization math -----------------------------------------------------


def test_all_lines_start_at_zero_and_points_difference():
    days = _days(0, 1, 2)
    acct = _acct(zip(days, [1000, 1050, 1100], strict=True))
    closes = {"SPY": list(zip(days, [500.0, 505.0, 510.0], strict=True))}
    r = bm.compare(acct, closes)
    assert r["start"] == "2026-03-02" and r["end"] == "2026-03-04"
    assert [p["pct"] for p in r["account"]["points"]] == [0.0, 5.0, 10.0]
    spy = r["benchmarks"][0]
    assert spy["status"] == "ok" and spy["label"] == "S&P 500 (SPY)"
    assert [p["pct"] for p in spy["points"]] == [0.0, 1.0, 2.0]
    assert spy["change_pct"] == 2.0
    assert spy["diff_pts"] == 8.0  # +10% vs +2%: 8 percentage points ahead
    assert not spy["starts_late"] and spy["from"] == "2026-03-02"


def test_day_zero_on_a_holiday_uses_the_last_close_before_it():
    # The account has a point on Saturday; the fund's last close was Friday.
    sat = D + timedelta(days=5)
    acct = _acct([(sat, 100), (sat + timedelta(days=2), 90)])
    closes = {"QQQ": [(D + timedelta(days=4), 200.0), (sat + timedelta(days=2), 210.0)]}
    q = bm.compare(acct, closes)["benchmarks"][0]
    assert q["points"][0] == {"date": sat.isoformat(), "pct": 0.0}
    assert q["change_pct"] == 5.0
    assert q["diff_pts"] == -15.0  # -10% vs +5%


def test_missing_days_are_forward_filled_on_the_accounts_dates():
    days = _days(0, 1, 2, 3)
    acct = _acct(zip(days, [100, 101, 102, 103], strict=True))
    closes = {"SPY": [(days[0], 50.0), (days[2], 55.0)]}  # no bar on day 1 or 3
    pts = bm.compare(acct, closes)["benchmarks"][0]["points"]
    assert [p["date"] for p in pts] == [d.isoformat() for d in days]
    assert [p["pct"] for p in pts] == [0.0, 0.0, 10.0, 10.0]


def test_symbol_with_shorter_history_starts_late_and_compares_the_same_window():
    days = _days(0, 1, 2, 3)
    acct = _acct(zip(days, [100, 110, 121, 133.1], strict=True))
    closes = {"NEWCO": [(days[2], 10.0), (days[3], 11.0)]}
    b = bm.compare(acct, closes)["benchmarks"][0]
    assert b["status"] == "ok" and b["starts_late"] and b["from"] == days[2].isoformat()
    assert [p["pct"] for p in b["points"]] == [0.0, 10.0]
    # The account's change over the same two days is +10%, so the gap is 0.
    assert b["account_change_pct"] == pytest.approx(10.0)
    assert b["diff_pts"] == pytest.approx(0.0)


def test_unavailable_unknown_and_no_overlap():
    days = _days(0, 1)
    acct = _acct(zip(days, [100, 101], strict=True))
    r = bm.compare(acct, {"SPY": None, "ZZZZ": [], "OLD": [(D - timedelta(days=30), 5.0)],
                          "LATE": [(days[1], 5.0)]})
    status = {b["symbol"]: b["status"] for b in r["benchmarks"]}
    assert status == {"SPY": "unavailable", "ZZZZ": "unknown", "OLD": "no_overlap",
                      "LATE": "no_overlap"}
    assert all(b["points"] == [] and b["diff_pts"] is None for b in r["benchmarks"])


def test_too_little_account_history():
    r = bm.compare(_acct([(D, 100)]), {"SPY": [(D, 1.0)]})
    assert r["start"] is None and r["account"]["points"] == []
    assert r["benchmarks"][0]["status"] == "no_account_history"


def test_one_point_per_day_and_bad_values_dropped():
    pts = [(_et_close(D), Decimal(100)), (_et_close(D) + timedelta(hours=10), Decimal(102)),
           (_et_close(D + timedelta(days=1)), Decimal(0)),
           (_et_close(D + timedelta(days=2)), Decimal(105))]
    assert bm.daily_series(pts) == [(D, 102.0), (D + timedelta(days=2), 105.0)]


def test_point_date_reads_date_only_rows_as_their_own_day():
    # The shadow ledger's rows are midnight UTC: that IS the day, not the
    # evening before in New York.
    assert bm.point_date(datetime(2026, 3, 2, tzinfo=UTC)) == date(2026, 3, 2)
    # Yahoo/Alpaca stamps (midnight New York) and the demo's 20:00 UTC.
    assert bm.point_date(datetime(2026, 3, 2, 5, 0, tzinfo=UTC)) == date(2026, 3, 2)
    assert bm.point_date(datetime(2026, 3, 2, 20, 0, tzinfo=UTC)) == date(2026, 3, 2)


@pytest.mark.parametrize("raw, expected", [
    (None, ["SPY", "QQQ"]), ("", []), (" spy, qqq ,SPY,", ["SPY", "QQQ"]),
    ("brk.b,BF-B", ["BRK.B", "BF-B"]), ("a,b,c,d", ["A", "B", "C", "D"])])
def test_parse_symbols(raw, expected):
    assert bm.parse_symbols(raw) == expected


@pytest.mark.parametrize("raw", ["$$", "SPY;DROP", "1ABC", "TOOLONGTICKER", "<b>",
                                 "a,b,c,d,e"])
def test_parse_symbols_refuses(raw):
    with pytest.raises(bm.SymbolError):
        bm.parse_symbols(raw)


# -- the endpoint, demo -----------------------------------------------------


def test_demo_endpoint_uses_the_offline_sample_series(demo_client):
    r = demo_client.get("/api/v1/portfolio/benchmarks?range=1m")
    assert r.status_code == 200
    d = r.json()
    assert d["account"] == "paper" and d["symbols"] == ["SPY", "QQQ"]
    assert [b["status"] for b in d["benchmarks"]] == ["ok", "ok"]
    assert d["account_line"]["points"][0]["pct"] == 0.0
    for b in d["benchmarks"]:
        assert b["points"][0] == {"date": d["start"], "pct": 0.0}
        assert b["diff_pts"] == pytest.approx(d["account_line"]["change_pct"] - b["change_pct"],
                                              abs=1e-3)
    assert d["cash_flows"]["status"] == "none"
    assert any("not advice" in n for n in d["notes"])
    assert "Sample daily closes" in d["price_basis"]
    assert_english_only(r.text)
    # Deterministic: the same numbers twice.
    api_bm._closes_cache.clear()
    again = demo_client.get("/api/v1/portfolio/benchmarks?range=1m").json()
    assert again["benchmarks"] == d["benchmarks"]


def test_demo_endpoint_sample_stock_and_unknown_ticker(demo_client):
    d = demo_client.get("/api/v1/portfolio/benchmarks?symbols=nvda,ZZZZ").json()
    status = {b["symbol"]: b["status"] for b in d["benchmarks"]}
    assert status == {"NVDA": "ok", "ZZZZ": "unknown"}


@pytest.mark.parametrize("query", ["symbols=$$", "symbols=A,B,C,D,E", "range=5y",
                                   "account=evil"])
def test_endpoint_rejects_bad_input(demo_client, query):
    assert demo_client.get(f"/api/v1/portfolio/benchmarks?{query}").status_code == 400


def test_endpoint_with_no_symbols_returns_the_account_line_only(demo_client):
    d = demo_client.get("/api/v1/portfolio/benchmarks?symbols=").json()
    assert d["benchmarks"] == [] and d["account_line"]["points"]
    assert d["message"] == ""


def test_endpoint_needs_sign_in(anon_demo):
    client, _token = anon_demo
    assert client.get("/api/v1/portfolio/benchmarks", follow_redirects=False).status_code == 401


# -- the endpoint, real-install shapes with fake data sources --------------


class BarsData(DataSource):
    """Daily bars from a fixed table; records every get_bars call."""

    closes_include_dividends = True

    def __init__(self, table: dict[str, list[tuple[date, float]]]):
        self.table = table
        self.calls: list[str] = []
        self.fail = False

    def get_quote(self, ticker):
        return Quote(ticker=ticker, price=Decimal(1), as_of=datetime.now(UTC))

    def get_bars(self, ticker, days=365):
        self.calls.append(ticker)
        if self.fail:
            raise RuntimeError("rate limited")
        return [Bar(ts=_et_close(d), open=c, high=c, low=c, close=c, volume=1)
                for d, c in self.table.get(ticker, [])]


def _recent(n):
    today = datetime.now(UTC).date()
    return [today - timedelta(days=n - 1 - i) for i in range(n)]


class HistoryBroker(FakeBroker):
    name = "alpaca-like"

    def __init__(self, values):
        super().__init__()
        self.values = values

    def get_equity_history(self, days):
        return [(_et_close(d), Decimal(str(v)))
                for d, v in zip(_recent(len(self.values)), self.values, strict=True)]


def _client(tmp_path, monkeypatch, broker, **kw):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "strategies").mkdir(exist_ok=True)
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="secret",
                        **{**CONFIGURED_KEYS, **kw})
    from allpath_trade.web.app import create_app
    return TestClient(create_app(settings, broker=broker))


def _table():
    days = _recent(5)
    return {"SPY": list(zip(days, [100, 101, 102, 103, 104], strict=True)),
            "QQQ": list(zip(days, [200, 198, 196, 194, 192], strict=True))}


def test_broker_account_endpoint(tmp_path, monkeypatch):
    data = BarsData(_table())
    with _client(tmp_path, monkeypatch, HistoryBroker([1000, 1010, 1020, 1030, 1050])) as c:
        monkeypatch.setattr(c.app.state.holder.get(), "data", data)
        c.post("/login", data={"token": "secret"})
        d = c.get("/api/v1/portfolio/benchmarks?range=1w&account=paper").json()
    assert d["account_line"]["change_pct"] == pytest.approx(5.0)
    spy, qqq = d["benchmarks"]
    assert spy["change_pct"] == pytest.approx(4.0) and spy["diff_pts"] == pytest.approx(1.0)
    assert qqq["change_pct"] == pytest.approx(-4.0) and qqq["diff_pts"] == pytest.approx(9.0)
    assert d["dividends_included"] is True and "dividends included" in d["price_basis"]
    # A broker's history does not say whether money moved in or out.
    assert d["cash_flows"]["status"] == "unknown"
    assert any("Deposits or withdrawals" in n for n in d["notes"])


def test_fail_soft_and_failure_is_cached_briefly(tmp_path, monkeypatch):
    data = BarsData(_table())
    data.fail = True
    with _client(tmp_path, monkeypatch, HistoryBroker([1000, 1010, 1020, 1030, 1050])) as c:
        monkeypatch.setattr(c.app.state.holder.get(), "data", data)
        c.post("/login", data={"token": "secret"})
        r = c.get("/api/v1/portfolio/benchmarks?range=1w")
        assert r.status_code == 200
        d = r.json()
        assert [b["status"] for b in d["benchmarks"]] == ["unavailable", "unavailable"]
        assert d["available"] is False
        assert d["message"] == "Comparison data is not available right now."
        assert d["account_line"]["points"]  # the account's own line still comes back
        calls = len(data.calls)
        c.get("/api/v1/portfolio/benchmarks?range=1w")
        assert len(data.calls) == calls  # the failure is cached, not retried per load


def test_closes_are_cached_across_ranges(tmp_path, monkeypatch):
    data = BarsData(_table())
    with _client(tmp_path, monkeypatch, HistoryBroker([1000, 1010, 1020, 1030, 1050])) as c:
        monkeypatch.setattr(c.app.state.holder.get(), "data", data)
        c.post("/login", data={"token": "secret"})
        for rng in ("1w", "1m", "ytd", "1y", "1w"):
            assert c.get(f"/api/v1/portfolio/benchmarks?range={rng}").status_code == 200
    assert sorted(data.calls) == ["QQQ", "SPY"]  # one fetch per ticker, not per range


def test_fetch_budget_marks_the_rest_unavailable(monkeypatch):
    data = BarsData(_table())
    assert api_bm.cached_closes(data, "SPY", deadline=0.0) is None
    assert data.calls == []


def test_shadow_account_detects_hand_edits(tmp_path, monkeypatch):
    data = BarsData(_table())
    with _client(tmp_path, monkeypatch, FakeBroker()) as c:
        holder = c.app.state.holder.get()
        monkeypatch.setattr(holder, "data", data)
        c.post("/login", data={"token": "secret"})
        ledger = bundle_for(holder, "shadow").broker
        assert isinstance(ledger, ShadowLedger)
        for d, v in zip(_recent(5), [1000, 1000, 1100, 1100, 1120], strict=True):
            ledger._conn.execute(
                "INSERT INTO shadow_equity_daily (date, equity, cash) VALUES (?, ?, ?)",
                (d.isoformat(), str(v), "0"))
        d = c.get("/api/v1/portfolio/benchmarks?range=1w&account=shadow").json()
        assert d["account"] == "shadow" and d["cash_flows"]["status"] == "none"
        assert d["account_line"]["change_pct"] == pytest.approx(12.0)
        assert d["start"] == _recent(5)[0].isoformat()  # date-only rows keep their own day
        ledger.set_cash(Decimal(500))
        dashboard_route._equity_history_cache.clear()
        d = c.get("/api/v1/portfolio/benchmarks?range=1w&account=shadow").json()
        assert d["cash_flows"] == {"status": "found", "count": 1}
        assert any("changed by hand" in n for n in d["notes"])


def test_practice_account_endpoint(tmp_path, monkeypatch):
    data = BarsData(_table())
    with _client(tmp_path, monkeypatch, None, practice_mode=True,
                 alpaca_api_key="", alpaca_secret_key="") as c:
        holder = c.app.state.holder.get()
        monkeypatch.setattr(holder, "data", data)
        c.post("/login", data={"token": "secret"})
        practice = bundle_for(holder, "paper").broker
        assert practice.name == "practice"
        # Opening the practice account just now wrote its funding row; this
        # test's history is backdated, so move that row before the range.
        practice._conn.execute("UPDATE shadow_orders SET ts = '2000-01-01T00:00:00+00:00'"
                               " WHERE side = 'adjust'")
        for d, v in zip(_recent(5), [100000, 99000, 98000, 99500, 101000], strict=True):
            practice._conn.execute(
                "INSERT OR REPLACE INTO shadow_equity_daily (date, equity, cash) VALUES (?, ?, ?)",
                (d.isoformat(), str(v), "0"))
        d = c.get("/api/v1/portfolio/benchmarks?range=1w&account=paper").json()
    assert d["account_line"]["change_pct"] == pytest.approx(1.0)
    assert [b["status"] for b in d["benchmarks"]] == ["ok", "ok"]
    assert d["cash_flows"]["status"] == "none"


# -- the page ---------------------------------------------------------------


def test_dashboard_without_a_comparison_is_unchanged(tmp_path, monkeypatch):
    data = BarsData(_table())
    broker = HistoryBroker([1000, 1010, 1020, 1030, 1050])
    with _client(tmp_path, monkeypatch, broker) as c:
        monkeypatch.setattr(c.app.state.holder.get(), "data", data)
        c.post("/login", data={"token": "secret"})
        body = c.get("/dashboard?range=1w").text
    # The chart is the same server-drawn dollar chart as before, and the
    # headline is the same dollar line.
    history = broker.get_equity_history(7)
    assert equity_svg(history, up=True) in body
    assert "+$9,000.00 (+900.00%)" in body  # live equity 10,000 vs first point 1,000
    # Nothing was fetched for a comparison nobody asked for.
    assert data.calls == []
    # The controls are there, all off; the comparison parts start hidden.
    assert 'data-symbol="SPY" aria-pressed="false"' in body
    assert 'data-symbol="QQQ" aria-pressed="false"' in body
    assert '<div class="bench-chart" id="bench-chart" hidden></div>' in body
    assert '<div class="bench-summary" id="bench-summary" hidden></div>' in body
    assert "/static/benchmarks.js?v=" in body
    assert_english_only(body)


def test_static_script_is_served(demo_client):
    r = demo_client.get("/static/benchmarks.js")
    assert r.status_code == 200 and "/api/v1/portfolio/benchmarks" in r.text


def test_new_words_are_on_the_word_list(demo_client):
    body = demo_client.get("/help/words").text
    for word in ("percentage points", "benchmark", "index fund", "dividends included"):
        assert word in body


def test_the_desk_shows_performance_with_index_lines(demo_client):
    body = demo_client.get("/", follow_redirects=True).text
    assert 'id="perf"' in body and "/static/desk_perf.js?v=" in body
    assert 'data-symbol="SPY" aria-pressed="true"' in body
    assert 'data-symbol="QQQ" aria-pressed="true"' in body
    assert 'href="/dashboard?range=ytd"' in body
    js = demo_client.get("/static/desk_perf.js")
    assert js.status_code == 200 and "/portfolio/benchmarks" in js.text


def test_the_account_line_comes_back_with_no_comparison(demo_client):
    d = demo_client.get("/api/v1/portfolio/benchmarks?range=1m&symbols=").json()
    assert d["benchmarks"] == [] and len(d["account_line"]["points"]) >= 2
