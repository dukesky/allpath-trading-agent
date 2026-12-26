"""The reminder before a trade (HABITS): when the owner is about to make a
trade that is a moment of the habit they chose to work on, one line says so.

Only the focus speaks here; the other habits stay quiet. The same moment
(habit, stock, side, New York day, kept or slipped) is mentioned once: a
chat order that was paused with it does not repeat it on the card. Nothing
here places, sizes or blocks anything, and any failure means no line.

`note_for` returns the facts as plain data; it is stored on the review
(`snapshot["habit_note"]`) so the web card can show the same line."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

from allpath_trade import habit_facts, habit_words, habits, i18n
from allpath_trade.habit_store import HabitStore
from allpath_trade.store.app_state import AppState

NOTE_KEY = "habit_note"
SAID_KEY = "habits_said:{account}"
TOLD = ("The order card already carries a line about the habit the owner is working on. Do not "
        "repeat it or judge it.")


def enabled(queue: object) -> bool:
    return getattr(queue, "habits", False) is True


def _said(state: AppState, account: str) -> dict[str, str]:
    try:
        said = json.loads(state.get(SAID_KEY.format(account=account)) or "{}")
    except (TypeError, ValueError):
        return {}
    return said if isinstance(said, dict) else {}


def _first_time(conn: Any, account: str, key: str, now: datetime) -> bool:
    """Remember that `key` was said; False when it already was."""
    state = AppState(conn)
    said = _said(state, account)
    if key in said:
        return False
    since = (now - timedelta(days=3)).isoformat()
    said = {k: ts for k, ts in said.items() if ts >= since}
    said[key] = now.isoformat()
    state.set(SAID_KEY.format(account=account), json.dumps(said))
    return True


def forget(queue: Any, note: dict | None) -> None:
    """The line was never shown (the chat turn died): it may be said again."""
    if not note:
        return
    state = AppState(queue._conn)
    said = _said(state, queue._account)
    if said.pop(note.get("key", ""), None) is not None:
        state.set(SAID_KEY.format(account=queue._account), json.dumps(said))


def unsaid(queue: Any, ticker: str, side: str) -> None:
    """`forget` for a paused order whose notice was never shown."""
    if not enabled(queue):
        return
    state = AppState(queue._conn)
    mark = f":{ticker.upper()}:{side}:"
    said = {k: ts for k, ts in _said(state, queue._account).items() if mark not in k}
    state.set(SAID_KEY.format(account=queue._account), json.dumps(said))


def note_for(queue: Any, *, broker: Any, strategies: Any, data: Any, ticker: str, side: str,
             price: Any = None, rule: tuple[str, str] | None = None, condition: str = "",
             action: str = "", only: str = "", again: bool = False, now: datetime | None = None) -> dict | None:
    """What to say about this trade, or None. `rule`/`condition`/`action`:
    the rule that raised it. `only`: say it just for this outcome (and do not
    count anything else as said). `again`: also when it was said before."""
    if not enabled(queue):
        return None
    try:
        now = now or datetime.now(UTC)
        conn, account = queue._conn, queue._account
        store = HabitStore(conn, account)
        focus = store.focus()
        ticker, side = str(ticker or "").strip().upper(), str(side or "").lower()
        if focus is None or not habit_facts.is_stock(ticker):
            return None
        code = focus["habit"]
        if code == "skip_stop":
            if rule is None or not habits.is_stop(condition, action):
                return None
            outcome, facts = "asked", {"condition": condition, "strategy": rule[0]}
        else:
            if code not in (habits.BUY_CODES if side == "buy" else habits.SELL_CODES):
                return None
            verdict = habits.JUDGES[code](habit_facts.live_trade(
                conn=conn, account=account, broker=broker, strategies=strategies, data=data,
                ticker=ticker, side=side, price=price, rule=rule, now=now))
            if verdict is None or not verdict.outcome:
                return None
            outcome, facts = verdict.outcome, verdict.facts
        if only and outcome != only:
            return None
        key = f"{code}:{ticker}:{side}:{habit_facts.et_day(now).isoformat()}:{outcome}"
        last = store.last_slip(code) if outcome != habits.KEPT else None
        if not _first_time(conn, account, key, now) and not again:
            return None
        return {"habit": code, "direction": focus["direction"], "own_words": focus["own_words"],
                "ticker": ticker, "side": side, "outcome": outcome, "facts": facts, "key": key,
                "last": {k: last[k] for k in ("habit", "ticker", "ts", "outcome", "facts", "ref")}
                if last else None}
    except Exception as exc:  # noqa: BLE001 — a reminder must never stop a trade
        print(f"[habits] no reminder for {ticker}: {exc}", file=sys.stderr)
        return None


def on_card(queue: Any, review_id: int, note: dict | None) -> list[str]:
    """Keep `note` on the review; the lines for its notification."""
    if not note:
        return []
    try:
        queue.merge_snapshot(int(review_id), {NOTE_KEY: note})
        return [habit_words.reminder(note, i18n.of(queue))]
    except Exception as exc:  # noqa: BLE001 — the card goes out without it
        print(f"[habits] no line on card #{int(review_id)}: {exc}", file=sys.stderr)
        return []


def on_rule_card(queue: Any, review_id: int, **trade: Any) -> list[str]:
    """`on_card` for an order a rule raised and the owner must answer."""
    try:
        row = queue.get(int(review_id))
        rule = (row["strategy_id"], row["rule_id"])
        condition, action = row["condition"], row["action"]
    except Exception as exc:  # noqa: BLE001 — the card goes out without it
        print(f"[habits] no line on card #{int(review_id)}: {exc}", file=sys.stderr)
        return []
    return on_card(queue, review_id, note_for(queue, rule=rule, condition=condition,
                                              action=action, **trade))


def card_line(snapshot: Any) -> str:
    """The stored line for a web card (English, like the page)."""
    note = snapshot.get(NOTE_KEY) if isinstance(snapshot, dict) else None
    if not isinstance(note, dict):
        return ""
    try:
        return habit_words.reminder(note)
    except (KeyError, TypeError, ValueError):
        return ""


def _confirmed_today(queue: Any, ticker: str, side: str) -> bool:
    today = habit_facts.et_day(datetime.now(UTC))
    return any(
        (at := habit_facts.when(r["resolved_ts"])) and habit_facts.et_day(at) == today
        for r in queue._conn.execute(
            "SELECT resolved_ts FROM trade_cooloffs WHERE account=? AND ticker=? AND side=?"
            " AND status='confirmed'", (queue._account, ticker.upper(), side)))


def second_look(queue: Any, *, broker: Any, strategies: Any, data: Any, ticker: str,
                side: str) -> tuple[str, str]:
    """`(the reason to pause, the habit)` for a chat order that would be a
    slip of the focus (IMPULSE_GUARD); ("", "") otherwise. The same reason
    stands until the owner has confirmed such an order that day: asking for
    another size must not slip past the pause because it was said once."""
    if not enabled(queue):
        return "", ""
    try:
        if _confirmed_today(queue, ticker, side):
            return "", ""
        return _second_look(queue, broker, strategies, data, ticker, side)
    except Exception as exc:  # noqa: BLE001 — the guard's own reasons still stand
        print(f"[habits] no second look for {ticker}: {exc}", file=sys.stderr)
        return "", ""


def _second_look(queue: Any, broker: Any, strategies: Any, data: Any, ticker: str,
                 side: str) -> tuple[str, str]:
    note = note_for(queue, broker=broker, strategies=strategies, data=data, ticker=ticker,
                    side=side, only=habits.SLIPPED, again=True)
    if note is None:
        return "", ""
    return habit_words.reminder(note, i18n.of(queue), decide=False), note["habit"]
