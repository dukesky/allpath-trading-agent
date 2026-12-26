"""The habit catalogue and its detectors (HABITS / SHADOW_HABITS).

A habit here is a fixed kind of MOMENT in the owner's own trading: they buy,
they sell, a stop of theirs asks them. Each moment is `kept` or `slipped`,
decided by the rules below and nothing else. No model reads, creates, counts
or dismisses one.

Everything in this file is pure: plain facts in, a verdict out. Collecting
the facts from the tables is allpath_trade/habit_facts.py; storing and
choosing is habit_store.py; words are habit_words.py.

A wrong accusation is worse than a missed one, so each judge has three
answers: a `Verdict`, `NOT_A_MOMENT` (the facts are known and the habit does
not apply), and None (a fact is missing: skip, say nothing).

About behaviour, never about returns: no judge looks at what a trade earned
afterwards."""

from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any

from allpath_trade.advisor import CHASE_DAY_PCT, REBUY_COOLDOWN_DAYS

FLAG = "habits"
VERSION = 1                      # stored on every event; bump when a rule changes
KEPT, SLIPPED = "kept", "slipped"
CODES = ("chase", "average_down", "no_plan", "skip_stop", "quick_rebuy", "sell_early")
BUY_CODES = ("chase", "average_down", "no_plan", "quick_rebuy")
SELL_CODES = ("sell_early",)
DIRECTIONS = ("break", "build")
REBUY_WINDOW_DAYS = 30           # a buy later than this is not a buy "back"
FEW = 5                          # fewer moments than this in a period: no comparison


@dataclass(frozen=True)
class Verdict:
    outcome: str
    facts: dict[str, str] = field(default_factory=dict)


NOT_A_MOMENT = Verdict("")


@dataclass(frozen=True)
class Held:
    """The position just before the trade. `avg` None: the cost is not known.
    `earlier_qty`: the part already held when the trading day began."""

    qty: Decimal
    avg: Decimal | None
    earlier_qty: Decimal


@dataclass(frozen=True)
class PlansAt:
    """The active strategies covering the stock at that time. `complete`
    False: there may have been another one whose text then is not known."""

    docs: tuple[Any, ...] = ()
    complete: bool = True


@dataclass(frozen=True)
class StopOut:
    """A stop rule that sold the whole position, before this buy. `day`
    None: the owner reported the sale and its day is not known."""

    day: date | None
    strategy_id: str
    rule_id: str
    bought_since: bool = False   # someone bought the stock back already


@dataclass(frozen=True)
class Trade:
    """One buy or sell the owner decided, with what was true at the time.
    Every None means "not known"."""

    ticker: str
    side: str
    day: date                              # ET trading day
    price: Decimal | None = None
    previous_close: Decimal | None = None
    held: Held | None = None
    plans: PlansAt | None = None
    stop_out: StopOut | None = None        # None: no stop-out on record
    from_rule: tuple[str, str] | None = None  # (strategy, rule) that raised it
    weight: Decimal | None = None          # position weight before the trade


# ---------------------------------------------------------------------------
# Did one of the strategy's own rules hold?
# ---------------------------------------------------------------------------

def holds(condition: str, ctx: dict[str, Decimal]) -> bool | None:
    """The condition with three answers: True, False, or None when it turns
    on a value `ctx` does not have (`price < 90 and position_weight < 0.1`
    at a price of 95 is False whatever the weight was)."""
    from allpath_trade.strategy.conditions import ConditionError, _eval, parse_condition

    def walk(node: ast.AST) -> bool | None:
        if isinstance(node, ast.BoolOp):
            parts = [walk(v) for v in node.values]
            stop = isinstance(node.op, ast.Or)      # True settles an "or", False an "and"
            if stop in parts:
                return stop
            return None if None in parts else not stop
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            inner = walk(node.operand)
            return None if inner is None else not inner
        try:
            return bool(_eval(node, ctx))
        except ConditionError:
            return None

    try:
        return walk(parse_condition(condition).body)
    except (ConditionError, RecursionError):
        return None


def _stock_rules(doc: Any, side: str) -> list[Any] | None:
    """The strategy's own stock rules on `side`, without the ones its author
    switched off. None: an action could not be read."""
    from allpath_trade.strategy.actions import ActionError, ActionKind, parse_action
    from allpath_trade.strategy.model import RuleState

    kinds = ({ActionKind.BUY_VALUE, ActionKind.BUY_TO_TARGET} if side == "buy" else
             {ActionKind.SELL_ALL, ActionKind.SELL_PCT, ActionKind.SELL_VALUE})
    out = []
    for rule in doc.rules:
        if rule.state == RuleState.DISABLED:
            continue
        try:
            if parse_action(rule.action).kind in kinds:
                out.append(rule)
        except ActionError:
            return None
    return out


