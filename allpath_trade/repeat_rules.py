"""A rule the owner keeps turning down (MORNING_NOTE).

From the third rejection in a row its card offers "Change the rule" (a chat
turn in which the agent drafts a change the owner still has to approve) and
"Quiet for 30 days". Quiet stops the asking, not the rule: the strategy file
is untouched, each day it would have fired is logged, and it ends early when
the price moves 10%, when the rule changes, or when the owner says so. It is
never offered for, and never applied to, a sell rule that limits a loss."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from itertools import takewhile
from typing import Any

from allpath_trade import i18n
from allpath_trade.compact_cards import (
    EMAIL_FOOTER,
    SHADOW_ORDER_LINE,
    CardBody,
    _comparisons,
    _mapping,
    _rule_changes,
    _rules_by_id,
    money,
    one_sentence,
    percent,
    plain_condition,
    shares,
    verdict_word,
    why_risk,
)
from allpath_trade.config import account_flag
from allpath_trade.market_hours import ET
from allpath_trade.notify.events import _prefix
from allpath_trade.store.asks import QUIET_DAYS, QUIET_MOVE, QuietStore
from allpath_trade.store.reviews import ReviewError, RevisionValidationError
from allpath_trade.strategy.actions import ActionError, ActionKind, parse_action
from allpath_trade.strategy.model import Authorization, Rule, RuleType
from allpath_trade.strategy.stops import _downside

FLAG = "morning_note"
REPEATS = 3
FORMAT = "question"
CALLBACK_RE = re.compile(r"^mq:(q|c|u):(\d+):([0-9a-f]{16})\Z")
_SELLS = (ActionKind.SELL_ALL, ActionKind.SELL_PCT, ActionKind.SELL_VALUE,
          ActionKind.CLOSE_OPTIONS)

i18n.register({
    "sell all": "全部卖出", "sell {x}": "卖出 {x}", "buy {x}": "买入 {x}",
    "buy up to the target size": "买到目标仓位", "close the options": "平掉期权",
    "buy {x} of calls": "买 {x} 的 call", "buy {x} of puts": "买 {x} 的 put",
    "Buy {size} of {t}?": "买入 {t} {size}？", "Sell {size} of {t}?": "卖出 {t} {size}？",
    "{n} shares (about {value})": "{n} 股（约 {value}）", "{n} shares": "{n} 股",
    "{value} (about {n} shares)": "{value}（约 {n} 股）",
    "You hold {n} shares, average cost {cost}, up {pct}.": "你有 {n} 股，平均成本 {cost}，赚 {pct}。",
    "You hold {n} shares, average cost {cost}, down {pct}.": "你有 {n} 股，平均成本 {cost}，亏 {pct}。",
    "You hold {n} shares.": "你有 {n} 股。", "You hold no {t}.": "你现在没有 {t}。",
    "Price {price}; your rule: {rule}.": "现价 {price}，你的规则：{rule}。",
    "Agent's advice: go ahead.": "Agent 建议：可以做。",
    "Agent's advice: don't.": "Agent 建议：不做。",
    "You have turned this rule down {n} times in a row.": "这条规则你已经连续拒绝 {n} 次。",
    "“{name}” has a change waiting for your yes or no that would change this rule.":
        "“{name}” 有一个等你决定的改法，会改掉这条规则。",
    "the plan was changed after it was drafted": "起草之后计划又改过",
    "that plan is gone": "那个计划已经不在了",
    "it no longer passes the checks": "它已经通不过检查",
    "If you do nothing, nothing is bought.": "不处理就不会买。",
    "If you do nothing, nothing is sold.": "不处理就不会卖。",
    "Approving places the order.": "批准就会下单。",
    "🔧 Let the agent change it (opens chat)": "🔧 让代理改规则（打开聊天）",
    "🔕 Quiet for 30 days": "🔕 30 天内别再问这条",
    ("✓ Quiet until {day}. The rule is still there and asks again then, or sooner if {t} moves "
     "10% from {price}."):
        "✓ 停问到 {day}。规则没有删，到时恢复；如果 {t} 比 {price} 变动 10%，会提前恢复。",
    "This item is closed.": "这一项已经结束。", "Undo": "撤销",
    "✓ This rule asks you again. The rejected order stays rejected.":
        "✓ 这条规则恢复提问。已拒绝的那笔订单仍是拒绝。",
    "This rule limits a loss, so it always asks.": "这条规则是用来控制亏损的，所以一定会问你。",
    "Let's work on it.": "我们来改。",
    "{t}: {rule}; quiet until {day}": "{t}：{rule}；停问到 {day}",
})


def _now() -> datetime:
    return datetime.now(UTC)


def enabled(queue: Any) -> bool:
    return getattr(queue, "morning_note", False) is True


def is_sell(kind: ActionKind) -> bool:
    return kind in _SELLS


def holds(value: Any, op: str, number: Decimal) -> bool:
    if value is None:
        return False
    return {"<": value < number, "≤": value <= number, ">": value > number,
            "≥": value >= number, "=": value == number}[op]


def can_quiet(rule: Rule) -> bool:
    """Any buy; a sell only when it can be read as acting on a rise (or a
    size), never one that could be there to limit a loss."""
    try:
        kind = parse_action(rule.action).kind
    except ActionError:
        return False
    if not is_sell(kind):
        return True
    terms = _comparisons(rule.condition)
    if terms is None or _downside(rule.condition):
        return False
    return any(v in ("price", "pnl_pct", "position_weight") and op in (">", "≥")
               and not (v == "pnl_pct" and n <= 0) and not (v == "position_weight" and n <= 0)
               for v, op, n in terms)


def streak(queue: Any, strategy_id: str, rule_id: str, *, before: int | None = None) -> int:
    """How many cards of this rule the owner turned down in a row, newest
    first. What the agent resolved, expired or replaced does not count
    either way."""
    rows = queue._conn.execute(
        "SELECT status FROM pending_reviews WHERE account = ? AND strategy_id = ? AND rule_id = ?"
        " AND kind IN ('order', 'option_order') AND status IN ('approved', 'rejected')"
        " AND COALESCE(resolved_by, 'owner') != 'agent' AND id != ?"
        " ORDER BY resolved_ts DESC, id DESC LIMIT 100",
        (queue._account, strategy_id, rule_id, before or 0))
    return sum(1 for _ in takewhile(lambda r: r["status"] == "rejected", rows))


def blocked(queue: Any, row: Any) -> str:
    """Why approving this pending strategy change would be refused as things
    stand, in a few words (an i18n key); "" when it would go through."""
    check = getattr(getattr(queue, "_revision_applier", None), "check", None)
    if check is None:
        return ""
    try:
        snap = json.loads(row["snapshot"])
        check(row["strategy_id"], snap["new_yaml"], snap["old_yaml"], row["source"],
              snap.get("is_new", snap["old_yaml"] == ""))
    except RevisionValidationError as exc:
        if "since this proposal" in str(exc) or "after this proposal" in str(exc):
            return "the plan was changed after it was drafted"
        return "that plan is gone" if "no longer exists" in str(exc) else \
            "it no longer passes the checks"
    except (KeyError, TypeError, ValueError):
        return "it no longer passes the checks"
    return ""


def changes_rule(snapshot: dict, rule_id: str) -> bool:
    """Whether a proposed change really changes, turns off or removes this
    rule (or stops the whole plan it belongs to)."""
    old = None if snapshot.get("is_new") else _mapping(snapshot.get("old_yaml", ""))
    new = _mapping(snapshot.get("new_yaml", ""))
    if old is None or new is None or rule_id not in _rules_by_id(old):
        return False
    after = _rules_by_id(new).get(rule_id)
    return (after is None or bool(_rule_changes(rule_id, _rules_by_id(old)[rule_id], after))
            or (old.get("status") == "active" and new.get("status") != "active"))


def waiting_change(queue: Any, strategy_id: str, rule_id: str) -> bool:
    """Whether a strategy change that waits for the owner, and can still be
    approved, would change this rule."""
    return any(r["kind"] == "strategy_revision" and r["strategy_id"] == strategy_id
               and changes_rule(json.loads(r["snapshot"] or "{}"), rule_id)
               and not blocked(queue, r) for r in queue.list())


def action_words(action: str, lang: str = "en") -> str:
    """A rule's action as a person says it; the text itself when unread."""
    try:
        spec = parse_action(action)
    except ActionError:
        return action
    kind = spec.kind
    if kind == ActionKind.SELL_PCT:
        return i18n.tr(lang, "sell {x}", x=percent(spec.amount / 100))
    if kind in (ActionKind.SELL_VALUE, ActionKind.BUY_VALUE):
        return i18n.tr(lang, "sell {x}" if kind == ActionKind.SELL_VALUE else "buy {x}",
                       x=money(spec.amount))
    if kind in (ActionKind.BUY_CALL, ActionKind.BUY_PUT):
        return i18n.tr(lang, "buy {x} of calls" if kind == ActionKind.BUY_CALL
                       else "buy {x} of puts", x=money(spec.amount))
    return i18n.tr(lang, {ActionKind.SELL_ALL: "sell all",
                          ActionKind.BUY_TO_TARGET: "buy up to the target size",
                          ActionKind.CLOSE_OPTIONS: "close the options"}[kind])


