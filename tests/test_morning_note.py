"""MORNING_NOTE / SHADOW_MORNING_NOTE: what is asked, how an answer acts, the
one Telegram message, quiet rules and the question-first order card. Invented
tickers and prices; a fake Telegram and a fake model."""

from __future__ import annotations

import html
import json
import urllib.error
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from allpath_trade import market_hours, morning_asks, morning_note, repeat_rules
from allpath_trade.agent.review import ReviewAnalysis
from allpath_trade.config import Settings, account_flag
from allpath_trade.llm.base import LLMResponse
from allpath_trade.strategy.model import Rule, RuleState
from allpath_trade.telegram import TelegramAPI
from tests.morning_world import CHAT, FAR, NOW, Morning, plan
from tests.morning_world import DIP_RULE as DIP

DAY = timedelta(days=1)
TAKE = ("take", "soft", "price >= 400", "sell 50%")
STOP = ("stop", "hard", "price < 240", "sell all")


@pytest.fixture
def make(tmp_path, monkeypatch):
    return lambda **kw: Morning(tmp_path, monkeypatch, **kw)


def open_topics(m):
    return [r["topic"] for r in m.asks.open()]


# --- flag, calendar -----------------------------------------------------------

def test_the_flag_is_per_account_and_off_by_default():
    s = Settings(_env_file=None)
    assert not account_flag(s, "morning_note", "paper")
    assert not account_flag(s, "morning_note", "shadow")
    s = Settings(_env_file=None, shadow_morning_note=True)
    assert account_flag(s, "morning_note", "shadow")
    assert not account_flag(s, "morning_note", "paper")


@pytest.mark.parametrize(("day", "trading"), [
    ("2026-11-26", False), ("2026-11-27", True), ("2026-12-25", False), ("2026-04-03", False),
    ("2026-07-03", False), ("2027-06-18", False), ("2027-12-24", False), ("2027-12-31", True),
    ("2026-12-12", False), ("2026-12-08", True)])
def test_trading_days_know_the_regular_holidays(day, trading):
    assert market_hours.is_trading_day(date.fromisoformat(day)) is trading


def test_last_session_is_the_last_one_that_closed():
    monday_morning = datetime(2026, 12, 7, 14, tzinfo=UTC)
    assert market_hours.last_session(monday_morning) == date(2026, 12, 4)
    assert market_hours.last_session(datetime(2026, 12, 7, 22, tzinfo=UTC)) == date(2026, 12, 7)
    after_thanksgiving = datetime(2026, 11, 27, 14, tzinfo=UTC)
    assert market_hours.last_session(after_thanksgiving) == date(2026, 11, 25)


# --- detectors ------------------------------------------------------------------

def test_option_expiry_says_what_it_cost_what_is_left_and_what_doing_nothing_means(make):
    m = make()
    m.quote("DDDD", 108)
    m.option("DDDD", 150, 10, 11, 8.2, 1.35)
    m.option("EEEE", 50, 22, 1, 1)  # further out than 21 days
    m.send()
    [ask] = m.asks.open()
    text = " ".join(ask["why"])
    assert ask["topic"] == "option_expiry" and "10 days left" in ask["title"]
    assert "11 DDDD $150 call contracts (the right to buy at $150)" in text
    assert "You paid $9,020; at the last quote on file about $1,485 of it is left (16%)." in text
    assert "an old one, from Dec 3: $1.35 a share ($135 a contract). Check the price" in text
    assert "rise 39%" in text and "they end worth nothing" in text
    assert [o["label"] for o in ask["options"]] == [
        "Plan to sell half (5)", "Plan to sell all (11)", "Keep them until expiry"]


def test_an_option_without_a_quote_or_a_stock_price_leaves_the_facts_out(make):
    m = make()
    m.option("DDDD", 150, 10, 1, 8.2)
    m.data.get_quote = lambda t: (_ for _ in ()).throw(RuntimeError("no data"))
    m.send()
    [ask] = m.asks.open()
    text = " ".join(ask["why"])
    assert "no price on file" in text and "The stock is at" not in text
    assert "1 DDDD $150 call contract " in text
    assert [o["label"] for o in ask["options"]] == ["Plan to sell it", "Keep it until expiry"]


def test_an_option_past_its_strike_is_not_called_worthless(make):
    m = make()
    m.quote("DDDD", 160)
    m.option("DDDD", 150, 10, 2, 8.2, 11, mark_age=0)
    m.send()
    text = " ".join(m.asks.open()[0]["why"])
    assert "$10 above $150" in text and "200 shares" in text
    assert "worth nothing" not in text and "an old one" not in text


def test_target_near_needs_an_armed_rule_a_holding_and_five_percent(make):
    m = make(strategies={"aaaa": plan("AAAA", TAKE, STOP, cap="80%"),
                         "eeee": plan("EEEE", DIP, cap="80%"),
                         "bbbb": plan("BBBB", ("take", "soft", "price >= 105", "sell all"))})
    m.hold("AAAA", 100, 280, 386)
    m.quote("EEEE", 300)          # 25% away
    m.quote("BBBB", 104)          # near, but nothing held
    m.send()
    [ask] = m.asks.open()
    assert (ask["topic"], ask["subject"]) == ("target_near", "aaaa/take")
    text = " ".join(ask["why"])
    assert "3.6% from $400" in text and "average cost of $280" in text
    assert "price ≥ $400 → sell 50%" in text and "about 50 shares, $20,000" in text


def test_a_stop_close_by_says_what_a_stop_is(make):
    m = make(strategies={"aaaa": plan("AAAA", STOP, cap="80%")})
    m.hold("AAAA", 10, 280, 245)
    m.send()
    assert "where you sell to limit a loss" in m.asks.open()[0]["title"]


def test_overweight_uses_the_strategys_own_maximum(make):
    m = make(strategies={"bbbb": plan("BBBB", FAR, cap="25%"), "aaaa": plan("AAAA", FAR)})
    m.hold("BBBB", 120, 150, 190)
    m.hold("AAAA", 10, 100, 100)
    m.send()
    [ask] = m.asks.open()
    assert ask["subject"] == "BBBB" and "above your limit of 25%" in ask["title"]
    assert ask["options"][0]["label"].startswith("Plan to trim to the limit (~")


def test_view_expiring_leaves_out_answers_the_note_filed_itself(make):
    m = make()
    m.view("AAAA", "Hold until 400", expires_days=4)
    m.view("BBBB", "From an earlier tap", expires_days=4, source="morning_note")
    m.view("CCCC", "Plenty of time", expires_days=20)
    m.send()
    assert [r["said"] for r in m.asks.open()] == ["Hold until 400"]


def test_a_big_move_is_the_headline_and_never_a_question(make):
    m = make(strategies={"aaaa": plan("AAAA", TAKE, cap="80%")})
    m.hold("CCCC", 100, 40, 54.4)
    m.closes("CCCC", 48, 52.75)
    m.hold("AAAA", 10, 280, 386)
    m.closes("AAAA", 340, 386)
    m.hold("BBBB", 10, 100, 107)
    m.closes("BBBB", 100, 107)  # 7%
    text, _ = m.send()
    assert [r["subject"] for r in m.asks.rows()] == ["aaaa/take"]
    assert "Worth knowing: AAAA rose 14% on Mon Dec 7." in text


def test_rule_repeats_counts_only_the_owners_rejections_in_a_row(make):
    m = make(strategies={"eeee": plan("EEEE", DIP)})
    m.rejected("eeee", "dip", "EEEE", 2)
    assert repeat_rules.streak(m.queue, "eeee", "dip") == 2
    m.rejected("eeee", "dip", "EEEE", 5, by="agent")
    assert repeat_rules.streak(m.queue, "eeee", "dip") == 2
    m.send()
    assert open_topics(m) == []
    m.rejected("eeee", "dip", "EEEE", 1)
    m.quote("EEEE", 161)
    m.deck.refresh()
    assert open_topics(m) == ["rule_repeats"]
    m.conn.execute("INSERT INTO pending_reviews (account, ts, strategy_id, rule_id, ticker,"
                   " rule_type, condition, action, snapshot, status, resolved_ts, kind, source)"
                   " VALUES ('shadow', ?, 'eeee', 'dip', 'EEEE', 'hard', '', '', '{}', 'approved',"
                   " ?, 'order', 'sentinel')", (NOW.isoformat(), NOW.isoformat()))
    assert repeat_rules.streak(m.queue, "eeee", "dip") == 0


