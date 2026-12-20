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
commit."""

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
    ("chat", "6c331416813008a96202c3bbf1d282dca8346c99736cd0caaa03c16e14cc36dd"),
    ("chat", "ad834d75e83299a0ee30dd020b61be607ae865a3afff9424d9e3c4be43ddd070"),
    ("chat", "036fd3adbb161aa60f2ca64ab4b88618ad8b65254d85d8abb2f93c8d550a2375"),
    ("chat", "16a73e3b8459db0872d1499b90ae548b8aaa234004873fccf5bac5175b07b67c"),
    ("chat", "76de7c5535dead291572010c58c68524bb073b3e9929c2466c2fbb8ccc12d2d8"),
    ("chat", "53bb54d2a982072dab41fd5e294d8aee625a51607b3b57bf6f59aec2ba53ee78"),
    ("marker", "7eb5be17fb34e0035edd50f540f24151b977efc4b74a19ec513c6c01c2dbc3fd"),
    ("marker", "bf5980dc8fdc4d0b092171e167d8d4f2aabb4846ae0fefc16434779b0a789dc9"),
    ("marker", "7eb5be17fb34e0035edd50f540f24151b977efc4b74a19ec513c6c01c2dbc3fd"),
    ("marker", "7eb5be17fb34e0035edd50f540f24151b977efc4b74a19ec513c6c01c2dbc3fd"),
    ("chat", "c0f4fb2168d9aad212183d20b5285b82ad053d34343c00fc06a7b80e2611bdb8"),
    ("chat", "fd79ba2a5c9f77cf401843126a7b9d207b1a36b06e70898ceaa348714cfdeac3"),
    ("chat", "91dc9abe2f01f8a8cc5593cc502d6c149e2e95d0e634528311f2b9d58e7e79ee"),
    ("chat", "ecd23c08fd0c09ad37d618dc407208750bf2e5f1a0eedefe273b5ac77e859dc1"),
    ("chat", "494e0c2a1ae78e84286bc56da5946391bd35d44aaf635b26cd1c8c5ea971682c"),
    ("chat", "5c67434bd7db0d83e0896d754545ae16b25bc13867a737aa8fb8a31c217d188f"),
    ("chat", "2bc5db77ebc80c68a0f6a1d7b64e1ca44c65bb5ce9db3c9c1bcf72106814e8e1"),
    ("chat", "6bfe8c13b2836b0baca7353b19909a485ac8906f19db4bb13e39c5b13baed0db"),
    ("marker", "31f5d757e42e6ec3d8969789227a9b8d4278d63248924e78522f8d097c161e12"),
    ("marker", "7592ea340236b4b9a2f8349a2b28a371c40c0938b40e85ee6219868ae6016347"),
    ("marker", "1ebc11c1cfe5ebca4fa6b2165127e8ac2d53d4dbe33c11e3c91857790078b276"),
    ("marker", "31f5d757e42e6ec3d8969789227a9b8d4278d63248924e78522f8d097c161e12"),
    ("marker", "7592ea340236b4b9a2f8349a2b28a371c40c0938b40e85ee6219868ae6016347"),
    ("marker", "31f5d757e42e6ec3d8969789227a9b8d4278d63248924e78522f8d097c161e12"),
    ("marker", "7592ea340236b4b9a2f8349a2b28a371c40c0938b40e85ee6219868ae6016347"),
    ("chat", "af0208899c914b19e73d581273ef7037408b9b8d846b5d26028ae713388e7651"),
    ("chat", "1abb3780a3181ab08542b5cea86f4eee4cf2f41da4b51dc8224958f0e83cc8b8"),
    ("memory", "3be3a5bc0777747a0bf7fe6451a0c70f6facc25152220d0b7c90455cad89f05f"),
    ("memory", "c6f2d3f570438b3529fb74a524a45a6fa88bb4a750e2c7301f0ba1b4e8ffc6f0"),
    ("memory", "e61ad82406686e44d91de9203c36e7a1d75de8811a1fc6217479232405b41531"),
    ("memory", "66aad19efdbd5d709e7d13e8557d8b3c68fa635367b65be45a848a010101cf01"),
    ("memory", "cefb9b531ab4e4b9483070f840f2ecb6e791a2809ace5f8e1ee23293ab8d2b0f"),
    ("memory", "77fe5bd4c4ee6f9090f685e7eed31617ff3409f2a96bdd115efb7304e91ece38"),
    ("memory", "44af23d6ec6c7acfbc2b6c8bef0ab1923f3a25355afc4bada0b87bb6d32c06b1"),
    ("memory", "cb9446bed97924f5fea3d0d0b551dcefe384248767a193eaf951d51af3792c84"),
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
