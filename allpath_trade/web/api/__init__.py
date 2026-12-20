"""The `/api/v1` JSON API (V2 Track A).

Same authentication as the pages (the session cookie, or the same token as
`Authorization: Bearer` for a non-browser client; see web/auth.py), every
endpoint scoped to one account (web/api/common.py). Everything here is
read-only except `POST /chat` (starts a chat turn, exactly like the /chat
page's form) and `POST /catchup/dismiss` (a UI preference). Approving or
rejecting a review is NOT part of this API: clients post to the existing
`/reviews/{id}/approve` and `/reviews/{id}/reject` endpoints, unchanged.
"""

from __future__ import annotations

from fastapi import APIRouter

from allpath_trade.web.api import (
    activity,
    benchmarks,
    chat,
    market,
    onboarding,
    plan,
    portfolio,
    reviews,
    strategies,
    stream,
)

router = APIRouter(prefix="/api/v1")
# `plan` (V2 track D) answers 404 unless PLAN_PROFILE is on for the account.
for module in (portfolio, benchmarks, strategies, reviews, activity, market, chat, stream,
               onboarding, plan):
    router.include_router(module.router)


@router.get("")
def index() -> dict:
    return {"version": 1, "endpoints": [
        "/api/v1/portfolio", "/api/v1/portfolio/benchmarks?range=&symbols=",
        "/api/v1/positions", "/api/v1/strategies",
        "/api/v1/strategies/{id}", "/api/v1/strategies/{id}/versions/{row}",
        "/api/v1/reviews?status=pending|resolved", "/api/v1/reviews/{id}",
        "/api/v1/events?since=&until=&kinds=&account=", "/api/v1/day/{date}",
        "/api/v1/reports", "/api/v1/catchup", "/api/v1/chat/history",
        "POST /api/v1/chat", "/api/v1/bars/{ticker}", "/api/v1/chart/{ticker}",
        "/api/v1/stream (SSE)"]}