def test_a_failed_detector_costs_one_topic_and_closes_nothing(make, monkeypatch, capsys):
    m = make()
    m.view("AAAA", "Hold", expires_days=4)
    m.trip()
    m.send()
    assert sorted(open_topics(m)) == ["breaker", "view_expiring"]
    monkeypatch.setitem(morning_asks.DETECTORS, "breaker",
                        lambda c, only: (_ for _ in ()).throw(RuntimeError("boom")))
    m.deck.refresh()
    assert sorted(open_topics(m)) == ["breaker", "view_expiring"]
    assert "breaker could not be checked: boom" in capsys.readouterr().err


# --- one record per matter ------------------------------------------------------

def test_a_matter_is_one_row_and_an_answer_keeps_it_closed(make):
    m = make()
    m.trip()
    m.send()
    m.tap("Leave it on")
    for i in range(1, 4):
        m.now = NOW + i * DAY
        m.deck.refresh()
    [row] = m.asks.rows()
    assert row["status"] == "answered"


def test_a_material_change_brings_it_back_and_says_what_changed(make):
    m = make()
    m.trip("50000")
    m.send()
    m.tap("Leave it on")
    m.ledger.set_cash(Decimal("38000"))  # 24% down
    text, _ = m.send(NOW + DAY)
    assert "You answered “Leave it on” on Tue Dec 8. New since then: the account is now 24%" in text


def test_a_snoozed_ask_is_back_on_its_day(make):
    m = make()
    m.trip()
    m.send()
    m.tap("Ask next week")
    assert m.ask("breaker")["snooze_until"] == "2026-12-15"
    m.now = NOW + 6 * DAY
    m.deck.refresh()
    assert m.ask("breaker")["status"] == "snoozed"
    text, _ = m.send(NOW + 7 * DAY)
    assert "You asked me to come back to this." in text


def test_a_snooze_never_passes_the_deadline(make):
    m = make()
    m.quote("DDDD", 108)
    m.option("DDDD", 150, 6, 2, 8)
    m.send()
    m.tap("Ask again Fri Dec 11")
    assert m.ask("option_expiry")["snooze_until"] == "2026-12-11"
    m.now = NOW + 3 * DAY
    m.deck.refresh()
    assert m.ask("option_expiry")["status"] == "open"


def test_an_ask_past_its_day_closes_and_says_so(make):
    m = make()
    m.view("AAAA", "Hold until 400", expires_days=2)
    m.send()
    text, _ = m.send(NOW + 2 * DAY)
    assert m.ask("view_expiring")["status"] == "expired"
    assert "Closed by itself: Your view on AAAA (its time passed)" in text


def test_an_ask_that_no_longer_holds_closes(make):
    m = make()
    m.trip()
    m.send()
    m.sentinel.breaker.reset()
    text, _ = m.send(NOW + DAY)
    assert "(no longer the case)" in text and open_topics(m) == []


def test_three_a_day_by_deadline_then_money_and_the_rest_counted(make):
    m = make()
    for t, days in (("AAAA", 3), ("BBBB", 4), ("CCCC", 2)):
        m.view(t, "Hold", expires_days=days)
    m.trip()
    m.quote("DDDD", 108)
    m.option("DDDD", 150, 10, 2, 8)
    text, _ = m.send()
    asked = [m.asks.get(i) for i in m.note["ids"]]
    assert [r["ticker"] or r["topic"] for r in asked] == ["DDDD", "breaker", "CCCC"]
    assert "3 questions for you, one tap each. 2 more can wait for another day: " in text
    assert "your view on AAAA; your view on BBBB." in text
    m.deck.refresh()
    assert len(m.deck.ids()) == 3


# --- the note ---------------------------------------------------------------------

def test_a_quiet_day_says_so_without_promising_a_quiet_day(make):
    m = make(strategies={"aaaa": plan("AAAA", TAKE, cap="80%")})
    m.hold("AAAA", 100, 280, 330)
    text, keys = m.send()
    assert "Nothing needs you right now; if a rule fires after the open you will get a card." in text
    assert "Watching: AAAA is 21% from your sell price of $400." in text and keys == []


def test_a_waiting_card_is_not_called_nothing(make):
    m = make()
    m.queue.add(strategy_id="", rule_id="", ticker="AAAA", rule_type="chat", condition="",
                action="buy 1 AAAA", snapshot={}, intent=None, source="chat")
    text, _ = m.send()
    assert text.count("1 card is still waiting for you under Action needed: an order for AAAA."
                      ) == 1 and "Nothing needs you" not in text


@pytest.mark.parametrize(("when", "sent"), [
    (NOW - timedelta(minutes=10), False),           # 08:55
    (NOW, True), (NOW + timedelta(hours=2, minutes=50), True),
    (datetime(2026, 12, 25, 14, 30, tzinfo=UTC), False),   # Christmas
    (datetime(2026, 12, 12, 14, 30, tzinfo=UTC), False)])  # Saturday
def test_it_goes_out_on_trading_mornings_only(make, when, sent):
    m = make()
    assert bool(m.send(when)) is sent


def test_once_a_day_even_after_a_restart(make):
    m = make()
    m.send()
    m.send(NOW + timedelta(minutes=5))
    m.send(NOW + timedelta(hours=4))
    assert len(m.api.notes) == 1
    m.send(NOW + DAY)
    assert len(m.api.notes) == 2


def test_a_failed_send_is_retried_then_given_up_with_the_reason(make, capsys):
    m = make()
    m.trip()
    m.api.fail = True
    assert m.send() is None
    m.api.fail = False
    assert m.send(NOW + timedelta(minutes=5))
    m.api.fail = True
    m.send(NOW + DAY)
    m.send(NOW + DAY + timedelta(hours=3))  # 12:05
    m.send(NOW + DAY + timedelta(hours=3, minutes=5))
    lines = [r["text"] for r in m.conn.execute(
        "SELECT text FROM observations WHERE source = 'morning_note'")]
    assert len(lines) == 1 and "Telegram did not accept the message" in lines[0]
    assert open_topics(m) == ["breaker"]  # kept for the Desk
    assert "questions stay on the Desk" in capsys.readouterr().err


def test_unpaired_telegram_keeps_the_questions(make):
    m = make()
    m.app_state.delete("telegram_chat_id")
    m.trip()
    m.send()
    assert m.note == {}  # it may be connected before noon
    m.send(NOW + timedelta(hours=10, minutes=50))  # 19:55
    assert m.note == {}
    m.send(NOW + timedelta(hours=11))
    assert m.api.notes == {} and open_topics(m) == ["breaker"]
    assert m.note["reason"] == "Telegram is not connected"


def test_the_deck_moves_in_one_message_and_the_next_note_reports(make):
    m = make()
    m.trip()
    m.view("AAAA", "Hold until 400", expires_days=3)
    m.send()
    first = m.note["message_id"]
    m.tap("Leave it on")
    assert "2/2 · Your view on AAAA" in m.text()
    m.tap("Still true")
    assert len(m.api.notes) == 1 and "That was the last question." in m.text()
    text, _ = m.send(NOW + DAY)
    assert "From your answers:" in text and "the safety stop stays on" in text
    assert (str(CHAT), first, None) in m.api.edited_markups


def test_a_missed_note_day_starts_with_the_catch_up_sentence(make):
    m = make(shadow_catch_up=True)
    m.app_state.set("last_seen:shadow", (NOW - 9 * DAY).isoformat())
    from allpath_trade import catch_up

    since = catch_up.away_since(m.app_state, m.components.settings, "shadow", NOW)
    text, _ = m.send()
    if since is not None:
        assert text.splitlines()[1] == catch_up.summary(m.bundle, since, now=NOW)
    else:
        pytest.fail("away was not noticed")


def test_the_stale_holdings_line_moves_into_the_note(make):
    m = make(shadow_holdings_sync=True)
    from allpath_trade.holdings_sync import stale_line

    m.hold("AAAA", 1, 1, 1)
    want = stale_line(m.conn, now=NOW, lang="en", stale_days=7)
    text, _ = m.send()
    assert want and want in text


# --- answers --------------------------------------------------------------------------

