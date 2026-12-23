"""Events, days, reports and the catch-up panel (`/api/v1/events`,
`/api/v1/day/{date}`, `/api/v1/reports`, `/api/v1/catchup`) -- read-only,
except dismissing the catch-up panel (a UI preference, not account data)."""

from __future__ import annotations

from datetime import UTC, date, datetime

from fastapi import APIRouter, HTTPException, Query, Request

from allpath_trade.web import last_seen, plain, timeline, timeline_query
from allpath_trade.web.api.common import api_bundle

router = APIRouter()


@router.get("/events")
def list_events(request: Request, since: str | None = Query(None),
                until: str | None = Query(None), kinds: str | None = Query(None),
                limit: int = Query(200), q: str = Query("", max_length=200),
                ticker: str | None = Query(None), date_: str | None = Query(None, alias="date"),
                days: int | None = Query(None), minor: bool = Query(True),
                grouped: bool = Query(False)) -> dict:
    """The feed, newest first. `date` (with `days`, default 14) shows the
    New York days ending with that one, instead of `since`/`until`. `q` and
    `ticker` filter; `minor=0` leaves out memory writes and strategy saves.
    `empty`, `next_older` and `next_newer` (within the same filters) tell a
    page where to go when a window has nothing; `truncated` says `limit` cut
    the list. `grouped=1` adds `groups`, where one order is one entry."""
    account, _c, b = api_bundle(request)
    since_dt, until_dt = timeline.parse_bound(since), timeline.parse_bound(until)
    if since and since_dt is None:
        raise HTTPException(status_code=400, detail="since is not a date or ISO timestamp")
    if until and until_dt is None:
        raise HTTPException(status_code=400, detail="until is not a date or ISO timestamp")
    wanted = {k for k in (kinds or "").split(",") if k} or None
    if wanted and not wanted <= set(timeline.KINDS):
        raise HTTPException(status_code=400,
                            detail=f"kinds must be among {', '.join(timeline.KINDS)}")
    window = None
    if date_ is None and days is not None:
        raise HTTPException(status_code=400, detail="days needs a date")
    if date_ is not None:
        if since or until:
            raise HTTPException(status_code=400, detail="use date, or since and until, not both")
        days = 14 if days is None else days
        try:
            if len(date_) != 10 or not 1 <= days <= 366:
                raise ValueError
            since_dt, until_dt = timeline_query.window_for(date.fromisoformat(date_), days)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD and days "
                                                        "between 1 and 366") from exc
        window = {"date": date_, "days": days}
    symbol = None
    if ticker:
        symbol = timeline_query.clean_ticker(ticker)
        if symbol is None:
            raise HTTPException(status_code=400, detail="that is not a ticker symbol")
    keep = timeline_query.make_filter(b, q=q, ticker=symbol, minor=minor)
    limit = max(1, min(limit, 1000))
    evts = timeline.events(b.conn, account, since=since_dt, until=until_dt, kinds=wanted,
                           limit=limit + 1, keep=keep,
                           scan=timeline_query.SCAN if keep is not None else None)
    truncated = len(evts) > limit
    evts = evts[:limit]
    body = {"account": account, "since": since_dt.isoformat() if since_dt else None,
            "until": until_dt.isoformat() if until_dt else None,
            "count": len(evts), "events": evts, "empty": not evts, "truncated": truncated,
            "window": window,
            "next_older": (timeline_query.next_older(b, since_dt, kinds=wanted, keep=keep)
                           if since_dt else None),
            "next_newer": (timeline_query.next_newer(b, until_dt, kinds=wanted, keep=keep)
                           if until_dt else None)}
    if grouped:
        body["groups"] = timeline_query.group(b, evts)
    return body


def parse_day(raw: str) -> date:
    if len(raw) != 10 or not raw[:4].isdigit():
        raise HTTPException(status_code=404, detail="not a date")
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="not a date") from exc
    from allpath_trade.scheduler import today_et_date

    if parsed > date.fromisoformat(today_et_date()):
        raise HTTPException(status_code=404, detail="that day has not happened yet")
    return parsed


@router.get("/day/{day}")
def get_day(request: Request, day: str) -> dict:
    account, _c, b = api_bundle(request)
    view = timeline.day_view(b, parse_day(day))
    # The page tells each thing once, with strategies and rules by name.
    # `events` stays the full list as the timeline has it.
    names = plain.Names(b.conn, account)
    view["rest"] = [{**e, "detail": names.plain(e["detail"])}
                    for e in timeline_query.day_rest(b, view)]
    for story in view["stories"]:
        for step in story["steps"]:
            step["detail"] = names.plain(step["detail"])
    view["memory"] = [{**e, "detail": names.plain(e["detail"])} for e in view["memory"]]
    for change in view["diffs"]:
        change["reason"] = names.plain(change["reason"])
    if view["report"] is not None:
        from allpath_trade.web.markdown import render_markdown

        view["report"]["body_html"] = render_markdown(names.prose(view["report"]["body"]))
        view["report"]["summary"] = names.plain(view["report"]["summary"])
    return view


@router.get("/reports")
def list_reports(request: Request, limit: int = Query(60)) -> dict:
    account, _c, b = api_bundle(request)
    rows = b.reports.list(limit=max(1, min(limit, 365)))
    return {"account": account, "reports": [
        {"date": r["date"], "summary": r["summary"], "status": r["status"],
         "created_at": r["created_at"], "link": f"/reports/{r['date']}"} for r in rows]}


def catchup_payload(c, b, account: str) -> dict | None:
    window = last_seen.current_catchup(c.app_state, account)
    if window is None:
        return None
    evts = timeline.events(b.conn, account, since=window["since"],
                           until=window["until"], limit=300)
    hours = (window["until"] - window["since"]).total_seconds() / 3600
    pending = len(b.queue.list("pending"))
    return {"since": window["since"].isoformat(), "until": window["until"].isoformat(),
            "away_hours": round(hours, 1), "pending_now": pending,
            **timeline.summarize(evts)}


@router.get("/catchup")
def get_catchup(request: Request) -> dict:
    account, c, b = api_bundle(request)
    return {"account": account, "catchup": catchup_payload(c, b, account),
            "last_seen": c.app_state.get(last_seen.last_seen_key(account)),
            "now": datetime.now(UTC).isoformat()}


@router.post("/catchup/dismiss")
def dismiss_catchup(request: Request) -> dict:
    account, c, _b = api_bundle(request)
    last_seen.dismiss(c.app_state, account)
    return {"account": account, "dismissed": True}
