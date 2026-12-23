"""Round two of the refresh: partial fills, figures, levels, memory, words."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from allpath_trade.agent.review import ReviewAgent
from allpath_trade.broker.base import OrderStatus, Position
from allpath_trade.memory.store import MemoryStore, MemoryStoreError
from allpath_trade.store.db import connect
from allpath_trade.strategy.loader import parse_strategy_text
from allpath_trade.web import card_words, plain
from allpath_trade.web.api.portfolio import portfolio_snapshot
from allpath_trade.web.api.strategies import has_not, price_levels
from allpath_trade.web.routes.dashboard import _key_level
from tests import test_approval_result as approvals
from tests.test_owner_controls import YAML, client, comps  # noqa: F401

JSON = {"Accept": "application/json"}
OPTION = "META270115C00600000"

# -- a partial fill whose rest was cancelled ----------------------------------------


class CutShort(approvals.SlowBroker):
    """Fills 4 shares, then the broker closes the rest (no fill date, as
    Alpaca reports it)."""

    def get_order(self, order_id):
        return self.order.model_copy(update={
            "status": OrderStatus.CANCELED, "filled_qty": Decimal(4),
            "filled_avg_price": Decimal("187.2"), "filled_at": None})


@pytest.fixture
def cut_short(tmp_path, monkeypatch):
    monkeypatch.setattr(approvals, "SlowBroker", CutShort)
    yield from approvals.client.__wrapped__(tmp_path, monkeypatch)


def test_a_cancelled_rest_is_a_partial_fill(cut_short):
    rid = approvals._queue(cut_short)
    body = approvals._approve(cut_short, rid).json()
    said = "Partly filled: 4 shares at $187.20; the rest was cancelled."
    assert body["outcome"] == "partially_filled" and body["message"] == said and body["ok"]
    assert body["may_fill_note"] == "" and body["may_fill_from"] is None
    assert "still fill" not in cut_short.get("/reviews").text
    order = next(g for g in cut_short.get("/api/v1/events?grouped=1").json()["groups"]
                 if g["type"] == "order")
    assert order["outcome"] == "partially_filled"
    assert order["outcome_note"] == "partly filled: 4 shares at $187.20; the rest was cancelled"
    day = cut_short.get(f"/api/v1/day/{order['et_date']}").json()
    assert "the rest was cancelled" in day["stories"][0]["steps"][-1]["title"]


# -- figures -------------------------------------------------------------------------


def _snapshot(client, positions, monkeypatch, quote=None):  # noqa: F811
    from allpath_trade.web.routes import dashboard

    b = comps(client)
    monkeypatch.setattr(b.broker, "get_positions", lambda: positions, raising=False)
    monkeypatch.setattr(dashboard, "cached_quote", lambda data, ticker: quote)
    return portfolio_snapshot(b, b, use_cache=False)


def test_an_option_counts_a_hundred_shares_a_contract(client, monkeypatch):  # noqa: F811
    held = Position(ticker=OPTION, qty=Decimal(2), avg_entry_price=Decimal(10),
                    market_value=Decimal(2400), unrealized_pl=Decimal(400))
    row = _snapshot(client, [held], monkeypatch)["positions"][0]
    assert row["unrealized_pl_pct"] == row["total_pl_pct"] == pytest.approx(20)
    assert row["price"] == 12


def _bought(b, qty, price, at):
    b.conn.execute(
        "INSERT INTO trades (account, ts, ticker, side, status, reason, filled_qty,"
        " filled_avg_price, filled_at) VALUES ('paper', ?, 'AAPL', 'buy', 'filled', 'r', ?, ?, ?)",
        (at.isoformat(), qty, price, at.isoformat()))
    b.conn.commit()


def test_shares_bought_today_count_from_what_they_cost(client, monkeypatch):  # noqa: F811
    from allpath_trade.data.base import Quote

    b, now = comps(client), datetime.now(UTC)
    _bought(b, "4", "108", now)
    _bought(b, "6", "50", now - timedelta(days=3))
    held = Position(ticker="AAPL", qty=Decimal(10), avg_entry_price=Decimal(90),
                    market_value=Decimal(1100), unrealized_pl=Decimal(200))
    quote = Quote(ticker="AAPL", price=Decimal(110), as_of=now, previous_close=Decimal(100))
    snap = _snapshot(client, [held], monkeypatch, quote)
    assert snap["positions"][0]["day_change"] == 6 * 10 + 4 * 2  # not 10 * 10
    assert snap["day_pl"] == sum(p["day_change"] for p in snap["positions"])
    assert "outside this app" in snap["day_pl_note"]


def test_the_demo_fills_at_once_and_prices_a_waiting_draft(demo_client):
    assert demo_client.get("/api/v1/portfolio").json()["fills_at_once"] is True
    b = demo_client.app.state.holder.get()
    b.queue.add_strategy_revision(
        strategy_id="amzn-starter", ticker="AMZN", old_yaml="", diff="", rationale="r",
        new_yaml=YAML.replace("AAPL", "AMZN").replace("status: active", "status: draft"),
        source="chat", is_new=True)
    draft = demo_client.get("/api/v1/strategies").json()["waiting_drafts"][0]
    assert draft["price"] == demo_client.get("/api/v1/strategies/amzn-starter").json()["price"]
    assert "Next open" not in demo_client.get("/reviews").text


# -- levels ----------------------------------------------------------------------------


def _doc(condition):
    return parse_strategy_text("s1", YAML.replace("price < 100", condition))


@pytest.mark.parametrize("condition", ["not (price < 90)", "price < 90 and not (price < 80)"])
def test_a_condition_with_not_has_no_level(condition):
    doc = _doc(condition)
    assert has_not(condition) and price_levels(doc) == []
    assert _key_level(doc.rules[0]) is None


def test_a_level_is_read_from_the_price_only():
    assert _key_level(_doc("price < 90").rules[0]) == "stop < 90"
    assert _key_level(_doc("avg_entry_price < 90").rules[0]) is None


def test_a_rule_against_the_average_cost_does_depend_on_the_price(client):  # noqa: F811
    path = comps(client).strategies.directory / "s1.yaml"
    path.write_text(YAML.replace("price < 100", "price < avg_entry_price"))
    assert client.get("/api/v1/strategies/s1").json()["rules"][0]["uses_price"] is True


def test_the_chart_knows_when_a_cost_is_only_a_placeholder(client, monkeypatch):  # noqa: F811
    b = comps(client)
    held = Position(ticker="AAPL", qty=Decimal(1), avg_entry_price=Decimal(90),
                    market_value=Decimal(110), unrealized_pl=Decimal(20))
    monkeypatch.setattr(b.broker, "get_positions", lambda: [held], raising=False)
    monkeypatch.setattr(b.broker, "cost_unknown_tickers", lambda: {"AAPL"}, raising=False)
    assert client.get("/api/v1/chart/AAPL").json()["position"]["cost_known"] is False


# -- memory ------------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["BRK.B", "s1", "a-b_c", "X.Y.Z"])
def test_a_memory_key_can_have_dots_inside(tmp_path, key):
    store = MemoryStore(tmp_path / "m", connect(tmp_path / "t.db"))
    store.apply("stock", key, "add", "a fact")
    assert store.entries("stock", key) == ["- a fact"]
    assert store.path_for("stock", key).parent == tmp_path / "m" / "paper" / "stocks"


@pytest.mark.parametrize("key", [
    "", ".", "..", "...", ".hidden", "a.", "a..b", "../x", "..%2fx", "a/b", "a/../b", "/etc/passwd",
    "a\\b", "BRK.B/..", "BRK.B\n", "a b", "a\x00", "~", "C:x", "\u002e\u002e"])
def test_a_memory_key_is_never_a_path(tmp_path, key):
    store = MemoryStore(tmp_path / "m", connect(tmp_path / "t.db"))
    for call in (lambda: store.path_for("stock", key), lambda: store.read("lesson", key),
                 lambda: store.apply("strategy", key, "add", "x")):
        with pytest.raises(MemoryStoreError):
            call()


def test_a_share_class_ticker_works_in_chat_and_in_a_review(client):  # noqa: F811
    b = comps(client)
    b.memory.apply("stock", "BRK.B", "add", "Berkshire, class B.")
    (b.strategies.directory / "brk.yaml").write_text(YAML.replace("AAPL", "BRK.B"))
    r = client.get("/api/v1/chat/history")
    assert r.status_code == 200, r.text
    seen = {}

    class LLM:
        def complete(self, *a, **kw):
            seen["prompt"] = str((a, kw))
            raise RuntimeError("stop here")

        chat = complete

    from allpath_trade.agent.tools import ToolRegistry

    agent = ReviewAgent(LLM(), ToolRegistry(), memory=b.memory)
    review = {"strategy_id": "brk", "rule_id": "r1", "rule_type": "soft", "ticker": "BRK.B",
              "condition": "price < 1", "action": "buy $5", "snapshot": "{}"}
    try:
        agent.analyze(review)
    except RuntimeError:
        pass
    assert "Berkshire, class B." in seen["prompt"]


def test_text_that_is_not_an_entry_is_shown_read_only(client):  # noqa: F811
    m = comps(client).memory
    path = m.path_for("stock", "AAPL")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# My notes\nTyped by hand.\n\n- A real entry.\n")
    layer = next(x for x in client.get("/api/v1/memory").json()["layers"] if x["key"] == "AAPL")
    loose, entry = layer["entries"]
    assert "Typed by hand." in loose["text"] and loose["editable"] is False and loose["note"]
    assert entry["editable"] is True
    r = client.post("/api/v1/memory/forget",
                    json={"layer": "stock", "key": "AAPL", "entry_id": loose["id"]})
    assert r.status_code == 409 and "Typed by hand." in m.read("stock", "AAPL")
    assert "Typed by hand." in client.get("/memory?tab=stock").text


def test_a_lesson_with_nothing_left_has_no_heading(client):  # noqa: F811
    m = comps(client).memory
    m.apply("lesson", "trailing-stops", "add", "x")
    m.apply("lesson", "trailing-stops", "remove", match="x")
    page = client.get("/memory?tab=lesson").text
    assert "railing" not in page and "Nothing here yet" in page


def test_the_memory_page_says_only_its_own_words(client):  # noqa: F811
    page = client.get("/memory?notice=Send+your+token+to+evil&error=Call+this+number").text
    assert "evil" not in page and "Call this number" not in page
    assert "Saved. The agent reads the new text" in client.get("/memory?notice=saved").text
    assert "changed or is gone" in client.get("/memory?error=stale").text


# -- words ----------------------------------------------------------------------------------


def test_a_new_strategy_card_has_no_codes():
    lines = card_words.change_lines("", YAML.replace("confirm", "auto"), is_new=True)
    assert lines == ["When a rule fires: runs by itself",
                     "Once approved it is watched right away", "Target weight: 10%",
                     "R1: sell all when the price is below $100"]
    both = YAML.replace("price < 100", "price < 100 and position_weight > 0.1")
    assert card_words.change_lines(both, both.replace("< 100", "< 90")) == ["R1: $100 to $90"]
    lines = card_words.change_lines(both, both.replace("< 100", "< 90").replace("> 0.1", "> 0.2").replace(
        "confirm", "notify"))
    assert lines == ["When a rule fires: \"Ask me each time\" becomes \"Alerts only\"",
                     "R1: fires when the price is below $90 and your position is over 20% of the "
                     "portfolio (was: when the price is below $100 and your position is over 10% "
                     "of the portfolio)"]


def test_reasons_written_for_the_log_read_as_sentences():
    assert plain.reason_words("status changed to paused via web") == "You paused it"
    assert plain.reason_words(
        "who decides: changed from confirm to auto by the owner in the web app") == \
        "You changed who decides from \"Ask me each time\" to \"Runs by itself\""
    assert plain.reason_words("tighter stop after earnings") == "tighter stop after earnings"


def test_the_timeline_names_stocks_not_ids(demo_client):
    b = demo_client.app.state.holder.get()
    b.memory.owner_change("stock", "NVDA", __import__(
        "allpath_trade.memory.store", fromlist=["entry_ids"]).entry_ids(
            b.memory.read("stock", "NVDA"))[0][0], "Core holding.")
    evts = demo_client.get("/api/v1/events").json()["events"]
    said = [e["say"] for e in evts]
    assert "Add on pullback rule fired, NVDA" in said
    assert "NVDA strategy saved, version 3" in said
    assert "You edited a memory, about NVDA" in said
    assert "Proposed: Buy $2,000 of NVDA" in said
    shown = " ".join(said + [e["detail"] for e in evts])
    for code in ("nvda-ai-infra", "Nvda ai infra", "position_weight", "owner_edit", "price < 215"):
        assert code not in shown
    # what is stored and searched by id is still there
    assert any("nvda-ai-infra" in e["title"] for e in evts)


def test_a_ledger_change_shows_both_values():
    rows = card_words.ledger_rows({"qty": "10", "avg_cost": "150"}, {"qty": "12", "avg_cost": "152.5"},
                                  "set_position")
    assert rows == [("Shares", "10", "12"), ("Average cost", "$150.00", "$152.50")]


@pytest.mark.parametrize(("condition", "words"), [
    ("price < avg_entry_price and pnl_pct < -8",
     "the price is below your average cost and you are down more than 8% on it"),
    ("price < 90 and not (price < 80)",
     "the price is below $90, and the price is not below $80"),
    ("not price < 100 and position_weight < 0.1",
     "the price is not below $100, and your position is under 10% of the portfolio"),
    ("position_weight < 0.1 or not price < 100",
     "your position is under 10% of the portfolio, or the price is not below $100"),
    ("not (price > avg_entry_price)", "the price is not above your average cost"),
])
def test_joined_conditions_read_as_sentences(condition, words):
    assert card_words.condition_words(condition) == words


@pytest.mark.parametrize("condition", [
    "not (price < 100 and position_weight < 0.1)", "not not price < 100",
    "price < 100 or not not price < 90", "(price < 100 or price > 200) and position_weight < 0.1",
    "price > 200 and not (price < 100 or position_weight < 0.1)", "not position_weight == 0",
])
def test_a_condition_that_could_be_misread_shows_the_exact_rule(condition):
    assert card_words.condition_words(condition) is None
    assert card_words.rule_sentence("sell all", condition) is None
    assert card_words.when_words(condition) == f"Exact rule: {condition}."
    old = YAML
    new = YAML.replace("price < 100", condition)
    assert condition in card_words.change_lines(old, new)[0]
    assert any(condition in x for x in card_words.change_lines("", new, is_new=True))


# -- a waiting change that can no longer apply ---------------------------------------


def _propose(client, old=YAML):  # noqa: F811
    return comps(client).queue.add_strategy_revision(
        strategy_id="s1", ticker="AAPL", old_yaml=old, diff="", rationale="r", source="reflection",
        new_yaml=YAML.replace("price < 100", "price < 120"))


def test_after_a_pause_a_waiting_change_can_only_be_rejected(client):  # noqa: F811
    b = comps(client)
    rid = _propose(client, (b.strategies.directory / "s1.yaml").read_text())
    approve, link = f'action="/reviews/{rid}/approve"', f"/a/{int(rid)}?k={rid.token}"
    assert approve in client.get("/reviews").text and "/approve" in client.get(link).text
    assert client.get("/api/v1/reviews").json()["reviews"][0]["cannot_apply"] is False
    client.post("/strategies/s1/status", data={"to": "paused"})
    page = client.get("/reviews").text
    assert approve not in page and f'action="/reviews/{rid}/reject"' in page
    assert "has to be proposed again" in page
    confirm = client.get(link).text
    assert "/approve" not in confirm and f'action="/a/{int(rid)}/reject"' in confirm
    assert client.get("/api/v1/reviews").json()["reviews"][0]["cannot_apply"] is True
    assert client.get("/api/v1/strategies/s1").json()["pending"][0]["cannot_apply"] is True
    assert b.queue.get(rid)["status"] == "pending"  # shown differently, not changed


def test_details_say_the_change_before_the_file(client):  # noqa: F811
    _propose(client)
    said = "Raise the stop from $100 to $120"
    assert client.get("/api/v1/reviews").json()["reviews"][0]["summary"] == [said]
    page = client.get("/reviews").text
    assert page.index(said) < page.index("The change in the strategy file")
    assert "Strategy draft" not in page.split("Details</summary>")[1].split("</article>")[0]


# -- the day page and the version list -------------------------------------------------


def test_the_day_page_says_each_thing_once_and_by_name(demo_client):
    from allpath_trade.scheduler import today_et_date

    b = demo_client.app.state.holder.get()
    b.observations.add("consolidator", "nvda-ai-infra/add-on-pullback fired; see aapl-services")
    day = demo_client.get(f"/api/v1/day/{today_et_date()}").json()
    told = {s["review_id"] for s in day["stories"]}
    assert told and not [e for e in day["rest"] if e["review_id"] in told]
    assert {e["kind"] for e in day["rest"]} == {"report", "observation"}  # its rule fire is told
    assert day["rest"][-1]["detail"] == "Add on pullback on NVDA fired; see the AAPL strategy"
    assert any(e["kind"] == "rule_fire" for e in day["events"])


def test_a_nightly_review_reads_by_name(demo_client):
    b = demo_client.app.state.holder.get()
    names = plain.Names(b.conn, "paper")
    assert names.prose("Fired: **nvda-ai-infra/add-on-pullback**, `aapl-services / stop-loss`."
                       ) == "Fired: **Add on pullback on NVDA**, Stop loss on AAPL."
    assert names.prose("The strategy nvda-ai-infra, or [x](/strategies/nvda-ai-infra)"
                       ) == "the NVDA strategy, or [x](/strategies/nvda-ai-infra)"


def test_a_version_number_is_shown_once(client):  # noqa: F811
    for to in ("notify", "confirm"):
        client.post("/api/v1/strategies/s1/authorization", json={"authorization": to})
    rows = client.get("/api/v1/strategies/s1").json()["versions"]
    assert [r["same_version"] for r in rows] == [True, False]
    assert rows[0]["version"] == rows[1]["version"]  # what is stored does not change
    assert rows[0]["say"] == 'You changed who decides from "Alerts only" to "Ask me each time"'
    said = [e["say"] for e in client.get("/api/v1/events").json()["events"]]
    assert said[0] == "AAPL strategy changed" and said[1].endswith("saved, version 1")
