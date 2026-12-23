"""Strategies (`/api/v1/strategies`, `/api/v1/strategies/{id}`) -- read-only,
except `POST /strategies/{id}/authorization`, where the signed-in owner sets
who decides (allpath_trade/owner_controls.py). No endpoint changes a rule or
a threshold.

Reuses `dashboard.summarize_strategy` for the card-level fields so the Desk
list and the classic pages agree, and adds what the Desk and the strategy
workspace need on top: every numeric threshold in every rule condition
(parsed with the same `strategy.conditions.parse_condition` the sentinel
evaluates with), the price levels worth drawing on a chart, each rule's fire
history, and the version list.
"""

from __future__ import annotations

import ast
import json
import re
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from allpath_trade import owner_controls
from allpath_trade.scheduler import ET
from allpath_trade.strategy.conditions import ConditionError, parse_condition
from allpath_trade.strategy.loader import (
    StrategyValidationError,
    is_valid_strategy_id,
    parse_strategy_text,
)
from allpath_trade.strategy.model import RuleType, StrategyDoc
from allpath_trade.web.api.common import api_bundle, jsonable, loads_or_none, num
from allpath_trade.web.api.portfolio import portfolio_snapshot
from allpath_trade.web.card_words import rule_sentence
from allpath_trade.web.plain import reason_words
from allpath_trade.web.routes import dashboard as dashboard_route
from allpath_trade.web.routes.dashboard import summarize_strategy
from allpath_trade.web.routes.reviews import current_strategy_yaml

router = APIRouter()

_OPS = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "=="}
_FLIP = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "==": "=="}
_VERSIONS_SHOWN = 30


def _literal(node: ast.AST) -> float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float) \
            and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _literal(node.operand)
        return -inner if inner is not None else None
    return None


def thresholds(condition: str) -> list[dict]:
    """Every `variable <op> number` comparison in a condition, in source
    order, normalised so the variable is on the left. A condition that does
    not parse yields `[]` (the sentinel would refuse it too)."""
    try:
        tree = parse_condition(condition)
    except ConditionError:
        return []
    found: list[dict] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        for i, op in enumerate(node.ops):
            left, right = operands[i], operands[i + 1]
            sym = _OPS.get(type(op))
            if sym is None:
                continue
            if isinstance(left, ast.Name) and (value := _literal(right)) is not None:
                found.append({"var": left.id, "op": sym, "value": value,
                              "col": getattr(right, "col_offset", 0)})
            elif isinstance(right, ast.Name) and (value := _literal(left)) is not None:
                found.append({"var": right.id, "op": _FLIP[sym], "value": value,
                              "col": getattr(left, "col_offset", 0)})
    found.sort(key=lambda t: t["col"])
    return found


def has_not(condition: str) -> bool:
    """A condition containing `not` turns its comparisons round, so none of them
    is a level the price stops or buys at."""
    try:
        return any(isinstance(n, ast.Not) for n in ast.walk(parse_condition(condition)))
    except ConditionError:
        return False


def uses_price(condition: str) -> bool:
    """Whether the rule looks at the price, or at the gain it makes."""
    try:
        names = {n.id for n in ast.walk(parse_condition(condition)) if isinstance(n, ast.Name)}
    except ConditionError:
        return False
    return bool(names & {"price", "pnl_pct"})


def _level_kind(rule, op: str) -> str:
    action = rule.action.lower()
    below = op.startswith("<")
    if "sell" in action and below:
        return "stop" if rule.type == RuleType.HARD else "exit"
    if "sell" in action:
        return "target"
    if "buy" in action and below:
        return "add"
    if "buy" in action:
        return "entry"
    return "trigger"


def price_levels(doc: StrategyDoc) -> list[dict]:
    levels = []
    for rule in doc.rules:
        if has_not(rule.condition):
            continue
        for t in thresholds(rule.condition):
            if t["var"] != "price":
                continue
            levels.append({"rule_id": rule.id, "kind": _level_kind(rule, t["op"]),
                           "op": t["op"], "price": t["value"],
                           "state": rule.state.value, "rule_type": rule.type.value,
                           "label": f"{rule.id} {t['op']} {t['value']:g}"})
    return levels


def _fires(b, strategy_id: str, limit: int = 200) -> list[dict]:
    rows = b.conn.execute(
        "SELECT id, rule_id, ts FROM rule_fires WHERE account = ? AND strategy_id = ?"
        " ORDER BY id DESC LIMIT ?", (b.account, strategy_id, limit))
    return [{"id": r["id"], "rule_id": r["rule_id"], "ts": r["ts"]} for r in rows]


