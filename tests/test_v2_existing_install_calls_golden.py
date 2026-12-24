"""Every LLM call an existing install makes with all V2 flags off (paper and
shadow, SHADOW_COMPACT_CARDS on, as production runs) must stay byte for byte
what it was when V2 went to production: chat from the web page, the Desk
(with a `context` payload, which flags-off must ignore) and Telegram, every
chat tool, approve/reject notes, the sentinel and its review agent, the
nightly reflection and consolidation.

Adopted from the pre-deploy reviewer's harness, which found these calls
identical between main (5240812) and v2. Each call is normalised
(timestamps, dates, clock times, temp paths) and hashed. If this fails, a
change leaked into what production's model sees: put it behind a flag
instead of updating the hashes. To see what changed, run with
ALLPATH_DUMP_CALLS=<file> and diff the dump against one from the base
commit.

The chat hashes were updated once on purpose, on 2026-12-24 (a decision of
the owner for every account): the "Which stock, which account" note joined
the chat prompt, and the script's NVDA draft, made while the owner only
talked about AAPL, is now refused (allpath_trade/named_stock.py). The dump
was diffed against v2.0.0: nothing else changed, and the later nightly calls
differ only because those drafts no longer exist."""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from allpath_trade.config import Settings
from allpath_trade.llm.base import LLMClient, LLMResponse, ToolCall
from allpath_trade.web.app import create_app
from tests.helpers import CONFIGURED_KEYS
from tests.test_sentinel import FakeBroker, FakeData

