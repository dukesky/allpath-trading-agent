""""Since you last looked" (V2 Track A, milestone A2).

`last_seen:{account}` in `app_state` is stamped on every authenticated page
view of that account (throttled to one write a minute). When a view arrives
more than `GAP_HOURS` after the previous stamp, the gap itself is saved as
`catchup:{account}` = `{"since": <previous stamp>, "until": <now>}` and the
Desk shows a catch-up panel for it -- built from the event feed, so it says
what actually happened -- until the user dismisses it or it is a day old.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from allpath_trade.web.timeline import parse_ts

GAP_HOURS = 36
_THROTTLE = timedelta(seconds=60)
_CATCHUP_TTL = timedelta(hours=24)


def last_seen_key(account: str) -> str:
    return f"last_seen:{account}"


def catchup_key(account: str) -> str:
    return f"catchup:{account}"


def record_view(app_state, account: str, now: datetime | None = None,
                settings: object = None) -> None:
    """`settings` is only read for CATCH_UP (allpath_trade/catch_up.py). With
    that flag on for the account, the web, Telegram and the daily brief share
    ONE catch-up per absence: this view goes through `catch_up.record`, the
    Desk panel is shown for an absence nobody has been told about yet, and
    showing it here marks it shown everywhere. Flag off (or no settings):
    exactly the old behaviour below."""
    now = now or datetime.now(UTC)
    prev = parse_ts(app_state.get(last_seen_key(account)))
    if prev is not None and now - prev < _THROTTLE:
        return
    if settings is not None:
        from allpath_trade import catch_up

        if catch_up.enabled(settings, account):
            since = catch_up.away_since(app_state, settings, account, now)
            catch_up.record(app_state, settings, account, now)
            if since is not None:
                app_state.set(catchup_key(account), json.dumps(
                    {"since": since.isoformat(), "until": now.isoformat()}))
                catch_up.mark_shown(app_state, account, since)
            return
    if prev is not None and now - prev > timedelta(hours=GAP_HOURS):
        app_state.set(catchup_key(account), json.dumps(
            {"since": prev.isoformat(), "until": now.isoformat()}))
    app_state.set(last_seen_key(account), now.isoformat())


def current_catchup(app_state, account: str, now: datetime | None = None) -> dict | None:
    now = now or datetime.now(UTC)
    raw = app_state.get(catchup_key(account))
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    since, until = parse_ts(data.get("since")), parse_ts(data.get("until"))
    if since is None or until is None or now - until > _CATCHUP_TTL:
        return None
    return {"since": since, "until": until}


def dismiss(app_state, account: str) -> None:
    app_state.delete(catchup_key(account))
