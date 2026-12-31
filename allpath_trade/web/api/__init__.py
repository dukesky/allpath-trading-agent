"""The `/api/v1` JSON API (V2 Track A).

Same authentication as the pages (the session cookie, or the same token as
`Authorization: Bearer` for a non-browser client; see web/auth.py), every
endpoint scoped to one account (web/api/common.py). Everything here is
read-only except `POST /chat` (starts a chat turn, exactly like the /chat
page's form), `POST /catchup/dismiss` (a UI preference), and the owner's own
controls (`POST /strategies/{id}/authorization`, `POST /memory/edit`,
`POST /memory/forget`; allpath_trade/owner_controls.py; `POST /today/...`,
the answers to the morning note's questions). Approving or
rejecting a review is NOT part of this API: clients post to the existing
`/reviews/{id}/approve` and `/reviews/{id}/reject` endpoints; approve
answers with fields when the request accepts `application/json`.
"""

from __future__ import annotations

from fastapi import APIRouter

from allpath_trade.web.api import (
    activity,
    benchmarks,
    chat,
    habits,
    market,
    memory,
    onboarding,
    plan,
    portfolio,
    reviews,
    strategies,
    stream,
    today,
)

router = APIRouter(prefix="/api/v1")
# `plan` (V2 track D) answers 404 unless PLAN_PROFILE is on for the account,
# `habits` unless HABITS is, `today` unless MORNING_NOTE is.
for module in (portfolio, benchmarks, strategies, reviews, activity, market, chat, stream,
               onboarding, plan, memory, habits, today):
    router.include_router(module.router)


@router.get("")
def index() -> dict:
    return {"version": 1, "endpoints": [
        "/api/v1/portfolio", "/api/v1/portfolio/benchmarks?range=&symbols=",
        "/api/v1/portfolio/return",
        "/api/v1/positions", "/api/v1/strategies",
        "/api/v1/strategies/{id}", "POST /api/v1/strategies/{id}/authorization",
        "/api/v1/memory", "POST /api/v1/memory/edit", "POST /api/v1/memory/forget",
        "/api/v1/strategies/{id}/versions/{row}",
        "/api/v1/reviews?status=pending|resolved", "/api/v1/reviews/{id}",
        "/api/v1/events?since=&until=&kinds=&account=", "/api/v1/day/{date}",
        "/api/v1/reports", "/api/v1/catchup", "/api/v1/chat/history",
        "POST /api/v1/chat", "/api/v1/bars/{ticker}", "/api/v1/chart/{ticker}",
        "/api/v1/stream (SSE)"]}
