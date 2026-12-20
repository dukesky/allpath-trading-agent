"""The owner's long-term plan over the API (V2 track D, PLAN_PROFILE).

`GET /api/v1/plan` returns the plan, its plain lines and any edit waiting
for the owner. The three POSTs are the owner's own buttons: accept or
decline a proposed edit, and import the first-run interview's answers as a
proposed edit. Nothing here lets a model write the plan. Every endpoint is
404 for an account whose flag is off.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from allpath_trade import plan_profile
from allpath_trade.config import account_flag
from allpath_trade.web.api.common import api_bundle

router = APIRouter()


def plan_store(request: Request) -> tuple[str, object, object, plan_profile.PlanStore]:
    account, c, b = api_bundle(request)
    if not account_flag(c.settings, plan_profile.FLAG, account):
        raise HTTPException(status_code=404)  # the same body as an unknown path
    return account, c, b, plan_profile.PlanStore(c.conn, account)


def refresh_chat(request: Request, account: str) -> None:
    """The chat prompt carries a snapshot of the plan: rebuild it. Open
    Desks are told too, so their plan fragment refreshes."""
    services = getattr(request.app.state, "chat_services", None) or {}
    service = services.get(account)
    if service is not None:
        service.invalidate()
    plan_changed(request, account)


def plan_changed(request: Request, account: str) -> None:
    """Tell open Desks (`/api/v1/stream`, event `plan`) to refetch the plan
    fragment. Carries no plan text; the page fetches `/partials/plan`."""
    bus = getattr(request.app.state, "bus", None)
    if bus is None:
        return
    try:
        bus.publish({"type": "plan", "account": account})
    except Exception:  # noqa: BLE001 -- a stale fragment must never fail the action
        pass


def tell_chat(request: Request, account: str, edit_id: int, *, accepted: bool,
              version: int = 0, where: str = "in the app") -> None:
    """Put the owner's accept/decline of a plan edit in the chat transcript
    (the same echo an approval gets), so the agent knows on its next turn
    that the draft it may have mentioned is no longer waiting. Only reached
    with PLAN_PROFILE on (these routes are 404 otherwise)."""
    line = (f"You accepted plan edit {edit_id} {where}. It is saved now (plan version "
            f"{version}); it is no longer waiting." if accepted else
            f"You declined plan edit {edit_id} {where}. The plan is unchanged; the edit is "
            "no longer waiting.")
    services = getattr(request.app.state, "chat_services", None) or {}
    service = services.get(account)
    if service is None:
        return
    try:
        service.note_resolution(line)
    except Exception as exc:  # noqa: BLE001 — the accept/decline itself is already done
        import sys

        print(f"[plan] chat note failed: {exc}", file=sys.stderr)


@router.get("/plan")
def get_plan(request: Request) -> dict:
    _account, _c, _b, store = plan_store(request)
    return plan_profile.public(store)


@router.post("/plan/edits/{edit_id}/accept")
def accept_edit(request: Request, edit_id: int) -> dict:
    account, _c, _b, store = plan_store(request)
    try:
        _profile, lines = store.accept_edit(edit_id, via="web")
    except plan_profile.PlanError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    refresh_chat(request, account)
    tell_chat(request, account, edit_id, accepted=True, version=store.version())
    return {"account": account, "accepted": edit_id, "changed": lines,
            **plan_profile.public(store)}


@router.post("/plan/edits/{edit_id}/decline")
def decline_edit(request: Request, edit_id: int) -> dict:
    account, _c, _b, store = plan_store(request)
    if not store.decline_edit(edit_id, via="web"):
        raise HTTPException(status_code=409, detail=f"no open plan edit #{edit_id}")
    refresh_chat(request, account)
    tell_chat(request, account, edit_id, accepted=False)
    return {"account": account, "declined": edit_id, **plan_profile.public(store)}


@router.post("/plan/import")
def import_interview(request: Request) -> dict:
    """Read the first-run interview's answers from the profile memory and
    record them as ONE proposed edit for the owner to accept."""
    account, _c, b, store = plan_store(request)
    result = plan_profile.import_interview(store, b.memory)
    plan_changed(request, account)
    return {"account": account, **result}


@router.get("/lessons")
def get_lessons(request: Request) -> dict:
    """The lessons the owner accepted and the ones waiting for them (LESSONS).
    Accepting, declining and retiring are the Plan page's buttons
    (`POST /plan/lessons/{id}/accept|decline|retire`)."""
    from allpath_trade import lessons

    account, c, _b = api_bundle(request)
    if not account_flag(c.settings, lessons.FLAG, account):
        raise HTTPException(status_code=404)
    return lessons.public(lessons.LessonStore(c.conn, account))


def _weekly(request: Request):
    from allpath_trade import weekly_review

    account, c, _b = api_bundle(request)
    if not account_flag(c.settings, weekly_review.FLAG, account):
        raise HTTPException(status_code=404)
    return account, weekly_review.WeeklyStore(c.conn, account)


@router.get("/weekly")
def list_weekly(request: Request) -> dict:
    account, store = _weekly(request)
    return {"account": account, "reviews": [
        {"week_end": r["week_end"], "sent_ts": r["sent_ts"], "prose_status": r["prose_status"],
         "link": f"/review/week/{r['week_end']}"} for r in store.list()]}


@router.get("/weekly/{week_end}")
def get_weekly(request: Request, week_end: str) -> dict:
    account, store = _weekly(request)
    review = store.get(week_end)
    if review is None:
        raise HTTPException(status_code=404)
    return {"account": account, "week_end": week_end, "text": review["text"],
            "facts": review["facts"], "prose": review["prose"],
            "prose_status": review["prose_status"], "sent_ts": review["sent_ts"]}