GOLDEN: list[tuple[str, str]] = [
    ("marker", "61f61de984c4bfe61bad156d71939b84701a0de1bb135a79d0177b7b687de779"),
    ("marker", "1728510891be94ca830157f75d0bd64b72749e3bea34f3a3cb3ce05d79e8d521"),
    ("review", "f54a6acb6e66e763df71b6a7a3e0393694ef71008fbfc64a08aaf11641fa8811"),
    ("marker", "b894fc67729c0b04b0237ae0e8b80af9b946daf9e034b227e37b0ef2ce32ddcf"),
    ("marker", "ecbf21e7474e3749178666c899bc93f0f87376132aeb2f6bd1d8c2cc35819c60"),
    ("chat", "246e2657b9ca7338b4b93ab89dd38a151107ae428312040bda4373db7a048dfc"),
    ("chat", "65895b88f1d8f8f996a90296b3b2bebb4d9a949fde1643e7cdb53a28b609e556"),
    ("chat", "1b4d125605864a8e2af1605cae53d741f3f33c3ef03edae1e0afe78edd6d6c4b"),
    ("chat", "a67b55e1302d4918bf1fe76dd2a5bb60a6768e07eeb7feb4e8eb3bec4e052435"),
    ("chat", "711d854edcc64e9b7cc5ccdd21d907e5328f0341b28aacf76d45b3097b62c558"),
    ("chat", "a413e3571d2e8a0d696029754176ee0075fd4ee5f068f1697fe063d9a57953c0"),
    ("marker", "7eb5be17fb34e0035edd50f540f24151b977efc4b74a19ec513c6c01c2dbc3fd"),
    ("marker", "7eb5be17fb34e0035edd50f540f24151b977efc4b74a19ec513c6c01c2dbc3fd"),
    ("marker", "7eb5be17fb34e0035edd50f540f24151b977efc4b74a19ec513c6c01c2dbc3fd"),
    ("chat", "ffaa6939c1cae214aaa2562c2ebbfea8bd1ba3ae74bd5bfa15a2314f7eab2595"),
    ("chat", "26caec84c8fcc0cdb1f06fb2581cbe980268df216f9ed4a28dc95a6fff3ae367"),
    ("chat", "a2bb694d5efe11329b8e29593049228d8a1fff2d4c7e076a09bc322f17317034"),
    ("chat", "c12ab17fce8cedc2f9d0826598795809f6682f48167d333431d416db5741c410"),
    ("chat", "477c8a0cb4278d7ba8e15a48d52e90623fcc795ca81d4627422694be8946c15e"),
    ("chat", "4730a672e0800e936de1792660a48494f69e61aba3cdba21558783a6bde2db57"),
    ("chat", "856324d5d04e148386f5a9732b5997a50564a3b8bb7e8a8147a66bed16fbd72d"),
    ("chat", "7e3b6d381dee2daf2af5255b5423e59ee54e065b59ce544ab7e2ebacd35e2425"),
    ("marker", "31f5d757e42e6ec3d8969789227a9b8d4278d63248924e78522f8d097c161e12"),
    ("marker", "7592ea340236b4b9a2f8349a2b28a371c40c0938b40e85ee6219868ae6016347"),
    ("marker", "31f5d757e42e6ec3d8969789227a9b8d4278d63248924e78522f8d097c161e12"),
    ("marker", "7592ea340236b4b9a2f8349a2b28a371c40c0938b40e85ee6219868ae6016347"),
    ("marker", "31f5d757e42e6ec3d8969789227a9b8d4278d63248924e78522f8d097c161e12"),
    ("marker", "7592ea340236b4b9a2f8349a2b28a371c40c0938b40e85ee6219868ae6016347"),
    ("chat", "f1cf9b60a273815a7c6aeef2b5778f1415e004d7baa420f8adc1c6399e7fc2e5"),
    ("chat", "554b28e3c2090567b003c9b1ee97714ab0d55a47f0cad9bc4a5d4d0c66b5d410"),
    ("memory", "79cd79c2988129a3824d2925c14981022d0dd69c104d12cf61bef9da024c1e82"),
    ("memory", "9d2073947db695567d4e6ae68d5e17508c3e91808b10f2c4d79543a97d57a06d"),
    ("memory", "1bea3797b6be4be8f10f249d345641af327df22d3d71538ed5ecccff12491bfc"),
    ("memory", "66aad19efdbd5d709e7d13e8557d8b3c68fa635367b65be45a848a010101cf01"),
    ("memory", "cefb9b531ab4e4b9483070f840f2ecb6e791a2809ace5f8e1ee23293ab8d2b0f"),
    ("memory", "8c286192e5aed87fd657be0e66fc75b8c2e3882919b7cd3db798934c1a472387"),
    ("memory", "280baccd7b4234956b045e2431804eedb03aec02e66e2834b09ba7b59a6b9235"),
    ("memory", "2f8b8f6b3394a2ed14b4e41cfed907f89381443d33e51158c1e8d84e80996431"),
    ("memory", "ed319ed43d951bd283b4a49e308c5930944a96d2e51a47b1f32ead1be76e24dd"),
    ("memory", "d9a831438bb41dd9afe394db3cb8d3ae7755a6ff20dc61169babf37e69f12401"),
]

OVERRIDES = {
    "propose_order": {"ticker": "AAPL", "side": "buy", "notional": "500",
                      "reason": "add on dip"},
    "draft_strategy": {"strategy_id": "nvda-new", "reason": "new idea", "yaml_text":
                       'name: "NVDA"\nstatus: draft\nauthorization: confirm\n'
                       'position: {ticker: NVDA, target_weight: 5%}\n'
                       'rules:\n  - {id: r1, type: soft, condition: "price < 100",'
                       ' action: "buy $500"}\n'},
    "memory_update": {"layer": "stock", "key": "AAPL", "action": "add",
                      "text": "Owner wants AAPL under 15%."},
    "memory_read": {"layer": "stock", "key": "AAPL"},
}
SKIP_TOOLS = {"web_search", "fetch_url", "web_fetch"}


def _arg_for(name, schema):
    kind = schema.get("type")
    if "enum" in schema:
        return schema["enum"][0]
    n = name.lower()
    if "ticker" in n or n == "symbol":
        return "AAPL"
    if "strategy" in n:
        return "aapl-core"
    if n == "side":
        return "buy"
    if n == "layer":
        return "facts"
    if kind in ("integer", "number"):
        return 1
    if kind == "boolean":
        return False
    if kind == "array":
        return []
    if kind == "object":
        return {}
    if n in ("qty", "notional", "amount"):
        return "1"
    return "test"