def test_an_answer_files_a_view_the_reflection_reads_and_undo_takes_it_back(make):
    m = make()
    m.quote("DDDD", 108)
    m.option("DDDD", 150, 10, 11, 8.2)
    m.send()
    assert m.tap("Plan to sell half") == "[Shadow] Noted."
    [view] = m.views.active(NOW)
    assert view["subject"] == "DDDD" and "Plan to sell half (5)" in view["stance"]
    assert [v["id"] for v in m.views.relevant("DDDD")] or view
    assert ("Noted: you plan to sell 5 DDDD contracts. To sell, place the order at your broker; "
            "tonight's review works from this.") in m.text()
    assert "✓ DDDD" not in m.text()
    assert m.conn.execute("SELECT COUNT(*) FROM shadow_orders WHERE side IN ('buy', 'sell')"
                          ).fetchone()[0] == 0
    m.tap("↩️ Undo")
    assert m.views.active(NOW) == [] and m.ask("option_expiry")["status"] == "open"


def test_the_breaker_reset_asks_twice_and_undo_restores_all_of_it(make):
    m = make()
    m.trip("60000")
    breaker = m.sentinel.breaker
    keys = (breaker._peak_key, breaker._tripped_key, breaker._alert_level_key)
    before = [m.app_state.get(k) for k in keys]
    m.send()
    m.tap("Reset it")
    assert breaker.tripped_at() is not None
    assert "drops from $51,000 to about $42,500, which leaves about $8,500 more room" in m.text()
    assert m.labels() == ["Yes, reset", "Back, no reset"]
    m.tap("Back")
    assert "Reset it" in m.labels() and breaker.tripped_at() is not None
    m.tap("Reset it")
    m.tap("Yes")
    assert breaker.tripped_at() is None and breaker.peak() is None
    m.tap("↩️ Undo")
    assert [m.app_state.get(k) for k in keys] == before


def test_undo_ends_with_the_next_note(make):
    m = make()
    m.trip()
    m.send()
    m.tap("Leave it on")
    undo = m.button("↩️")
    old = m.note["message_id"]
    m.send(NOW + DAY)
    assert "older note" in m.press(undo, message_id=old)
    assert m.deck.undo(m.ask("breaker")["id"]) == "late"


def test_a_view_is_kept_or_dropped(make):
    m = make()
    m.view("AAAA", "Hold until 400", expires_days=3)
    m.view("BBBB", "Hold", expires_days=4)
    m.send()
    m.tap("Still true")
    m.tap("Drop it")
    [kept] = m.views.active(NOW)
    assert kept["stance"] == "Hold until 400" and kept["source"] == "checkin"
    assert kept["expires_ts"][:10] == "2027-01-07"
    m.press(m.shown()[1][-1][1]["callback_data"])  # undo the drop
    assert {v["subject"] for v in m.views.active(NOW)} == {"AAAA", "BBBB"}


def test_double_taps_stale_messages_and_strangers(make):
    m = make()
    m.trip()
    m.view("AAAA", "Hold", expires_days=3)
    m.send()
    data = m.button("Leave it on")
    assert m.press(data, user=999) is None and m.asks.rows("answered") == []
    assert "older note" in m.press(data, message_id=12345)
    assert "older note" in m.press(data[:-16] + "0" * 16)
    m.press(data)
    assert m.press(data) == "[Shadow] Already answered."
    keep = m.button("Still true")
    m.press(keep)
    m.press(keep)
    assert len(m.conn.execute("SELECT id FROM views").fetchall()) == 2
    assert all(len(b["callback_data"].encode()) <= 64 for r in m.shown()[1] for b in r)


def test_moved_facts_are_shown_before_a_tap_counts(make):
    m = make(strategies={"aaaa": plan("AAAA", TAKE, cap="90%")})
    m.hold("AAAA", 100, 280, 382)
    m.send()
    m.quote("AAAA", 397)
    assert "Something changed" in m.tap("Keep $400")
    assert m.ask("target_near")["status"] == "open" and "$397" in m.text()
    m.tap("Keep $400")
    assert m.ask("target_near")["status"] == "answered"


def test_a_tap_on_a_matter_that_is_over_closes_it(make):
    m = make()
    m.trip()
    m.send()
    data = m.button("Leave it on")
    m.sentinel.breaker.reset()
    assert "no longer the case" in m.press(data)
    assert m.ask("breaker")["status"] == "expired" and m.views.active(NOW) == []


def test_a_strategy_change_resolves_through_the_review_queue(make):
    old = plan("AAAA", TAKE, STOP, cap="80%")
    m = make(strategies={"aaaa": old})
    m.hold("AAAA", 10, 280, 330)
    rid = int(m.queue.add_strategy_revision(
        strategy_id="aaaa", ticker="AAAA", old_yaml=old, diff="",
        new_yaml="version: 2" + old.replace("price < 240", "price < 280"),
        rationale="The stop should follow."))
    text, _ = m.send()
    assert "Stop price: from $240 up to $280" in text and "Why: The stop should follow." in text
    m.tap("Approve")
    assert m.queue.get(rid)["status"] == "pending"
    m.tap("Yes")
    row = m.queue.get(rid)
    assert row["status"] == "approved" and "price < 280" in (
        m.components.settings.strategies_dir / "shadow" / "aaaa.yaml").read_text()
    assert "is in place" in m.text() and not any("Undo" in x for x in m.labels())


def test_a_change_decided_on_its_own_card_closes_the_question(make):
    old = plan("AAAA", STOP)
    m = make(strategies={"aaaa": old})
    rid = int(m.queue.add_strategy_revision(
        strategy_id="aaaa", ticker="AAAA", old_yaml=old, diff="",
        new_yaml="version: 2" + old.replace("price < 240", "price < 280"), rationale="Follow."))
    m.send()
    m.queue.reject(rid)
    m.deck.sync()
    row = m.ask("pending_revision")
    assert (row["status"], row["answer"]) == ("answered", "reject")


def test_a_tap_after_the_change_was_decided_elsewhere_says_so(make):
    old = plan("AAAA", STOP)
    m = make(strategies={"aaaa": old})
    rid = revision(m, old, old.replace("240", "280"))
    m.send()
    data = m.button("Approve")
    m.queue.reject(rid)
    assert "Already answered" in m.press(data)
    row = m.ask("pending_revision")
    assert (row["status"], row["answer"]) == ("answered", "reject")


# --- one bad fact, stale buttons, nagging, undo ---------------------------------------------

@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 0.0])
@pytest.mark.parametrize("which", [0, 1])
def test_a_close_that_is_no_number_costs_one_line(make, bad, which):
    m = make()
    m.hold("AAAA", 10, 280, 330)
    m.hold("CCCC", 10, 40, 54)
    m.closes("CCCC", 48, 54)
    m.closes("AAAA", *((bad, 330) if which == 0 else (300, bad)))
    text, _ = m.send()
    assert "Worth knowing: CCCC rose 13%" in text and "AAAA rose" not in text


@pytest.mark.parametrize("part", ["moves", "watching", "catch_up.away_since", "Deck._came_of",
                                  "Deck._account", "Deck._yesterday", "Deck.cards", "find_all"])
def test_any_optional_part_can_fail_without_the_note(make, monkeypatch, capsys, part):
    m = make(shadow_catch_up=True)
    m.trip()
    m.deck.refresh()
    if part == "watching":
        monkeypatch.setattr(morning_asks, "_levels", lambda *a: 1 / 0)
    else:
        monkeypatch.setattr(f"allpath_trade.morning_note.{part}", lambda *a, **kw: 1 / 0)
        if part == "Deck.cards":
            monkeypatch.setattr(morning_note.Deck, "closing", lambda self, ids: [])
    text, _ = m.send()
    assert "The safety stop" in text and m.note["sent"] is True


def test_a_tap_only_ever_means_the_words_on_the_button(make):
    m = prepared(make, {"headline": "", "ask": ASK})
    m.send()
    row = m.ask("view_conflict")
    data = m.button("Still no selling")
    # the model words it again under the live message: the shown question stays
    m.app_state.delete("morning_model:shadow")
    morning_note.prepare(m.components, now=NOW + timedelta(hours=8), llm=Model({
        "headline": "", "ask": {**ASK, "options": ["Sell half", "Still no selling"]}}))
    assert m.ask("view_conflict")["options"] == row["options"]
    # and even with the stored answers changed, the button keeps its meaning
    m.conn.execute("UPDATE asks SET options = ? WHERE id = ?",
                   (json.dumps(row["options"][::-1]), row["id"]))
    m.press(data)
    assert m.views.active(NOW)[-1]["stance"].endswith("Still no selling")


