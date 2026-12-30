"""The optional talk-volume tool (AssetFeed mention counts). No test reaches
the network: replies are invented and passed in, or `urlopen` is replaced."""

from __future__ import annotations

import io
import json
import urllib.error
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from allpath_trade.agent.mentions_tools import check_mentions, register_mentions_tools
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.cli import main
from allpath_trade.config import Settings
from allpath_trade.llm.base import LLMResponse, ToolCall
from allpath_trade.web.app import create_app
from tests.test_agent_loop import ScriptedLLM, tool_response
from tests.test_sentinel import FakeBroker
from tests.test_web_chat import CONFIGURED_KEYS

TODAY = date(2026, 12, 23)  # a Wednesday


def reply(values, end=TODAY - timedelta(days=2)):
    """A get_chart_data answer: consecutive days ending on `end`, by default
    the day before yesterday, which is as fresh as a free key gets."""
    days = [end - timedelta(days=len(values) - 1 - i) for i in range(len(values))]
    return {"success": True, "data": {
        "asset": {"class": "stock", "identifier": "NVDA", "name": "NVIDIA"},
        "kind": "mentions", "unit": "mentions per day", "days": len(values),
        "series": [{"date": d.isoformat(), "value": v} for d, v in zip(days, values, strict=True)],
    }}


def check(values, end=TODAY - timedelta(days=2), **kwargs):
    return check_mentions("NVDA", api_key="k", today=TODAY,
                          fetch=lambda url, key: reply(values, end), **kwargs)


# Dec 15 2026 is a Tuesday; the 7 days end on Monday Dec 21.
QUIET_WEEKEND = [1000, 1100, 900, 1000, 200, 180]  # Tue..Fri, Sat, Sun


def test_much_more_talk_than_usual_on_a_weekday():
    out = check([*QUIET_WEEKEND, 2500])
    assert "NVDA: 2,500 posts mentioned it on 2026-12-21 (Mon, UTC)" in out
    assert "4 earlier weekdays" in out
    assert "1,000" in out
    assert "2.5x: much more talk than usual" in out


def test_a_quiet_weekend_in_the_window_does_not_make_a_weekday_a_spike():
    out = check([*QUIET_WEEKEND, 1050])
    assert "about the usual amount" in out


def test_much_less_talk_than_usual():
    out = check([*QUIET_WEEKEND, 400])
    assert "much less talk than usual" in out


@pytest.mark.parametrize("end", [date(2026, 12, 19), date(2026, 12, 20)])
def test_a_weekend_day_is_never_compared(end):
    out = check([1000, 1000, 1000, 1000, 1000, 200, 180], end=end)
    assert "Not compared" in out and "weekend" in out.lower()
    assert "less talk" not in out and "more talk" not in out


@pytest.mark.parametrize("offset", range(5))
def test_every_weekday_ending_has_enough_weekdays(offset):
    end = date(2026, 12, 14) + timedelta(days=offset)  # Mon..Fri
    values = [200 if (end - timedelta(days=6 - i)).weekday() >= 5 else 1000 for i in range(7)]
    out = check(values, end=end)
    assert "4 earlier weekdays" in out
    assert "about the usual amount" in out


def test_null_days_are_left_out_not_counted_as_zero():
    out = check([1000, None, 900, 1100, 200, 180, None])
    assert "on 2026-12-20" in out  # the null Monday is not "0 posts on Monday"
    out = check([1000, None, 900, 1100, 200, 180, 1500])
    assert "3 earlier weekdays" in out
    assert "1,000" in out  # median of 1000, 900, 1100
    assert "1.5x: about the usual amount" in out


def test_too_few_weekdays_gives_the_count_without_a_comparison():
    out = check([None, None, 900, 1100, 200, 180, 3000])
    assert "3,000 posts" in out
    assert "Not compared" in out


def test_tiny_counts_are_not_compared():
    out = check([2, 3, 1, 2, 0, 0, 9])
    assert "Not compared" in out and "too few posts" in out


def test_todays_unfinished_count_is_ignored():
    out = check([*QUIET_WEEKEND, 1000, 900, 30], end=TODAY)
    assert "on 2026-12-22" in out


@pytest.mark.parametrize("values", [[], [None] * 7])
def test_no_numbers_says_so(values):
    assert "no mention counts" in check(values)


def test_says_it_is_neither_price_nor_signal():
    assert "not a price or a trading signal" in check([*QUIET_WEEKEND, 1000])


def test_a_ticker_that_is_not_one_is_not_sent():
    def fetch(url, key):
        raise AssertionError("must not be called")

    out = check_mentions("NVDA&days=365", api_key="k", fetch=fetch, today=TODAY)
    assert out.startswith("error:")


def test_unknown_asset_class_is_not_sent():
    out = check([1] * 7, asset_class="crypto")
    assert out.startswith("error:")


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_asks_for_seven_days_with_the_key_in_a_header(monkeypatch):
    seen = {}

    def urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["auth"] = request.get_header("Authorization")
        seen["timeout"] = timeout
        return _Response(json.dumps(reply([*QUIET_WEEKEND, 1000])).encode())

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    out = check_mentions("nvda", api_key="secret-key", today=TODAY)
    assert seen["url"] == ("https://api.assetfeed.com/api/v2/get_chart_data"
                           "?class=stock&identifier=NVDA&kind=mentions&days=7")
    assert seen["auth"] == "Bearer secret-key"
    assert seen["timeout"] > 0
    assert "1,000" in out