def rule_held(trade: Trade) -> tuple[bool | None, str]:
    """`(did a rule of the owner's own strategy on this side hold, which
    strategy)`. An order a rule raised was called for by that rule."""
    if trade.from_rule is not None:
        return True, trade.from_rule[0]
    if trade.plans is None:
        return None, ""
    if trade.price is None:
        return None, ""
    ctx: dict[str, Decimal] = {"price": trade.price}
    if trade.held is not None:
        ctx["position_qty"] = trade.held.qty
        if trade.held.qty == 0:
            ctx["position_weight"] = Decimal(0)
        if trade.held.avg:
            ctx["avg_entry_price"] = trade.held.avg
            ctx["pnl_pct"] = (trade.price - trade.held.avg) / trade.held.avg * 100
    if trade.weight is not None:
        ctx["position_weight"] = trade.weight
    unknown = not trade.plans.complete
    for doc in trade.plans.docs:
        target = getattr(doc.position, "target_weight", None)
        full = {**ctx, "target_weight": target} if target is not None else ctx
        rules = _stock_rules(doc, trade.side)
        if rules is None:
            unknown = True
            continue
        for rule in rules:
            answer = holds(rule.condition, full)
            if answer:
                return True, doc.id
            unknown = unknown or answer is None
    return (None if unknown else False), ""


# ---------------------------------------------------------------------------
# The judges, one per habit.
# ---------------------------------------------------------------------------

def _n(value: Decimal) -> str:
    return format(value.normalize(), "f")


def judge_chase(t: Trade) -> Verdict | None:
    """Slipped: the price is CHASE_DAY_PCT or more above the previous close."""
    if t.side != "buy":
        return NOT_A_MOMENT
    if not t.price or not t.previous_close:
        return None
    move = (t.price - t.previous_close) / t.previous_close * 100
    return Verdict(SLIPPED if move >= CHASE_DAY_PCT else KEPT, {
        "price": _n(t.price), "close": _n(t.previous_close),
        "move_pct": _n(move.quantize(Decimal("0.1"), rounding=ROUND_DOWN))})


def judge_average_down(t: Trade) -> Verdict | None:
    """A buy of a stock trading below its average cost. Slipped: no buy rule
    of the owner's strategy held at that price, or there was no strategy.
    Shares bought earlier the same day are one purchase, not a second look."""
    if t.side != "buy":
        return NOT_A_MOMENT
    if t.held is None:
        return None
    if t.held.qty <= 0 or t.held.earlier_qty <= 0:
        return NOT_A_MOMENT
    if t.held.avg is None or t.price is None:
        return None
    if t.price >= t.held.avg:
        return NOT_A_MOMENT
    held, strategy = rule_held(t)
    if held is None:
        return None
    facts = {"price": _n(t.price), "avg": _n(t.held.avg)}
    if held:
        return Verdict(KEPT, {**facts, "strategy": strategy})
    docs = t.plans.docs if t.plans is not None else ()
    return Verdict(SLIPPED, {**facts, **({"strategy": docs[0].id} if docs else {})})


def judge_no_plan(t: Trade) -> Verdict | None:
    """Slipped: no active strategy covered the stock at that moment."""
    if t.side != "buy":
        return NOT_A_MOMENT
    price = {"price": _n(t.price)} if t.price is not None else {}
    if t.from_rule is not None:
        return Verdict(KEPT, {**price, "strategy": t.from_rule[0]})
    if t.plans is None:
        return None
    if t.plans.docs:
        return Verdict(KEPT, {**price, "strategy": t.plans.docs[0].id})
    return Verdict(SLIPPED, price) if t.plans.complete else None


def judge_quick_rebuy(t: Trade) -> Verdict | None:
    """The first buy of a stock after a stop sold it, within
    REBUY_WINDOW_DAYS. Slipped: within REBUY_COOLDOWN_DAYS calendar days."""
    if t.side != "buy" or t.stop_out is None or t.stop_out.bought_since:
        return NOT_A_MOMENT
    if t.stop_out.day is None:
        return None
    days = (t.day - t.stop_out.day).days
    if days < 0 or days > REBUY_WINDOW_DAYS:
        return NOT_A_MOMENT
    return Verdict(SLIPPED if days <= REBUY_COOLDOWN_DAYS else KEPT, {
        **({"price": _n(t.price)} if t.price is not None else {}), "days": str(days),
        "stop_day": t.stop_out.day.isoformat(), "strategy": t.stop_out.strategy_id})


