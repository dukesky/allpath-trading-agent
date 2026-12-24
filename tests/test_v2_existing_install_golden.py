"""An existing install (Alpaca paper keys, every V2 flag off, AGENT_LANGUAGE
unset) must give the model exactly what it got before the first-run fixes
of the third real-model walk: the chat system prompt, the chat tool names /
descriptions / schemas (paper and shadow), and the nightly reflection's
system prompt, briefing and tools.

The hashes were taken from the code at b86ab87 (the commit the walk ran)
before any of those fixes; nothing that reaches the model changed between
b86ab87 and the start of that work. If one of these fails, a change leaked
into what production's model sees: put it behind a flag or a first-run
gate instead of updating the hash.

The two chat prompt hashes were updated once on purpose, on 2026-12-24, for
the "Which stock, which account" note (allpath_trade/named_stock.py): a
decision of the owner for every account, not a leak. Tools, the reflection
and the review agent did not change."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from allpath_trade.config import Settings
from allpath_trade.llm.base import LLMResponse
from allpath_trade.reflect import Reflector
from allpath_trade.web.app import create_app
from tests.helpers import CONFIGURED_KEYS
from tests.test_agent_loop import ScriptedLLM
from tests.test_sentinel import FakeBroker

GOLDEN = {
    "chat:paper:prompt": "12667e0124db4781c95e2bbf04e39cdb622ce818f43fc508d8be0f78735addac",
    "chat:paper:tools": "05f7efb75af5dbed3c1c851a1f9607c871dd01ecd10d9a39f8d9f1028062de76",
    "chat:shadow:prompt": "f93fdef4baef1040440c261b35e8d3bb86c0096b98297dc0010555af0bacffde",
    "chat:shadow:tools": "c5058d1b73a1d1b3c1d56c4ae476fc7941a3ad3a222dd5ec42ae3e968a30fe3a",
    "reflect:paper:prompt": "90e814780518a9057e924745e14933d30a39c2465a082d04a72d2f0e496dd360",
    "reflect:paper:briefing": "ea0c69694d47a824de57cdedae6af6d88363290212b00ad81ae5fb73ae8f8b31",
    "reflect:paper:tools": "d4030c9db8224721233b84458c48a47bdfe92690c77b0b44781557e8ecf89aad",
}


def _h(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _tools_text(specs) -> str:
    return json.dumps([{"name": s.name, "description": s.description,
                        "parameters": s.parameters} for s in specs], sort_keys=True)


def _client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "strategies").mkdir()
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="secret",
                        **CONFIGURED_KEYS)
    monkeypatch.setattr("allpath_trade.llm.factory.build_llm",
                        lambda settings, tier="chat", usage_store=None: ScriptedLLM([]))
    return TestClient(create_app(settings, broker=FakeBroker()))


def chat_hashes(tmp_path, monkeypatch) -> dict[str, str]:
    client = _client(tmp_path, monkeypatch)
    out = {}
    for account in ("paper", "shadow"):
        session = client.app.state.chat_services[account].session()
        out[f"chat:{account}:prompt"] = _h(session.system_prompt)
        out[f"chat:{account}:tools"] = _h(_tools_text(session.registry.specs()))
    return out


class _SpyLLM(ScriptedLLM):
    def __init__(self, responses):
        super().__init__(responses)
        self.tools_seen = []

    def complete(self, messages, tools=None):
        self.tools_seen.append(tools)
        return super().complete(messages, tools)


def reflect_hashes(tmp_path, monkeypatch) -> dict[str, str]:
    from tests.test_reflect import REPORT_TEXT, make_components, make_settings

    monkeypatch.chdir(tmp_path)  # the built-in identity, not the repo's IDENTITY.md

    components = make_components(tmp_path, account="paper")
    llm = _SpyLLM([LLMResponse(text=REPORT_TEXT)])
    Reflector(llm=llm, components=components, settings=make_settings()).run_daily(
        now=datetime(2026, 4, 1, 21, 0, tzinfo=UTC))
    return {"reflect:paper:prompt": _h(llm.seen[0][0]["content"]),
            "reflect:paper:briefing": _h(llm.seen[0][1]["content"]),
            "reflect:paper:tools": _h(_tools_text(llm.tools_seen[0] or []))}


def test_existing_install_chat_model_input_is_unchanged(tmp_path, monkeypatch):
    got = chat_hashes(tmp_path, monkeypatch)
    assert got == {k: v for k, v in GOLDEN.items() if k.startswith("chat:")}


def test_existing_install_reflection_model_input_is_unchanged(tmp_path, monkeypatch):
    got = reflect_hashes(tmp_path, monkeypatch)
    assert got == {k: v for k, v in GOLDEN.items() if k.startswith("reflect:")}
