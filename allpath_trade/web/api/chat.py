"""Chat over the API (`/api/v1/chat/history`, `POST /api/v1/chat`).

`POST /api/v1/chat` starts a turn on the account's own `ChatService` -- the
same object the /chat page and the Telegram poller use, so the turn lock,
history and mirror behave exactly as before -- on a background thread, and
answers 202 at once with the turn id. The reply then arrives on
`/api/v1/stream` as `chat.start`, `chat.thinking`, `chat.tool`,
`chat.delta` (text as it is generated) and finally `chat.done` with the full
reply (or `chat.error`). When the model did not answer, `chat.done` carries
the plain line and `failed` (the failure kind), as the history does; the
provider's raw error stays in the stored turn and the Telegram mirror only.

`context` (`{"ticker", "strategy_id"}`) is what the user has selected on the
Desk. Only for an account with a V2 advisor flag on (PLAN_PROFILE or
IMPULSE_GUARD; `ChatService.context_sharing`) does ChatService validate it
again and add one bracketed line to the model's copy of the message, never
to the transcript. With the flags off it is ignored entirely. The history
says which (`context_sharing`), so the Desk shows the control only when it
does something.
"""

from __future__ import annotations

import sys
import threading
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from allpath_trade.llm.factory import LLMConfigError
from allpath_trade.llm.health import failure_kind, friendly_llm_notice, is_llm_error_notice
from allpath_trade.web.api.common import api_account

router = APIRouter()

MAX_MESSAGE_CHARS = 8000


class ChatIn(BaseModel):
    text: str
    context: dict | None = None


def _service(request: Request, account: str):
    return request.app.state.chat_services[account]


def history_payload(service, limit: int = 200) -> dict:
    try:
        raw = service.messages()
    except LLMConfigError as exc:
        return {"messages": [], "llm_error": str(exc), "demo_prompts": [],
                "in_flight": None, "context_sharing": _sharing(service)}
    out = []
    pending_tools: list[str] = []
    from allpath_trade.web.note_words import kinds_for_service, note_display

    kind_of = kinds_for_service(service)
    for m in raw:
        role = m.get("role")
        if role == "tool":
            continue
        if role == "assistant" and m.get("tool_calls"):
            pending_tools.extend(c.get("name", "") for c in m["tool_calls"])
            if m.get("content"):
                out.append({"role": "assistant", "text": m["content"], "interim": True,
                            "tools": []})
            continue
        if role == "user" and m.get("kind") == "system_note":
            # Shown in plain words; the stored note (model input) is unchanged.
            out.append({"role": "system", "text": note_display(m.get("display") or "", kind_of),
                        "tools": []})
            continue
        if role == "user":
            out.append({"role": "user", "text": m.get("display") or m.get("content") or "",
                        "source": m.get("source"), "context": m.get("ui_context"),
                        "tools": []})
            pending_tools = []
            continue
        if (role == "assistant" and m.get("kind") == "owner_notice" and out
                and out[-1]["role"] == "assistant" and not out[-1].get("interim")):
            # V2 track D: the code-written notice is part of the reply it
            # was shown under (a client asking for the last message gets both).
            out[-1]["text"] = f"{out[-1]['text']}\n\n{m.get('content') or ''}".strip()
            continue
        if role == "assistant" and is_llm_error_notice(m.get("content")):
            # The model did not answer. The stored notice (kept as it is: it
            # is what the model and the mirror see) carries the provider's
            # raw error; the person gets one plain line instead.
            out.append({"role": "assistant", "text": friendly_llm_notice(m["content"]),
                        "tools": pending_tools, "failed": failure_kind(m["content"])})
            pending_tools = []
            continue
        if role == "assistant":
            out.append({"role": "assistant", "text": m.get("content") or "",
                        "tools": pending_tools})
            pending_tools = []
    try:
        prompts = list(service.demo_prompts())
    except Exception:  # noqa: BLE001
        prompts = []
    from allpath_trade.web.markdown import render_markdown

    out = out[-limit:]
    for m in out:
        if m["role"] == "assistant":
            # Rendered by the escape-first markdown renderer (web/markdown.py),
            # the same one the /chat page uses.
            m["html"] = render_markdown(m["text"])
    return {"messages": out, "llm_error": None, "demo_prompts": prompts,
            "in_flight": service.in_flight(), "context_sharing": _sharing(service)}


def _sharing(service) -> bool:
    check = getattr(service, "context_sharing", None)
    return bool(check()) if check is not None else False


@router.get("/chat/history")
def chat_history(request: Request, limit: int = 200) -> dict:
    account = api_account(request)
    return {"account": account,
            **history_payload(_service(request, account), max(1, min(limit, 1000)))}


def _run_turn(service, text: str, context: dict | None, turn_id: str) -> None:
    try:
        service.send(text, source="web", context=context, turn_id=turn_id)
    except LLMConfigError:
        pass  # ChatService already published chat.error with the reason
    except Exception as exc:  # noqa: BLE001 -- a background thread; report, don't die
        print(f"[api] chat turn failed: {exc}", file=sys.stderr)


@router.post("/chat")
def post_chat(request: Request, body: ChatIn) -> JSONResponse:
    account = api_account(request)
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="message is empty")
    if len(text) > MAX_MESSAGE_CHARS:
        raise HTTPException(status_code=413,
                            detail=f"message is longer than {MAX_MESSAGE_CHARS} characters")
    service = _service(request, account)
    if service.in_flight() is not None or service._turn_lock.locked():
        return JSONResponse({"error": "busy", "detail": "The agent is still answering."},
                            status_code=409)
    turn_id = uuid.uuid4().hex[:12]
    threading.Thread(target=_run_turn, args=(service, text, body.context, turn_id),
                     daemon=True, name=f"chat-turn-{account}").start()
    return JSONResponse({"account": account, "turn_id": turn_id, "accepted": True},
                        status_code=202)
