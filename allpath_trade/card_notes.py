"""Plain lines on a card that say what it rests on.

For a strategy draft from chat: which stock and account the agent understood,
the owner's own words, how far the price moved since, and what approving would
do right now. For an order a rule raised: why it came at this moment, when that
is known. Display only: nothing here decides, stores a rule or places anything.

Written after 2026-12-24: a draft waited a day and a half, was approved in the
evening, and asked to buy at the next morning's first check because its price
condition had been true all along. The card said only that the rule fired."""

from __future__ import annotations

import sys
import time
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from allpath_trade.i18n import tr

_ET = ZoneInfo("America/New_York")
MOVED = Decimal("0.02")  # a smaller move since the draft is not worth a line


def _when(iso: object) -> str:
    try:
        at = datetime.fromisoformat(str(iso))
    except ValueError:
        return ""
    at = (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(_ET)
    return f"{at:%b} {at.day}, {at:%I:%M %p} ET".replace(", 0", ", ")


def understood(ticker: str, account: str, asked: str = "", lang: str = "en") -> str:
    name = account.capitalize()
    if asked:
        return tr(lang, "You wrote: “{asked}”. The agent took this as {ticker}, in your "
                        "{account} account.", asked=asked, ticker=ticker, account=name)
    return tr(lang, "The agent took this as {ticker}, in your {account} account.",
              ticker=ticker, account=name)


def _dec(value: object) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number > 0 else None


def moved(ticker: str, then: object, now: object, lang: str = "en") -> str:
    """The price when it was drafted against now, or "" for a small move."""
    old, new = _dec(then), _dec(now)
    if old is None or new is None or abs(new - old) / old < MOVED:
        return ""
    return tr(lang, "{ticker} was ${then} when this was drafted and is ${now} now ({change}%).",
              ticker=ticker, then=f"{old:,.2f}", now=f"{new:,.2f}",
              change=f"{(new - old) / old * 100:+.1f}")


def why_now(reason: object, lang: str = "en") -> str:
    """The stored `why_now` of a rule's order as a sentence, "" without one."""
    if not isinstance(reason, dict):
        return ""
    if reason.get("kind") == "first_check":
        at = _when(reason.get("since"))
        return tr(lang, "Why now: this is the first check since the plan changed ({at}). The "
                        "price may already have been in range before that.", at=at) if at else ""
    if reason.get("kind") == "rearmed":
        return tr(lang, "Why now: this rule fired before, its waiting time is over, and it is "
                        "still true.")
    return ""


def effect_line(queue: Any, new_yaml: str, strategy_id: str, lang: str = "en") -> str:
    dry_run = getattr(queue, "revision_effect", None)
    text = dry_run(new_yaml, strategy_id) if dry_run else ""
    return tr(lang, "Effect now: {effect}", effect=text) if text else ""


_EFFECT_SECONDS = 30.0


def _recent_effect(queue: Any, new_yaml: str, strategy_id: str) -> str:
    """`effect_line` for a page: the dry run asks the broker, and the Desk
    redraws often, so one answer serves for a short while."""
    cache = queue.__dict__.setdefault("_effect_cache", {})
    key, now = (strategy_id, new_yaml), time.monotonic()
    for old in [k for k, (at, _t) in cache.items() if now - at > _EFFECT_SECONDS]:
        del cache[old]
    if key not in cache:
        cache[key] = (now, effect_line(queue, new_yaml, strategy_id))
    return cache[key][1]


def draft_lines(ticker: str, account: str, queue: Any, new_yaml: str, strategy_id: str, *,
                effect_shown: bool, lang: str = "en") -> list[str]:
    """For the message sent when a chat draft is queued. The owner's words
    are left out: notifications also go to email and push services."""
    lines = [understood(ticker, account, lang=lang)]
    if not effect_shown:
        lines.append(effect_line(queue, new_yaml, strategy_id, lang))
    return [line for line in lines if line]


def for_card(item: dict, *, queue: Any, data: Any = None) -> list[str]:
    """The lines for one decorated review on the web (English). A resolved
    card keeps what was understood and why it came; the live lines (price,
    effect) are for a pending one."""
    snap = item.get("snapshot")
    if not isinstance(snap, dict):
        return []
    lines: list[str] = []
    if item.get("kind") == "strategy_revision":
        ticker = str(item.get("ticker") or "")
        if snap.get("asked"):
            lines.append(understood(ticker, str(item.get("account") or ""), str(snap["asked"])))
        if item.get("status") == "pending":
            if snap.get("price_then") and data is not None:
                try:
                    lines.append(moved(ticker, snap["price_then"], data.get_quote(ticker).price))
                except Exception as exc:  # noqa: BLE001 — no quote, no line
                    print(f"[cards] no quote for {ticker}: {exc}", file=sys.stderr)
            if not (item.get("compact") or {}).get("effect"):
                from allpath_trade.web import card_words

                text = _recent_effect(queue, str(snap.get("new_yaml") or ""),
                                      str(item.get("strategy_id") or ""))
                lines.append(card_words.in_words(
                    card_words.action_words(text), card_words.rule_ids(snap.get("new_yaml", "")))
                    if text else "")
    elif item.get("kind") in ("order", "option_order"):
        lines.append(why_now(snap.get("why_now")))
        if snap.get("habit_note"):  # HABITS
            from allpath_trade import habit_watch

            lines.append(habit_watch.card_line(snap))
    return [line for line in lines if line]