def _rule_rows(doc: StrategyDoc, fires: list[dict]) -> list[dict]:
    today = datetime.now(UTC).astimezone(ET).date().isoformat()
    by_rule: dict[str, list[dict]] = {}
    for f in fires:
        by_rule.setdefault(f["rule_id"], []).append(f)
    rows = []
    for rule in doc.rules:
        rf = by_rule.get(rule.id, [])
        fires_today = 0
        for f in rf:
            try:
                d = datetime.fromisoformat(f["ts"])
            except ValueError:
                continue
            if d.tzinfo is None:
                d = d.replace(tzinfo=UTC)
            if d.astimezone(ET).date().isoformat() == today:
                fires_today += 1
        rows.append({
            "id": rule.id, "type": rule.type.value, "condition": rule.condition,
            "action": rule.action, "state": rule.state.value,
            "sentence": rule_sentence(rule.action, rule.condition),
            "uses_price": uses_price(rule.condition),
            "rearm_minutes": rule.rearm, "max_fires_per_day": rule.max_fires_per_day,
            "key_level": dashboard_route._key_level(rule),
            "thresholds": [{k: v for k, v in t.items() if k != "col"}
                           for t in thresholds(rule.condition)],
            "last_fire": rf[0]["ts"] if rf else None,
            "fires_today": fires_today, "fire_count": len(rf),
        })
    return rows


def _find(b, strategy_id: str) -> StrategyDoc:
    if not is_valid_strategy_id(strategy_id):
        raise HTTPException(status_code=404, detail="strategy not found")
    for doc in b.strategies.load_all(status=None, errors=[]):
        if doc.id == strategy_id:
            return doc
    raise HTTPException(status_code=404, detail="strategy not found")


def waiting_drafts(b) -> list[tuple[int, StrategyDoc, str]]:
    """New strategies the owner has not approved yet: `(review id, the
    proposed strategy, its YAML)`. They have no file, so nothing monitors
    them; a proposal that does not parse is left out."""
    out = []
    for row in b.queue.list("pending"):
        if row["kind"] != "strategy_revision":
            continue
        snap = loads_or_none(row["snapshot"]) or {}
        sid = row["strategy_id"]
        if (not snap.get("is_new") or not is_valid_strategy_id(sid)
                or (b.strategies.directory / f"{sid}.yaml").exists()):
            continue
        try:
            text = snap.get("new_yaml") or ""
            out.append((row["id"], parse_strategy_text(sid, text), text))
        except StrategyValidationError:
            continue
    return out


def find_waiting_draft(b, strategy_id: str) -> tuple[int, StrategyDoc, str] | None:
    return next((d for d in waiting_drafts(b) if d[1].id == strategy_id), None)


def strategy_list(c, b) -> list[dict]:
    snap = portfolio_snapshot(c, b)
    by_ticker = {p["ticker"]: p for p in snap["positions"]}
    pending = b.queue.list("pending")
    pending_ids = {row["strategy_id"] for row in pending}
    pending_count: dict[str, int] = {}
    for row in pending:
        pending_count[row["strategy_id"]] = pending_count.get(row["strategy_id"], 0) + 1
    out = []
    for doc in b.strategies.load_all(status=None, errors=[]):
        quote = dashboard_route.cached_quote(c.data, doc.position.ticker)
        card = summarize_strategy(doc, None, quote, has_pending=doc.id in pending_ids)
        pos = by_ticker.get(doc.position.ticker)
        card = jsonable(card)
        card.update({
            "current_weight_pct": pos["weight_pct"] if pos else None,
            "position_value": pos["market_value"] if pos else None,
            "unrealized_pl": pos["unrealized_pl"] if pos else None,
            "max_weight_pct": (float(doc.position.max_weight * 100)
                               if doc.position.max_weight is not None else None),
            "pending_count": pending_count.get(doc.id, 0),
            "triggered_rules": [r.id for r in doc.rules if r.state.value == "triggered"],
            "rule_count": len(doc.rules),
            # What the Desk needs to place each rule next to the price.
            "rules": [{"id": r.id, "type": r.type.value, "action": r.action,
                       "state": r.state.value, "condition": r.condition,
                       "sentence": rule_sentence(r.action, r.condition),
                       "uses_price": uses_price(r.condition),
                       "thresholds": [{k: v for k, v in t.items() if k != "col"}
                                      for t in thresholds(r.condition)]}
                      for r in doc.rules],
            "horizon": doc.horizon.value if doc.horizon else None,
            "bias": doc.bias.value if doc.bias else None,
            "version": doc.version,
        })
        out.append(card)
    order = {"active": 0, "paused": 1, "draft": 2, "archived": 3}
    out.sort(key=lambda s: (order.get(s["status"], 9), s["id"]))
    return out


def _cannot_apply(b, row) -> bool:
    """A waiting change whose strategy has moved since: approving it is
    refused (agent/reflection_tools.py), so no page offers it."""
    if row["kind"] != "strategy_revision":
        return False
    try:
        base = json.loads(row["snapshot"])["old_yaml"]
    except (TypeError, ValueError, KeyError):
        return False
    return current_strategy_yaml(b, row["strategy_id"]) != base


