"""V2 Track A, milestone A1: the /api/v1 JSON API."""

from __future__ import annotations

import json

import pytest

from tests.helpers import assert_english_only

GETS = ["/api/v1", "/api/v1/portfolio", "/api/v1/positions", "/api/v1/strategies",
        "/api/v1/strategies/nvda-ai-infra", "/api/v1/reviews",
        "/api/v1/reviews?status=resolved", "/api/v1/events", "/api/v1/reports",
        "/api/v1/catchup", "/api/v1/chat/history", "/api/v1/bars/NVDA?days=30",
        "/api/v1/chart/NVDA?days=60"]


@pytest.mark.parametrize("path", GETS)
def test_every_endpoint_answers_json(demo_client, path):
    r = demo_client.get(path)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    assert_english_only(r.text)


@pytest.mark.parametrize("path", GETS)
def test_unauthenticated_api_gets_401_json_not_a_redirect(anon_demo, path):
    client, _token = anon_demo
    r = client.get(path, follow_redirects=False)
    assert r.status_code == 401
    assert r.json() == {"error": "not signed in"}


def test_bearer_token_works_on_api_paths_only(anon_demo):
    client, token = anon_demo
    auth = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/v1/portfolio", headers=auth).status_code == 200
    assert client.get("/api/v1/portfolio", headers={"Authorization": "Bearer nope"}).status_code == 401
    r = client.get("/reviews", headers=auth, follow_redirects=False)
    assert r.status_code == 303  # pages still need the cookie


def test_portfolio_numbers_add_up(demo_client):
    p = demo_client.get("/api/v1/portfolio").json()
    pos = demo_client.get("/api/v1/positions").json()["positions"]
    assert p["equity"] == pytest.approx(p["cash"] + sum(x["market_value"] for x in pos))
    assert p["day_pl"] == pytest.approx(sum(x["day_change"] for x in pos))
    nvda = next(x for x in pos if x["ticker"] == "NVDA")
    assert nvda["weight_pct"] == pytest.approx(nvda["market_value"] / p["equity"] * 100)
    assert nvda["strategy"]["id"] == "nvda-ai-infra"
    assert nvda["day_change_pct"] == pytest.approx((212.40 - 217.90) / 217.90 * 100)


def test_strategy_detail_carries_rules_levels_fires_versions(demo_client):
    s = demo_client.get("/api/v1/strategies/nvda-ai-infra").json()
    rules = {r["id"]: r for r in s["rules"]}
    assert rules["add-on-pullback"]["state"] == "triggered"
    assert rules["add-on-pullback"]["fire_count"] == 1
    assert {"var": "price", "op": "<", "value": 215.0} in rules["add-on-pullback"]["thresholds"]
    assert {"var": "position_weight", "op": "<", "value": 0.12} in rules["add-on-pullback"]["thresholds"]
    kinds = {(lv["rule_id"], lv["kind"], lv["price"]) for lv in s["levels"]}
    assert ("stop-loss", "stop", 170.0) in kinds
    assert ("add-on-pullback", "add", 215.0) in kinds
    assert s["versions"] and s["pending"][0]["rule_id"] == "add-on-pullback"
    v = demo_client.get(f"/api/v1/strategies/nvda-ai-infra/versions/{s['versions'][0]['id']}").json()
    assert "nvda-ai-infra" in v["content"]


def test_unknown_strategy_and_bad_ticker(demo_client):
    assert demo_client.get("/api/v1/strategies/nope").status_code == 404
    assert demo_client.get("/api/v1/strategies/..%2Fetc").status_code == 404
    assert demo_client.get("/api/v1/bars/not a ticker").status_code == 400


def test_account_param_is_validated(demo_client):
    assert demo_client.get("/api/v1/portfolio?account=shadow").json()["account"] == "shadow"
    assert demo_client.get("/api/v1/portfolio?account=evil").status_code == 400


def test_reviews_are_read_only_and_name_the_existing_endpoints(demo_client):
    r = demo_client.get("/api/v1/reviews").json()
    assert r["count"] == 2
    for item in r["reviews"]:
        assert item["actions"]["approve"]["url"] == f"/reviews/{item['id']}/approve"
        assert "approval_token_hash" not in item and "token_expires_ts" not in item
    rev = next(i for i in r["reviews"] if i["kind"] == "strategy_revision")
    assert rev["revision_diff"]["rows"]
    order = next(i for i in r["reviews"] if i["kind"] == "order")
    assert order["price_context"]["current_price"] == pytest.approx(212.4)
    # No mutating verbs on the API's review resources.
    assert demo_client.post(f"/api/v1/reviews/{order['id']}").status_code == 405
    assert demo_client.post(f"/api/v1/reviews/{order['id']}/approve").status_code == 404


def test_api_read_does_not_change_the_database(demo_client):
    conn = demo_client.app.state.holder.get().conn

    def snapshot():
        return [tuple(r) for t in ("pending_reviews", "trades", "rule_states", "rule_fires")
                for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")]
    before = snapshot()
    for path in GETS:
        demo_client.get(path)
    assert snapshot() == before


def test_chart_payload_overlays(demo_client):
    c = demo_client.get("/api/v1/chart/NVDA?days=60").json()
    assert len(c["bars"]) == 60
    assert any(lv["kind"] == "stop" for lv in c["levels"])
    assert c["fires"] and c["fires"][0]["price"] == pytest.approx(212.4)
    assert c["fills"] and c["position"]["avg_entry_price"] > 0


def test_chat_post_validates_input(demo_client):
    assert demo_client.post("/api/v1/chat", json={"text": "   "}).status_code == 400
    assert demo_client.post("/api/v1/chat", json={"text": "x" * 9000}).status_code == 413
    assert demo_client.post("/api/v1/chat", json={}).status_code == 422


def test_cross_origin_api_post_is_refused(demo_client):
    r = demo_client.post("/api/v1/chat", json={"text": "hi"},
                         headers={"origin": "http://evil.example"})
    assert r.status_code == 403


def test_events_filters(demo_client):
    all_ = demo_client.get("/api/v1/events").json()["events"]
    kinds = {e["kind"] for e in all_}
    assert {"rule_fire", "review_created", "fill", "report", "memory",
            "strategy_version"} <= kinds
    only = demo_client.get("/api/v1/events?kinds=fill").json()["events"]
    assert only and {e["kind"] for e in only} == {"fill"}
    assert demo_client.get("/api/v1/events?kinds=bogus").status_code == 400
    assert demo_client.get("/api/v1/events?since=garbage").status_code == 400
    future = demo_client.get("/api/v1/events?since=2999-01-01").json()
    assert future["count"] == 0
    assert demo_client.get("/api/v1/events?account=shadow").json()["count"] == 0
    json.dumps(all_)
