"""HABITS, twelve weeks of one made-up owner on the shadow ledger: a pattern
shows, the app suggests it, the owner chooses it, is reminded, slips once,
keeps to it, sees the counts change, and is offered another habit. Every
trade goes through the real detectors, store, brief and weekly review.

Read it the way the owner would:
    uv run pytest -q -s tests/test_v2_habits_walk.py
Invented tickers and prices only."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from allpath_trade import habit_store, habit_watch, habit_words, i18n, weekly_review
from allpath_trade.day_brief import day_brief
from allpath_trade.habit_store import HabitStore
from allpath_trade.habits import KEPT, SLIPPED
from allpath_trade.market_hours import ET
from allpath_trade.store.reports import ReportStore
from tests.habit_world import World, et, plan
from tests.test_reflect import make_components, make_settings

START = date(2026, 8, 31)  # a Monday
NAMES = ("AAAA", "BBBB", "CCCC", "DDDD", "EEEE")


class Walk:
    def __init__(self, tmp_path, lang="en"):
        self.w = w = World(tmp_path)
        w.queue.language = lang
        (tmp_path / "c").mkdir()
        self.c = make_components(tmp_path / "c", broker=w.ledger, data=w.data, account="shadow")
        self.c.conn.close()
        self.c.conn, self.c.queue, self.c.strategies = w.conn, w.queue, w.strategies
        self.c.reports = ReportStore(w.conn, account="shadow")
        self.store, self.lang, self.log = HabitStore(w.conn, "shadow"), lang, []
        self.settings = make_settings(shadow_habits=True, shadow_weekly_review=True)

    def say(self, day, where, text):
        self.log.append((day, where, text))
        print(f"\n[{day:%a %b} {day.day}, {where}]\n{text}")

    def buy(self, week, weekday, ticker, price):
        """The owner states the trade (a reminder may show), then makes it."""
        day = START + timedelta(days=7 * week + weekday)
        self.w.data.today = day
        self.w.data.quotes[ticker] = (str(price), "100")
        note = habit_watch.note_for(self.w.queue, broker=self.w.ledger, data=self.w.data,
                                    strategies=self.w.strategies, ticker=ticker, side="buy",
                                    now=et(day, 10, 58))
        if note:
            self.say(day, "before the trade", habit_words.reminder(note, self.lang))
        self.w.consult(et(day, 10, 58), ticker, "buy")
        self.w.real(et(day), ticker, "buy", 1, price)
        self.night(day)
        return note

    def night(self, day):
        self.w.data.today = day
        habit_store.scan(self.w.bundle, now=et(day, 17))
        self.say(day, "daily brief", day_brief(self.c, day.isoformat())["text"])

    def friday(self, week):
        day = START + timedelta(days=7 * week + 4)
        self.w.data.today = day
        habit_store.scan(self.w.bundle, now=et(day, 17))
        text = weekly_review.build_review(self.c, day.isoformat(), settings=self.settings)["text"]
        self.say(day, "weekly review", text)
        return text


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_twelve_weeks(tmp_path, lang):
    k = Walk(tmp_path, lang)
    t = lambda text, **kw: i18n.tr(lang, text, **kw)
    offer = t("A habit you could work on: {name}. In the last 60 days this happened {n} times.",
              name=habit_words.name("chase", "break", lang), n=2)
    few, less = t("Too few to tell yet."), t("You slipped less often than before.")
    for name in NAMES:  # every stock has a strategy: only the chasing stands out
        k.w.strategy(f"{name.lower()}-plan", plan(name))

    # Weeks 1 to 4: before any choice. One jump says nothing, the second does.
    k.buy(0, 1, "AAAA", 107)
    assert offer not in k.friday(0)
    k.buy(1, 2, "BBBB", 101)
    k.buy(1, 3, "CCCC", 106)
    assert offer in k.friday(1)
    assert not any("before" in where for _d, where, _t in k.log)  # nothing chosen, no reminder

    # The owner picks it on the page.
    chosen = START + timedelta(days=11 + 3)
    k.store.start("chase", "break", "Wait one day after a jump" if lang == "en" else
                  "大涨后先等一天", via="web", now=et(chosen, 9))
    k.say(chosen, "habits page", habit_words.name("chase", "break", lang))
    assert k.buy(2, 2, "DDDD", 108)["outcome"] == SLIPPED   # reminded, and bought anyway
    assert k.buy(3, 1, "EEEE", 105.5)["last"]["ticker"] == "DDDD"
    text = k.friday(3)
    assert few in text and offer not in text

    # Weeks 5 to 8: one more slip, then it holds.
    k.buy(4, 1, "AAAA", 107)
    for week, weekday, name, price in ((5, 1, "BBBB", 101), (6, 2, "CCCC", 99),
                                       (7, 1, "DDDD", 102), (7, 3, "EEEE", 100)):
        assert k.buy(week, weekday, name, price)["outcome"] == KEPT
    text = k.friday(7)
    assert less in text
    # Weeks 9 to 12: five moments, no slip.
    for week, weekday, name in ((8, 1, "AAAA"), (9, 2, "BBBB"), (10, 1, "CCCC"),
                                (10, 3, "DDDD"), (11, 1, "EEEE")):
        k.buy(week, weekday, name, 102)
    text = k.friday(11)
    assert habit_words.settled({"last": k.store.progress(
        et(START + timedelta(days=81), 16))["last"]}, lang) in text

    # The same nights again change nothing, and nothing was said twice.
    before = [(e["ref"], e["outcome"]) for e in k.store.events()]
    k.night(START + timedelta(days=81))
    assert [(e["ref"], e["outcome"]) for e in k.store.events()] == before
    reminders = [day for day, where, _text in k.log if where == "before the trade"]
    assert len(reminders) == len(set(reminders)) == 12
    days = {e["at"].astimezone(ET).date() for e in k.store.events("chase")}
    title = t("The habit you are working on ({name}):",
              name=habit_words.name("chase", "break", lang))
    for day, where, text in k.log:
        if where == "daily brief":
            assert (title in text) == (day in days and day > chosen), text