def test_the_share_count_filed_is_the_one_on_the_button(make):
    m = make(strategies={"bbbb": plan("BBBB", FAR, cap="25%")})
    m.hold("BBBB", 120, 150, 190)
    m.send()
    label = next(x for x in m.labels() if x.startswith("Plan to trim"))
    m.quote("BBBB", 194)   # inside three percent, another share count
    m.deck.refresh()
    assert m.ask("overweight")["options"][0]["label"] != label
    m.tap("Plan to trim")
    assert m.ask("overweight")["answer_label"] == label


def test_a_button_whose_words_are_gone_does_nothing(make):
    m = make()
    m.trip()
    m.send()
    data = m.button("Leave it on")
    assert "Something changed" in m.press(data.replace(data[4:12], "00000000"))
    assert m.ask("breaker")["status"] == "open" and m.views.active(NOW) == []


def test_an_ask_shown_twice_steps_back_until_it_has_news(make):
    m = make()
    for i in range(4):
        m.option(f"D{'ABCD'[i]}", 150, 20, 2, 9 - i)
    m.trip("50000")
    shown = []
    for i in range(3):
        m.send(NOW + i * DAY)
        shown.append(m.asks.get(m.note["ids"][0])["ticker"])
    assert shown == ["DA", "DA", "DB"]
    first = next(r for r in m.asks.rows("open") if r["ticker"] == "DA")
    assert first["id"] not in m.note["ids"] and first["id"] in [r["id"] for r in m.deck.later(
        m.note["ids"])]
    assert "2 more can wait for another day: DA options" in m.text()
    m.asks.on_show(first["id"], m.note["date"])
    m.option("DA", 150, 20, 2, 9)
    m.now = NOW + 13 * DAY   # its last week: the stage changed
    m.deck.refresh()
    assert m.asks.get(first["id"])["shown"] == 0
    assert "New since you last saw this: 7 days left now." in m.asks.get(first["id"])["changed"]


def test_a_stepped_back_ask_returns_near_its_deadline(make):
    m = make()
    m.view("AAAA", "Hold", expires_days=4)
    m.send()
    row = m.ask("view_expiring")
    m.conn.execute("UPDATE asks SET shown = 5, due = '2026-12-13' WHERE id = ?", (row["id"],))
    assert m.deck._line() == []
    m.conn.execute("UPDATE asks SET due = '2026-12-11' WHERE id = ?", (row["id"],))
    assert [r["id"] for r in m.deck._line()] == [row["id"]]


def test_a_change_about_to_expire_goes_first(make):
    old = plan("AAAA", STOP)
    m = make(strategies={"aaaa": old})
    m.quote("DDDD", 108)
    m.option("DDDD", 150, 2, 2, 8)
    rid = int(m.queue.add_strategy_revision(
        strategy_id="aaaa", ticker="AAAA", old_yaml=old, diff="",
        new_yaml="version: 2" + old.replace("price < 240", "price < 280"), rationale="Follow."))
    m.conn.execute("UPDATE pending_reviews SET expires_ts = ? WHERE id = ?",
                   ((NOW + 3 * DAY).isoformat(), rid))
    m.send()
    assert [m.asks.get(i)["topic"] for i in m.note["ids"]] == ["pending_revision", "option_expiry"]


@pytest.mark.parametrize("again", [True, False])
def test_undoing_a_reset_never_overwrites_a_newer_trip(make, again):
    m = make()
    m.trip("60000")
    b = m.sentinel.breaker
    m.send()
    m.tap("Reset it")
    m.tap("Yes, reset")
    m.app_state.set(b._peak_key, "52000")
    if again:
        m.app_state.set(b._tripped_key, NOW.isoformat())
    said = m.tap("↩️ Undo")
    assert m.app_state.get(b._peak_key) == ("52000" if again else "60000")
    assert (b.tripped_at() == NOW.isoformat()) is again and ("gone on again" in said) is again
    assert not again or not any("Undo" in x for x in m.labels())


def revision(m, old, new, why="Tidy up.", *, sid="aaaa", source="reflection", days=0) -> int:
    rid = int(m.queue.add_strategy_revision(
        strategy_id=sid, ticker=sid.upper(), old_yaml=old, diff="", new_yaml="version: 2" + new,
        rationale=why, source=source))
    m.conn.execute("UPDATE pending_reviews SET ts = ? WHERE id = ?",
                   ((NOW - days * DAY).isoformat(), rid))
    m.conn.commit()
    return rid


def test_no_key_change_is_hidden_behind_and_more(make):
    rules = [(f"r{i}", "hard", f"price >= {i}00", "sell 10%") for i in (5, 6, 7, 8)]
    moved = [(i, t, c.replace("00", "10"), a) for i, t, c, a in rules]
    old = plan("AAAA", *rules, STOP, cap="80%")
    m = make(strategies={"aaaa": old})
    m.hold("AAAA", 10, 280, 330)
    revision(m, old, plan("AAAA", *moved, cap="80%", auth="auto"), source="chat", days=1)
    text, _ = m.send()
    assert "hard rules place orders without asking" in text and "stop: removed" in text
    assert "and 2 more changes, on the Desk" in text
    assert "Sell price: from $500 up to $510 (r5)" in text


def test_a_moved_stop_is_never_left_off_and_one_more_is_singular(make):
    rules = [(f"r{i}", "hard", f"price >= {i}00", "sell 10%") for i in (5, 6, 7, 8)]
    moved = [(i, t, c.replace("00", "10"), a) for i, t, c, a in rules]
    old = plan("AAAA", *rules, STOP, cap="80%")
    m = make(strategies={"aaaa": old})
    m.hold("AAAA", 10, 280, 330)
    revision(m, old, plan("AAAA", *moved, (*STOP[:2], "price < 200", STOP[3]), cap="80%"))
    text, _ = m.send()
    assert "· Stop price: from $240 down to $200\n" in text
    assert "and 1 more change, on the Desk" in text
    assert "At today's price of $330 this change does not trade anything right away." in text


def test_a_negative_account_value_leaves_the_share_out(make):
    m = make(strategies={"aaaa": plan("AAAA", ("take", "soft", "price >= 340", "sell 50%"))})
    m.ledger.set_cash(Decimal(-40000))
    m.hold("AAAA", 100, 200, 330)
    m.send()
    text = " ".join(m.ask("target_near")["why"])
    assert "average cost of $200." in text and "of the portfolio" not in text


def test_two_strategies_on_one_stock_are_one_question_with_the_tighter_limit(make):
    m = make(strategies={"a1": plan("AAAA", FAR, cap="12%"), "a2": plan("AAAA", FAR, cap="10%")})
    m.hold("AAAA", 100, 280, 330)
    m.send()
    [ask] = m.asks.open()
    assert "above your limit of 10%" in ask["title"]


@pytest.mark.parametrize("filler", ["<", "&", "x", "😀"])
def test_the_message_fits_and_the_question_survives(make, filler):
    m = make()
    m.trip()
    note = {"token": "t", "head": ["Tue Dec 8", *[filler * 900] * 9], "later": []}
    m.send()
    note["ids"] = m.note["ids"]
    text, _, shown = m.deck.render(note)
    assert len(text.encode("utf-16-le")) // 2 <= 4096 and shown
    assert "<b>1/1 · The safety stop (drawdown breaker) is still on</b>" in text
    assert "If you do nothing it stays on" in text and text.endswith("reply")
    m.conn.execute("UPDATE asks SET why = ?", (json.dumps([filler * 5000, "The last line."]),))
    text, _, _ = m.deck.render(note)
    assert len(text.encode("utf-16-le")) // 2 <= 4096
    assert "1/1 · The safety stop" in text and "The last line." in text


# --- words -----------------------------------------------------------------------------------

def test_answers_collapse_into_one_line_and_the_waiting_ones_have_names(make):
    m = make(strategies={"bbbb": plan("BBBB", FAR, cap="25%")}, web_base_url="https://desk.example")
    m.quote("DDDD", 108)
    m.option("DDDD", 150, 10, 11, 8.2)
    m.view("AAAA", "Hold", expires_days=2)
    m.view("CCCC", "Hold", expires_days=3)
    m.hold("BBBB", 120, 150, 190)
    text, _ = m.send()
    assert "1 more can wait for another day: your view on CCCC." in text
    assert text.endswith('↩️ You can also just reply · '
                         '<a href="https://desk.example/?account=shadow">Open the Desk</a>')
    assert "The buttons only note your plan; they place no order." in text
    m.tap("Keep them")
    m.tap("Leave it")
    assert ("Noted 2: the DDDD options stay until expiry; BBBB stays above its limit for now. "
            "None of it has traded.") in m.text()