def _day(ts: str | datetime, lang: str) -> str:
    from allpath_trade.day_brief import day_label

    when = ts if isinstance(ts, datetime) else datetime.fromisoformat(ts)
    return day_label(when.astimezone(ET).date().isoformat(), lang)


def quiet_line(lang: str, ticker: str, price: Any, now: datetime) -> str:
    return i18n.tr(lang, "✓ Quiet until {day}. The rule is still there and asks again then, or "
                         "sooner if {t} moves 10% from {price}.",
                   day=_day(now + timedelta(days=QUIET_DAYS), lang), t=ticker, price=money(price))


def _find(strategies: Any, strategy_id: str, rule_id: str) -> tuple[Any, Rule] | None:
    try:
        doc = strategies.load(strategy_id)
    except Exception:  # noqa: BLE001 — removed or unreadable
        return None
    rule = next((r for r in doc.rules if r.id == rule_id), None)
    return None if rule is None else (doc, rule)


def start_quiet(bundle: Any, strategy_id: str, rule_id: str, price: Any,
                now: datetime | None = None) -> dict | None:
    """Quiet one rule, or None when it must keep asking (or is gone)."""
    now = now or _now()
    found = _find(bundle.strategies, strategy_id, rule_id)
    if found is None or not can_quiet(found[1]) or price is None:
        return None
    doc, rule = found
    return QuietStore(bundle.conn, bundle.account).add(
        strategy_id=strategy_id, rule_id=rule_id, ticker=doc.position.ticker,
        rule_text=f"{rule.condition} -> {rule.action}", price=price, now=now)


