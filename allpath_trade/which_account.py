"""Telegram is one chat for two accounts. When a plain message arrives while
the owner's latest words were in the OTHER account's chat, ask before sending
it anywhere.

On 2026-12-22 a message about a Shadow stock, one minute after a Shadow
reply, went to the Paper chat because that is where `/account` pointed. Its
agent had none of the context and guessed (see named_stock.py).

The message is held until a button is tapped; until then neither agent sees
it. Only the TIME of the other chat's last message is read, never its text."""

from __future__ import annotations

import html
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from allpath_trade import i18n
from allpath_trade.store.accounts import ACCOUNTS
from allpath_trade.store.app_state import TELEGRAM_ACCOUNT_KEY
from allpath_trade.store.conversations import ConversationStore

RECENT = timedelta(minutes=30)
HOLD = timedelta(hours=1)
SWITCHED_KEY = "telegram_account_switched"
HELD_KEY = "telegram_held_message"
CALLBACK_RE = re.compile(r"^to:(paper|shadow):([0-9a-f]{12})\Z")


def _at(value: object) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def switched(app_state: Any) -> None:
    """The owner chose an account just now; that settles the question."""
    app_state.set(SWITCHED_KEY, datetime.now(UTC).isoformat())


def _expired_notice(poller: Any, chat_id: str, lang: str) -> None:
    """A held message nobody answered for: say it was never passed on."""
    try:
        held = json.loads(poller.app_state.get(HELD_KEY) or "")
    except ValueError:
        return
    if not isinstance(held, dict) or not held.get("text") or _held(poller.app_state):
        return
    poller.app_state.delete(HELD_KEY)
    poller.api.send_message(chat_id, i18n.tr(
        lang, "I never passed this earlier message on, because no account was chosen: "
              "“{text}”. Please write it again if you still need it.",
        text=html.escape(held["text"][:500], quote=False)))


def _deliver(poller: Any, held: dict, account: str, chat_id: str) -> None:
    # Cleared before the turn runs: a second tap can never send it twice.
    poller.app_state.delete(HELD_KEY)
    poller._handle_chat_text(chat_id, held["text"], account=account)


def after_switch(poller: Any, account: str, chat_id: str) -> None:
    """The owner answered with the /account buttons instead."""
    held = _held(poller.app_state)
    if held is not None:
        _deliver(poller, held, account, chat_id)


def _held(app_state: Any) -> dict | None:
    try:
        held = json.loads(app_state.get(HELD_KEY) or "")
    except ValueError:
        return None
    if not isinstance(held, dict) or not held.get("text"):
        return None
    at = _at(held.get("ts"))
    return held if at and datetime.now(UTC) - at <= HOLD else None


def unclear(conn: Any, app_state: Any, current: str) -> bool:
    """Did the owner last write, within RECENT, in the other account?"""
    seen = {a: _at(ConversationStore(conn, a).last_owner_ts()) for a in ACCOUNTS}
    here = max((t for t in (seen.get(current), _at(app_state.get(SWITCHED_KEY))) if t),
               default=None)
    now = datetime.now(UTC)
    return any(t is not None and now - t <= RECENT and (here is None or t > here)
               for a, t in seen.items() if a != current)


def _conn(poller: Any) -> Any:
    return getattr(poller.holder.get(), "conn", None)


def hold(poller: Any, text: str, chat_id: str) -> bool:
    """Hold `text` and ask which account it is for. False: send it on."""
    current = poller._telegram_account()
    try:
        app_state = poller.app_state
        _expired_notice(poller, chat_id, poller._account_language(current))
        held = _held(app_state)
        conn = _conn(poller)
        if conn is None or (held is None and not unclear(conn, app_state, current)):
            return False
        # Another line before the tap joins the one that is waiting.
        nonce = held["id"] if held else secrets.token_hex(6)
        app_state.set(HELD_KEY, json.dumps({
            "id": nonce, "ts": datetime.now(UTC).isoformat(),
            "text": f"{held['text']}\n{text}" if held else text}))
    except Exception as exc:  # noqa: BLE001 — a question must never lose a message
        poller._log_error(f"which-account check failed: {exc}")
        return False
    lang = poller._account_language(current)
    poller.api.send_message(
        chat_id,
        i18n.tr(lang, "Which account is this for? You were just writing in the other one. "
                      "I have not passed your message on yet."),
        reply_markup={"inline_keyboard": [[
            {"text": a.capitalize(), "callback_data": f"to:{a}:{nonce}"} for a in ACCOUNTS]]})
    return True


def handle_callback(poller: Any, data: str, chat_id: str, message_id: Any,
                    callback_id: Any) -> bool:
    """A tap on one of `hold`'s buttons. The chat stays on that account."""
    match = CALLBACK_RE.match(data)
    if match is None:
        return False
    account, nonce = match.groups()
    app_state, lang = poller.app_state, poller._account_language(account)
    held = _held(app_state)
    fresh = held is not None and held["id"] == nonce
    if isinstance(callback_id, str):
        poller.api.answer_callback_query(callback_id, i18n.tr(
            lang, "Sent to {account}" if fresh else
            "Already sent, or too old. Please write it again if you still need it.",
            account=account.capitalize()))
    if isinstance(message_id, int):
        poller.api.edit_message_reply_markup(chat_id, message_id, reply_markup=None)
    if not fresh:
        return True
    app_state.set(TELEGRAM_ACCOUNT_KEY, account)
    switched(app_state)
    poller.api.send_message(chat_id, i18n.tr(
        lang, "Sent to <b>{account}</b>. This chat now talks to your {name} account.",
        account=account.capitalize(), name=account))
    _deliver(poller, held, account, chat_id)
    return True