def test_a_long_button_has_its_own_row(make):
    m = make()
    m.quote("DDDD", 108)
    m.option("DDDD", 150, 10, 11, 8.2)
    m.send()
    assert [[b["text"] for b in r] for r in m.shown()[1]][:2] == [
        ["Plan to sell half (5)", "Plan to sell all (11)"], ["Keep them until expiry"]]
    rows = morning_note._layout([{"text": x} for x in (
        "短", "让代理改规则（打开聊天）啊啊啊啊", "先不动", "减", "x" * 25)])
    assert [len(r) for r in rows] == [1, 1, 2, 1]


@pytest.mark.parametrize(("days", "price", "says"), [
    (1, 300, "since yesterday."), (1, 280, "The biggest part of it is AAAA: −$5,000."),
    (3, 330, "since Dec 8.")])
def test_the_account_line_says_since_when_and_what_moved_it(make, days, price, says):
    m = make()
    m.hold("AAAA", 100, 280, 330)
    m.hold("BBBB", 100, 100, 100)
    m.send()
    m.quote("AAAA", price)
    text, _ = m.send(NOW + days * DAY)
    assert says in text
    if price == 300:
        assert "biggest part" in text  # 3.2% down


def test_the_main_holding_is_left_out_when_holdings_changed(make):
    m = make()
    m.hold("AAAA", 100, 280, 330)
    m.send()
    m.hold("AAAA", 50, 280, 280)
    text, _ = m.send(NOW + DAY)
    assert "since yesterday" in text and "biggest part" not in text


def test_the_same_quote_is_not_said_twice(make):
    m = make(strategies={"aaaa": plan("AAAA", TAKE, cap="80%")})
    m.hold("AAAA", 10, 280, 386)
    m.closes("AAAA", 340, 386)
    m.view("AAAA", "Half goes at the target")
    text, _ = m.send()
    assert "AAAA rose 14%" in text and text.count("Half goes at the target") == 1


@pytest.mark.parametrize(("days", "label"), [
    (1, None), (2, "Ask again Wed Dec 9"), (3, "Ask again Wed Dec 9")])
def test_an_ending_view_can_wait_while_a_note_is_left(make, days, label):
    m = make()
    m.view("AAAA", "Hold", expires_days=days, at=NOW)
    m.send()
    assert next((x for x in m.labels() if x.startswith("Ask")), None) == label
    if label:
        m.tap(label)
        m.deck.refresh()
        assert m.ask("view_expiring")["status"] == "snoozed"
        m.send(NOW + DAY)
        assert m.ask("view_expiring")["status"] == "open"


# --- second dry run ---------------------------------------------------------------------

LONG = ("Owner is willing to wait for AAAA and intends to sell between a third and a half of the "
        "position on a rebound towards 400, but not before; he does not want to add. He may "
        "look again later.")


def test_a_view_in_the_other_language_is_only_shown_where_it_is_needed(make):
    m = make(lang="zh", strategies={"aaaa": plan("AAAA", TAKE, cap="80%")})
    m.hold("AAAA", 10, 280, 386)
    m.view("AAAA", LONG, expires_days=4)
    text, _ = m.send()
    assert "你说过" not in text and "Owner" not in text          # target_near does without
    assert m.ask("view_expiring") is None                        # a line may still come tonight
    m.now = NOW + 2 * DAY                                        # its last day but one
    m.deck.refresh()
    said = m.ask("view_expiring")["said"]
    assert said.startswith("Owner is willing") and len(said) <= 160 and "He may" not in said
    m.view("AAAA", "反弹到 400 先卖一半。其余不动。", expires_days=20, at=NOW - timedelta(hours=1))
    m.send(NOW + 3 * DAY)
    assert m.text().count("可以改天再说") <= 1
    assert "你之前的意思：反弹到 400 先卖一半。\n" in m.text() and "“反弹" not in m.text()


@pytest.mark.parametrize(("line", "shown"), [
    ("反弹到 400 附近时先卖三分之一到一半，之前不卖也不加仓", True),
    ("反弹到 450 附近时先卖一半", False),             # a number that is not there
    ("Sell a third to a half near 400", False),       # not the account's language
    ("到 400 先卖。之后再看情况", False), ("先拿着" * 20, False), (7, False)])
def test_the_model_puts_a_view_in_one_short_line(make, line, shown):
    m = make(lang="zh", strategies={"aaaa": plan("AAAA", TAKE, cap="80%")})
    m.hold("AAAA", 10, 280, 386)
    vid = m.view("AAAA", LONG)
    model = Model({"headline": "", "ask": None, "views": {str(vid): line}})
    morning_note.prepare(m.components, llm=model, now=EVENING)
    assert ("Views to put in one line" in model.asked) and f"id {vid} (AAAA): Owner" in model.asked
    text, _ = m.send()
    assert ("你之前的意思：反弹到 $400 附近时先卖三分之一到一半，之前不卖也不加仓" in text) is shown
    assert shown or "你之前的意思" not in text
    morning_note.prepare(m.components, llm=model, now=EVENING + DAY)
    assert ("Views to put in one line" in model.asked) is not shown       # kept by id and text


@pytest.mark.parametrize(("stance", "at", "asked"), [
    ("Sell half before 2026-12-04", NOW - 20 * DAY, False),
    ("Wait for the report on Dec 4", NOW - 20 * DAY, False),
    ("12月4日之前先不动", NOW - 20 * DAY, False),
    ("Decide between Dec 4 and Dec 20", NOW - 20 * DAY, True),
    ("Bought on 2026-10-02, hold", NOW - 20 * DAY, True),      # not a date it runs to
    ("Trim 1/3 at 400", NOW - 20 * DAY, True), ("Hold until Dec 8", NOW - 20 * DAY, True)])
def test_a_view_over_by_its_own_dates_is_not_asked(make, stance, at, asked):
    m = make()
    m.view("AAAA", stance, expires_days=22, at=at)
    m.send()
    assert open_topics(m) == (["view_expiring"] if asked else [])


def test_a_replaced_view_ends_without_a_word(make):
    m = make()
    m.view("AAAA", "Hold", expires_days=4)
    m.trip()
    m.send()
    assert open_topics(m) == ["breaker", "view_expiring"]
    newer = m.view("AAAA", "Sell on a rebound", expires_days=20)
    m.views.set_expiry(newer, NOW.isoformat())             # even once the newer one is over
    text, _ = m.send(NOW + DAY)
    assert open_topics(m) == ["breaker"] and "Closed by itself" not in text


def test_a_year_is_read_around_new_year():
    def ended(text, filed, today):
        view = {"ts": filed, "stance": text, "horizon": "", "invalidation": ""}
        return morning_asks.view_ended(view, date.fromisoformat(today))

    assert not ended("Hold until Jan 15", "2026-12-20T15:00:00+00:00", "2026-12-30")
    assert ended("Hold until Jan 15", "2026-12-20T15:00:00+00:00", "2027-01-16")


def test_a_chat_draft_becomes_a_question_after_a_day(make):
    old = plan("AAAA", STOP)
    m = make(lang="zh", strategies={"aaaa": old})
    rid = revision(m, old, old.replace("240", "280"), source="chat")
    m.now = NOW + timedelta(hours=20)
    m.deck.refresh()
    assert open_topics(m) == [] and "还有 1 张卡在 Desk 等你决定：“AAAA plan” 的改法。" == m.deck.cards()
    text, _ = m.send(NOW + 9 * DAY)      # Dec 17
    assert "1/1 · “AAAA plan” 的改法等了 9 天，要不要用？" in text and "张卡" not in text
    m.tap("批准")
    m.tap("确定")
    assert m.queue.get(rid)["status"] == "approved"


def test_a_change_that_cannot_be_approved_says_which_and_why(make):
    old = plan("AAAA", STOP)
    m = make(strategies={"aaaa": old, "bbbb": plan("BBBB", FAR)})
    revision(m, old + "# older\n", old.replace("240", "280"), source="chat", days=9)
    revision(m, "", "\nname: [", sid="bbbb", days=1)
    text, _ = m.send()
    assert open_topics(m) == [] and "2 cards are still waiting for you under Action needed: " in text
    assert ("the change to “AAAA plan”, which can no longer be approved because the plan was "
            "changed after it was drafted") in text
    assert "“BBBB plan”, which can no longer be approved because" in text
    assert "Nothing needs you" not in text