def held_back(store: QuietStore, doc: Any, rule: Rule, price: Decimal,
              now: datetime) -> tuple[bool, str]:
    """For the sentinel, once a rule's condition is true: (do not ask, what
    to log). A rule that acts by itself is not asking, so quiet does not
    apply to it."""
    quiet = store.active(doc.id, rule.id, now)
    if quiet is None:
        return False, ""
    if doc.authorization == Authorization.AUTO and rule.type == RuleType.HARD:
        return False, ""
    why = ""
    try:
        then = Decimal(quiet["price"])
    except InvalidOperation:
        then = Decimal(0)
    if not can_quiet(rule):
        why = "it limits a loss"
    elif quiet["rule_text"] != f"{rule.condition} -> {rule.action}":
        why = "the rule changed"
    elif then <= 0 or abs(price - then) / then >= QUIET_MOVE:
        why = f"the price moved from {then} to {price}"
    if why:
        store.end(quiet["id"], why, now)
        return False, f"{doc.id}/{rule.id} asks again: {why}"
    first = store.skipped(quiet["id"], now.astimezone(ET).date().isoformat())
    return True, (f"{doc.id}/{rule.id} would have asked at {price}; quiet until "
                  f"{quiet['until_ts'][:10]} at the owner's request") if first else ""


def quiet_list(bundle: Any, now: datetime | None = None) -> list[dict]:
    """The Desk's list of rules that are quiet now."""
    now = now or _now()
    lang = i18n.of(bundle.queue)
    out = []
    for q in QuietStore(bundle.conn, bundle.account).all_active(now):
        condition, _, action = q["rule_text"].partition(" -> ")
        out.append({"id": q["id"], "ticker": q["ticker"], "strategy_id": q["strategy_id"],
                    "text": i18n.tr(lang, "{t}: {rule}; quiet until {day}", t=q["ticker"],
                                    rule=f"{plain_condition(condition, lang)} → "
                                         f"{action_words(action, lang)}",
                                    day=_day(q["until_ts"], lang))})
    return out


# ---------------------------------------------------------------------------
# The order card and its two extra buttons.
# ---------------------------------------------------------------------------