def take_profit(docs: Iterable[Any]) -> tuple[Decimal, str] | None:
    """The nearest take-profit price in the strategies, and whose it is."""
    from allpath_trade.advisor import price_levels

    found = [(lv["level"], doc.id) for doc in docs for lv in price_levels(doc, None)
             if lv["kind"] == "take_profit" and lv["state"] != "disabled"]
    return min(found) if found else None


def judge_sell_early(t: Trade) -> Verdict | None:
    """A sale at a gain of a stock whose strategy has a take-profit price.
    Slipped: below that price, and no sell rule held."""
    if t.side != "sell":
        return NOT_A_MOMENT
    if t.held is None or t.held.avg is None or t.price is None or t.plans is None:
        return None
    if t.held.qty <= 0 or t.price <= t.held.avg:
        return NOT_A_MOMENT
    target = take_profit(t.plans.docs)
    if target is None:
        return NOT_A_MOMENT if t.plans.complete else None
    facts = {"price": _n(t.price), "avg": _n(t.held.avg), "target": _n(target[0]),
             "strategy": target[1]}
    if t.price >= target[0]:
        return Verdict(KEPT, facts)
    held, strategy = rule_held(t)
    if held is None:
        return None
    if held:
        return Verdict(KEPT, {**facts, "strategy": strategy, "by_rule": "1"})
    return Verdict(SLIPPED, facts)


def judge_skip_stop(*, condition: str, action: str, status: str,
                    sold_anyway: bool = False, placed: bool = True, strategy_id: str = "") -> Verdict | None:
    """A rule fired and asked the owner. A moment only when that rule is a
    stop. `sold_anyway`: they turned the card down but sold the stock
    themselves about then, so what they meant is not clear. `placed` False:
    they approved it, but the order was refused or failed. Order cards do not
    expire, so one left alone is still a question, not an answer."""
    if not is_stop(condition, action):
        return NOT_A_MOMENT
    facts = {"condition": condition, "answer": status, "strategy": strategy_id}
    if status == "approved":
        return Verdict(KEPT, facts) if placed else None
    if status == "rejected":
        return None if sold_anyway else Verdict(SLIPPED, facts)
    return NOT_A_MOMENT  # still waiting, or replaced by a newer card


def is_stop(condition: str, action: str, *, whole: bool = False) -> bool:
    """A stock sell that fires on a falling price. `whole`: it sells the
    entire position (a stop-OUT)."""
    from allpath_trade.strategy.actions import ActionError, ActionKind, parse_action
    from allpath_trade.strategy.model import Rule, RuleType
    from allpath_trade.strategy.stops import is_stop_rule

    try:
        rule = Rule(id="r", type=RuleType.HARD, condition=condition, action=action)
        return is_stop_rule(rule) and (
            not whole or parse_action(action).kind == ActionKind.SELL_ALL)
    except (ActionError, ValueError):
        return False


JUDGES = {"chase": judge_chase, "average_down": judge_average_down,
          "no_plan": judge_no_plan, "quick_rebuy": judge_quick_rebuy,
          "sell_early": judge_sell_early}


# ---------------------------------------------------------------------------
# Counting.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Count:
    kept: int = 0
    slipped: int = 0

    @property
    def total(self) -> int:
        return self.kept + self.slipped


def count(events: Iterable[dict], start: datetime, end: datetime) -> Count:
    """Moments in [start, end) that count (the owner can set one aside)."""
    kept = slipped = 0
    for e in events:
        if not e.get("counts", 1) or not start <= e["at"] < end:
            continue
        if e["outcome"] == SLIPPED:
            slipped += 1
        else:
            kept += 1
    return Count(kept, slipped)


def compare(now: Count, before: Count) -> str:
    """`few` unless both periods have FEW moments; else `less` or `more` when
    the slips differ by at least two and the share of moments slipped moved
    the same way (6 of 20 is not "more often" than 4 of 5); else `same`."""
    if now.total < FEW or before.total < FEW:
        return "few"
    slips = now.slipped - before.slipped
    share = now.slipped * before.total - before.slipped * now.total
    if slips <= -2 and share < 0:
        return "less"
    return "more" if slips >= 2 and share > 0 else "same"
