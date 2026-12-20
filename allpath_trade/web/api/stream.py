"""`GET /api/v1/stream` -- one Server-Sent Events stream per open page.

Event types (each `data:` is one JSON object):

* `hello`    -- once, on connect: the account and the intervals in use.
* `tick`     -- every `TICK_SECONDS`: the portfolio snapshot (same shape as
                `/api/v1/portfolio` plus `positions`) and a `quotes` map for
                every strategy ticker.
* `reviews`  -- on connect and whenever this account's pending set changes
                (a new row, an approval/rejection anywhere -- web, Telegram,
                an approve-by-link tap): `{pending_count, pending_ids}`.
* `activity` -- whenever a new rule fire, order/fill, report, memory change
                or strategy version lands for the account; clients refetch
                the event feed.
* `chat.*`   -- the account's live chat turn (see web/api/chat.py).

The stream ends on its own when the client disconnects and when the server
shuts down (`app.state.shutdown_event`, set by cli.serve_http on SIGTERM and
by the app lifespan), so an open Desk tab never holds the process up.

Change detection is polling the database on a short interval rather than a
hook in the stores: the review lifecycle belongs to Track B, and polling
sees every writer (scheduler, Telegram, CLI) without touching any of them.
"""

from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from allpath_trade.web.account_ctx import bundle_for
from allpath_trade.web.api.common import api_account, num
from allpath_trade.web.api.portfolio import portfolio_snapshot
from allpath_trade.web.deps import components
from allpath_trade.web.routes import dashboard as dashboard_route

router = APIRouter()

TICK_SECONDS = 15.0
REVIEW_POLL_SECONDS = 3.0
ACTIVITY_POLL_SECONDS = 10.0
LOOP_SLEEP_SECONDS = 0.15
HEARTBEAT_SECONDS = 20.0


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def review_signature(conn, account: str) -> tuple:
    rows = conn.execute("SELECT id FROM pending_reviews WHERE account = ? AND status = 'pending'"
                        " ORDER BY id", (account,)).fetchall()
    last = conn.execute("SELECT MAX(resolved_ts) AS r, MAX(id) AS m FROM pending_reviews"
                        " WHERE account = ?", (account,)).fetchone()
    return (tuple(r["id"] for r in rows), last["r"], last["m"])


def activity_signature(conn, account: str) -> tuple:
    out = []
    for table, extra in (("rule_fires", ""), ("trades", ""), ("reports", ""),
                         ("memory_log", ""), ("strategy_versions", ""),
                         ("observations", "")):
        row = conn.execute(f"SELECT MAX(id) AS m FROM {table} WHERE account = ?{extra}",
                           (account,)).fetchone()
        out.append(row["m"])
    filled = conn.execute("SELECT MAX(filled_at) AS f FROM trades WHERE account = ?",
                          (account,)).fetchone()
    out.append(filled["f"])
    return tuple(out)


def tick_payload(c, b) -> dict:
    snap = portfolio_snapshot(c, b)
    quotes = {}
    for doc in b.strategies.load_all(status=None, errors=[]):
        t = doc.position.ticker
        if t in quotes:
            continue
        q = dashboard_route.cached_quote(c.data, t)
        if q is None:
            quotes[t] = None
            continue
        pct = (float((q.price - q.previous_close) / q.previous_close * 100)
               if q.previous_close else None)
        quotes[t] = {"price": num(q.price), "day_change_pct": pct}
    return {**snap, "quotes": quotes}


@router.get("/stream")
async def stream(request: Request, limit: int | None = Query(None)) -> StreamingResponse:
    """`limit` stops the stream after that many events (tests, diagnostics)."""
    account = api_account(request)
    bus = request.app.state.bus
    sub = bus.subscribe(account)

    shutdown = getattr(request.app.state, "shutdown_event", None)

    def bundle():
        c = components(request)
        return c, bundle_for(c, account)

    async def gen():
        sent = 0
        last_tick = last_reviews = last_activity = -1e9
        last_beat = time.monotonic()
        review_sig = activity_sig = None
        try:
            yield "retry: 3000\n\n"
            yield _sse("hello", {"account": account, "tick_seconds": TICK_SECONDS})
            sent += 1
            while True:
                if limit is not None and sent >= limit:
                    return
                if shutdown is not None and shutdown.is_set():
                    return  # the server is stopping: let it exit promptly
                if await request.is_disconnected():
                    return
                for event in sub.drain():
                    yield _sse(event.get("type", "message"), event)
                    sent += 1
                now = time.monotonic()
                if now - last_reviews >= REVIEW_POLL_SECONDS:
                    last_reviews = now
                    c, b = bundle()
                    sig = await run_in_threadpool(review_signature, b.conn, account)
                    if sig != review_sig:
                        review_sig = sig
                        yield _sse("reviews", {"account": account,
                                               "pending_count": len(sig[0]),
                                               "pending_ids": list(sig[0])})
                        sent += 1
                if now - last_activity >= ACTIVITY_POLL_SECONDS:
                    last_activity = now
                    c, b = bundle()
                    sig = await run_in_threadpool(activity_signature, b.conn, account)
                    if activity_sig is not None and sig != activity_sig:
                        yield _sse("activity", {"account": account})
                        sent += 1
                    activity_sig = sig
                if now - last_tick >= TICK_SECONDS:
                    last_tick = now
                    c, b = bundle()
                    try:
                        payload = await run_in_threadpool(tick_payload, c, b)
                    except Exception as exc:  # noqa: BLE001 -- keep the stream alive
                        payload = {"account": account, "broker_error": str(exc)}
                    yield _sse("tick", payload)
                    sent += 1
                    last_beat = now
                if now - last_beat >= HEARTBEAT_SECONDS:
                    last_beat = now
                    yield ": keep-alive\n\n"
                await asyncio.sleep(LOOP_SLEEP_SECONDS)
        finally:
            bus.unsubscribe(sub)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})
