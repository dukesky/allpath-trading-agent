"""MORNING_NOTE on the Desk: /api/v1/today, its answers, and the page with
the flag off. Invented tickers and prices."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from allpath_trade import morning_note
from allpath_trade.web.app import create_app
from allpath_trade.web.setup_status import SETUP_DISMISSED_KEY
from tests.morning_world import DIP_RULE, NOW, Morning, plan

ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def web(tmp_path, monkeypatch):
    def make(*, login=True, **flags):
        monkeypatch.chdir(tmp_path)
        m = Morning(tmp_path, monkeypatch, **flags)
        monkeypatch.setattr("allpath_trade.web.api.today._redraw",
                            lambda c, account: morning_note.redraw_note(c, account, m.api))
        app = create_app(m.components.settings, start_scheduler=False,
                         builder=lambda s, b, c: m.components)
        client = TestClient(app)
        if login:
            client.post("/login", data={"token": m.components.settings.web_token})
            client.cookies.set("account", "shadow")
        return m, client
    return make


def test_the_deck_is_the_same_in_both_places(web):
    m, client = web()
    m.trip()
    m.view("AAAA", "Hold until 400", expires_days=3)
    m.send()
    d = client.get("/api/v1/today").json()
    assert [a["title"] for a in d["asks"]][0] == "Your view on AAAA ends Thu Dec 10"
    first = d["asks"][0]
    r = client.post("/api/v1/today/answer", headers=ORIGIN, json={
        "id": first["id"], "option": "renew", "seen": first["seen"]}).json()
    assert r["status"] == "done" and r["today"]["answered"][0]["undo"] is True
    assert "2/2 · The safety stop" in m.text()          # the Telegram message followed
    m.tap("Leave it on")
    d = client.get("/api/v1/today").json()
    assert d["asks"] == [] and "last question" in d["closing"]
    r = client.post("/api/v1/today/answer", headers=ORIGIN,
                    json={"id": first["id"], "action": "undo"}).json()
    assert r["status"] == "done" and "1/2 · Your view on AAAA" in m.text()


def test_a_question_that_waits_can_be_answered_and_taken_back(web):
    m, client = web()
    for t, days in (("AAAA", 3), ("BBBB", 3), ("CCCC", 3)):
        m.view(t, "Hold", expires_days=days)
    m.trip()
    m.send()
    d = client.get("/api/v1/today").json()
    assert [a["n"] for a in d["asks"]] == [1, 2, 3] and d["total"] == 3
    [waits] = d["later"]
    assert waits["name"] == "the safety stop" and waits["n"] is None
    r = client.post("/api/v1/today/answer", headers=ORIGIN, json={
        "id": waits["id"], "option": "leave", "label": "Leave it on"}).json()
    assert r["status"] == "done" and r["today"]["later"] == []
    [told] = r["today"]["answered"]
    assert told["undo"] is True and told["name"] == "safety stop"


def test_the_label_on_the_button_has_to_match(web):
    m, client = web()
    m.trip()
    ask = client.get("/api/v1/today").json()["asks"][0]
    r = client.post("/api/v1/today/answer", headers=ORIGIN, json={
        "id": ask["id"], "option": "leave", "label": "Something else"}).json()
    assert r["status"] == "changed" and m.ask("breaker")["status"] == "open"


def test_undoing_a_reset_after_a_new_trip_says_so(web):
    m, client = web()
    m.trip()
    m.send()
    ask = client.get("/api/v1/today").json()["asks"][0]
    client.post("/api/v1/today/answer", headers=ORIGIN, json={
        "id": ask["id"], "option": "reset", "confirm": True, "seen": ask["seen"]})
    m.trip("55000", at=NOW)
    r = client.post("/api/v1/today/answer", headers=ORIGIN,
                    json={"id": ask["id"], "action": "undo"}).json()
    assert r["status"] == "failed" and "gone on again" in r["text"]
    assert m.app_state.get(m.sentinel.breaker._peak_key) == "55000"


def test_the_reset_needs_a_second_yes(web):
    m, client = web()
    m.trip()
    ask = client.get("/api/v1/today").json()["asks"][0]
    body = {"id": ask["id"], "option": "reset", "seen": ask["seen"]}
    r = client.post("/api/v1/today/answer", headers=ORIGIN, json=body).json()
    assert r["status"] == "confirm" and m.sentinel.breaker.tripped_at()
    r = client.post("/api/v1/today/answer", headers=ORIGIN, json={**body, "confirm": True}).json()
    assert r["status"] == "done" and not m.sentinel.breaker.tripped_at()


def test_a_strategy_change_is_never_approved_here(web):
    old = plan("AAAA", DIP_RULE)
    m, client = web(strategies={"aaaa": old})
    rid = int(m.queue.add_strategy_revision(
        strategy_id="aaaa", ticker="AAAA", old_yaml=old, diff="", rationale="Cheaper.",
        new_yaml="version: 2" + old.replace("225", "200")))
    ask = client.get("/api/v1/today").json()["asks"][0]
    assert ask["review_id"] == rid
    r = client.post("/api/v1/today/answer", headers=ORIGIN, json={
        "id": ask["id"], "option": "approve", "confirm": True}).json()
    assert r["status"] == "failed" and m.queue.get(rid)["status"] == "pending"
    client.post(f"/reviews/{rid}/reject", headers=ORIGIN)
    d = client.get("/api/v1/today").json()
    assert d["asks"] == [] and "stays as it was" in d["answered"][0]["text"]


def test_snooze_stale_facts_and_quiet_rules(web):
    m, client = web(strategies={"eeee": plan("EEEE", DIP_RULE)})
    m.quote("EEEE", 161)
    m.rejected("eeee", "dip", "EEEE", 3)
    ask = client.get("/api/v1/today").json()["asks"][0]
    stale = client.post("/api/v1/today/answer", headers=ORIGIN, json={
        "id": ask["id"], "option": "quiet",
        "seen": {**ask["seen"], "price": "120"}}).json()
    assert stale["status"] == "changed" and m.quiet.all_active(NOW) == []
    r = client.post("/api/v1/today/answer", headers=ORIGIN, json={
        "id": ask["id"], "option": "quiet", "seen": ask["seen"]}).json()
    [quiet] = r["today"]["quiet"]
    assert "price ≤ $225 → buy $1,000; quiet until Thu Jan 7" in quiet["text"]
    url = f"/api/v1/today/quiet/{quiet['id']}/end"
    assert client.post(url, headers=ORIGIN).json()["today"]["quiet"] == []
    assert client.post(url, headers=ORIGIN).status_code == 404


def test_login_origin_account_and_flag_are_checked(web):
    m, client = web(login=False)
    m.trip()
    assert client.get("/api/v1/today", follow_redirects=False).status_code in (401, 303)
    assert client.post("/api/v1/today/answer", headers=ORIGIN, json={"id": 1},
                       follow_redirects=False).status_code in (401, 303)
    client.post("/login", data={"token": m.components.settings.web_token})
    client.cookies.set("account", "shadow")
    ask = client.get("/api/v1/today").json()["asks"][0]
    body = {"id": ask["id"], "option": "leave"}
    bad = client.post("/api/v1/today/answer", headers={"Origin": "https://evil.example"},
                      json=body)
    assert bad.status_code == 403 and m.ask("breaker")["status"] == "open"
    assert client.post("/api/v1/today/answer", headers=ORIGIN, json={"id": 999}).status_code == 404
    client.cookies.set("account", "paper")  # the flag is only on for shadow
    assert client.get("/api/v1/today").status_code == 404
    assert client.post("/api/v1/today/answer", headers=ORIGIN, json=body).status_code == 404


@pytest.mark.parametrize("on", [True, False])
def test_the_desk_page_carries_the_section_only_with_the_flag(web, on):
    m, client = web(shadow_morning_note=on)
    m.app_state.set(SETUP_DISMISSED_KEY, "1")
    page = client.get("/").text
    assert ('id="today"' in page) is on
    if not on:
        assert '<section id="v-port" aria-label="Portfolio">\n      <div class="hero"' in page
        assert client.get("/api/v1/today").status_code == 404


def test_the_demo_has_questions_to_click(demo_client):
    d = demo_client.get("/api/v1/today").json()
    assert {a["topic"] for a in d["asks"]} == {"view_conflict", "view_expiring", "pending_revision"}
    ask = next(a for a in d["asks"] if a["topic"] == "view_conflict")
    r = demo_client.post("/api/v1/today/answer", headers=ORIGIN, json={
        "id": ask["id"], "option": "m1", "seen": ask["seen"]}).json()
    assert r["status"] == "done" and "Nothing was traded" in r["today"]["answered"][0]["text"]