@pytest.mark.parametrize(("code", "expected"), [
    (401, "did not accept the key"),
    (422, "no mention data for NVDA"),
    (429, "no requests left"),
    (500, "not available right now"),
])
def test_http_errors_become_a_sentence_without_the_key(monkeypatch, code, expected):
    def urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, code, "secret-key", {}, None)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    out = check_mentions("NVDA", api_key="secret-key", today=TODAY)
    assert expected in out
    assert "secret-key" not in out


@pytest.mark.parametrize("body", [b"<html>", b"[]", b'{"success": true, "data": null}',
                                  b'{"data": {"series": [{"date": "x", "value": 1}]}}'])
def test_an_unexpected_answer_becomes_a_sentence(monkeypatch, body):
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: _Response(body))
    out = check_mentions("NVDA", api_key="k", today=TODAY)
    assert "not available right now" in out


def test_no_key_no_tool():
    registry = ToolRegistry()
    register_mentions_tools(registry, api_key="  ")
    assert registry.specs() == []


def test_the_tool_runs_through_the_registry():
    registry = ToolRegistry()
    register_mentions_tools(
        registry, api_key="k",
        fetch=lambda url, key: reply([*QUIET_WEEKEND, 1000], end=date(2026, 7, 6)))
    out = registry.execute(ToolCall(id="x", name="get_mentions", arguments={"ticker": "nvda"}))
    assert out.startswith("NVDA:")


def _web_tools(tmp_path, monkeypatch, account, **extra):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "strategies").mkdir()
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="secret",
                        **CONFIGURED_KEYS, **extra)
    monkeypatch.setattr("allpath_trade.llm.factory.build_llm",
                        lambda settings, tier="chat", usage_store=None: ScriptedLLM([]))
    client = TestClient(create_app(settings, broker=FakeBroker()))
    return {s.name for s in client.app.state.chat_services[account].session().registry.specs()}


@pytest.mark.parametrize("account", ["paper", "shadow"])
def test_web_chat_has_the_tool_when_a_key_is_set(tmp_path, monkeypatch, account):
    assert "get_mentions" in _web_tools(tmp_path, monkeypatch, account, assetfeed_api_key="k")


def test_web_chat_without_a_key_is_unchanged(tmp_path, monkeypatch):
    assert "get_mentions" not in _web_tools(tmp_path, monkeypatch, "paper")


def test_terminal_chat_reads_the_key_from_the_environment(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "strategies").mkdir()
    monkeypatch.setenv("ASSETFEED_API_KEY", "k")
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: _Response(
        json.dumps(reply([1000] * 7, end=date(2026, 7, 6))).encode()))
    lines = iter(["any buzz?", "/exit"])
    monkeypatch.setattr("builtins.input", lambda *a: next(lines))
    llm = ScriptedLLM([tool_response("get_mentions", {"ticker": "NVDA"}),
                       LLMResponse(text="normal")])
    assert main(["chat"], broker_factory=lambda s: FakeBroker(),
                llm_factory=lambda s, tier: llm) == 0
    assert any("posts mentioned it on 2026-07-06" in str(m.get("content"))
               for m in llm.seen[-1])


@pytest.mark.parametrize(("status", "code", "expected"), [
    (401, "invalid_api_key", "did not accept the key"),
    (403, "tier_restricted", "set ASSETFEED_DAYS to 7 or fewer"),
    (403, "account_blocked", "refused this request"),
    (429, "credits_exhausted", "no requests left"),
    (429, "insufficient_credits", "no requests left"),
    (429, "rate_limited", "no requests left"),
    (429, "too_many_invalid_keys", "did not accept the key"),
])
def test_refusals_use_the_error_code(monkeypatch, status, code, expected):
    body = json.dumps({"success": False, "error": {"code": code, "message": "x"}}).encode()

    def urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, status, "no", {}, io.BytesIO(body))

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    assert expected in check_mentions("NVDA", api_key="k", today=TODAY)


@pytest.mark.parametrize(("raw", "sent"), [("", 7), ("30", 30), ("365", 365)])
def test_days_can_be_raised(raw, sent):
    urls = []

    def fetch(url, key):
        urls.append(url)
        return reply([*QUIET_WEEKEND, 1000])

    check_mentions("NVDA", api_key="k", days=raw, today=TODAY, fetch=fetch)
    assert urls[0].endswith(f"days={sent}")


def test_unsupported_days_value_is_reported_without_a_request():
    out = check_mentions("NVDA", api_key="k", days="10", today=TODAY,
                         fetch=lambda url, key: pytest.fail("no request expected"))
    assert "ASSETFEED_DAYS must be one of" in out


def test_days_setting_reaches_the_tool(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSETFEED_DAYS", "90")
    assert Settings(_env_file=None).assetfeed_days == "90"
