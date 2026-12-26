"""What HABITS puts in the brief, the weekly review, the page, the API and
the chat tool: stored moments turned into lines. Reads only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from allpath_trade import habit_words, habits, i18n
from allpath_trade.habit_facts import LOOKBACK_DAYS, et_day
from allpath_trade.habit_store import HabitStore, last_scan

i18n.register({"Also this week: {items}": "本周还有：{items}"})


def brief_line(conn: Any, account: str, start: str, end: str, lang: str = "en") -> str:
    """The line for one day, "" without a focus or without a moment of it."""
    store = HabitStore(conn, account)
    focus = store.focus()
    if focus is None:
        return ""
    events = store.between(focus["habit"], datetime.fromisoformat(start),
                           datetime.fromisoformat(end))
    return habit_words.brief_line(focus, events, lang) if events else ""


def weekly_lines(conn: Any, account: str, week_end: str, lang: str = "en") -> list[str]:
    from allpath_trade.weekly_review import week_bounds

    store = HabitStore(conn, account)
    start, stop, _monday = week_bounds(week_end)
    p = store.progress(stop)
    week = store.between(p["focus"]["habit"], start, stop) if p else []
    return habit_words.weekly_lines(p, week, store.suggestion(stop), lang)


def moment(e: dict, lang: str = "en") -> dict:
    """One stored moment for a page or a client. `link` is the day of the
    decision, where its order or card is listed."""
    kind, _sep, number = e["ref"].partition(":")
    return {"id": e["id"], "habit": e["habit"], "ref": e["ref"],
            "label": f"{'order card' if kind == 'review' else 'trade'} {number}",
            "ts": e["ts"], "date": et_day(e["at"]).isoformat(),
            "day": habit_words.when(e, lang), "day_known": not e["facts"].get("reported"), "ticker": e["ticker"],
            "outcome": e["outcome"], "counts": bool(e["counts"]), "facts": e["facts"],
            "text": habit_words.happened(e, lang),
            "link": f"/day/{et_day(e['at']).isoformat()}?account={e['account']}"}


def view(conn: Any, account: str, *, lang: str = "en", now: datetime | None = None) -> dict:
    """Everything the page shows, as plain data."""
    now = now or datetime.now(UTC)
    store = HabitStore(conn, account)
    p, s = store.progress(now), store.suggestion(now)
    since = now - timedelta(days=LOOKBACK_DAYS)
    focus = None
    if p is not None:
        f = p["focus"]
        events = store.events(f["habit"])
        started = datetime.fromisoformat(f["started_ts"])
        focus = {
            "habit": f["habit"], "direction": f["direction"], "own_words": f["own_words"],
            "name": habit_words.name(f["habit"], f["direction"], lang),
            "about": habit_words.ABOUT[f["habit"]], "started_ts": f["started_ts"],
            "started": habit_words.day(started, lang),
            "last_four_weeks": {"kept": p["last"].kept, "slipped": p["last"].slipped},
            "four_weeks_before": {"kept": p["before"].kept, "slipped": p["before"].slipped},
            "compare": p["compare"], "progress": habit_words.progress(p, lang),
            "settled": habit_words.settled(p, lang) if p["settled"] else "",
            "weeks": [{**w, "events": [moment(e, lang) for e in w["events"]]}
                      for w in habit_words.weeks(events, now)],
            "moments": [moment(e, lang) for e in reversed(events)]}
    rows = []
    for code in habits.CODES:
        if focus is not None and code == focus["habit"]:
            continue
        events = [e for e in store.events(code) if e["at"] >= since]
        n = habits.count(events, since, now)
        rows.append({"habit": code, "name": habit_words.name(code, "break", lang),
                     "build_name": habit_words.name(code, "build", lang),
                     "about": habit_words.ABOUT[code], "slipped": n.slipped, "kept": n.kept,
                     "total": n.total, "moments": [moment(e, lang) for e in reversed(events)]})
    rows.sort(key=lambda r: -r["total"])
    return {
        "account": account, "catalogue": habits.VERSION, "last_scan": last_scan(conn, account),
        "focus": focus,
        "suggestion": {"habit": s["habit"], "name": habit_words.name(s["habit"], "break", lang),
                       "text": habit_words.suggestion(s, lang),
                       "moments": [moment(e, lang) for e in s["slips"][:2]]} if s else None,
        "proposals": [{"id": x["id"], "kind": x["kind"], "habit": x["habit"],
                       "direction": x["direction"], "own_words": x["own_words"],
                       "name": habit_words.name(x["habit"], x["direction"], lang),
                       "ts": x["ts"]} for x in store.proposals()],
        "habits": rows,
        "past": [{"habit": x["habit"], "direction": x["direction"],
                  "name": habit_words.name(x["habit"], x["direction"], lang),
                  "started_ts": x["started_ts"], "ended_ts": x["ended_ts"],
                  "how": x["ended_how"]} for x in store.past()[:8]]}
