"""How the web shows a chat system note (an approval receipt) to the owner.

Display only. `ChatService.note_resolution` stores the note as written
("You resolved #2. Result: blocked by the risk gate (order value 40000
exceeds max_order_value 5000)"): that stored text is what the model reads
and what the Telegram mirror sends, and nothing here changes it. The Desk
chat, the /chat page and `/api/v1/chat/history` show the owner the same
note in plain words instead: the safety limits as `safety_words.py` says
them, and what the number is ("order card 2", "strategy draft 1"), since
order cards, paused orders and plan edits are numbered separately.

A note this module does not recognise is shown as stored; so is a note an
account with PLAN_PROFILE or IMPULSE_GUARD on already wrote in these plain
words (web/routes/reviews.py `_plain_notes`).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

_RESOLVED = re.compile(r"^You resolved #(?P<id>\d{1,9})\. Result: (?P<result>.*)$", re.DOTALL)
_BLOCKED = re.compile(r"^blocked by the risk gate \((?P<reasons>.*)\)$", re.DOTALL)

# What a queue row is called on the owner's screens, by its `kind`.
KIND_WORDS = {"order": "order card", "option_order": "option order card",
              "strategy_revision": "strategy draft", "shadow_edit": "ledger change"}

# Results only an order card can have, for when the row cannot be looked up.
_ORDER_RESULTS = ("order submitted", "order recorded in your shadow ledger",
                  "execution failed:")


def note_display(line: Any, kind_of: Callable[[int], str | None] | None = None) -> str:
    """The note as the owner reads it. `kind_of(review_id)` (optional)
    gives the queue row's kind, to name it."""
    text = str(line or "")
    match = _RESOLVED.match(text)
    if match is None:
        return text
    review_id, result = int(match["id"]), match["result"]
    blocked = _BLOCKED.match(result)
    if blocked is not None:
        from allpath_trade import safety_words

        words = safety_words.plain_reasons(
            [r for r in blocked["reasons"].split("; ") if r.strip()])
        detail = f" ({'; '.join(words)})" if words else ""
        return (f"You approved order card {review_id}, but it was not placed: stopped by "
                f"the safety limits{detail}.")
    kind = None
    if kind_of is not None:
        try:
            kind = kind_of(review_id)
        except Exception:  # noqa: BLE001 -- a lookup that fails names nothing
            kind = None
    if kind is None and result.startswith(_ORDER_RESULTS):
        kind = "order"
    name = KIND_WORDS.get(kind or "")
    if name is None:
        return text
    return _plain_result(name, review_id, result)


_REVISION_APPLIED = re.compile(r"^revision applied to (?P<sid>[a-z0-9][a-z0-9_\-]*)$")
_REJECTED = re.compile(r"^rejected(?: \((?P<note>.*)\))?$", re.DOTALL)


def _plain_result(name: str, review_id: int, result: str) -> str:
    """The common results in plain words (real-model walk 6: "Result:
    revision applied to aapl-starter" for a new strategy draft); anything
    else keeps "Result: ..." as stored."""
    applied = _REVISION_APPLIED.match(result)
    if applied is not None and name == "strategy draft":
        return f"You approved strategy draft {review_id}: {applied['sid']} is saved."
    if result == "order submitted" and name == "order card":
        return f"You approved order card {review_id}. It was placed."
    rejected = _REJECTED.match(result)
    if rejected is not None:
        note = (rejected["note"] or "").strip()
        line = f"You rejected {name} {review_id}."
        return f"{line} Your note: {note}" if note else line
    return f"You resolved {name} {review_id}. Result: {result}"


def kinds_from(conn: Any, account: str) -> Callable[[int], str | None]:
    """`kind_of` for `note_display`, reading the account's queue."""
    def kind_of(review_id: int) -> str | None:
        row = conn.execute("SELECT kind FROM pending_reviews WHERE id = ? AND account = ?",
                           (int(review_id), account)).fetchone()
        return row["kind"] if row is not None else None
    return kind_of


def kinds_for_service(service: Any) -> Callable[[int], str | None] | None:
    """`kind_of` for a ChatService's own account, or None if it has no
    database to read."""
    try:
        conn = service.holder.get().conn
        return kinds_from(conn, service.account)
    except Exception:  # noqa: BLE001
        return None
