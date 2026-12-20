"""V2 track C: the Desk's "Finish setting up" checklist and the first
conversation (allpath_trade/onboarding.py). Install-wide, not per account:
the interview belongs to the account the agent trades on (`paper`)."""

from __future__ import annotations

import sys
import threading
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from allpath_trade import onboarding
from allpath_trade.llm.factory import LLMConfigError
from allpath_trade.web.setup_status import llm_key_missing

router = APIRouter()


def _components(request: Request):
    return request.app.state.holder.get()


def _run_kickoff(service, turn_id: str) -> None:
    """The opening turn, on a background thread. `kickoff=True`: if the
    model does not answer, ChatService removes the exchange and the
    interview goes back to not started (onboarding.after_turn)."""
    try:
        service.send(onboarding.KICKOFF_MESSAGE, source="web", turn_id=turn_id,
                     kickoff=True)
    except LLMConfigError:
        pass  # ChatService already published chat.error with the reason
    except Exception as exc:  # noqa: BLE001 -- a background thread; report, don't die
        print(f"[api] first conversation did not start: {exc}", file=sys.stderr)


@router.get("/onboarding")
def get_onboarding(request: Request) -> dict:
    return onboarding.checklist(_components(request))


@router.post("/onboarding/dismiss")
def dismiss(request: Request) -> dict:
    _components(request).app_state.set(onboarding.CHECKLIST_KEY, "dismissed")
    return {"dismissed": True}


@router.post("/onboarding/interview/start")
def start_interview(request: Request) -> JSONResponse:
    """Open the first conversation: the app sends one opening message as the
    user and the advisor takes it from there. Happens once -- a second call
    (a reload, a second tab) finds the interview already active."""
    c = _components(request)
    state = onboarding.interview_state(c.app_state)
    if state in (onboarding.ACTIVE, onboarding.DONE):
        return JSONResponse({"started": False, "interview": state})
    if not onboarding.interview_allowed(c.app_state):
        return JSONResponse({"started": False, "interview": state,
                             "detail": "The first conversation is only for a new install."},
                            status_code=409)
    if llm_key_missing(c.settings):
        return JSONResponse({"started": False, "interview": state,
                             "detail": "Connect an AI model first."}, status_code=409)
    service = request.app.state.chat_services[onboarding.INTERVIEW_ACCOUNT]
    if service.in_flight() is not None or service._turn_lock.locked():
        return JSONResponse({"started": False, "interview": state,
                             "detail": "The advisor is still answering."}, status_code=409)
    onboarding.begin_interview(c.app_state)
    onboarding.open_checklist(c.app_state)
    service.invalidate()  # the next session carries the interview section
    turn_id = uuid.uuid4().hex[:12]
    threading.Thread(target=_run_kickoff, args=(service, turn_id),
                     daemon=True, name="chat-turn-interview").start()
    return JSONResponse({"started": True, "interview": onboarding.ACTIVE,
                         "turn_id": turn_id}, status_code=202)


@router.post("/onboarding/interview/skip")
def skip_interview(request: Request) -> dict:
    c = _components(request)
    onboarding.skip_interview(c.app_state)
    request.app.state.chat_services[onboarding.INTERVIEW_ACCOUNT].invalidate()
    return {"interview": onboarding.interview_state(c.app_state)}
