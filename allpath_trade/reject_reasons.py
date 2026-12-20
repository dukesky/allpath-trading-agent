"""One-tap reject reasons on Telegram (REJECT_REASONS / SHADOW_REJECT_REASONS).

With the flag on for a review's account, the "❌ Rejected #N." message the
bot sends after a Reject tap carries four buttons: Not now / Disagree with
thesis / Too big / Other. A tap stores the reason on the review
(`ReviewQueue.record_reject_reason`); "Other" asks for a reply, and the
reply's text is stored the same way. The rejection itself happened before
any of this, exactly as without the flag: a reason never approves,
un-rejects or changes a review, and giving one is optional.

Callback data: `rr:<code>:<review_id>:<nonce>`, `nonce` the first 16 hex of
sha256("<review_id>:<resolved_ts>") -- the review's approval token is gone
once it is rejected, so the belt is tied to that one rejection instead. The
real gate is the same chat + user pairing check every callback passes
first (telegram.py `_handle_callback_query`)."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from allpath_trade import i18n
from allpath_trade.config import account_flag
from allpath_trade.decision_memory import REJECT_REASONS, REJECT_REASONS_FLAG
from allpath_trade.notify.events import _prefix
from allpath_trade.store.reviews import ReviewError

CALLBACK_RE = re.compile(r"^rr:(not_now|thesis|too_big|other):(\d+):([0-9a-f]{16})\Z")
PROMPT_KEY = "reject_reason_prompt:{chat_id}:{message_id}"
MAX_TEXT_CHARS = 300
TELEGRAM_NOTE = "rejected via Telegram"  # telegram.py's resolution note
TOAST_LIMIT = 200

i18n.register({
    "Not now": "现在不要",
    "Disagree with thesis": "不同意判断",
    "Too big": "太大",
    "Other": "其他",
    "{prefix}❌ Rejected #{review_id}. Why? (optional)":
        "{prefix}❌ 已拒绝 #{review_id}。原因？（可选）",
    "{prefix}Noted: #{review_id} — {reason}.": "{prefix}已记下：#{review_id} — {reason}。",
    "Not found": "未找到",
    "{prefix}Reply to this message with your reason for rejecting #{review_id} (one line).":
        "{prefix}请回复这条消息，用一句话说明拒绝 #{review_id} 的原因。",
    "{prefix}Noted your reason for #{review_id}.": "{prefix}已记下你拒绝 #{review_id} 的原因。",
    "Noted": "已记下",
})


def nonce(review_id: int, resolved_ts: Any) -> str:
    return hashlib.sha256(f"{int(review_id)}:{resolved_ts}".encode()).hexdigest()[:16]


def _bundle(components: Any, account: str) -> Any:
    return components.accounts[account] if account in getattr(components, "accounts", {}) \
        else components


def enabled(components: Any, account: str) -> bool:
    try:
        return account_flag(components.settings, REJECT_REASONS_FLAG, account)
    except Exception:  # noqa: BLE001 — a settings hiccup keeps the old path
        return False


def after_reject(components: Any, review_id: int) -> tuple[str, dict] | None:
    """For a review that was just rejected through a Telegram tap: the
    outcome line and the reason keyboard, or None (flag off for the row's
    account, an act-prompt card, or the row is not rejected) -- the caller
    then sends its usual outcome line, unchanged."""
    try:
        located = components.queue.locate(review_id)
        if located is None:
            return None
        account, row = located
        if (not enabled(components, account) or row["status"] != "rejected"
                or row["resolution_note"] != TELEGRAM_NOTE):
            return None
        resolved = datetime.fromisoformat(str(row["resolved_ts"]))
        if resolved.tzinfo is None:
            resolved = resolved.replace(tzinfo=UTC)
        if datetime.now(UTC) - resolved > timedelta(minutes=5):
            return None  # not the rejection this tap just made
        queue = _bundle(components, account).queue
        from allpath_trade import advisor

        if advisor.is_act_row(queue, row):
            return None  # "Skipped" on an act-prompt card is not a disagreement
        lang = i18n.of(queue)
        n = nonce(review_id, row["resolved_ts"])
        # "Too big" only makes sense for an order.
        codes = [c for c in REJECT_REASONS
                 if c != "too_big" or row["kind"] in ("order", "option_order")]
        buttons = [{"text": i18n.tr(lang, REJECT_REASONS[code]),
                    "callback_data": f"rr:{code}:{int(review_id)}:{n}"}
                   for code in codes]
        line = i18n.tr(lang, "{prefix}❌ Rejected #{review_id}. Why? (optional)",
                       prefix=_prefix(account), review_id=int(review_id))
        return line, {"inline_keyboard": [buttons[:2], buttons[2:]]}
    except Exception:  # noqa: BLE001 — never break the reject reply
        return None


def handle_callback(poller: Any, data: str, chat_id: str, message_id: Any,
                    callback_id: Any) -> bool:
    """A tap on one of the reason buttons. Returns False when `data` is not
    a reason callback (the caller goes on to its other handlers)."""
    match = CALLBACK_RE.match(data)
    if not match:
        return False
    code, rid_raw, given = match.groups()
    review_id = int(rid_raw)
    components = poller.holder.get()
    api = poller.api

    def toast(text: str) -> None:
        if isinstance(callback_id, str):
            api.answer_callback_query(callback_id, text[:TOAST_LIMIT])

    located = components.queue.locate(review_id)
    if located is None:
        toast(i18n.tr(i18n.of(components.queue), "Not found"))
        return True
    account, row = located
    queue = _bundle(components, account).queue
    lang = i18n.of(queue)
    if (not enabled(components, account) or row["status"] != "rejected"
            or not hmac.compare_digest(nonce(review_id, row["resolved_ts"]), given)):
        toast(i18n.tr(lang, "Unrecognized action."))
        return True
    try:
        queue.record_reject_reason(review_id, code)
    except ReviewError:
        toast(i18n.tr(lang, "Unrecognized action."))
        return True
    toast(_prefix(account) + i18n.tr(lang, "Noted"))
    if isinstance(message_id, int):
        api.edit_message_reply_markup(chat_id, message_id, reply_markup=None)
    prefix = _prefix(account)
    if code != "other":
        api.send_message(chat_id, _html(i18n.tr(
            lang, "{prefix}Noted: #{review_id} — {reason}.",
            prefix=prefix, review_id=review_id,
            reason=i18n.tr(lang, REJECT_REASONS[code]).lower())))
        return True
    text = _html(i18n.tr(
        lang, "{prefix}Reply to this message with your reason for rejecting "
              "#{review_id} (one line).", prefix=prefix, review_id=review_id))
    send_id = getattr(api, "send_message_id", None)
    sent_id = send_id(chat_id, text) if callable(send_id) else None
    if sent_id is None:
        if not callable(send_id):
            api.send_message(chat_id, text)
        return True
    components.app_state.set(
        PROMPT_KEY.format(chat_id=chat_id, message_id=int(sent_id)),
        json.dumps({"account": account, "review_id": review_id}))
    return True


def handle_reply(poller: Any, message: dict[str, Any], text: str, chat_id: str) -> bool:
    """A reply to the "Other" prompt: store its text as the reason. Returns
    False when `message` is not such a reply (normal routing goes on)."""
    reply_to = message.get("reply_to_message")
    if not isinstance(reply_to, dict) or not isinstance(reply_to.get("message_id"), int):
        return False
    try:
        components = poller.holder.get()
        key = PROMPT_KEY.format(chat_id=chat_id, message_id=reply_to["message_id"])
        raw = components.app_state.get(key)
        if not raw:
            return False
        target = json.loads(raw)
        account, review_id = target["account"], int(target["review_id"])
        if not enabled(components, account):
            return False  # flag turned off since the prompt: normal routing
        queue = _bundle(components, account).queue
        clean = " ".join(str(text or "").split())[:MAX_TEXT_CHARS]
        if not clean:
            return True
        queue.record_reject_reason(review_id, None, clean)
        components.app_state.delete(key)
        poller.api.send_message(chat_id, _html(i18n.tr(
            i18n.of(queue), "{prefix}Noted your reason for #{review_id}.",
            prefix=_prefix(account), review_id=review_id)))
        return True
    except Exception:  # noqa: BLE001 — routing must never break the poller
        return False


def _html(text: str) -> str:
    from allpath_trade.web.markdown import to_telegram_html

    return to_telegram_html(text)
