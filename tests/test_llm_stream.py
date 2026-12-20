"""V2 Track A: web/llm_stream.py's provider streaming, with fake SDK objects.

Pins the llm/ internals the adapter reaches into (`_RecordingClient._inner`/
`_usage_store`/`_tier`/`purpose`/`_record_failure`, `AnthropicClient._client`/
`_convert`/`max_tokens`, `OpenAICompatClient._client`/`_to_openai`), so a
rename there fails here instead of silently disabling streaming."""

from __future__ import annotations

from types import SimpleNamespace as NS

from allpath_trade.llm.anthropic_client import AnthropicClient
from allpath_trade.llm.base import LLMError, LLMResponse, ToolSpec
from allpath_trade.llm.factory import _RecordingClient
from allpath_trade.llm.openai_compat import OpenAICompatClient
from allpath_trade.web.llm_stream import StreamingLLM

MSGS = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
TOOLS = [ToolSpec(name="get_quote", description="q", parameters={"type": "object"})]


class FakeAnthropicStream:
    def __init__(self, texts, final):
        self._texts, self._final = texts, final

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        for t in self._texts:
            yield NS(type="text", text=t)
        yield NS(type="message_stop")

    def get_final_message(self):
        return self._final


class FakeAnthropicSDK:
    def __init__(self, stream=None, error=None):
        self.kwargs = None
        self._stream, self._error = stream, error
        self.messages = self

    def stream(self, **kwargs):
        self.kwargs = kwargs
        if self._error:
            raise self._error
        return self._stream

    def create(self, **kwargs):
        return NS(content=[NS(type="text", text="plain")], stop_reason="end_turn",
                  usage=NS(input_tokens=1, output_tokens=1))


class Usage:
    def __init__(self):
        self.rows, self.failures = [], []

    def record(self, **kw):
        self.rows.append(kw)

    def record_failure(self, **kw):
        self.failures.append(kw)


def test_anthropic_streams_text_and_returns_the_same_response():
    final = NS(content=[NS(type="text", text="Hello world"),
                        NS(type="tool_use", id="t1", name="get_quote", input={"ticker": "NVDA"})],
               stop_reason="tool_use", usage=NS(input_tokens=11, output_tokens=7))
    sdk = FakeAnthropicSDK(stream=FakeAnthropicStream(["Hello ", "world"], final))
    usage = Usage()
    client = _RecordingClient(AnthropicClient("k", "claude-x", client=sdk), "chat", usage)
    deltas = []
    resp = StreamingLLM(client, listener=lambda: deltas.append).complete(MSGS, TOOLS)
    assert deltas == ["Hello ", "world"]
    assert resp.text == "Hello world" and resp.tool_calls[0].arguments == {"ticker": "NVDA"}
    assert sdk.kwargs["system"] == "sys" and sdk.kwargs["tools"][0]["name"] == "get_quote"
    assert usage.rows == [{"tier": "chat", "model": "claude-x", "input_tokens": 11,
                           "output_tokens": 7, "purpose": "chat"}]


def test_no_listener_means_plain_complete():
    sdk = FakeAnthropicSDK(stream=None)
    resp = StreamingLLM(AnthropicClient("k", "m", client=sdk), listener=lambda: None).complete(MSGS)
    assert resp.text == "plain" and sdk.kwargs is None


def test_stream_refused_before_any_text_falls_back_to_plain_call():
    sdk = FakeAnthropicSDK(error=RuntimeError("streaming not supported"))
    deltas = []
    resp = StreamingLLM(AnthropicClient("k", "m", client=sdk), listener=lambda: deltas.append).complete(MSGS)
    assert resp.text == "plain" and "".join(deltas).strip() == "plain"


def chunk(content=None, tool=None, finish=None, usage=None):
    delta = NS(content=content, tool_calls=[tool] if tool else None)
    return NS(choices=[NS(delta=delta, finish_reason=finish)] if (content or tool or finish) else [],
              usage=usage)


class FakeOpenAISDK:
    def __init__(self, chunks):
        self._chunks, self.kwargs = chunks, None
        self.chat = NS(completions=self)

    def create(self, **kwargs):
        self.kwargs = kwargs
        return iter(self._chunks)


def test_openai_streams_text_and_assembles_tool_calls():
    tool_a = NS(index=0, id="c1", function=NS(name="get_", arguments='{"tic'))
    tool_b = NS(index=0, id=None, function=NS(name="quote", arguments='ker": "AAPL"}'))
    sdk = FakeOpenAISDK([chunk("Let me "), chunk("check."), chunk(tool=tool_a), chunk(tool=tool_b),
                         chunk(finish="tool_calls"),
                         chunk(usage=NS(prompt_tokens=5, completion_tokens=3))])
    deltas = []
    resp = StreamingLLM(OpenAICompatClient("k", "gpt-x", client=sdk),
                        listener=lambda: deltas.append).complete(MSGS, TOOLS)
    assert deltas == ["Let me ", "check."]
    assert resp.tool_calls[0].name == "get_quote"
    assert resp.tool_calls[0].arguments == {"ticker": "AAPL"}
    assert (resp.input_tokens, resp.output_tokens) == (5, 3)
    assert sdk.kwargs["stream"] is True


def test_error_after_text_is_recorded_and_raised():
    class Boom:
        def __iter__(self):
            yield chunk("partial")
            raise RuntimeError("connection reset")

    sdk = FakeOpenAISDK([])
    sdk.create = lambda **kw: Boom()
    usage = Usage()
    client = _RecordingClient(OpenAICompatClient("k", "m", client=sdk), "chat", usage)
    try:
        StreamingLLM(client, listener=lambda: (lambda t: None)).complete(MSGS)
    except LLMError:
        pass
    else:
        raise AssertionError("expected LLMError")
    assert usage.failures and usage.rows == []


def test_unknown_client_replays_its_text():
    class Scripted:
        model = "s"

        def complete(self, messages, tools=None):
            return LLMResponse(text="one two three four five six seven")

    deltas = []
    resp = StreamingLLM(Scripted(), listener=lambda: deltas.append).complete(MSGS)
    assert "".join(deltas) == resp.text and len(deltas) > 1