@pytest.mark.parametrize(("after", "touches"), [
    (("dip", "hard", "price <= 170", "buy $1000"), True),
    (("dip", "hard", "price <= 225", "buy $1000", ", state: disabled"), True),
    (None, True), (DIP[:4], False)])
def test_a_waiting_change_takes_the_place_of_the_repeated_rule(make, after, touches):
    old = plan("EEEE", DIP[:4], FAR, cap="90%")
    m = make(strategies={"eeee": old})
    m.hold("EEEE", 5, 200, 161)
    m.rejected("eeee", "dip", "EEEE", 3)
    m.deck.refresh()
    assert open_topics(m) == ["rule_repeats"]
    far = (*FAR[:2], "price > 950", FAR[3])
    revision(m, old, plan("EEEE", *([after] if after else []), far, cap="90%"), sid="eeee")
    text, _ = m.send()
    assert sorted(open_topics(m)) == ["pending_revision"] + ["rule_repeats"] * (not touches)
    assert "Closed by itself" not in text
    assert ("It changes the rule you keep turning down." in text) is touches
    card, keys = m.fire()
    assert ("“EEEE plan” has a change waiting for your yes or no that would change this rule."
            in card) is touches
    assert any(b["text"].startswith("🔧") for r in keys for b in r) is not touches
    assert any(b["text"].startswith("🔕") for r in keys for b in r)


@pytest.mark.parametrize(("lang", "raw", "want"), [
    ("en", "AAAA fell 4.7712% on 2026-12-07.", "AAAA fell 4.8% on Mon Dec 7."),
    ("zh", "AAAA 在 2026-12-07 跌了 4.7712%", "AAAA 在 12月7日 周一 跌了 4.8%"),
    ("en", "AAAA fell 4.7912% on 2026-12-07.", ""),        # the number as written is not there
    ("en", "AAAA fell. It may fall more.", ""), ("en", "AAAA " + "really " * 40 + "fell.", ""),
    ("zh", "AAAA fell on 2026-12-07.", ""), ("zh", "AAAA 跌了" + "很多很多" * 14, "")])
def test_the_headline_is_one_short_sentence_in_the_notes_own_format(make, lang, raw, want):
    m = make(lang=lang)
    got, ask = morning_asks.check_model(
        {"headline": raw}, "AAAA moved -4.7712% on 2026-12-07", m.deck.ctx, m.asks)
    assert (got, ask) == (want, None)


def test_the_model_is_told_what_question_one_says(make):
    m = make()
    m.trip()
    model = Model({"headline": "", "ask": None})
    morning_note.prepare(m.components, llm=model, now=EVENING)
    assert "Question 1: The safety stop (drawdown breaker) is still on (The account" in model.asked
    assert "never repeat what question 1 already says" in " ".join(morning_asks.PROMPT.split())


def test_far_off_options_of_one_expiry_take_two_places_at_most(make):
    m = make()
    for t in ("DA", "DB", "DC"):
        m.quote(t, 100)
        m.option(t, 150, 10, 2, 8)
    m.quote("DD", 100)
    m.option("DD", 110, 17, 2, 8)
    m.send()
    assert [m.asks.get(i)["ticker"] for i in m.note["ids"]] == ["DA", "DB", "DD"]
    m.quote("DC", 145)                                      # no longer far off
    m.send(NOW + DAY)
    assert "DC" in [m.asks.get(i)["ticker"] for i in m.note["ids"]]


def test_the_ledger_reminder_is_the_last_thing_said(make, monkeypatch):
    m = make(lang="zh", shadow_holdings_sync=True, web_base_url="https://desk.example")
    from allpath_trade import holdings_sync

    monkeypatch.setattr(holdings_sync, "last_sync",
                        lambda conn: {"ts": (NOW - 40 * DAY).isoformat()})
    m.trip()
    text, _ = m.send()
    blocks = text.split("\n\n")
    assert blocks[-2].startswith("Shadow 账本上次和真实账户对账是 40 天前") and "安全刹车" in blocks[-3]
    m.tap("先不动")
    assert m.text().split("\n\n")[-2] == blocks[-2]


def test_only_the_very_first_note_may_go_out_in_the_afternoon(make):
    m = make()
    assert m.send(NOW + timedelta(hours=10, minutes=50))[0].count("if a rule fires you will") == 1
    m.send(NOW + DAY + timedelta(hours=3))                  # 12:05
    assert len(m.api.notes) == 1 and m.note["reason"].endswith("between 09:00 and 12:00 ET")
    m.send(NOW + 2 * DAY + timedelta(hours=3))              # a missed day is not a new start
    assert len(m.api.notes) == 1


def test_a_day_without_telegram_leaves_the_first_note_first(make):
    m = make()
    m.app_state.delete("telegram_chat_id")
    m.send(NOW + timedelta(hours=11))
    assert m.note["sent"] is False
    m.app_state.set("telegram_chat_id", str(CHAT))
    assert m.send(NOW + DAY + timedelta(hours=6))


def test_a_change_put_off_is_not_called_nothing(make):
    old = plan("AAAA", STOP)
    m = make(lang="zh", strategies={"aaaa": old})
    revision(m, old, old.replace("240", "280"))
    m.send()
    m.tap("下周再问")
    assert "先放着、还在等你决定的：AAAA 的计划修改（12月15日 周二 再问）。" in m.text()
    assert "现在没有要你处理的事" not in m.text()
    text, _ = m.send(NOW + DAY)
    assert "先放着、还在等你决定的" in text and "现在没有要你处理的事" not in text


# --- talking ----------------------------------------------------------------------------

def reply(m, text, message_id):
    m.poller._handle_update({"update_id": 2, "message": {
        "message_id": 900, "chat": {"id": CHAT, "type": "private"}, "from": {"id": CHAT},
        "text": text, "reply_to_message": {"message_id": message_id, "text": "the note"}}})


def test_a_typed_reply_reaches_the_agent_with_the_question(make):
    m = make()
    m.trip()
    m.send()
    reply(m, "leave it a bit longer", m.note["message_id"])
    [call] = m.chats["shadow"].calls
    assert "The safety stop (drawdown breaker) is still on" in call["text"]
    assert call["text"].startswith("[Morning note") and "leave it a bit longer" in call["text"]
    reply(m, "hello", 4)
    assert len(m.chats["shadow"].calls) + len(m.chats["paper"].calls) == 2


def test_a_view_given_in_chat_closes_the_question(make):
    m = make()
    m.quote("DDDD", 108)
    m.option("DDDD", 150, 10, 2, 8)
    m.send()
    send = m.chats["shadow"].send

    def answer(text, **kw):
        m.now = NOW + timedelta(minutes=2)
        m.view("DDDD", "Hold to the end", at=m.now)
        return send(text, **kw)

    m.chats["shadow"].send = answer
    m.tap("💬 Talk")
    assert m.ask("option_expiry")["status"] == "answered"
    assert "Answered in chat: Hold to the end\n" in m.text()


# --- the model's part ----------------------------------------------------------------------

class Model:
    def __init__(self, reply):
        self.reply, self.calls, self.asked = reply, 0, ""

    def complete(self, messages, tools=None):
        self.calls += 1
        self.asked = messages[-1]["content"]
        if isinstance(self.reply, Exception):
            raise self.reply
        return LLMResponse(text=json.dumps(self.reply))


ASK = {"topic": "view_conflict", "subject": "AAAA", "title": "AAAA: still no selling?",
       "why": "The price is 330.", "options": ["Still no selling", "Sell half"]}
EVENING = NOW - timedelta(hours=16)


def prepared(make, reply, **flags):
    m = make(**flags)
    m.hold("AAAA", 10, 280, 330)
    m.view("AAAA", "No selling before 400")
    model = Model(reply)
    morning_note.prepare(m.components, llm=model, now=EVENING)
    morning_note.prepare(m.components, llm=model, now=EVENING)
    assert model.calls == 1 or isinstance(reply, Exception)
    return m


