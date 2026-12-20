"""V2 Track A, milestone A1: deep links survive a lapsed session."""

from __future__ import annotations

import pytest

from allpath_trade.web.auth import safe_next


@pytest.mark.parametrize("raw, expected", [
    ("/day/2026-12-17", "/day/2026-12-17"),
    ("/reviews?x=1", "/reviews?x=1"),
    (None, "/"), ("", "/"),
    ("https://evil.example/", "/"), ("//evil.example", "/"), ("/\\evil.example", "/"),
    ("\\\\evil", "/"), ("javascript:alert(1)", "/"), ("/login", "/"), ("/logout", "/"),
    ("/api/v1/portfolio", "/"), ("/ok\nSet-Cookie: x", "/"), ("day", "/"),
])
def test_safe_next(raw, expected):
    assert safe_next(raw) == expected


def test_deep_link_round_trip(anon_demo):
    client, token = anon_demo
    r = client.get("/day/2026-12-17", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=%2Fday%2F2026-12-17"
    page = client.get(r.headers["location"]).text
    assert 'name="next" value="/day/2026-12-17"' in page
    r = client.post("/login", data={"token": token, "next": "/day/2026-12-17"},
                    follow_redirects=False)
    assert r.headers["location"] == "/day/2026-12-17"


def test_login_refuses_an_offsite_next(anon_demo):
    client, token = anon_demo
    r = client.post("/login", data={"token": token, "next": "//evil.example/x"},
                    follow_redirects=False)
    assert r.headers["location"] == "/"


def test_wrong_token_keeps_next(anon_demo):
    client, _token = anon_demo
    r = client.post("/login", data={"token": "bad", "next": "/timeline"})
    assert r.status_code == 401 and 'value="/timeline"' in r.text


def test_timeline_says_when_the_agent_resolved_a_review(demo_client):
    """A review Track B marked `resolved_by='agent'` must not read as the
    owner's own approval on the timeline."""
    from datetime import UTC, datetime

    from allpath_trade.broker.base import OrderIntent, OrderSide
    from allpath_trade.web import timeline

    c = demo_client.app.state.holder.get()
    queue = c.accounts["paper"].queue
    ids = []
    for who in ("agent", None):
        review_id = int(queue.add(
            strategy_id="", rule_id="", ticker="ACME", rule_type="chat", condition="chat",
            action="buy", snapshot={}, source="chat",
            intent=OrderIntent(ticker="ACME", side=OrderSide.BUY, notional="500",
                               reason="test")))
        c.conn.execute("UPDATE pending_reviews SET status='rejected', resolved_ts=?,"
                       " resolved_by=? WHERE id=?", (datetime.now(UTC).isoformat(), who,
                                                     review_id))
        ids.append(review_id)
    c.conn.commit()
    titles = {e["review_id"]: e["title"] for e in timeline.events(c.conn, "paper",
                                                                   kinds={"review_resolved"})}
    assert titles[ids[0]].startswith("Rejected by the agent: ")
    assert titles[ids[0]].endswith(f"(order card {ids[0]})")
    assert "by the agent" not in titles[ids[1]]
    # What the Timeline page renders (it draws the API's titles as they are).
    shown = {e["review_id"]: e["title"] for e in
             demo_client.get("/api/v1/events?kinds=review_resolved").json()["events"]
             if e["kind"] == "review_resolved"}
    assert shown[ids[0]] == titles[ids[0]] and "by the agent" not in shown[ids[1]]