class SpyLLM(LLMClient):
    """Records every call; on the first user turn of a chat (or a memory /
    review call with tools) it calls every tool once, so each tool's result
    text reaches the model too."""

    def __init__(self, tier, calls):
        self.tier = tier
        self.model = f"spy-{tier}"
        self.calls = calls

    def complete(self, messages, tools=None):
        self.calls.append({"tier": self.tier, "messages": messages,
                           "tools": [{"name": t.name, "description": t.description,
                                      "parameters": t.parameters} for t in (tools or [])]})
        last = messages[-1]
        if tools and last.get("role") == "user" and (
                self.tier == "chat"
                or (self.tier in ("memory", "review") and len(messages) == 2)):
            out = []
            for i, t in enumerate(sorted(tools, key=lambda t: t.name)):
                if t.name in SKIP_TOOLS:
                    continue
                props = (t.parameters or {}).get("properties", {})
                args = {k: _arg_for(k, props.get(k, {}))
                        for k in (t.parameters or {}).get("required", [])}
                args.update(OVERRIDES.get(t.name, {}))
                out.append(ToolCall(id=f"c{i}", name=t.name, arguments=args))
            return LLMResponse(text=None, tool_calls=out, stop_reason="tool_use")
        if self.tier == "review":
            return LLMResponse(text=json.dumps({"verdict": "approve", "summary": "ok",
                                                "reasoning": "fine", "risks": []}))
        if self.tier == "memory":
            return LLMResponse(text=json.dumps({"updates": []}))
        return LLMResponse(text="Done. Nothing to add.")


def _norm(text: str) -> str:
    text = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?(\+00:00|Z)?", "<TS>", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "<D>", text)
    text = re.sub(r"\b\d{1,2}:\d{2}(:\d{2})?\b", "<T>", text)
    return re.sub(r"/(private/)?(tmp|var)/[^\s\"'\\]+", "<P>", text)


