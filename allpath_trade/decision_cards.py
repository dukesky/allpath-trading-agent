"""Decision cards (DECISION_CARDS / SHADOW_DECISION_CARDS), V2 track B2.

A compact card (allpath_trade/compact_cards.py) says what and how much, the
agent's verdict and one sentence of why. That is enough when you look at the
app every day; after three days away it is not. With this flag on (and
COMPACT_CARDS on for the same account) a card also carries what a person
needs to decide without opening anything else:

order card
- the strategy's thesis, one line;
- position before -> after, with portfolio weight;
- what happened on this ticker since the owner's last decision on it;
- the agent's recommendation with its confidence (asked for in the same
  review-agent reply, agent/review.py);
- "If you do nothing: ...".

strategy-revision card
- the change in plain words (the compact card's change list);
- why it is back, when it is a re-proposal (`new_evidence`, B1) and what the
  owner said last time;
- the expiry (REVISION_LIFECYCLE) and what happens if they do nothing;
- the link to the full rationale on the web card.

Every decision card ends with "Reply to discuss": the card is recorded for
Telegram order threads (order_threads.py), so a reply reaches the agent
with the card as context. A reply never approves or changes anything.

Facts only: every line is computed from the queue, the broker/ledger and
the strategy file. No model call here. Any failure drops the line, never
the card."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from allpath_trade import i18n
from allpath_trade.compact_cards import money, one_sentence, percent, shares
from allpath_trade.decision_memory import REJECT_REASONS, expiry_label
from allpath_trade.market_hours import ET

FLAG = "decision_cards"

DISCUSS_HINT = "\n\n↩️ Reply to discuss this with the agent. Only the buttons approve or reject."

CONFIDENCE_ADDENDUM = (
    '\nAlso include "confidence": "low" | "medium" | "high" in the same JSON '
    "object: how sure you are of that recommendation given what you found.")

_CONFIDENCE = ("low", "medium", "high")

i18n.register({
    "Thesis: {text}": "判断：{text}",
    "Position: {before} → {after}": "持仓：{before} → {after}",
    "none": "无",
    "{qty} sh, {weight} of the portfolio": "{qty} 股，占组合 {weight}",
    "Since your last decision ({day}, you {outcome} {what}): ":
        "自你上次决定以来（{day}，你{outcome}了 {what}）：",
    "price {now} vs {then} on that card ({change}); ": "价格 {now}，当时卡片为 {then}（{change}）；",
    " (plan: {target})": "（计划：{target}）",
    "a strategy change": "一项策略修改",
    "1 more card on {ticker} since.": "此后 {ticker} 又有 1 张卡片。",
    "{count} more cards on {ticker} since.": "此后 {ticker} 又有 {count} 张卡片。",
    "nothing new on {ticker} since.": "此后 {ticker} 没有新卡片。",
    "Agent: {verdict} · confidence {confidence}": "代理：{verdict} · 把握{confidence}",
    "If you do nothing: {text}": "如果你不处理：{text}",
    "no order is placed; the card stays open until you decide.": "不会下单；卡片会一直保留到你决定。",
    "nothing is recorded; the card stays open until you decide.": "不会记录任何操作；卡片会一直保留到你决定。",
    "nothing is sold; you keep {qty} sh, and the card stays open until you decide.":
        "不会卖出；你保留 {qty} 股，卡片会一直保留到你决定。",
    "it expires {when} and the strategy stays as it is.": "它将在 {when} 过期，策略保持不变。",
    "it waits under Action needed; the strategy stays as it is.":
        "它会留在 Action needed 里等你；策略保持不变。",
    "Back again — the agent says: {text}": "再次提出——代理的说法：{text}",
    "Last time you said: {text}": "你上次说：{text}",
    "Full reasoning and diff: {url}": "完整理由与改动：{url}",
    "approved": "批准", "rejected": "拒绝", "expired": "放过（过期）",
    "low": "低", "medium": "中", "high": "高",
    "You confirmed this on {day} after a second look (1 difference from your plan).":
        "你在 {day} 再次确认了这笔交易（与你的计划有 1 处不同）。",
    "You confirmed this on {day} after a second look ({n} differences from your plan).":
        "你在 {day} 再次确认了这笔交易（与你的计划有 {n} 处不同）。",
    DISCUSS_HINT: "\n\n↩️ 回复这条消息与代理讨论。只有按钮能批准或拒绝。",
})


def enabled(queue: object) -> bool:
    """app.py sets `ReviewQueue.decision_cards` once at startup, only where
    COMPACT_CARDS is on as well. Anything else counts as off."""
    return getattr(queue, "decision_cards", False) is True


def _dec(value: Any) -> Decimal | None:
    try:
        return None if value is None or value == "" else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def confidence_of(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in _CONFIDENCE else ""


# ---------------------------------------------------------------------------
# Facts.
# ---------------------------------------------------------------------------

def position_change(broker: Any, ticker: str, *, side: str, qty: Any = None,
                    notional: Any = None, price: Any = None) -> dict | None:
    """Before/after share count and weight, from the account as it is now.
    None when the account cannot be read or the size is unknown."""
    try:
        account = broker.get_account()
        positions = broker.get_positions()
    except Exception:  # noqa: BLE001 — the line is optional
        return None
    equity = _dec(getattr(account, "equity", None))
    held = next((p for p in positions if str(p.ticker).upper() == ticker.upper()), None)
    qty_before = _dec(getattr(held, "qty", 0)) or Decimal(0)
    value_before = _dec(getattr(held, "market_value", 0)) or Decimal(0)
    px = _dec(price)
    if px is None and qty_before:
        px = value_before / qty_before
    count = _dec(qty)
    if count is None and _dec(notional) is not None and px:
        count = _dec(notional) / px
    if count is None or px is None or not equity:
        return None
    sign = Decimal(-1) if str(side).lower() == "sell" else Decimal(1)
    qty_after = max(qty_before + sign * count, Decimal(0))
    return {"qty_before": qty_before, "qty_after": qty_after,
            "weight_before": qty_before * px / equity,
            "weight_after": qty_after * px / equity}


def day_label(ts: Any, lang: str = "en") -> str:
    """`Fri Dec 18` in ET (zh `12月18日 周五`), or "?"."""
    try:
        when = datetime.fromisoformat(str(ts))
    except ValueError:
        return "?"
    when = (when if when.tzinfo else when.replace(tzinfo=UTC)).astimezone(ET)
    if lang == "zh":
        return f"{when.month}月{when.day}日 周{'一二三四五六日'[when.weekday()]}"
    return f"{when:%a %b} {when.day}"


def _side_and_size(row: Any, lang: str = "en") -> str:
    try:
        intent = json.loads(row["intent"] or "{}")
    except (TypeError, ValueError):
        intent = {}
    side = i18n.word(lang, str(intent.get("side") or "").lower())
    if intent.get("notional"):
        return f"{side} {money(intent['notional'])}".strip()
    if intent.get("qty"):
        return f"{side} {shares(intent['qty'])} sh".strip()
    return str(row["action"])[:40]


def since_last_decision(queue: Any, ticker: str, *, exclude_id: int,
                        price: Any = None) -> dict | None:
    """The owner's last decision on `ticker` in this account (a review they
    approved or rejected, or one that expired on them), the price then and
    now, and how many cards came after it."""
    rows = [r for r in queue.list(status=None)
            if str(r["ticker"]).upper() == ticker.upper() and int(r["id"]) != int(exclude_id)]
    # The OWNER's decisions only: not what the agent resolved by itself, not
    # what expired or was superseded.
    decided = [r for r in rows if r["status"] in ("approved", "rejected")
               and r["resolved_ts"] and r["resolved_by"] != "agent"]
    if not decided:
        return None
    last = max(decided, key=lambda r: str(r["resolved_ts"]))
    try:
        snap = json.loads(last["snapshot"] or "{}")
    except (TypeError, ValueError):
        snap = {}
    then = _dec(snap.get("price")) if isinstance(snap, dict) else None
    later = sum(1 for r in rows if str(r["ts"]) > str(last["resolved_ts"])
                and int(r["id"]) != int(last["id"]))
    what = (_side_and_size(last, i18n.of(queue)) if last["kind"] in ("order", "option_order")
            else i18n.tr(i18n.of(queue), "a strategy change"))
    lang = i18n.of(queue)
    return {"day": day_label(last["resolved_ts"], lang), "outcome": last["status"],
            "what": what, "price_then": then, "price_now": _dec(price),
            "cards_since": later}


def order_decision(queue: Any, *, broker: Any, doc: Any = None, ticker: str,
                   review_id: int, side: str = "", qty: Any = None, notional: Any = None,
                   price: Any = None, confidence: str = "") -> dict:
    """Everything the order card adds, as plain data (also what a phone app
    or the day page can show). Missing facts are simply absent."""
    out: dict[str, Any] = {"kind": "order", "side": str(side).lower(), "ticker": ticker,
                           "account": getattr(queue, "_account", "")}
    thesis = one_sentence(getattr(doc, "thesis", "") or "", 22) if doc is not None else ""
    if thesis:
        out["thesis"] = thesis
    try:
        change = position_change(broker, ticker, side=side, qty=qty, notional=notional,
                                 price=price)
    except Exception:  # noqa: BLE001
        change = None
    if change:
        target = getattr(getattr(doc, "position", None), "target_weight", None)
        if target is not None:
            change["target_weight"] = Decimal(str(target))
        out["position"] = change
    try:
        since = since_last_decision(queue, ticker, exclude_id=review_id, price=price)
    except Exception:  # noqa: BLE001
        since = None
    if since:
        out["since"] = since
    if confidence_of(confidence):
        out["confidence"] = confidence_of(confidence)
    _add_plan_check(out, queue, review_id)
    return out


def _add_plan_check(out: dict, queue: Any, review_id: Any = None, row: Any = None) -> None:
    """PLAN_PROFILE (allpath_trade/plan_check.py): the plan check stored on
    the review, when the flag is on for the queue's account. Off, or no
    check stored: `out` is exactly what it was."""
    from allpath_trade import plan_check

    try:
        row = row if row is not None else queue.get(int(review_id))
    except Exception:  # noqa: BLE001 — the lines are optional
        return
    try:  # IMPULSE_GUARD: the cooling-off the owner confirmed (chat orders)
        cooloff = json.loads(row["snapshot"] or "{}").get("cooloff")
    except (TypeError, ValueError, AttributeError, KeyError, IndexError):
        cooloff = None
    if isinstance(cooloff, dict) and cooloff.get("confirmed_ts"):
        out["cooloff"] = {"day": day_label(cooloff["confirmed_ts"], i18n.of(queue)),
                          "count": len(cooloff.get("conflicts") or [])}
    if not plan_check.enabled(queue):
        return
    check = plan_check.stored(row)
    if check:
        out["plan_check"] = check
    elif _kind(row) == "option_order":
        out["plan_check_options"] = True  # no check for options: say so


def _kind(row: Any) -> str:
    try:
        return str(row["kind"])
    except (TypeError, KeyError, IndexError):
        return ""


def revision_decision(queue: Any, row: Any) -> dict:
    """What the revision card adds: expiry, why it is back, what the owner
    said last time about this strategy."""
    out: dict[str, Any] = {"kind": "strategy_revision"}
    keys = set(row.keys())
    if "expires_ts" in keys and row["expires_ts"]:
        out["expires"] = expiry_label(row["expires_ts"])
        out["expires_ts"] = row["expires_ts"]
    try:
        snap = json.loads(row["snapshot"] or "{}")
    except (TypeError, ValueError):
        snap = {}
    if isinstance(snap, dict) and snap.get("new_evidence"):
        out["new_evidence"] = one_sentence(snap["new_evidence"], 40)
    try:
        prior = [r for r in queue.list(status="rejected")
                 if r["kind"] == "strategy_revision" and r["strategy_id"] == row["strategy_id"]
                 and int(r["id"]) != int(row["id"])]
    except Exception:  # noqa: BLE001
        prior = []
    if prior:
        last = max(prior, key=lambda r: str(r["resolved_ts"] or ""))
        said = []
        if last["reject_reason"]:
            said.append(i18n.tr(i18n.of(queue), REJECT_REASONS.get(
                last["reject_reason"], last["reject_reason"])).lower())
        if last["reject_reason_text"]:
            said.append(f'"{one_sentence(last["reject_reason_text"], 25)}"')
        if said:
            out["last_said"] = " — ".join(said)
    _add_plan_check(out, queue, row=row)
    return out


# ---------------------------------------------------------------------------
# Lines.
# ---------------------------------------------------------------------------

def _qty(qty: Decimal) -> str:
    if qty == qty.to_integral_value():
        return str(int(qty))
    return f"~{qty.quantize(Decimal('0.1'))}"


def _pos(qty: Decimal, weight: Decimal, lang: str) -> str:
    if not qty:
        return i18n.tr(lang, "none")
    # A computed weight is a long division: show one decimal (6.6%, not
    # 6.590559...%). Found by track D on a live-shaped account.
    return i18n.tr(lang, "{qty} sh, {weight} of the portfolio", qty=_qty(qty),
                   weight=percent(Decimal(weight).quantize(Decimal("0.001"))))


def _change(now: Decimal, then: Decimal) -> str:
    pct = (now - then) / then * 100
    return f"{'+' if pct >= 0 else '−'}{abs(pct):.1f}%"


def order_lines(decision: dict, *, verdict: str = "", lang: str = "en") -> dict[str, Any]:
    """{"top": [...], "verdict": str | None, "bottom": [...]} -- the lines
    the compact order card puts after its headline, replaces its verdict
    line with, and puts before its footer."""
    top: list[str] = []
    if decision.get("thesis"):
        top.append(i18n.tr(lang, "Thesis: {text}", text=decision["thesis"]))
    pos = decision.get("position")
    if pos:
        line = i18n.tr(lang, "Position: {before} → {after}",
                       before=_pos(pos["qty_before"], pos["weight_before"], lang),
                       after=_pos(pos["qty_after"], pos["weight_after"], lang))
        if pos.get("target_weight") is not None:
            line += i18n.tr(lang, " (plan: {target})", target=percent(pos["target_weight"]))
        top.append(line)
    if decision.get("plan_check"):
        from allpath_trade import plan_check

        text = plan_check.line(decision["plan_check"], lang)
        if text:
            top.append(text)
    elif decision.get("plan_check_options"):
        from allpath_trade import plan_check

        top.append(plan_check.options_note(lang))
    if decision.get("cooloff"):
        n = decision["cooloff"]["count"]
        top.append(i18n.tr(
            lang, "You confirmed this on {day} after a second look (1 difference from "
                  "your plan)." if n == 1 else
                  "You confirmed this on {day} after a second look ({n} differences from "
                  "your plan).", day=decision["cooloff"]["day"], n=n))
    since = decision.get("since")
    if since:
        line = i18n.tr(lang, "Since your last decision ({day}, you {outcome} {what}): ",
                       day=since["day"], outcome=i18n.tr(lang, since["outcome"]),
                       what=since["what"])
        now, then = since.get("price_now"), since.get("price_then")
        if now is not None and then:
            line += i18n.tr(lang, "price {now} vs {then} on that card ({change}); ",
                            now=money(now), then=money(then), change=_change(now, then))
        line += (i18n.tr(lang, "1 more card on {ticker} since." if since["cards_since"] == 1
                         else "{count} more cards on {ticker} since.",
                         count=since["cards_since"], ticker=decision.get("ticker", "it"))
                 if since["cards_since"] else
                 i18n.tr(lang, "nothing new on {ticker} since.",
                         ticker=decision.get("ticker", "it")))
        top.append(line)
    verdict_line = None
    if verdict and decision.get("confidence"):
        verdict_line = i18n.tr(lang, "Agent: {verdict} · confidence {confidence}",
                               verdict=verdict.upper() if lang == "en" else i18n.word(lang, verdict),
                               confidence=i18n.tr(lang, decision["confidence"]))
    if decision.get("account") == "shadow":
        ignored = i18n.tr(lang, "nothing is recorded; the card stays open until you "
                                "decide.")
    elif decision.get("side") == "sell" and pos:
        ignored = i18n.tr(lang, "nothing is sold; you keep {qty} sh, and the card stays "
                                "open until you decide.", qty=_qty(pos["qty_before"]))
    else:
        ignored = i18n.tr(lang, "no order is placed; the card stays open until you decide.")
    bottom = [i18n.tr(lang, "If you do nothing: {text}", text=ignored)]
    return {"top": top, "verdict": verdict_line, "bottom": bottom}


def revision_lines(decision: dict, *, lang: str = "en") -> list[str]:
    """Lines the compact revision card adds before its link line."""
    lines: list[str] = []
    if decision.get("plan_check"):
        from allpath_trade import plan_check

        text = plan_check.line(decision["plan_check"], lang)
        if text:
            lines.append(text)
    if decision.get("new_evidence"):
        lines.append(i18n.tr(lang, "Back again — the agent says: {text}",
                             text=decision["new_evidence"]))
    if decision.get("last_said"):
        lines.append(i18n.tr(lang, "Last time you said: {text}", text=decision["last_said"]))
    if decision.get("expires_ts"):
        decision = {**decision, "expires": expiry_label(decision["expires_ts"], lang)}
    if decision.get("expires"):
        ignored = i18n.tr(lang, "it expires {when} and the strategy stays as it is.",
                          when=decision["expires"])
    else:
        ignored = i18n.tr(lang, "it waits under Action needed; the strategy stays as it is.")
    lines.append(i18n.tr(lang, "If you do nothing: {text}", text=ignored))
    return lines


def now_iso() -> str:
    return datetime.now(UTC).isoformat()
