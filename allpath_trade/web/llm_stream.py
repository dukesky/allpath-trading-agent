"""Token streaming for the web chat (V2 Track A), without touching `llm/`.

`StreamingLLM` wraps the chat-tier client `ChatService._build` gets from
`build_llm`. With no active listener it is a plain pass-through to
`complete()`. While a web/Telegram chat turn is running it streams the same
request through the provider SDK and reports text deltas as they arrive,
then returns the same `LLMResponse` the non-streaming call would have.

It reaches into the clients' internals on purpose -- `_RecordingClient`'s
inner client and usage store, the SDK object on `AnthropicClient` /
`OpenAICompatClient`, and their static message converters -- because Track
C owns `llm/` for now. Moving this into `LLMClient` as a first-class
`stream_complete()` is the obvious follow-up; tests/test_llm_stream.py
pins the internals relied on here so a rename fails loudly.

Any client it does not recognise (the keyless demo's scripted model, test
doubles) is called with `complete()` and its final text is replayed to the
listener in short chunks, so the UI behaves the same either way.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

from allpath_trade.llm.base import (
    LLMClient,
    LLMError,
    LLMImageUnsupported,
    LLMResponse,
    ToolCall,
    ToolSpec,
    has_image_parts,
    wrap_request_error,
)

DeltaFn = Callable[[str], None]

_REPLAY_CHUNK_WORDS = 3
_REPLAY_BUDGET_SECONDS = 1.0


def _unwrap(client: LLMClient) -> tuple[LLMClient, LLMClient | None]:
    """(provider client, recording wrapper or None)."""
    inner = getattr(client, "_inner", None)
    if inner is not None and hasattr(client, "_usage_store"):
        return inner, client
    return client, None


class StreamingLLM(LLMClient):
    def __init__(self, inner: LLMClient, listener: Callable[[], DeltaFn | None],
                 on_call: Callable[[], None] | None = None) -> None:
        self._client = inner
        self._listener = listener
        self._on_call = on_call
        # The keyless demo's scripted model exposes its prompts here; keep
        # ChatService.demo_prompts() working through the wrapper.
        self.suggested_prompts = getattr(inner, "suggested_prompts", ())

    @property
    def model(self) -> str:  # type: ignore[override]
        return getattr(self._client, "model", "")

    def complete(self, messages: list[dict],
                 tools: list[ToolSpec] | None = None) -> LLMResponse:
        sink = self._listener()
        if self._on_call is not None and sink is not None:
            self._on_call()
        if sink is None:
            return self._client.complete(messages, tools)
        provider, recorder = _unwrap(self._client)
        streamer = _streamer_for(provider)
        if streamer is None:
            resp = self._client.complete(messages, tools)
            if resp.text:
                _replay(resp.text, sink)
            return resp
        emitted = []

        def tracking_sink(text: str) -> None:
            emitted.append(True)
            sink(text)

        try:
            resp = streamer(provider, messages, tools, tracking_sink)
        except LLMError as exc:
            if not emitted and not isinstance(exc, LLMImageUnsupported):
                # Nothing reached the user yet: an endpoint that refuses the
                # streaming form of the request (a provider without
                # stream_options, a proxy that buffers) gets the plain call
                # instead, which records its own usage or failure.
                resp = self._client.complete(messages, tools)
                if resp.text:
                    _replay(resp.text, sink)
                return resp
            if recorder is not None:
                recorder._record_failure(exc)
            raise
        if recorder is not None:
            try:
                recorder._usage_store.record(
                    tier=recorder._tier, model=provider.model,
                    input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                    purpose=recorder.purpose)
            except Exception:  # noqa: BLE001, S110 -- same as _RecordingClient
                pass
        return resp


def _replay(text: str, sink: DeltaFn) -> None:
    words = text.split(" ")
    chunks = [" ".join(words[i:i + _REPLAY_CHUNK_WORDS])
              for i in range(0, len(words), _REPLAY_CHUNK_WORDS)]
    pause = min(0.02, _REPLAY_BUDGET_SECONDS / max(len(chunks), 1))
    for i, chunk in enumerate(chunks):
        sink(chunk + (" " if i < len(chunks) - 1 else ""))
        if pause:
            time.sleep(pause)


def _streamer_for(provider: LLMClient):
    from allpath_trade.llm.anthropic_client import AnthropicClient
    from allpath_trade.llm.openai_compat import OpenAICompatClient

    if isinstance(provider, AnthropicClient) and hasattr(provider._client, "messages"):
        return _stream_anthropic
    if isinstance(provider, OpenAICompatClient) and hasattr(provider._client, "chat"):
        return _stream_openai
    return None


def _stream_anthropic(provider, messages: list[dict], tools, sink: DeltaFn) -> LLMResponse:
    system, converted = provider._convert(messages)
    kwargs: dict = {"model": provider.model, "max_tokens": provider.max_tokens,
                    "messages": converted}
    if system:
        kwargs["system"] = system
    if tools:
        kwargs["tools"] = [{"name": t.name, "description": t.description,
                            "input_schema": t.parameters} for t in tools]
    try:
        with provider._client.messages.stream(**kwargs) as stream:
            for event in stream:
                if getattr(event, "type", "") == "text" and getattr(event, "text", ""):
                    sink(event.text)
            resp = stream.get_final_message()
    except Exception as exc:
        raise wrap_request_error(exc, had_images=has_image_parts(messages)) from exc
    text_parts, calls = [], []
    for block in resp.content:
        if block.type == "text":
            text_parts.append(block.text)
        elif block.type == "tool_use":
            calls.append(ToolCall(id=block.id, name=block.name, arguments=dict(block.input)))
    stop = "tool_use" if calls else ("length" if resp.stop_reason == "max_tokens" else "end")
    usage = getattr(resp, "usage", None)
    return LLMResponse(text="".join(text_parts) or None, tool_calls=calls, stop_reason=stop,
                       input_tokens=getattr(usage, "input_tokens", 0) or 0,
                       output_tokens=getattr(usage, "output_tokens", 0) or 0)


def _stream_openai(provider, messages: list[dict], tools, sink: DeltaFn) -> LLMResponse:
    kwargs: dict = {"model": provider.model, "messages": provider._to_openai(messages),
                    "stream": True, "stream_options": {"include_usage": True}}
    if tools:
        kwargs["tools"] = [{"type": "function",
                            "function": {"name": t.name, "description": t.description,
                                         "parameters": t.parameters}} for t in tools]
    text_parts: list[str] = []
    pending: dict[int, dict] = {}
    finish = None
    input_tokens = output_tokens = 0
    try:
        for chunk in provider._client.chat.completions.create(**kwargs):
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                input_tokens = getattr(usage, "prompt_tokens", 0) or 0
                output_tokens = getattr(usage, "completion_tokens", 0) or 0
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            choice = choices[0]
            finish = getattr(choice, "finish_reason", None) or finish
            delta = getattr(choice, "delta", None)
            if delta is None:
                continue
            if getattr(delta, "content", None):
                text_parts.append(delta.content)
                sink(delta.content)
            for tc in getattr(delta, "tool_calls", None) or []:
                slot = pending.setdefault(getattr(tc, "index", 0) or 0,
                                          {"id": "", "name": "", "args": ""})
                if getattr(tc, "id", None):
                    slot["id"] = tc.id
                fn = getattr(tc, "function", None)
                if fn is not None:
                    if getattr(fn, "name", None):
                        slot["name"] += fn.name
                    if getattr(fn, "arguments", None):
                        slot["args"] += fn.arguments
    except Exception as exc:
        raise wrap_request_error(exc, had_images=has_image_parts(messages)) from exc
    calls = []
    for _i, slot in sorted(pending.items()):
        try:
            args = json.loads(slot["args"] or "{}")
        except json.JSONDecodeError as exc:
            raise LLMError(f"malformed tool arguments for {slot['name']}") from exc
        calls.append(ToolCall(id=slot["id"] or f"call_{_i}", name=slot["name"], arguments=args))
    stop = "tool_use" if calls else ("length" if finish == "length" else "end")
    return LLMResponse(text="".join(text_parts) or None, tool_calls=calls, stop_reason=stop,
                       input_tokens=input_tokens, output_tokens=output_tokens)