def _record(tmp_path, monkeypatch) -> list[dict]:
    calls: list[dict] = []
    monkeypatch.chdir(tmp_path)
    for acct in ("paper", "shadow"):
        (tmp_path / "strategies" / acct).mkdir(parents=True)
    (tmp_path / "strategies" / "paper" / "aapl-core.yaml").write_text(
        'name: "AAPL core"\nstatus: active\nauthorization: confirm\n'
        'position: {ticker: AAPL, target_weight: 15%}\n'
        'thesis: "Services growth"\n'
        'rules:\n  - {id: r1, type: soft, condition: "price < 250", action: "buy $500"}\n')
    (tmp_path / "strategies" / "shadow" / "msft-core.yaml").write_text(
        'name: "MSFT core"\nstatus: active\nauthorization: confirm\n'
        'position: {ticker: MSFT, target_weight: 10%}\n'
        'rules:\n  - {id: r1, type: soft, condition: "price < 250", action: "buy $500"}\n')
    monkeypatch.setattr("allpath_trade.app.YFinanceSource", lambda *a, **k: FakeData("200"))
    monkeypatch.setattr("allpath_trade.sentinel._us_market_open_now", lambda: True)
    spy = lambda settings, tier="chat", usage_store=None: SpyLLM(tier, calls)
    monkeypatch.setattr("allpath_trade.llm.factory.build_llm", spy)
    monkeypatch.setattr("allpath_trade.app.build_llm", spy, raising=False)
    # Relative paths, as production's defaults are: no temp path reaches the
    # model, so the calls do not depend on where pytest puts tmp_path.
    settings = Settings(_env_file=None, db_path=Path("t.db"),
                        strategies_dir=Path("strategies"),
                        memory_dir=Path("memory"), web_token="secret",
                        shadow_compact_cards=True, **CONFIGURED_KEYS)
    app = create_app(settings, broker=FakeBroker())
    client = TestClient(app)
    client.post("/login", data={"token": "secret"})
    c = app.state.holder.get()

    def marker(**kw):
        calls.append({"tier": "marker", "messages": [kw]})

    from allpath_trade.broker.base import OrderIntent, OrderSide

    for acct in ("paper", "shadow"):
        q = c.accounts[acct].queue
        intent = OrderIntent(ticker="AAPL", side=OrderSide.BUY, qty=Decimal(1),
                             notional=None, reason="test", strategy_id="aapl-core")
        q.add(strategy_id="aapl-core", rule_id="r1", ticker="AAPL", rule_type="soft",
              condition="price < 250", action="buy 1", snapshot={"price": "200"},
              intent=intent)
        rid = q.add(strategy_id="aapl-core", rule_id="r1", ticker="AAPL", rule_type="soft",
                    condition="price < 250", action="buy 1", snapshot={"price": "200"},
                    intent=intent)
        q.add_strategy_revision(strategy_id="aapl-core", ticker="AAPL", old_yaml="a: 1\n",
                                new_yaml="a: 2\n", diff="-a: 1\n+a: 2", rationale="because")
        client.cookies.set("account", acct)
        r = client.post(f"/reviews/{int(rid)}/reject", data={"note": "too big"},
                        headers={"HX-Request": "true"})
        marker(reject=acct, status=r.status_code)
    for acct in ("paper", "shadow"):
        marker(sentinel=acct, rep=repr(c.accounts[acct].sentinel.run_once())[:2000])
    for acct in ("paper", "shadow"):
        svc = app.state.chat_services[acct]
        svc.send("How is my AAPL position doing?", source="web")
        # What the Desk sends: with the flags off the context is ignored.
        svc.send("Should I trim it?", source="web",
                 context={"ticker": "AAPL", "strategy_id": "aapl-core"})
        svc.send("And what is waiting for me?", source="telegram")
        q = c.accounts[acct].queue
        client.cookies.set("account", acct)
        for row in q.list("pending"):
            if row["source"] == "chat" and row["kind"] == "order":
                r = client.post(f"/reviews/{row['id']}/approve", headers={"HX-Request": "true"})
                marker(approve=acct, kind=row["kind"], status=r.status_code)
            elif row["source"] == "chat":
                r = client.post(f"/reviews/{row['id']}/reject", data={"note": "not now"},
                                headers={"HX-Request": "true"})
                marker(reject2=acct, kind=row["kind"], status=r.status_code)
        svc.send("Thanks. Anything else?", source="web")
    for acct in ("paper", "shadow"):
        b = c.accounts[acct]
        if b.reflector is not None:
            b.reflector.run_daily(now=datetime(2026, 12, 18, 21, 0, tzinfo=UTC))
        if b.consolidator is not None:
            b.consolidator.run_daily()
    client.close()
    return calls


def _fingerprints(calls) -> list[tuple[str, str]]:
    return [(call["tier"], hashlib.sha256(
        _norm(json.dumps(call, indent=1, sort_keys=True, default=str)).encode()).hexdigest())
        for call in calls]


def test_flags_off_llm_calls_match_the_golden(tmp_path, monkeypatch):
    calls = _record(tmp_path, monkeypatch)
    dump = os.environ.get("ALLPATH_DUMP_CALLS")
    if dump:
        with open(dump, "w") as fh:
            json.dump(calls, fh, indent=1, sort_keys=True, default=str)
    got = _fingerprints(calls)
    assert not any("Desk context" in json.dumps(call, default=str) for call in calls)
    assert [t for t, _ in got] == [t for t, _ in GOLDEN], "the sequence of calls changed"
    changed = [i for i, (a, b) in enumerate(zip(got, GOLDEN, strict=True)) if a != b]
    assert not changed, f"calls {changed} differ from the golden"