def test_the_model_may_word_the_headline_and_add_one_question(make):
    m = prepared(make, {"headline": "AAAA trades at 330.", "ask": ASK})
    text, _ = m.send()
    assert "Worth knowing: AAAA trades at $330." in text and "still no selling?" in text
    m.tap("Plan to sell half")
    assert "Plan to sell half" in m.views.active(NOW)[-1]["stance"]


@pytest.mark.parametrize("change", [
    {"why": "The price is 331."}, {"title": "AAAA: sell at 777?"}, {"subject": "ZZZZ"},
    {"options": ["Only one"]}, {"options": ["a", "b", "c", "d"]}, {"topic": "breaker"},
    {"options": ["Sell 45", "No"]}, {"options": ["Sell a little", "No"]},
    {"options": ["Yes, sell half", "No"]}, {"why": "It may fall below 10."}, {"options": ["Trim at $330", "No"]}, {"why": "See https://example.com"}])
def test_a_number_or_a_claim_the_facts_do_not_have_drops_the_question(make, change):
    m = prepared(make, {"headline": "AAAA fell to 123.", "ask": {**ASK, **change}})
    text, _ = m.send()
    assert open_topics(m) == [] and "Worth knowing" not in text


@pytest.mark.parametrize(("label", "want"), [
    ("先卖一半", ("打算卖一半", "sell")), ("还是一股不卖", ("还是一股不卖", "")),
    ("Don't sell yet", ("Don't sell yet", "")), ("Buy 5 shares", ("Plan to buy 5 shares", "buy")),
    ("Plan to trim a third", ("Plan to trim a third", "sell")), ("卖一点", None),
    ("Sell above $400", None), ("Exit the position", ("Plan to exit the position", "sell")),
    ("Exit", ("Plan to exit", "sell")), ("Liquidate half", ("Plan to liquidate half", "sell")),
    ("Dump 10 shares", ("Plan to dump 10 shares", "sell")), ("Dump some", None),
    ("Unload a third", ("Plan to unload a third", "sell")), ("Selling half", None),
    ("Close the position", ("Plan to close the position", "sell")), ("清仓", ("打算清仓", "sell")),
    ("先平仓", ("打算平仓", "sell")), ("补仓 5 股", ("打算补仓 5 股", "buy")), ("不清仓", ("不清仓", "")),
    ("Don't exit yet", ("Don't exit yet", "")), ("Hold until the close", ("Hold until the close", "")),
    ("Double down", ("Plan to double down", "buy")), ("Address it later", ("Address it later", "")),
    ("Closing half", None), ("先平一半", ("打算平一半", "sell")), ("不抄底", ("不抄底", "")),
    ("Build the case", ("Build the case", "")), ("Close the app", ("Close the app", ""))])
def test_a_model_answer_about_a_trade_is_a_plan_with_a_size(label, want):
    assert morning_asks._trade(label) == want


@pytest.mark.parametrize(("text", "kept"), [
    ("Sold half of AAAA", False), ("You bought more AAAA", False), ("The order was placed", False),
    ("Your order is in", False), ("Your sell order has been filled", False),
    ("We have trimmed AAAA", False), ("Exited AAAA", False), ("You closed the position", False),
    ("已卖出一半", False), ("已经下单", False), ("一半卖掉了", False), ("AAAA 买入了", False),
    ("订单已成交", False), ("AAAA 清仓了", False), ("AAAA closed lower", True),
    ("AAAA is oversold", True), ("Plan to sell half", True), ("打算卖一半", True),
    ("The sell-off went on", True), ("AAAA cut its forecast", True), ("还没到卖出的价格", True),
    ("AAAA 已经跌到你的买入价附近", True), ("成交量放大", True),
    ("AAAA 已经超卖了", True), ("已经到了你定的卖出规则", True), ("你已经把 AAAA 卖了一半", False),
    ("昨天已减仓", False), ("Sell orders in the book rose", True), ("trade talks in Asia", True),
    ("AAAA trimmed guidance", True), ("Insiders sold shares last week", True),
    ("The company purchased a rival", True), ("The stock has been sold off", True),
    ("机构已减仓", True), ("大股东减持了", True), ("还没卖掉", True), ("Not sold yet", True),
    ("Shares closed at an all-time high", True), ("已经买不到了", True),
    ("You added 10 shares", False), ("Half of AAAA was sold", False), ("Position closed", False),
    ("Executed the sale", False), ("The trade went through", False), ("Took profits", False),
    ("Reduced the position", False), ("Up 5%. Sold half", False), ("订单已提交", False),
    ("卖出一半了", False), ("平了仓", False), ("AAAA 跌了，已卖出 5 股", False),
    ("You already sold it", False), ("Cut half", False),
    ("不要卖掉", True), ("继续持有，先别卖掉", True), ("暂时不卖掉", True), ("AAAA was sold off", True),
    ("I went ahead and sold half", False), ("已经减了一半", False), ("卖出成功", False),
    ("AAAA was sold at the open", False), ("不要卖掉 AAAA，BBBB 已卖出", False)])
def test_a_model_text_never_says_a_trade_was_made(make, text, kept):
    m = make()
    assert bool(morning_asks._checked(text, 200, "", m.deck.ctx)) is kept


def test_what_can_wait_is_said_once(make):
    m = make(lang="zh", strategies={"aaaa": plan("AAAA", TAKE, cap="80%")})
    m.hold("AAAA", 10, 280, 386)
    for day in range(3):
        m.send(NOW + day * DAY)
    assert m.text().count("可以改天再说") == 1               # shown twice, so it steps back


def test_a_chat_answer_ends_with_one_full_stop(make):
    m = make(lang="zh", strategies={"aaaa": plan("AAAA", TAKE, cap="80%")})
    m.hold("AAAA", 10, 280, 386)
    m.send()
    m.view("AAAA", "先卖一半。", at=NOW + timedelta(hours=1))
    m.send(NOW + DAY)
    assert "先卖一半。" in m.text() and "。。" not in m.text()


def test_a_past_tense_line_or_question_is_dropped(make):
    m = prepared(make, {"headline": "Sold half of AAAA.", "ask": {**ASK, "why": "已卖出一半。"}})
    text, _ = m.send()
    assert open_topics(m) == [] and "Sold half" not in text


@pytest.mark.parametrize(("text", "want"), [
    ("Price 330.", "Price $330."), ("Up 12% to 330 on Dec 8.", "Up 12% to $330 on Dec 8."),
    ("到 400 之前", "到 $400 之前"), ("10 shares at $330", "10 shares at $330"),
    ("price is 77", "")])
def test_a_price_always_has_its_sign(text, want):
    assert morning_asks._dollars(text, "last $330.00, fee $8, sell before 400") == want


def test_a_view_conflict_needs_a_view(make):
    m = make()
    m.hold("AAAA", 10, 280, 330)
    morning_note.prepare(m.components, llm=Model({"headline": "", "ask": ASK}), now=EVENING)
    assert open_topics(m) == []


def test_without_a_model_the_note_still_goes_out(make, capsys):
    m = prepared(make, RuntimeError("no credit"))
    m.trip()
    text, _ = m.send()
    assert "The safety stop" in text and "model step skipped" in capsys.readouterr().err


# --- order cards and quiet rules ----------------------------------------------------------

def dip(make, times=3, price=161, rule=DIP, **kw):
    m = make(strategies={"eeee": plan("EEEE", rule, cap="90%")}, **kw)
    m.hold("EEEE", 5, 200, price)
    m.rejected("eeee", rule[0], "EEEE", times, condition=rule[2], action=rule[3])
    return m


def test_the_card_puts_the_question_first(make):
    m = dip(make, times=0)
    text, keys = m.fire()
    lines = text.split("\n")
    assert "Buy $1,000 (about 6.2 shares) of EEEE?" in lines and "Price $161; your rule: price ≤ $225 → buy $1,000." in lines
    assert "You hold 5 shares, average cost $200, down 19.5%." in lines
    assert "If you do nothing, nothing is bought." in text and len(keys) == 1


def test_the_agents_advice_stands_with_its_reason(make):
    m = dip(make)
    m.sentinel.review_agent = SimpleNamespace(analyze=lambda row: ReviewAnalysis(
        recommendation="skip", reasoning="Long text.",
        brief={"why": "You want a lower price.", "risk": "It may not come back."}))
    text, _ = m.fire()
    assert "Agent's advice: don't. You want a lower price.\nRisk: It may not" in html.unescape(text)


