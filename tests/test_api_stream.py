"""V2 Track A, milestone A1: the SSE stream and streamed chat turns."""

from __future__ import annotations

import json
import time

import pytest

from allpath_trade.web.api import stream as stream_mod


def _events(client, limit, path="/api/v1/stream"):
    out = []
    url = path if limit is None else f"{path}?limit={limit}"
    with client.stream("GET", url) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        kind = None
        for line in r.iter_lines():
            if line.startswith("event: "):
                kind = line[7:]
            elif line.startswith("data: "):
                out.append((kind, json.loads(line[6:])))
    return out


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(stream_mod, "TICK_SECONDS", 0.05)
    monkeypatch.setattr(stream_mod, "LOOP_SLEEP_SECONDS", 0.01)


def test_stream_says_hello_then_reviews_then_tick(demo_client):
    evts = _events(demo_client, 3)
    kinds = [k for k, _ in evts]
    assert kinds[0] == "hello"
    assert "reviews" in kinds and "tick" in kinds
    reviews = dict(evts)["reviews"]
    assert reviews["pending_count"] == 2
    tick = dict(evts)["tick"]
    assert tick["equity"] > 0 and "NVDA" in tick["quotes"]


def test_stream_reports_a_pending_change(demo_client, monkeypatch):
    monkeypatch.setattr(stream_mod, "REVIEW_POLL_SECONDS", 0.02)
    b = demo_client.app.state.holder.get()
    rid = b.queue.list("pending")[0]["id"]
    import threading

    def reject_soon():
        time.sleep(0.3)
        b.queue.reject(rid, "test")
    threading.Thread(target=reject_soon, daemon=True).start()
    evts = _events(demo_client, 12)
    counts = [d["pending_count"] for k, d in evts if k == "reviews"]
    assert counts[0] == 2 and counts[-1] == 1


def test_chat_turn_streams_deltas_and_tool_steps(demo_client):
    # Subscribed straight to the bus for the whole turn: the SSE transport
    # itself is covered above, and a second connection would miss whatever
    # was published between the two.
    sub = demo_client.app.state.bus.subscribe("paper")
    r = demo_client.post("/api/v1/chat", json={"text": "What's my riskiest position?",
                                                "context": {"ticker": "NVDA"}})
    assert r.status_code == 202
    turn = r.json()["turn_id"]
    seen = []
    deadline = time.time() + 10
    while time.time() < deadline and not any(e["type"] == "chat.done" for e in seen):
        seen += sub.drain()
        time.sleep(0.02)
    chat = [(e["type"], e) for e in seen if e.get("turn_id") == turn]
    kinds = [k for k, _ in chat]
    assert kinds[0] == "chat.start" and kinds[-1] == "chat.done"
    assert "chat.tool" in kinds and "chat.delta" in kinds and "chat.thinking" in kinds
    text = "".join(d["text"] for k, d in chat if k == "chat.delta")
    assert text.strip() == chat[-1][1]["reply"].strip()
    hist = demo_client.get("/api/v1/chat/history").json()["messages"]
    user = [m for m in hist if m["role"] == "user"][-1]
    assert user["text"] == "What's my riskiest position?"
    # The demo has every V2 flag off: the Desk context is ignored entirely
    # (tests/test_v2_desk_context_flags_off.py pins the stored turn and the
    # model input), and the history tells the page not to offer it.
    assert user["context"] is None
    assert demo_client.get("/api/v1/chat/history").json()["context_sharing"] is False


def test_context_is_ignored_with_the_flags_off(demo_client):
    service = demo_client.app.state.chat_services["paper"]
    service.send("Hello there", context={"ticker": "NVDA", "strategy_id": "nvda-ai-infra"})
    raw = [m for m in service.messages() if m["role"] == "user"][-1]
    assert raw["content"] == "Hello there"
    assert "display" not in raw and "ui_context" not in raw


def test_context_note_reaches_the_model_only(demo_client, monkeypatch):
    service = demo_client.app.state.chat_services["paper"]
    monkeypatch.setattr(service, "context_sharing", lambda: True)  # an advisor flag on
    service.send("Hello there", context={"ticker": "NVDA", "strategy_id": "nvda-ai-infra"})
    raw = [m for m in service.messages() if m["role"] == "user"][-1]
    assert raw["display"] == "Hello there"
    assert "[Desk context: the user has ticker NVDA and strategy nvda-ai-infra" in raw["content"]
    service.send("Again", context={"ticker": "<script>", "strategy_id": "../x"})
    raw = [m for m in service.messages() if m["role"] == "user"][-1]
    assert raw["content"] == "Again" and "display" not in raw


def test_busy_turn_is_refused_with_409(demo_client):
    service = demo_client.app.state.chat_services["paper"]
    with service._turn_lock:
        r = demo_client.post("/api/v1/chat", json={"text": "hi"})
    assert r.status_code == 409


def test_stream_ends_when_the_server_shuts_down(demo_client):
    # No `limit`: without the shutdown event this stream would never end
    # (an open Desk tab kept `serve` alive after launchd's SIGTERM).
    import threading

    event = demo_client.app.state.shutdown_event
    assert not event.is_set()
    threading.Timer(0.3, event.set).start()
    start = time.monotonic()
    kinds = [k for k, _ in _events(demo_client, None, path="/api/v1/stream")]
    assert kinds[0] == "hello"
    assert time.monotonic() - start < 5


def test_serve_http_sets_the_shutdown_event_and_bounds_the_wait(monkeypatch):
    import threading

    import uvicorn

    from allpath_trade import cli

    seen = {}

    class App:
        class state:
            shutdown_event = threading.Event()

    def fake_run(self, sockets=None):
        seen["timeout"] = self.config.timeout_graceful_shutdown
        self.handle_exit(15, None)
        self.started = True

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    cli.serve_http(App, "127.0.0.1", 8731)
    assert seen["timeout"] == cli.GRACEFUL_SHUTDOWN_SECONDS == 5
    assert App.state.shutdown_event.is_set()
