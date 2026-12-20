"""Pre-deploy fix: with no V2 advisor flag on, a Desk send's `context` is
ignored entirely. The model input and the stored turn are exactly what the
old /chat page sends and stores for the same message."""

from __future__ import annotations

import copy

from allpath_trade.llm.base import LLMResponse
from tests.test_onboarding import ScriptedLLM, _wait_idle, make_client  # noqa: F401


class RecordingLLM(ScriptedLLM):
    def __init__(self) -> None:
        super().__init__([])
        self.calls: list[list[dict]] = []

    def complete(self, messages, tools=None):
        self.calls.append(copy.deepcopy(list(messages)))
        return LLMResponse(text="noted", tool_calls=[], stop_reason="end")


_CTX = {"ticker": "NVDA", "strategy_id": "nvda-ai-infra"}


def _user_rows(client):
    service = client.app.state.chat_services["paper"]
    return [m for m in service.messages() if m["role"] == "user"]


def test_flags_off_desk_send_matches_the_chat_page_byte_for_byte(make_client):
    llm = RecordingLLM()
    with make_client(llm, first_run=False) as client:
        client.post("/chat/send", data={"message": "Hello there"})
        _wait_idle(client)
        r = client.post("/api/v1/chat", json={"text": "Hello there", "context": _CTX})
        assert r.status_code == 202
        _wait_idle(client)

        page_row, desk_row = _user_rows(client)[-2:]
        assert page_row == desk_row
        assert desk_row["content"] == "Hello there"
        assert "display" not in desk_row and "ui_context" not in desk_row

        assert len(llm.calls) == 2
        page_call, desk_call = llm.calls
        assert page_call[-1] == desk_call[-1] == page_call[-1] | {"content": "Hello there"}
        # Same system prompt, and the Desk call is the page call's history
        # plus that exchange -- nothing else differs.
        assert desk_call[0] == page_call[0]
        assert desk_call[: len(page_call)] == page_call
        assert not any("Desk context" in str(m.get("content")) for c in llm.calls for m in c)

        hist = client.get("/api/v1/chat/history").json()
        assert hist["context_sharing"] is False
        users = [m for m in hist["messages"] if m["role"] == "user"]
        assert users[-1]["context"] is None and users[-1]["text"] == "Hello there"


def test_flag_on_desk_send_shares_the_context(make_client):
    llm = RecordingLLM()
    with make_client(llm, first_run=False, plan_profile=True) as client:
        assert client.get("/api/v1/chat/history").json()["context_sharing"] is True
        client.post("/api/v1/chat", json={"text": "Hello there", "context": _CTX})
        _wait_idle(client)
        row = _user_rows(client)[-1]
        assert row["display"] == "Hello there"
        assert row["ui_context"] == _CTX
        assert "[Desk context: the user has ticker NVDA" in llm.calls[-1][-1]["content"]


def test_shadow_flag_alone_does_not_share_on_paper(make_client):
    llm = RecordingLLM()
    with make_client(llm, first_run=False, shadow_impulse_guard=True) as client:
        assert client.get("/api/v1/chat/history").json()["context_sharing"] is False
        assert client.app.state.chat_services["shadow"].context_sharing() is True


def test_desk_context_flag_alone_shares_on_shadow_only(make_client):
    llm = RecordingLLM()
    with make_client(llm, first_run=False, shadow_desk_context=True) as client:
        assert client.get("/api/v1/chat/history").json()["context_sharing"] is False
        assert client.app.state.chat_services["shadow"].context_sharing() is True
        r = client.get("/api/v1/chat/history?account=shadow")
        assert r.json()["context_sharing"] is True


def test_desk_context_flag_shares_the_context(make_client):
    llm = RecordingLLM()
    with make_client(llm, first_run=False, desk_context=True) as client:
        client.post("/api/v1/chat", json={"text": "Hello there", "context": _CTX})
        _wait_idle(client)
        assert "[Desk context: the user has ticker NVDA" in llm.calls[-1][-1]["content"]
