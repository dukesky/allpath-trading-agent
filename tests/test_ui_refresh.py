"""The refreshed pages and what they are wired to."""

from __future__ import annotations

from decimal import Decimal

import pytest

from allpath_trade.broker.base import OrderIntent, OrderSide, OrderStatus
from allpath_trade.rule_words import rule_words
from allpath_trade.web import card_words
from tests import test_approval_result as approvals
from tests.test_owner_controls import AUTH, YAML, client, comps, record_regime  # noqa: F401

JSON = {"Accept": "application/json"}


def _wait_for_change(b) -> int:
    old = (b.strategies.directory / "s1.yaml").read_text()
    return int(b.queue.add_strategy_revision(strategy_id="s1", ticker="AAPL", old_yaml=old,
                                             new_yaml=old.replace("price < 100", "price < 110"),
                                             diff="", rationale="raise the stop",
                                             source="reflection"))


def _wait_for_order(b) -> int:
    intent = OrderIntent(ticker="AAPL", side=OrderSide.BUY, reason="r", strategy_id="s1",
                         notional=Decimal(200))
    return int(b.queue.add(strategy_id="s1", rule_id="r1", ticker="AAPL", rule_type="soft",
                           condition="price < 1", action="buy", snapshot={}, intent=intent))


# -- who decides -------------------------------------------------------------


@pytest.mark.parametrize("wanted", ["notify", "auto"])
def test_changing_who_decides_makes_a_waiting_change_stale_but_not_an_order(client, wanted):  # noqa: F811
    """What the warning beside the control says beforehand."""
    b = comps(client)
    change, order = _wait_for_change(b), _wait_for_order(b)
    r = client.post(AUTH, json={"authorization": wanted, "confirm": wanted, "expected": "confirm"})
    assert r.status_code == 200, r.text

    r = client.post(f"/reviews/{change}/approve", headers=JSON)
    assert r.status_code == 409 and r.json()["ok"] is False
    assert b.queue.get(change)["status"] == "pending"
    assert "price < 100" in (b.strategies.directory / "s1.yaml").read_text()
    assert client.get(f"/api/v1/reviews/{change}").json()["review"]["revision_diff"]["stale"]

    r = client.post(f"/reviews/{order}/approve", headers=JSON)
    assert r.json()["outcome"] != "not_processed" and b.queue.get(order)["status"] == "approved"


def test_a_page_knows_who_decides_and_when_that_is_locked(client):  # noqa: F811
    def control():
        return client.get("/api/v1/strategies/s1").json()["authorization_control"]

    assert control()["editable"] is True
    record_regime(client)
    locked = control()
    assert locked["editable"] is False and locked["locked_reason"]
    r = client.post(AUTH, json={"authorization": "notify", "expected": "confirm"})
    assert r.status_code == 403


def test_the_desk_and_the_strategy_page_carry_the_control(client):  # noqa: F811
    assert 'id="who"' in client.get("/").text
    assert 'id="who"' in client.get("/strategies/s1").text


# -- memory ------------------------------------------------------------------


def test_memory_entries_are_read_only_while_locked(client):  # noqa: F811
    comps(client).memory.apply("profile", None, "add", text="Prefers small orders.")
    page = client.get("/memory").text
    assert "Forget" in page and 'id="memory-locked"' not in page
    record_regime(client)
    page = client.get("/memory").text
    assert "Prefers small orders." in page
    assert 'id="memory-locked"' in page and "Forget" not in page


# -- what approving really did ------------------------------------------------


slow_client = approvals.client


def test_a_refused_order_never_looks_like_a_success(slow_client):
    slow_client.app.state.holder.get().broker.later = OrderStatus.REJECTED
    rid = approvals._queue(slow_client)
    body = approvals._approve(slow_client, rid).json()
    assert body["outcome"] == "refused" and body["message"].startswith("Not placed")

    rid = approvals._queue(slow_client)
    page = slow_client.post(f"/reviews/{rid}/approve").text
    assert "Not placed" in page and "flash-err" in page and "flash-ok" not in page


def test_an_order_that_was_only_sent_is_not_called_done(slow_client):
    rid = approvals._queue(slow_client)
    page = slow_client.post(f"/reviews/{rid}/approve").text
    assert "Sent, not filled yet." in page and "flash-ok" not in page


def test_the_approve_link_page_says_a_refused_order_was_not_placed(slow_client):
    c = slow_client.app.state.holder.get()
    c.broker.later = OrderStatus.REJECTED
    intent = OrderIntent(ticker="AAPL", side=OrderSide.BUY, reason="r", notional=Decimal(200))
    rid = c.queue.add(strategy_id="s1", rule_id="r1", ticker="AAPL", rule_type="soft",
                      condition="price < 1", action="buy", snapshot={}, intent=intent)
    slow_client.cookies.clear()
    page = slow_client.post(f"/a/{int(rid)}/approve", data={"k": rid.token}).text
    assert "Not placed" in page and "Filled" not in page


# -- figures -------------------------------------------------------------------


def test_a_missing_total_return_says_why(client):  # noqa: F811
    r = client.get("/api/v1/portfolio/return?account=shadow").json()
    assert r["available"] is False and r["reason"]
    assert not r.get("sp500")
    assert 'id="s-note"' in client.get("/").text


# -- small wiring ---------------------------------------------------------------


def test_the_timeline_has_its_search_and_hides_small_entries_by_default(client):  # noqa: F811
    page = client.get("/timeline").text
    for part in ("tl-q", "tl-ticker", "tl-date", "tl-minor", "tl-more"):
        assert f'id="{part}"' in page
    assert "checked" not in page.split('id="tl-minor"')[1][:20]


def test_skipping_setup_says_which_step_was_skipped(client):  # noqa: F811
    page = client.get("/setup?step=2").text
    form = next(f for f in page.split("<form")[1:] if "Skip for now" in f.split("</form>")[0])
    assert '<input type="hidden" name="step" value="2">' in form.split("</form>")[0]


# -- words -----------------------------------------------------------------------


def test_a_change_leads_with_the_old_and_new_value():
    lines = card_words.change_lines(YAML.replace("id: r1", "id: stop-loss"),
                                    YAML.replace("id: r1", "id: stop-loss")
                                    .replace("price < 100", "price < 110"))
    assert lines == ["Stop loss: $100 to $110"]
    assert card_words.headline({"kind": "strategy_revision", "ticker": "AAPL",
                                "changes": lines}) == "AAPL stop loss: $100 to $110"


def test_a_rule_reads_as_a_sentence_or_stays_exact():
    assert card_words.rule_sentence("sell all", "price < 100") == "Sell all when the price is below $100"
    assert (card_words.rule_sentence("sell all", "price < avg_entry_price")
            == "Sell all when the price is below your average cost")
    # no sentence for it: the short form, never the raw condition
    assert (card_words.rule_sentence("buy $2000", "price < 90 and position_qty > 5")
            == "Buy $2,000 when price < $90 and shares > 5")
    assert card_words.rule_sentence("sell all", "price <") is None
    assert rule_words("pnl_pct > 35") == "you are up more than 35% on it"
    assert "8%" in rule_words("pnl_pct < -8")


def test_rules_come_with_their_sentence(client):  # noqa: F811
    rules = client.get("/api/v1/strategies/s1").json()["rules"]
    assert rules[0]["sentence"] == "Sell all when the price is below $100"
    assert rules[0]["condition"] == "price < 100"
