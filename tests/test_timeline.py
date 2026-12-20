"""V2 Track A, milestone A2: the event feed, the day page, "since you last looked"."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from allpath_trade.scheduler import today_et_date
from allpath_trade.store.app_state import AppState
from allpath_trade.store.db import connect
from allpath_trade.web import last_seen, timeline
from tests.helpers import assert_english_only


def test_parse_bound_reads_dates_as_et_midnight():
    assert timeline.parse_bound("2026-12-17").isoformat() == "2026-12-17T05:00:00+00:00"
    assert timeline.parse_bound("2026-07-01").isoformat() == "2026-07-01T04:00:00+00:00"
    assert timeline.parse_bound("2026-12-17T10:00:00Z").hour == 10
    assert timeline.parse_bound("nonsense") is None


def test_events_are_scoped_to_the_account_and_window(tmp_path):
    conn = connect(tmp_path / "t.db")
    now = datetime.now(UTC)
    for acct, ts in (("paper", now), ("shadow", now), ("paper", now - timedelta(days=10))):
        conn.execute("INSERT INTO rule_fires (account, strategy_id, rule_id, ts) VALUES (?,?,?,?)",
                     (acct, "s", "r", ts.isoformat()))
    conn.commit()
    paper = timeline.events(conn, "paper", since=now - timedelta(days=1))
    assert [e["kind"] for e in paper] == ["rule_fire"]
    assert len(timeline.events(conn, "paper")) == 2
    assert len(timeline.events(conn, "shadow")) == 1


def test_day_page_renders_and_day_api_tells_the_story(demo_client):
    today = today_et_date()
    r = demo_client.get(f"/day/{today}")
    assert r.status_code == 200 and "day.js" in r.text
    assert_english_only(r.text)
    d = demo_client.get(f"/api/v1/day/{today}").json()
    story = next(s for s in d["stories"] if s["kind"] == "order")
    steps = [s["step"] for s in story["steps"]]
    assert steps == ["trigger", "analysis", "decision"]
    assert story["steps"][-1]["title"] == "Waiting for you"
    assert any(e["kind"] == "rule_fire" for e in d["events"])
    assert d["memory"] and d["diffs"]
    assert_english_only(str(d))


def test_day_view_shows_the_outcome_of_an_approved_order(demo_client):
    b = demo_client.app.state.holder.get()
    rid = next(r["id"] for r in b.queue.list("pending") if r["kind"] == "order")
    r = demo_client.post(f"/reviews/{rid}/approve", follow_redirects=False)
    assert r.status_code == 303
    d = demo_client.get(f"/api/v1/day/{today_et_date()}").json()
    story = next(s for s in d["stories"] if s["review_id"] == rid)
    assert [s["step"] for s in story["steps"]] == ["trigger", "analysis", "decision", "fill"]
    assert story["steps"][2]["title"] == "Approved"
    assert story["steps"][3]["title"].startswith("Filled")


def test_report_day_has_rendered_reasoning(demo_client):
    report_date = demo_client.get("/api/v1/reports").json()["reports"][0]["date"]
    d = demo_client.get(f"/api/v1/day/{report_date}").json()
    assert d["report"]["summary"].startswith("Sample report")
    assert "<h2>" in d["report"]["body_html"] or "<strong>" in d["report"]["body_html"]
    assert demo_client.get(f"/reports/{report_date}").status_code == 200  # old page kept


def test_bad_day_is_404(demo_client):
    assert demo_client.get("/day/not-a-date").status_code == 404
    assert demo_client.get("/api/v1/day/2026-13-45").status_code == 404


def test_timeline_page_renders(demo_client):
    r = demo_client.get("/timeline")
    assert r.status_code == 200 and "timeline.js" in r.text


def test_record_view_saves_the_gap_and_throttles(tmp_path):
    state = AppState(connect(tmp_path / "t.db"))
    t0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
    last_seen.record_view(state, "paper", t0)
    assert last_seen.current_catchup(state, "paper", t0) is None
    last_seen.record_view(state, "paper", t0 + timedelta(seconds=10))
    assert state.get("last_seen:paper") == t0.isoformat()  # throttled
    later = t0 + timedelta(hours=40)
    last_seen.record_view(state, "paper", later)
    window = last_seen.current_catchup(state, "paper", later)
    assert window == {"since": t0, "until": later}
    assert last_seen.current_catchup(state, "shadow", later) is None
    assert last_seen.current_catchup(state, "paper", later + timedelta(hours=30)) is None
    last_seen.dismiss(state, "paper")
    assert last_seen.current_catchup(state, "paper", later) is None


def test_short_gap_makes_no_catchup(tmp_path):
    state = AppState(connect(tmp_path / "t.db"))
    t0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
    last_seen.record_view(state, "paper", t0)
    last_seen.record_view(state, "paper", t0 + timedelta(hours=30))
    assert last_seen.current_catchup(state, "paper", t0 + timedelta(hours=30)) is None


def test_page_view_stamps_last_seen_and_shows_catchup(demo_client):
    # The demo seeds last_seen two days back, so the first page view opens
    # a catch-up window.
    assert demo_client.get("/").status_code == 200
    c = demo_client.get("/api/v1/catchup").json()
    assert c["catchup"] and c["catchup"]["away_hours"] > 36
    assert "rule fire" in c["catchup"]["sentence"]
    html = demo_client.get("/").text
    assert "While you were away" in html or "catchup" in html
    assert demo_client.post("/api/v1/catchup/dismiss").json()["dismissed"]
    assert demo_client.get("/api/v1/catchup").json()["catchup"] is None


def test_api_calls_do_not_stamp_last_seen(demo_client):
    state = demo_client.app.state.holder.get().app_state
    before = state.get("last_seen:paper")
    demo_client.get("/api/v1/portfolio")
    assert state.get("last_seen:paper") == before


def test_summarize_counts():
    evts = [{"kind": "rule_fire"}, {"kind": "rule_fire"}, {"kind": "fill"}, {"kind": "order"},
            {"kind": "review_created", "status": "pending", "review_id": 4}]
    s = timeline.summarize(evts)
    assert s["sentence"] == "2 rule fires, 1 order, 1 fill, 1 new proposal"
    assert s["pending_created"] == [4]
    assert timeline.summarize([])["sentence"] == "Nothing happened"
    assert date.fromisoformat(timeline.et_date_of("2026-12-18T03:00:00+00:00")) == date(2026, 12, 17)


def test_future_day_is_404(demo_client):
    assert demo_client.get("/day/2999-01-01").status_code == 404
    assert demo_client.get("/api/v1/day/2999-01-01").status_code == 404


def test_account_param_pins_the_view_and_redirects(demo_client):
    r = demo_client.get("/day/2026-12-18?account=shadow&x=1", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/day/2026-12-18?x=1"
    assert "account=shadow" in r.headers["set-cookie"]
    html = demo_client.get(r.headers["location"]).text
    assert 'data-account="shadow"' in html
    assert 'class="acct-shadow on"' in html
    r = demo_client.get("/timeline?account=evil", follow_redirects=False)
    assert r.status_code == 303 and "set-cookie" not in r.headers


def test_a_chat_order_story_says_the_agent_proposed_it(tmp_path):
    # Chat orders come from the agent's propose_order tool: the story must
    # not claim the owner proposed it.
    from allpath_trade.broker.base import OrderIntent, OrderSide
    from allpath_trade.store.reviews import ReviewQueue

    conn = connect(tmp_path / "t.db")
    ReviewQueue(conn, None, account="paper").add(
        strategy_id="", rule_id="", ticker="ACME", rule_type="chat", condition="c",
        action="buy", snapshot={}, source="chat",
        intent=OrderIntent(ticker="ACME", side=OrderSide.BUY, notional="500", reason="t"))
    now = datetime.now(UTC)
    [story] = timeline._stories(conn, "paper", now - timedelta(days=1),
                                now + timedelta(days=1))
    titles = [s["title"] for s in story["steps"]]
    assert "Proposed by the agent, in your conversation" in titles
    assert not any("by you" in t for t in titles)