def order_card(queue: Any, review_id: int, *, account: str, doc: Any, ticker: str, action: str,
               recommendation: str, intent: Any, price: Any, brief: dict | None = None,
               no_analysis_reason: str = "", stop_warning: str = "", notes: list[str] = (),
               shadow_line: str = "", approve_url: str = "",
               decision: dict | None = None, held: Any = False) -> CardBody:
    """The question first, then the price against the rule, the agent's
    advice with its reason, and what doing nothing means. Every warning the
    other card layouts carry is kept. `held` is the position now: None when
    there is none, False when that is not known."""
    lang = i18n.of(queue)
    t = lambda _s, **kw: i18n.tr(lang, _s, **kw)
    row = queue.get(int(review_id))
    buying = intent.side.value == "buy"
    if intent.notional is not None:
        size = money(intent.notional)
        if price:
            size = t("{value} (about {n} shares)", value=size,
                     n=shares(intent.notional / price).lstrip("~"))
    elif price:
        size = t("{n} shares (about {value})", n=shares(intent.qty),
                 value=money((intent.qty * price).quantize(Decimal(1))))
    else:
        size = t("{n} shares", n=shares(intent.qty))
    lines = []
    if no_analysis_reason:
        lines.append(t("⚠ No agent analysis: {reason}. Check this order yourself.",
                       reason=t(no_analysis_reason)))
    if stop_warning:
        lines.append(f"⚠ {stop_warning}")
    lines.append(t("Buy {size} of {t}?" if buying else "Sell {size} of {t}?", size=size, t=ticker))
    rule = f"{plain_condition(row['condition'], lang)} → {action_words(action, lang)}"
    if price is not None:
        lines.append(t("Price {price}; your rule: {rule}.", price=money(price), rule=rule))
    if held is None:
        lines.append(t("You hold no {t}.", t=ticker))
    elif held is not False:
        n, cost = shares(held.qty).lstrip("~"), held.avg_entry_price
        gain = (price - cost) / cost * 100 if price is not None and cost > 0 else None
        lines.append(t("You hold {n} shares.", n=n) if gain is None else
                     t("You hold {n} shares, average cost {cost}, up {pct}." if gain >= 0 else
                       "You hold {n} shares, average cost {cost}, down {pct}.", n=n, cost=money(cost),
                       pct=f"{abs(gain):.1f}%"))
    verdict = "" if no_analysis_reason else verdict_word(recommendation).lower()
    why, risk = why_risk(brief, recommendation.partition(" — ")[2])
    if verdict:
        advice = {"execute": "Agent's advice: go ahead.", "skip": "Agent's advice: don't."}.get(
            verdict)
        said = t(advice) if advice else t("Agent: {verdict}", verdict=i18n.word(lang, verdict))
        lines.append(f"{said}{'' if lang == 'zh' else ' '}{why}".strip())
    if risk:
        lines.append(t("Risk: {text}", text=risk))
    if decision is not None:  # DECISION_CARDS: position, plan check, cooling-off
        from allpath_trade.decision_cards import order_lines

        lines += order_lines({k: v for k, v in decision.items()
                              if k not in ("thesis", "since")}, lang=lang)["top"]
    lines += [one_sentence(n, 60) for n in notes]
    times = streak(queue, row["strategy_id"], row["rule_id"], before=int(review_id))
    if times >= REPEATS:
        lines.append(t("You have turned this rule down {n} times in a row.", n=times))
        if waiting_change(queue, row["strategy_id"], row["rule_id"]):
            lines.append(t("“{name}” has a change waiting for your yes or no that would change "
                           "this rule.", name=doc.name))
    close = [shadow_line or t(SHADOW_ORDER_LINE) if account == "shadow"
             else t("Approving places the order."),
             t("If you do nothing, nothing is bought." if buying
               else "If you do nothing, nothing is sold.")]
    lines += ["", ("" if lang == "zh" else " ").join(close)]
    if approve_url:
        lines.append(t("Review & approve: {url}", url=approve_url))
    body = CardBody("\n".join(lines), footer=t(EMAIL_FOOTER), lang=lang)
    body.card_format = FORMAT
    body.decision = decision is not None
    return body


def extra_buttons(queue: Any, row: Any, nonce: str) -> list[list[dict]]:
    """The two extra buttons of a card whose rule was turned down three
    times in a row; [] otherwise, and always with the flag off. A rule that a
    waiting change already covers is not offered to be changed once more."""
    if not enabled(queue) or row["kind"] not in ("order", "option_order") or not row["rule_id"]:
        return []
    if streak(queue, row["strategy_id"], row["rule_id"], before=int(row["id"])) < REPEATS:
        return []
    lang, rid = i18n.of(queue), int(row["id"])
    rows = []
    if not waiting_change(queue, row["strategy_id"], row["rule_id"]):
        rows.append([{"text": i18n.tr(lang, "🔧 Let the agent change it (opens chat)"),
                      "callback_data": f"mq:c:{rid}:{nonce}"}])
    rule = Rule(id="x", type=row["rule_type"], condition=row["condition"], action=row["action"])
    if can_quiet(rule):
        rows.append([{"text": i18n.tr(lang, "🔕 Quiet for 30 days"),
                      "callback_data": f"mq:q:{rid}:{nonce}"}])
    return rows


