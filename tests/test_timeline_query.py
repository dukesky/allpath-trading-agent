"""Timeline API: search, ticker, jump to a date, empty windows, grouped orders."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from allpath_trade.config import Settings
from allpath_trade.web.app import create_app
from tests.helpers import CONFIGURED_KEYS
from tests.test_sentinel import FakeBroker


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "strategies").mkdir()
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="secret", **CONFIGURED_KEYS)
    with TestClient(create_app(settings, broker=FakeBroker())) as c:
        c.post("/login", data={"token": "secret"})
        yield c


@pytest.fixture
def conn(client):
    return client.app.state.holder.get().conn


def review(conn, ts, *, ticker="AAPL", sid="s1", status="approved", resolved=None,
           result=None, kind="order", account="paper", analysis=None):
    cur = conn.execute(
        "INSERT INTO pending_reviews (account, ts, strategy_id, rule_id, ticker, rule_type,"
        " condition, action, snapshot, intent, source, kind, status, resolved_ts,"
        " execution_result, agent_analysis) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (account, ts, sid, "entry", ticker, "soft", "price < 100", "buy $500", "{}",
         json.dumps({"ticker": ticker, "side": "buy", "notional": "500", "reason": "dip"}),
         "sentinel", kind, status, resolved, json.dumps(result) if result else None,
         json.dumps(analysis) if analysis else None))
    conn.commit()
    return cur.lastrowid


def trade(conn, ts, *, ticker="AAPL", sid="s1", oid="o-1", status="filled", filled_at=None,
          reasons="[]", account="paper"):
    cur = conn.execute(
        "INSERT INTO trades (account, ts, ticker, side, qty, notional, status, reason,"
        " strategy_id, risk_reasons, broker_order_id, filled_qty, filled_avg_price, filled_at)"
        " VALUES (?,?,?,'buy',NULL,'500',?,?,?,?,?,?,?,?)",
        (account, ts, ticker, status, "dip", sid, reasons, oid, "5" if filled_at else None,
         "100" if filled_at else None, filled_at))
    conn.commit()
    return cur.lastrowid


def result_for(oid):
    return {"submitted": True, "order": {"id": oid, "ticker": "AAPL"}, "decision": {}}


def fire(conn, ts, sid="s1", rule="entry"):
    conn.execute("INSERT INTO rule_fires (account, strategy_id, rule_id, ts)"
                 " VALUES ('paper', ?, ?, ?)", (sid, rule, ts))
    conn.commit()


def get(client, query=""):
    r = client.get(f"/api/v1/events{query}")
    assert r.status_code == 200, r.text
    return r.json()


def test_the_old_response_keeps_its_fields(client, conn):
    fire(conn, "2026-12-01T15:00:00+00:00")
    d = get(client)
    assert {"account", "since", "until", "count", "events"} <= set(d)
    assert d["count"] == 1 and "groups" not in d
    assert d["events"][0]["minor"] is False


def test_search_matches_every_word_in_any_case_and_past_the_clip(client, conn):
    long = "word " * 200 + "Needle"
    review(conn, "2026-12-01T15:00:00+00:00", status="pending",
           analysis={"recommendation": "approve", "reasoning": long})
    review(conn, "2026-12-01T16:00:00+00:00", ticker="MSFT", sid="s2", status="pending")
    assert [e["ticker"] for e in get(client, "?q=needle%20aapl")["events"]] == ["AAPL"]
    assert get(client, "?q=needle%20msft")["events"] == []
    assert get(client, "?q=s2")["count"] == 1
    assert get(client, "?q=%25")["count"] == 0  # a wildcard is just a character


def test_ticker_covers_events_that_only_name_the_strategy(client, conn):
    b = client.app.state.holder.get()
    review(conn, "2026-12-01T15:00:00+00:00", status="pending")
    fire(conn, "2026-12-01T14:59:00+00:00")
    fire(conn, "2026-12-01T14:58:00+00:00", sid="other")
    b.memory.apply("stock", "AAPL", "add", text="fact")
    b.memory.apply("stock", "AAPLX", "add", text="fact")
    trade(conn, "2026-12-01T15:30:00+00:00", ticker="AAPL261218C00200000", sid=None)
    d = get(client, "?ticker=aapl")
    assert sorted(e["kind"] for e in d["events"]) == ["memory", "order", "review_created",
                                                      "rule_fire"]
    assert get(client, "?ticker=AAPL&limit=1")["truncated"] is True
    assert client.get("/api/v1/events?ticker=bad%20one").status_code == 400


def test_a_filter_finds_an_old_event_behind_many_newer_ones(client, conn):
    fire(conn, "2026-10-01T15:00:00+00:00", sid="rare")
    for i in range(60):
        fire(conn, f"2026-12-01T15:{i:02d}:00+00:00")
    assert get(client, "?q=rare&limit=5")["count"] == 1


def test_jump_to_a_date_and_the_empty_signal(client, conn):
    fire(conn, "2026-09-10T03:00:00+00:00")  # 9 Sep, 11 PM New York
    fire(conn, "2026-12-01T15:00:00+00:00")
    d = get(client, "?date=2026-09-09&days=1")
    assert d["count"] == 1 and d["empty"] is False and d["window"] == {
        "date": "2026-09-09", "days": 1}
    d = get(client, "?date=2026-10-20&days=7")
    assert d["empty"] is True and d["events"] == []
    assert d["next_older"] == {"date": "2026-09-09", "ts": "2026-09-10T03:00:00+00:00"}
    assert d["next_newer"]["date"] == "2026-12-01"
    d = get(client, "?date=2026-09-09&days=7")
    assert d["next_older"] is None
    d = get(client, "?date=2026-10-20&q=nothing")
    assert d["next_older"] is None and d["next_newer"] is None


@pytest.mark.parametrize("query", ["?date=x", "?date=2026-12-01&days=0", "?days=3",
                                   "?date=2026-12-01&since=2026-11-01",
                                   "?date=0001-01-01&days=300", "?date=9999-12-31"])
def test_bad_dates_are_refused(client, query):
    assert client.get(f"/api/v1/events{query}").status_code == 400


def test_memory_writes_and_saves_are_minor_and_can_be_left_out(client, conn):
    b = client.app.state.holder.get()
    b.memory.apply("lesson", "x", "add", text="fact")
    conn.execute("INSERT INTO strategy_versions (account, strategy_id, version, ts, reason,"
                 " content) VALUES ('paper','s1',1,?,'r','x')", (datetime.now(UTC).isoformat(),))
    conn.commit()
    assert [e["minor"] for e in get(client)["events"]] == [True, True]
    assert get(client, "?minor=0")["empty"] is True


def test_one_order_is_one_entry(client, conn):
    rid = review(conn, "2026-12-01T15:00:00+00:00", resolved="2026-12-01T15:05:00+00:00",
                 result=result_for("o-1"))
    tid = trade(conn, "2026-12-01T15:05:01+00:00", filled_at="2026-12-01T15:05:03+00:00")
    fire(conn, "2026-12-01T14:59:00+00:00")
    groups = get(client, "?grouped=1")["groups"]
    assert [g["type"] for g in groups] == ["order", "event"]
    g = groups[0]
    assert g["id"] == f"order:review:{rid}" and g["outcome"] == "filled"
    assert [s["step"] for s in g["steps"]] == ["proposed", "decided", "placed", "filled"]
    assert g["steps"][2]["id"] == f"order:{tid}"
    assert g["ts"] == g["last_ts"] == "2026-12-01T15:05:03+00:00"
    assert g["ticker"] == "AAPL" and g["review_id"] == rid and g["minor"] is False
    assert g["tone"] == "up"


def test_an_order_across_two_windows_is_whole_in_both_with_one_id(client, conn):
    review(conn, "2026-12-04T20:00:00+00:00", resolved="2026-12-04T22:00:00+00:00",
           result=result_for("o-1"))
    trade(conn, "2026-12-04T22:00:01+00:00", filled_at="2026-12-07T14:30:05+00:00")
    friday = get(client, "?date=2026-12-04&days=1&grouped=1")["groups"]
    monday = get(client, "?date=2026-12-07&days=1&grouped=1")["groups"]
    assert len(friday) == len(monday) == 1
    assert friday[0]["id"] == monday[0]["id"]
    assert len(friday[0]["steps"]) == len(monday[0]["steps"]) == 4
    assert friday[0]["et_date"] == "2026-12-04" and monday[0]["et_date"] == "2026-12-07"


def test_two_orders_never_share_an_entry(client, conn):
    # The same broker id twice (a rebuilt simulated book), and a safety-limit
    # stop that has no broker id at all.
    for day in ("01", "02"):
        review(conn, f"2026-12-{day}T15:00:00+00:00", resolved=f"2026-12-{day}T15:05:00+00:00",
               result=result_for("o-1"))
        trade(conn, f"2026-12-{day}T15:05:01+00:00", filled_at=f"2026-12-{day}T15:05:02+00:00")
    review(conn, "2026-12-03T15:00:00+00:00", resolved="2026-12-03T15:05:00+00:00",
           result={"submitted": False, "order": None, "decision": {"reasons": ["x"]}})
    trade(conn, "2026-12-03T15:05:00+00:00", oid=None, status="rejected", reasons='["x"]')
    trade(conn, "2026-12-03T18:00:00+00:00", oid=None, status="rejected", reasons='["x"]')
    groups = get(client, "?grouped=1")["groups"]
    assert [g["outcome"] for g in groups] == ["not_placed", "not_placed", "filled", "filled"]
    assert [len(g["steps"]) for g in groups] == [1, 3, 4, 4]


def test_pending_and_rejected_orders_are_entries_too(client, conn):
    review(conn, "2026-12-01T15:00:00+00:00", status="pending")
    review(conn, "2026-12-02T15:00:00+00:00", status="rejected",
           resolved="2026-12-02T16:00:00+00:00")
    assert [g["outcome"] for g in get(client, "?grouped=1")["groups"]] == ["rejected", "waiting"]


def test_a_filter_that_matches_one_step_shows_the_whole_order(client, conn):
    review(conn, "2026-12-01T15:00:00+00:00", resolved="2026-12-01T15:05:00+00:00",
           result=result_for("o-1"))
    trade(conn, "2026-12-01T15:05:01+00:00", filled_at="2026-12-01T15:05:03+00:00")
    d = get(client, "?grouped=1&kinds=fill")
    assert d["count"] == 1 and len(d["groups"][0]["steps"]) == 4


def test_grouping_stays_inside_the_account(client, conn):
    review(conn, "2026-12-01T15:00:00+00:00", resolved="2026-12-01T15:05:00+00:00",
           result=result_for("o-1"))
    trade(conn, "2026-12-01T15:05:01+00:00", filled_at="2026-12-01T15:05:03+00:00",
          account="shadow")
    assert len(get(client, "?grouped=1&account=paper")["groups"][0]["steps"]) == 2
    assert get(client, "?grouped=1&account=shadow")["groups"][0]["id"].startswith("order:trade:")


def test_the_demo_groups_its_orders(demo_client):
    d = demo_client.get("/api/v1/events?grouped=1&limit=1000").json()
    orders = [g for g in d["groups"] if g["type"] == "order"]
    assert any([s["step"] for s in g["steps"]][-1] == "filled" for g in orders)
    ids = [s["id"] for g in d["groups"] for s in g["steps"]]
    assert len(ids) == len(set(ids))
    assert date.fromisoformat(d["groups"][0]["et_date"])