def strategy_detail(c, b, doc: StrategyDoc) -> dict:
    fires = _fires(b, doc.id)
    path = b.strategies.directory / f"{doc.id}.yaml"
    pending = [row for row in b.queue.list("pending") if row["strategy_id"] == doc.id]
    quote = dashboard_route.cached_quote(c.data, doc.position.ticker)
    versions = b.strategies.versions(doc.id)
    # The row that brought a version number in; later ones (who decides, a
    # pause) keep the number, so a list says what changed instead.
    first = {r["version"]: r["id"] for r in versions}
    return {
        "id": doc.id, "name": doc.name, "status": doc.status.value,
        "version": doc.version, "authorization": doc.authorization.value,
        "thesis": doc.thesis,
        "horizon": doc.horizon.value if doc.horizon else None,
        "bias": doc.bias.value if doc.bias else None,
        "ticker": doc.position.ticker,
        "position_plan": jsonable(doc.position.model_dump(mode="json")),
        "review": jsonable(doc.review.model_dump(mode="json")),
        "notify_email": doc.notify_email,
        "price": num(quote.price) if quote else None,
        "previous_close": num(quote.previous_close) if quote else None,
        "rules": _rule_rows(doc, fires),
        "levels": price_levels(doc),
        "fires": fires,
        "pending": [{"id": r["id"], "kind": r["kind"], "source": r["source"],
                     "rule_id": r["rule_id"], "action": r["action"],
                     "cannot_apply": _cannot_apply(b, r)} for r in pending],
        "versions": [{"id": r["id"], "same_version": r["id"] != first[r["version"]], "version": r["version"], "ts": r["ts"],
                      "reason": r["reason"], "say": reason_words(r["reason"])}
                     for r in versions[:_VERSIONS_SHOWN]],
        "yaml": path.read_text() if path.exists() else "",
    }


def _draft_row(c, review_id: int, doc: StrategyDoc) -> dict:
    quote = dashboard_route.cached_quote(c.data, doc.position.ticker)
    card = summarize_strategy(doc, None, quote)
    return {"id": doc.id, "ticker": doc.position.ticker, "name": doc.name,
            "review_id": review_id, "price": num(card["price"]),
            "day_change_pct": card["day_change_pct"]}


@router.get("/strategies")
def list_strategies(request: Request) -> dict:
    account, c, b = api_bundle(request)
    errors: list[str] = []
    b.strategies.load_all(status=None, errors=errors)
    return {"account": account, "strategies": strategy_list(c, b), "errors": errors,
            "waiting_drafts": [_draft_row(c, rid, doc) for rid, doc, _text in waiting_drafts(b)],
            "authorization_control": owner_controls.authorization_control(b)}


@router.get("/strategies/{strategy_id}")
def get_strategy(request: Request, strategy_id: str) -> dict:
    account, c, b = api_bundle(request)
    draft = find_waiting_draft(b, strategy_id)
    if draft is not None:
        # Proposed, not approved: no file yet, but there is a strategy to
        # show and a card to answer. "proposed" is not a stored status.
        rid, doc, text = draft
        return {"account": account, **strategy_detail(c, b, doc), "status": "proposed",
                "yaml": text, "waiting_review_id": rid,
                "authorization_control": {
                    **owner_controls.authorization_control(b), "editable": False,
                    "locked_reason": "This is still a draft waiting for your answer. "
                                     "Approve it first."}}
    doc = _find(b, strategy_id)
    return {"account": account, **strategy_detail(c, b, doc),
            "authorization_control": owner_controls.authorization_control(b)}


class _WhoDecides(BaseModel):
    model_config = ConfigDict(extra="forbid")  # nothing else about a strategy can be sent

    authorization: str
    confirm: str = ""
    expected: str = ""


@router.post("/strategies/{strategy_id}/authorization")
def set_authorization(request: Request, strategy_id: str, body: _WhoDecides) -> dict:
    account, _c, b = api_bundle(request)
    _find(b, strategy_id)
    try:
        done = owner_controls.set_authorization(
            b, strategy_id, body.authorization, confirm=body.confirm, expected=body.expected)
    except owner_controls.OwnerControlError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return {"account": account, "strategy_id": strategy_id, **done}


@router.get("/strategies/{strategy_id}/versions/{version_row}")
def get_version(request: Request, strategy_id: str, version_row: int) -> dict:
    """One stored version's YAML plus a diff against the version before it."""
    import difflib

    account, _c, b = api_bundle(request)
    _find(b, strategy_id)
    rows = list(b.conn.execute(
        "SELECT id, version, ts, reason, content FROM strategy_versions"
        " WHERE account = ? AND strategy_id = ? ORDER BY id", (account, strategy_id)))
    for i, r in enumerate(rows):
        if r["id"] != version_row:
            continue
        prior = rows[i - 1]["content"] if i > 0 else ""
        diff = [line.rstrip("\n") for line in difflib.unified_diff(
            prior.splitlines(keepends=True), r["content"].splitlines(keepends=True), n=2)][2:]
        return {"account": account, "strategy_id": strategy_id, "id": r["id"],
                "version": r["version"], "ts": r["ts"], "reason": r["reason"],
                "content": r["content"], "first": i == 0,
                "diff": [{"text": d, "op": d[:1] if d[:1] in "+-@" else " "} for d in diff]}
    raise HTTPException(status_code=404, detail="version not found")


_TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


def valid_ticker(raw: str) -> str:
    t = (raw or "").strip().upper()
    if not _TICKER_RE.match(t):
        raise HTTPException(status_code=400, detail="invalid ticker")
    return t
