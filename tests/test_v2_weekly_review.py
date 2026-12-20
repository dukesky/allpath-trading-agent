"""AllPath V2 track D, milestone D5 (allpath_trade/weekly_review.py): facts
in code, prose by the model, numbers checked. Off by default. Synthetic
data only."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from allpath_trade import weekly_review as wr
from allpath_trade.broker.base import OrderIntent, OrderSide
from allpath_trade.lessons import LessonStore
from allpath_trade.llm.base import LLMResponse
from allpath_trade.plan_profile import PlanStore
from allpath_trade.store.app_state import AppState
from tests.test_reflect import make_components, make_settings

WEEK_END = "2026-12-18"  # a Friday
IN_WEEK = datetime(2026, 12, 16, 18, 0, tzinfo=UTC)
LAST_WEEK = datetime(2026, 12, 9, 18, 0, tzinfo=UTC)


class Broker:
    is_paper = True

    def get_account(self):
        return SimpleNamespace(equity=Decimal(20000), cash=Decimal(600),
                               buying_power=Decimal(600))

    def get_positions(self):
        return [SimpleNamespace(ticker="ACME", qty=Decimal(30), market_value=Decimal(2840),
                                avg_entry_price=Decimal(90)),
                SimpleNamespace(ticker="BOLT", qty=Decimal(10), market_value=Decimal(580),
                                avg_entry_price=Decimal(50))]


class Data:
    PRICES = {"ACME": Decimal(92), "BOLT": Decimal(58)}

    def get_quote(self, ticker):
        return SimpleNamespace(price=self.PRICES[ticker])

    def get_bars(self, ticker, days=365):
        return []


def _review(c, ticker, side, *, when, status, price, reason=None, source="sentinel",
            analysis=None, by=None):
    rid = int(c.queue.add(
        strategy_id="t", rule_id="r", ticker=ticker, rule_type="soft", condition="c",
        action="a", snapshot={"price": str(price)}, source=source,
        intent=OrderIntent(ticker=ticker, side=OrderSide(side), notional="500", reason="x")))
    c.conn.execute("UPDATE pending_reviews SET ts=?, status=?, resolved_ts=?, reject_reason=?,"
                   " agent_analysis=?, resolved_by=? WHERE id=?",
                   (when.isoformat(), status, when.isoformat() if status != "pending" else None,
                    reason, json.dumps(analysis) if analysis else None, by, rid))
    c.conn.commit()
    return rid


def seeded(tmp_path):
    c = make_components(tmp_path, broker=Broker(), data=Data())
    plans = PlanStore(c.conn, "paper")
    plans.accept_edit(plans.propose_edit({"max_position_weight": "10%",
                                          "cash_floor_weight": "5%"})["id"], via="web")
    # Last week: one approval that fell, one rejection that rose.
    _review(c, "ACME", "buy", when=LAST_WEEK, status="approved", price=100,
            analysis={"recommendation": "execute"})
    _review(c, "BOLT", "buy", when=LAST_WEEK, status="rejected", price=50)
    # This week: two rejections (one with a reason), one approval, one the agent did itself.
    _review(c, "ACME", "buy", when=IN_WEEK, status="rejected", price=95, reason="too_big")
    _review(c, "BOLT", "buy", when=IN_WEEK, status="rejected", price=57)
    _review(c, "BOLT", "sell", when=IN_WEEK, status="approved", price=57)
    _review(c, "BOLT", "buy", when=IN_WEEK, status="approved", price=57, by="agent")
    # Waiting since Monday.
    _review(c, "ACME", "buy", when=datetime(2026, 12, 14, 15, 0, tzinfo=UTC), status="pending",
            price=96)
    c.conn.execute("INSERT INTO trade_cooloffs (account, ts, ticker, side, notional, conflicts,"
                   " status) VALUES ('paper', ?, 'ACME', 'buy', '900', '[]', 'confirmed'),"
                   " ('paper', ?, 'ZETA', 'buy', '300', '[]', 'dropped')",
                   (IN_WEEK.isoformat(), IN_WEEK.isoformat()))
    c.conn.commit()
    return c


SETTINGS = dict(plan_profile=True, weekly_review=True, lessons=True)


def test_facts_are_computed_and_stated_evenly(tmp_path):
    c = seeded(tmp_path)
    f = wr.facts(c, WEEK_END, settings=make_settings(**SETTINGS))
    assert (f["approved"], f["rejected"]) == (1, 2)       # the agent's own is not the owner's
    assert [(j["status"], j["change"]) for j in f["judged"]] == [
        ("approved", "−8.0%"), ("rejected", "+16.0%")]
    assert f["agent"]["turned_down"] == 2 and len(f["agent"]["bad_calls"]) == 1
    assert [h["code"] for h in f["habits"]] == ["cooloffs", "waiting"]
    assert [g["code"] for g in f["suggestions"]] == ["trim", "cash"]   # at most two
    text = "\n".join(wr.fact_lines(f))
    print(text)
    assert "Weekly review (Dec 14 – Dec 18)" in text
    assert "ACME 14.2% (limit 10.0%, over)" in text and "cash 3.0% (floor 5.0%, under)" in text
    assert "Your decisions this week: 1 approved, 2 rejected." in text
    assert ("you approved buy ACME $500 at $100.00, now $92.00 (−8.0%); you rejected buy BOLT "
            "$500 at $50.00, now $58.00 (+16.0%). A week or two is too short to call any of "
            "them right or wrong.") in text
    assert "you turned down 2 of its 5 proposals" in text
    assert "it recommended buy ACME $500 at $100.00, now $92.00 (−8.0%)" in text
    assert ("You asked for 2 trade(s) that differed from your plan; after the pause you went "
            "ahead with 1 and dropped 1.") in text
    assert "ACME is 14.2% of the portfolio against your limit of 10.0%: about $840 above it." in text
    assert "Cash is 3.0% against your floor of 5.0%: about $400 short." in text
    zh = "\n".join(wr.fact_lines(f, "zh"))
    assert zh.startswith("每周回顾（12月14日 – 12月18日）") and "14.2%" in zh and "−8.0%" in zh


class LLM:
    model = "scripted"

    def __init__(self, payload):
        self.payload, self.calls = payload, []

    def complete(self, messages, tools=None):
        self.calls.append(messages)
        text = self.payload if isinstance(self.payload, str) else json.dumps(self.payload)
        return LLMResponse(text=text)


GOOD = {"reading": "ACME is 14.2% of the portfolio against a 10.0% limit, and one of the two "
                   "trades outside the plan went ahead after the pause.",
        "lesson": {"text": "I add to ACME even when it is already past my own limit.",
                   "source_ref": "review:3"}}


def test_model_prose_is_kept_only_when_its_numbers_are_in_the_facts(tmp_path):
    c = seeded(tmp_path)
    f = wr.facts(c, WEEK_END, settings=make_settings(**SETTINGS))
    lines = wr.fact_lines(f)
    prose, status = wr.write_prose(LLM(GOOD), f, lines)
    assert status == "model" and prose["reading"].startswith("ACME is 14.2%")
    assert prose["lesson"]["source_ref"] == "review:3"
    bad_number = {**GOOD, "reading": "ACME is 24.2% of the portfolio, far past the limit."}
    assert wr.write_prose(LLM(bad_number), f, lines) == (
        {"reading": "", "lesson": None}, "fallback: numbers not in the facts: 24.2")
    promise = {**GOOD, "reading": "ACME will recover, so the 14.2% position is fine."}
    assert wr.write_prose(LLM(promise), f, lines)[1].startswith("fallback: reads as a promise")
    pressure = {**GOOD, "reading": "You must sell ACME this week."}
    assert wr.write_prose(LLM(pressure), f, lines)[1].startswith("fallback: reads as a promise")
    assert wr.write_prose(LLM("not json"), f, lines)[1].startswith("fallback:")
    assert wr.write_prose(None, f, lines)[1] == "fallback: no model configured"
    # A lesson tied to something that is not in the facts, or with a new number, is dropped.
    stray = {**GOOD, "lesson": {"text": "x", "source_ref": "review:999"}}
    assert wr.write_prose(LLM(stray), f, lines)[0]["lesson"] is None
    numbered = {**GOOD, "lesson": {"text": "I lose 37% when I chase.", "source_ref": "review:3"}}
    assert wr.write_prose(LLM(numbered), f, lines)[0]["lesson"] is None


class API:
    sent: list = []

    def __init__(self, token):
        pass

    def send_message(self, chat_id, html, reply_markup=None):
        API.sent.append((chat_id, html))
        return True


def _components(c, **flags):
    app_state = AppState(c.conn)
    app_state.set("telegram_chat_id", "111")
    settings = make_settings(telegram_bot_token="t", web_base_url="https://x.test", **flags)
    return SimpleNamespace(settings=settings, app_state=app_state, accounts={"paper": c},
                           data=Data(), llm_usage=None)


def test_weekly_step_runs_once_on_friday_and_proposes_the_lesson(tmp_path):
    API.sent = []
    c = seeded(tmp_path)
    comps = _components(c, **SETTINGS)
    run = lambda day, llm=GOOD: wr.run_weekly_step(
        comps, api_factory=API, today=date.fromisoformat(day), llm_factory=lambda a: LLM(llm))
    assert run("2026-12-17") is True and API.sent == []          # Thursday: nothing
    assert run("2026-12-18") is True and len(API.sent) == 1
    html = API.sent[0][1]
    assert html.startswith("[Paper] Weekly review (Dec 14 – Dec 18)")
    assert "one of the two trades outside the plan went ahead" in html
    assert "Proposed lesson (#1): I add to ACME even when it is already past my own limit." in html
    assert "https://x.test/review/week/2026-12-18" in html
    lesson = LessonStore(c.conn, "paper").list("proposed")[0]
    assert lesson["origin"] == "weekly" and lesson["source_ref"] == "review:3"
    assert LessonStore(c.conn, "paper").list("active") == []     # proposed, not saved
    # Saturday retry: not rebuilt, not sent again, no second lesson.
    assert run("2026-12-19", llm={"reading": "changed"}) is True and len(API.sent) == 1
    assert len(LessonStore(c.conn, "paper").list("proposed")) == 1
    stored = wr.WeeklyStore(c.conn, "paper").get(WEEK_END)
    assert stored["prose_status"] == "model" and stored["sent_ts"]


def test_bad_prose_falls_back_to_the_facts_and_flag_off_does_nothing(tmp_path):
    API.sent = []
    c = seeded(tmp_path)
    off = _components(c)
    assert wr.run_weekly_step(off, api_factory=API, today=date(2026, 12, 18)) is True
    assert API.sent == [] and wr.WeeklyStore(c.conn, "paper").list() == []
    assert c.conn.execute("SELECT COUNT(*) AS n FROM lessons").fetchone()["n"] == 0
    on = _components(c, **SETTINGS)
    bad = {"reading": "Expect ACME to gain 30% next month.", "lesson": None}
    wr.run_weekly_step(on, api_factory=API, today=date(2026, 12, 18),
                       llm_factory=lambda a: LLM(bad))
    assert len(API.sent) == 1 and "30%" not in API.sent[0][1]
    assert "Looking back on decisions" in API.sent[0][1]
    assert wr.WeeklyStore(c.conn, "paper").get(WEEK_END)["prose_status"].startswith("fallback")


def test_week_end_for():
    assert wr.week_end_for(date(2026, 12, 17)) is None
    assert wr.week_end_for(date(2026, 12, 18)) == "2026-12-18"
    assert wr.week_end_for(date(2026, 12, 20)) == "2026-12-18"


def test_page_and_api(demo_client):
    from tests.helpers import assert_english_only

    c = demo_client.app.state.holder.get()
    assert demo_client.get("/api/v1/weekly").status_code == 404
    assert demo_client.get(f"/review/week/{WEEK_END}").status_code == 404
    c.settings.weekly_review = True
    review = wr.build_review(c.accounts["paper"], WEEK_END, settings=c.settings, data=c.data)
    assert review["prose_status"] == "fallback: no model configured"
    page = demo_client.get(f"/review/week/{WEEK_END}")
    assert page.status_code == 200 and "Weekly review (Dec 14 – Dec 18)" in page.text
    assert "Nothing here is a forecast" in page.text
    assert_english_only(page.text)
    assert demo_client.get("/review/week/2020-01-03").status_code == 404
    body = demo_client.get("/api/v1/weekly").json()
    assert body["reviews"][0]["week_end"] == WEEK_END
    one = demo_client.get(f"/api/v1/weekly/{WEEK_END}").json()
    assert one["text"] == review["text"] and "standing" in one["facts"]
