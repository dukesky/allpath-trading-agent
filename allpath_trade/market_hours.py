from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
OPEN = time(9, 30)
CLOSE = time(16, 0)


def is_us_market_open(now: datetime | None = None) -> bool:
    """US regular session: Mon-Fri 09:30-16:00 America/New_York.

    No holiday calendar yet (docs/TODO.md) -- a US market holiday reads as
    open. This is the one shared implementation: `scheduler.is_market_hours`,
    `sentinel._us_market_open_now` and `ReviewQueue` (option approvals) all
    call it, so the store layer never has to import `sentinel`."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    et = now.astimezone(ET)
    return et.weekday() < 5 and OPEN <= et.time() < CLOSE


def next_us_market_open(now: datetime | None = None) -> datetime:
    """The next US market open (09:30 America/New_York on a weekday).

    If the market is currently closed, this is the next 09:30 ET strictly
    after `now` that falls on a weekday. If the market is currently open,
    this is the CURRENT session's own open (today's 09:30 ET), not the
    next one -- the approve-link market-closed page (web/routes/approve.py)
    uses this to compare against a pending option approval's token expiry,
    and "the session that's open right now started at ..." is the useful
    answer there, not "tomorrow's open".

    Same naive-as-UTC handling as `is_us_market_open`, and the same no-
    holiday-calendar caveat: a US market holiday reads as an ordinary
    session that opens on schedule."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    et = now.astimezone(ET)
    if is_us_market_open(now):
        return et.replace(hour=OPEN.hour, minute=OPEN.minute, second=0, microsecond=0)
    candidate_date = et.date()
    if not (et.weekday() < 5 and et.time() < OPEN):
        # Today's own open (if any) either doesn't exist (weekend) or has
        # already passed -- the next candidate is tomorrow at the earliest.
        candidate_date += timedelta(days=1)
    while candidate_date.weekday() >= 5:
        candidate_date += timedelta(days=1)
    return datetime.combine(candidate_date, OPEN, tzinfo=ET)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """The n-th `weekday` (Mon=0) of a month; n = -1 is the last one."""
    if n < 0:
        last = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
        return last - timedelta(days=(last.weekday() - weekday) % 7)
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _easter(year: int) -> date:
    """Gregorian Easter Sunday (the anonymous algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


def us_market_holidays(year: int) -> set[date]:
    """The regular full-day NYSE holidays of `year`. Unscheduled closures
    and half days are not known here."""
    fixed = [date(year, 6, 19), date(year, 7, 4), date(year, 12, 25)]
    observed = {d - timedelta(days=1) if d.weekday() == 5
                else d + timedelta(days=1) if d.weekday() == 6 else d for d in fixed}
    new_year = date(year, 1, 1)
    if new_year.weekday() == 6:
        observed.add(new_year + timedelta(days=1))
    elif new_year.weekday() < 5:  # on a Saturday the exchange stays open on Friday
        observed.add(new_year)
    return observed | {
        _nth_weekday(year, 1, 0, 3), _nth_weekday(year, 2, 0, 3),
        _easter(year) - timedelta(days=2), _nth_weekday(year, 5, 0, -1),
        _nth_weekday(year, 9, 0, 1), _nth_weekday(year, 11, 3, 4)}


def is_trading_day(day: date) -> bool:
    """A weekday that is not a regular US market holiday. Used by the
    morning note; the session checks above keep their old behaviour."""
    return day.weekday() < 5 and day not in us_market_holidays(day.year)


def last_session(now: datetime) -> date:
    """The latest trading day whose regular session has ended."""
    et = now.astimezone(ET)
    day = et.date() if et.time() >= CLOSE else et.date() - timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def previous_trading_day(day: date) -> date:
    day -= timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def next_trading_day(day: date) -> date:
    day += timedelta(days=1)
    while not is_trading_day(day):
        day += timedelta(days=1)
    return day