def _quiet_nonce(quiet: dict) -> str:
    return hashlib.sha256(f"{quiet['id']}:{quiet['ts']}".encode()).hexdigest()[:16]


def frame_change(row: Any, account: str, *, card_text: str = "") -> str:
    """The chat turn behind "Change the rule"."""
    from allpath_trade.order_threads import frame_order_thread

    return frame_order_thread(
        review_id=int(row["id"]), account=account, row=row, card_text=card_text, untrusted=[],
        owner_text=CHANGE_REQUEST)


CHANGE_REQUEST = (
    "(They tapped \"Change the rule\" after turning this same rule down several times in a "
    "row, and have not typed anything yet.) In two or three short lines say what you think "
    "is wrong with the rule and the one change you suggest, then draft that change with "
    "draft_strategy so they can approve or reject it. If you need one fact first, ask only "
    "that.")


def handle_callback(poller: Any, data: str, chat_id: str, message: Any,
                    callback_id: Any) -> bool:
    match = CALLBACK_RE.match(data)
    if not match:
        return False
    op, number, given = match.group(1), int(match.group(2)), match.group(3)
    c, api = poller.holder.get(), poller.api
    message_id = message.get("message_id") if isinstance(message, dict) else None

    def toast(text: str) -> None:
        if isinstance(callback_id, str):
            api.answer_callback_query(callback_id, text[:200])

    def bundle_of(account: str) -> Any:
        return c.accounts.get(account, c)

    if op == "u":
        for account in c.accounts:
            store = QuietStore(c.conn, account)
            quiet = store.get(number)
            if quiet is None:
                continue
            lang = i18n.of(bundle_of(account).queue)
            if not hmac.compare_digest(_quiet_nonce(quiet), given) or not store.end(
                    number, "the owner took it back", _now()):
                toast(_prefix(account) + i18n.tr(lang, "This item is closed."))
            else:
                toast(_prefix(account) + i18n.tr(lang, "Undo"))
                api.send_message(chat_id, _html(_prefix(account) + i18n.tr(
                    lang, "✓ This rule asks you again. The rejected order stays rejected.")))
            if isinstance(message_id, int):
                api.edit_message_reply_markup(chat_id, message_id, reply_markup=None)
            return True
        toast("Not found")
        return True

    located = c.queue.locate(number)
    if located is None:
        toast("Not found")
        return True
    account = located[0]
    bundle = bundle_of(account)
    lang = i18n.of(bundle.queue)
    try:
        row = bundle.queue.get(number)
    except ReviewError:
        toast("Not found")
        return True
    stored = (row["approval_token_hash"] or "")[:16]
    if (not account_flag(c.settings, FLAG, account) or row["status"] != "pending"
            or not hmac.compare_digest(stored, given)):
        toast(_prefix(account) + i18n.tr(lang, "This item is closed."))
        return True
    if op == "c":
        toast(_prefix(account) + i18n.tr(lang, "Let's work on it."))
        text = message.get("text") if isinstance(message, dict) else ""
        poller._handle_chat_text(chat_id, frame_change(
            row, account, card_text=text if isinstance(text, str) else ""), account=account)
        return True
    found = _find(bundle.strategies, row["strategy_id"], row["rule_id"])
    price = _snapshot_price(row)
    if found is None or price is None or not can_quiet(found[1]):
        toast(_prefix(account) + i18n.tr(lang, "This rule limits a loss, so it always asks."
                                         if found is not None and price is not None
                                         else "This item is closed."))
        return True
    outcome, said, acted = poller._resolve_review_callback(number, given, "reject")
    if not acted or bundle.queue.get(number)["status"] != "rejected":
        toast(said)
        return True
    quiet = start_quiet(bundle, row["strategy_id"], row["rule_id"], price)
    toast(said)
    if isinstance(message_id, int):
        api.edit_message_reply_markup(chat_id, message_id, reply_markup=None)
    api.send_message(
        chat_id, _html(f"{outcome} " + quiet_line(
            lang, row["ticker"], price, datetime.fromisoformat(quiet["ts"]))),
        reply_markup={"inline_keyboard": [[{
            "text": i18n.tr(lang, "Undo"),
            "callback_data": f"mq:u:{quiet['id']}:{_quiet_nonce(quiet)}"}]]})
    return True


def _snapshot_price(row: Any) -> Decimal | None:
    try:
        price = Decimal(str(json.loads(row["snapshot"] or "{}")["price"]))
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return None
    return price if price > 0 else None


def _html(text: str) -> str:
    from allpath_trade.web.markdown import to_telegram_html

    return to_telegram_html(text)