@pytest.mark.parametrize("times", [2, 3])
def test_two_more_buttons_from_the_third_rejection(make, times):
    _text, keys = dip(make, times=times).fire()
    assert [b["text"] for r in keys[1:] for b in r] == (
        ["🔧 Let the agent change it (opens chat)", "🔕 Quiet for 30 days"] if times >= 3 else [])


def quieted(make, **kw):
    m = dip(make, **kw)
    _, keys = m.fire()
    m.press(keys[2][0]["callback_data"], message_id=77)
    m.strategies = m.bundle.strategies
    return m


def test_quiet_rejects_the_card_and_holds_the_rule_back_with_a_log_line(make):
    m = quieted(make)
    [row] = [r for r in m.queue.list(status=None) if r["status"] == "rejected"][-1:]
    assert row["status"] == "rejected" and m.queue.list() == []
    assert "Quiet until Thu Jan 7" in m.api.sent_messages[-1][1]
    before = (m.components.settings.strategies_dir / "shadow" / "eeee.yaml").read_text()
    m.bundle.strategies.set_rule_state("eeee", "dip", RuleState.ARMED)
    assert m.fire() is None and m.fire() is None
    logs = m.conn.execute("SELECT text FROM observations WHERE source='quiet_rule'").fetchall()
    assert len(logs) == 1 and "would have asked" in logs[0]["text"]
    assert (m.components.settings.strategies_dir / "shadow" / "eeee.yaml").read_text() == before


@pytest.mark.parametrize(("price", "days", "asks"), [
    (150, 1, False), (144, 1, True), (178, 1, True), (161, 29, False), (161, 31, True)])
def test_quiet_ends_at_ten_percent_or_thirty_days(make, price, days, asks):
    m = quieted(make)
    m.bundle.strategies.set_rule_state("eeee", "dip", RuleState.ARMED)
    m.quote("EEEE", price)
    m.now = NOW + days * DAY
    assert bool(m.fire()) is asks


def test_quiet_ends_when_the_rule_changes_and_by_undo(make):
    m = quieted(make)
    m.press(m.api.sent_markups[-1]["inline_keyboard"][0][0]["callback_data"], message_id=78)
    assert m.quiet.all_active(NOW) == []
    m.bundle.strategies.set_rule_state("eeee", "dip", RuleState.ARMED)
    assert m.fire()


@pytest.mark.parametrize(("condition", "action", "can"), [
    ("price <= 225", "buy $100", True), ("price >= 400", "sell 50%", True),
    ("price < 80", "sell all", False), ("pnl_pct < -0.1", "sell all", False),
    ("position_weight > 0.3", "sell 20%", True), ("price < 80 or price > 200", "sell all", False),
    ("pnl_pct > -0.05", "sell all", False), ("price > 100 and pnl_pct < 0", "sell all", False)])
def test_quiet_is_never_offered_for_a_rule_that_limits_a_loss(condition, action, can):
    assert repeat_rules.can_quiet(Rule(id="r", type="hard", condition=condition,
                                       action=action)) is can


def test_a_stop_is_never_held_back_even_with_a_quiet_row(make):
    m = make(strategies={"aaaa": plan("AAAA", STOP, cap="90%")})
    m.hold("AAAA", 10, 280, 230)
    m.quiet.add(strategy_id="aaaa", rule_id="stop", ticker="AAAA",
                rule_text="price < 240 -> sell all", price="230", now=NOW)
    text, keys = m.fire()
    assert "Sell 10 shares" in text and len(keys) == 1
    assert repeat_rules.start_quiet(m.bundle, "aaaa", "stop", Decimal(230), NOW) is None


def test_change_the_rule_opens_a_framed_turn_and_leaves_the_card(make):
    m = dip(make)
    _, keys = m.fire()
    m.press(keys[1][0]["callback_data"], message_id=77, text="the card")
    [call] = m.chats["shadow"].calls
    assert "Change the rule" in call["text"] and "draft_strategy" in call["text"]
    assert len(m.queue.list()) == 1


def test_card_buttons_check_the_nonce_and_the_pending_state(make):
    m = dip(make)
    _, keys = m.fire()
    data = keys[2][0]["callback_data"]
    assert "closed" in m.press(data[:-16] + "0" * 16, message_id=77)
    assert len(m.queue.list()) == 1
    m.press(data, message_id=77)
    assert "closed" in m.press(data, message_id=77)
    assert len(m.quiet.all_active(NOW)) == 1


def test_quiet_from_the_note_and_its_undo(make):
    m = dip(make, price=230)
    m.send()
    m.tap("Quiet for 30 days")
    assert len(m.quiet.all_active(NOW)) == 1 and "Quiet until Thu Jan 7" in m.text()
    m.tap("↩️ Undo")
    assert m.quiet.all_active(NOW) == [] and m.ask("rule_repeats")["status"] == "open"


# --- flag off, and the evening messages ---------------------------------------------------

def test_flag_off_writes_nothing_and_keeps_the_old_card(make):
    m = dip(make, shadow_morning_note=False)
    assert m.send() is None
    text, keys = m.fire()
    assert "of EEEE?" not in text and len(keys) == 1
    morning_note.prepare(m.components, llm=Model({"headline": "x"}), now=EVENING)
    assert m.asks.rows() == [] and m.api.notes == {}
    assert m.conn.execute("SELECT COUNT(*) FROM app_state WHERE key LIKE 'morning%'"
                          ).fetchone()[0] == 0


@pytest.mark.parametrize("on", [True, False])
def test_the_evening_brief_and_check_in_wait_for_the_morning(make, monkeypatch, on):
    from allpath_trade import checkin, day_brief

    m = make(shadow_morning_note=on, shadow_daily_brief=True, shadow_daily_checkin=True)
    m.bundle.reflector = SimpleNamespace()
    asked = []
    monkeypatch.setattr(checkin.DailyCheckin, "run_daily", lambda self: asked.append(1))
    monkeypatch.setattr("allpath_trade.llm.factory.build_llm", lambda *a, **kw: None)
    day_brief.send_day_briefs(m.components, api_factory=lambda t: m.api, today="2026-12-08")
    checkin.run_checkin_step(m.components, verbose=False)
    assert (len(m.api.notes), len(asked)) == ((0, 0) if on else (1, 1))


def test_the_reflection_reads_the_answers_only_with_a_flag_on(make):
    from allpath_trade.reflect import Reflector

    for flags, reads in (({}, True), ({"shadow_morning_note": False}, False)):
        settings = Settings(_env_file=None, **{"shadow_morning_note": True, **flags})
        fake = SimpleNamespace(components=SimpleNamespace(account="shadow", conn=None),
                               settings=settings)
        assert (Reflector._views(fake) is not None) is reads


# --- transport ------------------------------------------------------------------------------

def test_edit_message_text_retries_plain_and_accepts_an_unchanged_message():
    sent = []

    class Resp:
        def __init__(self, body): self.body = body
        def read(self): return self.body
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fails(description):
        def urlopen(req, timeout):
            sent.append(json.loads(req.data))
            if len(sent) == 1:
                import io
                raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {},
                                             io.BytesIO(description))
            return Resp(b'{"ok": true}')
        return urlopen

    assert TelegramAPI("t", fails(b"can't parse entities")).edit_message_text("1", 2, "<b>x</b>")
    assert [p.get("parse_mode") for p in sent] == ["HTML", None] and sent[1]["text"] == "x"
    sent.clear()
    assert TelegramAPI("t", fails(b"message is not modified")).edit_message_text("1", 2, "x")
    assert len(sent) == 1


# --- the scheduler ----------------------------------------------------------------------------

@pytest.mark.parametrize("on", [True, False])
def test_the_run_daemon_gets_the_morning_job_only_with_the_flag(make, monkeypatch, on):
    from allpath_trade import cli, scheduler

    m = make(shadow_morning_note=on)
    seen = {}
    monkeypatch.setattr(scheduler, "run_daemon", lambda *a, **kw: seen.update(kw))
    monkeypatch.setattr(cli, "build_components", lambda *a, **kw: m.components, raising=False)
    monkeypatch.setattr(cli.SettingsStore, "load", lambda self: m.components.settings)
    monkeypatch.setattr("allpath_trade.app.build_components", lambda *a, **kw: m.components)
    assert cli.main(["run"]) == 0
    assert ("morning_job" in seen) is on
    if on:
        monkeypatch.setattr(morning_note, "send_due", lambda c, **kw: seen.update(sent=c))
        seen["morning_job"]()
        assert seen["sent"] is m.components
