"""A rule's condition in plain words, for display on web cards only.

`price < 215 and position_weight < 0.12` reads "the price is below $215 and
your position is under 12% of the portfolio". Only the common shapes are
read: the price above or below a level, the position's share of the
portfolio above or below a level, "you hold shares" / "you hold none", a
gain or a loss on the position past a percentage, and those joined by one kind of "and" / "or". Anything else returns None and the
page shows the exact rule instead. Nothing here is stored, evaluated, or
sent to the model or Telegram."""

from __future__ import annotations

import ast
from decimal import Decimal, InvalidOperation

from allpath_trade.compact_cards import money, percent

_PRICE = {ast.Lt: "the price is below {n}", ast.LtE: "the price is at or below {n}",
          ast.Gt: "the price is above {n}", ast.GtE: "the price is at or above {n}"}
_WEIGHT = {ast.Lt: "your position is under {n} of the portfolio",
           ast.LtE: "your position is at most {n} of the portfolio",
           ast.Gt: "your position is over {n} of the portfolio",
           ast.GtE: "your position is at least {n} of the portfolio"}


def _number(node: ast.AST) -> Decimal | None:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _number(node.operand)
        return None if inner is None else -inner
    if not isinstance(node, ast.Constant) or isinstance(node.value, bool) \
            or not isinstance(node.value, (int, float)):
        return None
    try:
        value = Decimal(str(node.value))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _term(node: ast.AST) -> str | None:
    if not (isinstance(node, ast.Compare) and len(node.ops) == 1
            and isinstance(node.left, ast.Name)):
        return None
    var, op, n = node.left.id, type(node.ops[0]), _number(node.comparators[0])
    if n is None:
        return None
    if var == "pnl_pct":  # in percent of the average cost (sentinel.py)
        size = f"{abs(n).normalize():f}%"
        if n < 0 and op in (ast.Lt, ast.LtE):
            return f"you are down {'more than' if op is ast.Lt else 'at least'} {size} on it"
        if n > 0 and op in (ast.Gt, ast.GtE):
            return f"you are up {'more than' if op is ast.Gt else 'at least'} {size} on it"
        return None
    if n < 0:
        return None
    if var == "price" and op in _PRICE and n > 0:
        return _PRICE[op].format(n=money(n))
    if var == "position_weight":
        if n == 0:
            if op is ast.Gt:
                return "you hold shares"
            if op in (ast.Eq, ast.LtE):
                return "you hold none"
            return None
        if op in _WEIGHT and n <= 1:
            return _WEIGHT[op].format(n=percent(n))
    return None


def rule_words(condition: object) -> str | None:
    """The plain-words reading of `condition`, or None when it is not one
    of the shapes above."""
    text = str(condition or "").strip()
    if not text or len(text) > 300:
        return None
    try:
        body = ast.parse(text, mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        return None
    if isinstance(body, ast.BoolOp):
        parts = [_term(v) for v in body.values]
        if any(p is None for p in parts):
            return None
        return (" and " if isinstance(body.op, ast.And) else " or ").join(parts)  # type: ignore[arg-type]
    return _term(body)
