"""The words on a decision card, shared by the Desk, Action needed and the
approve link: a headline, the change lines of a strategy proposal, a rule as
a sentence, and what happened after Approve.

Display only. Everything is read from the stored row; nothing here is
stored, evaluated, or sent to the model or Telegram.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from allpath_trade.compact_cards import money, revision_changes, shares
from allpath_trade.rule_words import rule_words

_ID_LINE = re.compile(r"^(?P<id>[A-Za-z0-9][\w-]*): (?P<rest>.+)$", re.DOTALL)
_ONE_NUMBER = re.compile(r"^trigger (?:price|weight|P&L) \S+ (?P<old>\S+) → (?P<new>\S+)$")
_DOLLARS = re.compile(r"\$([\d,]+(?:\.\d+)?)")
_ACTIONS = {"buy to target_weight": "buy up to the target weight",
            "close_options": "close the options"}


def label(rule_id: object) -> str:
    """`stop-loss` -> `Stop loss`."""
    text = str(rule_id or "").replace("_", " ").replace("-", " ").strip()
    return text[:1].upper() + text[1:]


def action_words(action: object) -> str:
    """A rule's action as it reads in a sentence: `buy $2000` -> `buy $2,000`."""
    text = " ".join(str(action or "").split())
    text = _ACTIONS.get(text.lower(), text)

    def amount(m: re.Match[str]) -> str:
        try:
            return money(Decimal(m[1].replace(",", "")))
        except InvalidOperation:
            return m[0]

    return _DOLLARS.sub(amount, text)


def rule_sentence(action: object, condition: object) -> str | None:
    """`Sell all when the price is below $225`, or None when the condition
    cannot be put into words with certainty (the page shows the exact rule)."""
    words = rule_words(condition)
    if words is None:
        return None
    what = action_words(action)
    return f"{what[:1].upper()}{what[1:]} when {words}"


def change_lines(old_yaml: str, new_yaml: str, *, is_new: bool = False) -> list[str]:
    """What a strategy proposal changes, one line each, the biggest first:
    `Stop loss: $225 to $245`. Empty when it cannot be summarised."""
    try:
        raw = revision_changes(old_yaml or "", new_yaml or "", is_new=is_new) or []
    except Exception:  # noqa: BLE001 -- the exact diff is still on the card
        return []
    out = []
    for line in raw:
        text = str(line)
        if text.startswith("rule ") and ": " in text:  # a new strategy's rules
            text = text[5:]
        m = _ID_LINE.match(text)
        if m is not None:
            one = _ONE_NUMBER.match(m["rest"])
            rest = f"{one['old']} to {one['new']}" if one else m["rest"]
            text = f"{label(m['id'])}: {rest}"
        out.append(text.replace(" → ", " to "))
    return out


def _load(value: object) -> dict:
    if isinstance(value, str) and value:
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def headline(item: dict) -> str:
    """The card's first line, for any kind of row."""
    kind, ticker = item.get("kind"), str(item.get("ticker") or "")
    intent, action = _load(item.get("intent")), str(item.get("action") or "")
    if kind == "strategy_revision":
        if item.get("is_new"):
            return f"New strategy for {ticker}"
        changes = item.get("changes") or []
        if len(changes) == 1:
            return f"{ticker} {changes[0][:1].lower()}{changes[0][1:]}"
        return f"{len(changes)} changes to your {ticker} strategy" if changes \
            else f"Change your {ticker} strategy"
    if kind == "shadow_edit":
        return action
    if kind == "option_order" and intent:
        under = intent.get("underlying") or ticker
        if intent.get("op") == "buy":
            return f"Buy {intent.get('right', 'option')}s on {under}, up to {money(intent.get('budget'))}"
        return f"Close your options on {under}"
    side = str(intent.get("side") or "")
    if side and (intent.get("notional") or intent.get("qty")):
        if intent.get("notional"):
            return f"{side.capitalize()} {money(intent['notional'])} of {ticker}"
        n = shares(intent["qty"])
        return f"{side.capitalize()} {n} {'share' if n == '1' else 'shares'} of {ticker}"
    if item.get("source") == "chat" or not action:
        return f"Order for {ticker}"
    return f"{label(action)}, {ticker}"


def _age(ts: object) -> timedelta | None:
    try:
        then = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return datetime.now(UTC) - (then if then.tzinfo else then.replace(tzinfo=UTC))


def result_line(item: dict, *, market_open: bool | None = None) -> str:
    """What came of an approved order, from the stored result: `Filled.
    Bought 9.42 shares at $212.40.` The row is not updated when a broker
    fills the order later, so what is said about an order that was only
    placed holds for a few minutes and is then left out. Empty when there
    is nothing certain to say."""
    if item.get("kind") != "order" or item.get("status") != "approved":
        return ""
    result = _load(item.get("execution_result"))
    if not result or result.get("error") or not result.get("submitted"):
        return ""
    order = _load(result.get("order"))
    age = _age(item.get("resolved_ts"))
    fresh = age is not None and age < timedelta(minutes=10)
    if item.get("account") == "shadow":
        if not fresh:
            return ""
        return "Recorded in your shadow ledger. Place it at your brokerage now."
    if str(order.get("status") or "").lower() == "filled" and order.get("filled_avg_price"):
        try:
            qty = Decimal(str(order.get("filled_qty"))).quantize(Decimal("0.0001")).normalize()
        except InvalidOperation:
            qty = None
        verb = "Sold" if str(order.get("side") or "").lower() == "sell" else "Bought"
        count = f" {qty:,f} {'share' if qty == 1 else 'shares'}" if qty else ""
        return f"Filled. {verb}{count} at {money(order['filled_avg_price'])}."
    if not fresh:
        return ""
    if market_open is False:
        return "Order placed. The market is closed, so it fills at the next open."
    return "Order placed. Waiting for the broker to fill it."


def attach(items: list[dict]) -> None:
    """Add `headline`, `changes` and `result` to decorated rows, in place."""
    from allpath_trade.scheduler import is_market_hours

    for item in items:
        snap = item.get("snapshot")
        if item.get("kind") == "strategy_revision" and isinstance(snap, dict):
            item["changes"] = change_lines(snap.get("old_yaml", ""), snap.get("new_yaml", ""),
                                           is_new=bool(item.get("is_new")))
        item["headline"] = headline(item)
        item["result"] = result_line(item, market_open=is_market_hours())
        age = _age(item.get("resolved_ts")) if item["result"] else None
        item["just_done"] = age is not None and age < timedelta(minutes=2)
