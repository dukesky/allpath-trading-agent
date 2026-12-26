"""The owner's own confirmation, checked in code (AllPath V2, track D).

Three things in track D must never happen on the model's say-so: a change
to the owner's long-term plan, saving or retiring a lesson, and queueing a
chat order that conflicts with the plan. Each is first recorded as a
proposal, together with the id of the owner's latest chat message at that
moment (`after_turn_id`), and CODE shows the owner what it is: the tool
hands a notice to the chat service, which appends it to the reply verbatim
(`Notices`), so what the owner confirms is what was recorded, whatever the
model says around it. The proposal goes through only when

- the owner's LATEST message in the same conversation is a later one
  (`turn id > after_turn_id`),
- it is a plain message of their own (not a reply frame, nothing quoted or
  forwarded), and
- it says yes (`says_yes`): a short, unhedged affirmative;

or when the owner presses the button on the `/plan` page. A tool argument
from the model is never enough: the model cannot write a user turn.

`says_yes` is deliberately narrow. The single word `confirm` (zh `确认`)
always works, the notice says so, and so does every refusal text, so a
decision the owner did make is never blocked by this check.

Nothing here writes anything."""

from __future__ import annotations

import re
from typing import Any

# The whole message has to BE one of these (punctuation, case and emoji
# aside). "ok thanks", "sure, tell me more", "yes, that's wrong" are not.
_YES = {
    "confirm", "confirmed", "i confirm", "yes confirm", "yes", "yes please", "yep", "yeah",
    "ok", "okay", "sure", "go ahead", "yes go ahead", "ok go ahead", "do it", "yes do it",
    "ok do it", "proceed", "approve", "approved", "i still want it", "yes i still want it",
    "still want it", "i am sure", "i'm sure", "yes i am sure", "yes i'm sure", "save it",
    "yes save it", "keep it", "yes keep it",
    "确认", "是的", "是", "好的", "好", "同意", "接受", "保存", "确认保存", "好的确认", "是的确认",
    "还是要", "仍然要", "我确认", "好的保存", "确认没问题",
}


# Choosing a habit to work on moves no money and changes no plan, so the
# everyday ways to agree count for it as well.
_YES_HABIT = {
    "set it", "yes set it", "ok set it", "please set it", "let's do it", "yes let's do it",
    "ok let's do it", "sounds good",
    "可以", "可以的", "行", "行的", "没问题", "设置吧", "设定吧", "设吧", "帮我设置", "就这样",
    "就这么办", "开始吧", "来吧", "好呀", "好啊", "嗯",
}


def owner_text(message: dict) -> str:
    """The owner's own words in a stored user turn, or "" when the turn is
    not a plain message of theirs. A web turn keeps what they typed in
    `display`. A Telegram turn that carries a frame (a reply to a card or to
    the brief, a forwarded or quoted message) mixes their words with text
    other people wrote; rather than parse it, such a turn confirms nothing."""
    text = message.get("display")
    if not isinstance(text, str):
        text = message.get("content")
    if not isinstance(text, str):
        return ""
    stripped = text.strip()
    if message.get("not_plain") or "<external-content" in text \
            or "Owner's message:" in text or stripped.startswith("["):
        return ""
    return stripped


def says_yes(text: str, kind: str = "") -> bool:
    """The message is a plain yes and nothing else."""
    raw = str(text or "").lower().replace("’", "'")
    if "?" in raw or "？" in raw or re.search(r"\d", raw):
        return False  # a question, or a number that is not this item's
    core = " ".join(re.sub(r"[^a-z'\u4e00-\u9fff ]+", " ", raw).split())
    core = re.sub(r"(?<=[\u4e00-\u9fff]) (?=[\u4e00-\u9fff])", "", core)
    if core in _YES:
        return True
    if kind != "habit":
        return False
    parts = [_core(p) for p in re.split(r"[,.;!，。；！、\n]+", raw)]
    parts = [p for p in parts if p]
    return bool(parts) and all(p in _YES or p in _YES_HABIT for p in parts)


def _core(text: str) -> str:
    """Letters only, with no space between Chinese characters."""
    core = " ".join(re.sub(r"[^a-z'\u4e00-\u9fff ]+", " ", text).split())
    return re.sub(r"(?<=[\u4e00-\u9fff]) (?=[\u4e00-\u9fff])", "", core)


# The same narrow rule for a no: the message is nothing but these.
_NO = {
    "no", "nope", "nah", "no thanks", "no thank you", "thanks", "thank you", "not now",
    "not this one", "not this", "not interested", "i'm not interested", "i am not interested",
    "i'd rather not", "i would rather not", "rather not", "i don't want to",
    "i do not want to", "i don't want this", "i don't want that", "don't", "do not",
    "decline", "declined", "i decline", "reject", "drop it", "skip", "skip it", "skip this",
    "skip this one", "leave it", "forget it", "cancel", "pass", "don't suggest this again",
    "don't suggest it again", "do not suggest it again", "stop suggesting this",
    "不", "不要", "不用", "不用了", "不要了", "不了", "不想", "不想要", "算了", "先不", "先不用",
    "先不要", "暂时不用", "不需要", "没兴趣", "不感兴趣", "拒绝", "谢谢", "不谢谢", "不用谢谢",
    "不要这个", "不想改", "别再提了", "不要再提了",
    "不想改了", "不想改这个", "不想改这个了", "不想设置", "不设置", "不设置了", "不想跟进",
    "不想跟进了", "不想再跟进", "不想再跟进了", "不想跟进这个", "不想跟进这个了",
    "不想再跟进这个", "不想再跟进这个了", "不改了", "不改", "不改这个", "不改这个了", "取消", "取消吧",
}


def says_no(text: str) -> bool:
    """The message is a plain no and nothing else. "Not bad, let's do it" and
    "I'm not sure" are not; neither is a bare thanks."""
    raw = str(text or "").lower().replace("’", "'")
    if "?" in raw or "？" in raw or re.search(r"\d", raw):
        return False
    parts = [re.sub(r"^我(?=不|想取消)", "", _core(p))
             for p in re.split(r"[,.;!，。；！、\n]+", raw)]
    parts = [p for p in parts if p]
    return all(p in _NO for p in parts) and any(
        p not in ("thanks", "thank you", "谢谢") for p in parts)


def latest_owner_turn(conversations: Any, conversation_id: int | None) -> tuple[int, str]:
    """`(turn id, the owner's words)` of the newest real user message in the
    conversation, `(0, "")` when there is none. System notes (approval
    receipts) are not the owner speaking."""
    if conversations is None or conversation_id is None:
        return 0, ""
    try:
        turns = conversations.history_with_ids(conversation_id)
    except Exception:  # noqa: BLE001 — unreadable history confirms nothing
        return 0, ""
    for turn_id, message in reversed(turns):
        if message.get("role") == "user" and message.get("kind") != "system_note":
            return int(turn_id), owner_text(message)
    return 0, ""


def mark(conversations: Any, conversation_id: int | None) -> int:
    """The `after_turn_id` to store on a new proposal: the id of the owner's
    latest message now. Their confirmation has to come after it."""
    return latest_owner_turn(conversations, conversation_id)[0]


def owner_turns_after(conversations: Any, conversation_id: int | None,
                      after_turn_id: int | None) -> list[tuple[int, str]]:
    """The owner's real messages after `after_turn_id`, oldest first."""
    if conversations is None or conversation_id is None:
        return []
    try:
        turns = conversations.history_with_ids(conversation_id, int(after_turn_id or 0))
    except Exception:  # noqa: BLE001
        return []
    return [(int(i), owner_text(m)) for i, m in turns
            if m.get("role") == "user" and m.get("kind") != "system_note"]


# The kind words an owner may add to "confirm N"; the longer ones first, so
# "confirm paused order 2" and "confirm plan edit 1" (what the notices call
# them) work as well as "confirm order 2".
KINDS = {"plan": ("plan edit", "plan", "计划"), "order": ("paused order", "order", "订单"),
         "lesson": ("lesson", "经验"), "habit": ("habit proposal", "habit", "习惯")}
_OPEN = {"plan": ("plan_edits", "proposed"), "order": ("trade_cooloffs", "open"),
         "lesson": ("lessons", "proposed"), "habit": ("habit_proposals", "proposed")}


def waiting_tables() -> list[tuple[str, str]]:
    """`(table, open status)` of everything that waits for the owner's yes."""
    return list(_OPEN.values())


def needs_number(conn: Any, account: str, after_turn_id: int | None) -> bool:
    """Whether a bare yes could mean more than one thing: more than one item
    of ANY kind (plan edit, paused order, lesson, habit) is waiting, or more than
    one was recorded in the same owner turn."""
    waiting = same = 0
    for table, status in _OPEN.values():
        waiting += int(conn.execute(
            f"SELECT COUNT(*) AS n FROM {table} WHERE account=? AND status=?",
            (account, status)).fetchone()["n"])
        same += same_turn(conn, table, account, after_turn_id)
    return waiting > 1 or same > 1


def id_clash(conn: Any, account: str, kind: str, item_id: int) -> bool:
    """Whether an item of ANOTHER kind with the same number is waiting too:
    "confirm 1" would then not say which, and the kind word is needed
    ("confirm plan 1", "confirm order 1", "confirm lesson 1")."""
    for other, (table, status) in _OPEN.items():
        if other == kind:
            continue
        row = conn.execute(
            f"SELECT 1 FROM {table} WHERE account=? AND status=? AND id=?",
            (account, status, int(item_id))).fetchone()
        if row is not None:
            return True
    return False


def confirmed_later(conversations: Any, conversation_id: int | None,
                    after_turn_id: int | None, *, proposed_in: int | None = None,
                    ref: str = "", need_ref: bool = False,
                    kind: str = "", clash: bool = False) -> tuple[bool, str]:
    """`(True, the owner's words)` when the owner confirmed; else `(False,
    why not)` as a message for the agent. The owner confirmed when, in the
    conversation the proposal was made in, their LATEST message is a plain
    yes of their own and either

    - it is their FIRST message since the notice was shown (the direct
      answer to it), and nothing else is waiting that the yes could mean
      (`need_ref` false); or
    - it carries the proposal's number (`confirm 7`): the only way to
      confirm later, or when several things are waiting."""
    if proposed_in is not None and conversation_id is not None \
            and int(proposed_in) != int(conversation_id):
        return False, ("this was proposed in another conversation; the owner can accept it "
                       "on the Plan page")
    after = owner_turns_after(conversations, conversation_id, after_turn_id)
    if not after:
        return False, ("the owner has not answered yet. They were shown what this is; they "
                       f"confirm by replying \"confirm {ref}\" in their next message")
    text = after[-1][1]
    core = re.sub(rf"\s*#?(?<!\d){re.escape(str(ref))}(?!\d)", "", text).strip() if ref else text
    named = bool(ref) and core != text
    # "confirm plan 3": the kind word may ride along, and another kind's word
    # means the yes was for that other thing.
    low = text.lower()
    mine = KINDS.get(kind, ())
    theirs = [w for k, words in KINDS.items() if k != kind for w in words]
    if named and not any(w in low for w in mine) and (
            clash or any(w in low for w in theirs)):
        named = False
    if clash and kind:
        ref = f"{kind} {ref}"
    for word in mine:
        core = re.sub(rf"\s*{re.escape(word)}\s*", " ", core, flags=re.IGNORECASE).strip()
    if re.search(r"\d", core):
        named = named and False  # another number in the message: not this item
        core = text
    if not named and (need_ref or len(after) > 1):
        return False, ("the owner's latest message does not say which item it answers (it is "
                       "not their direct reply to the notice, or more than one thing is "
                       f"waiting). Do not assume; ask them to reply \"confirm {ref}\" if "
                       "they want it")
    if not says_yes(core, kind):
        return False, ("the owner's latest message is not a plain yes of their own (a reply "
                       "to a card, a forwarded message, a question, a thanks or a condition "
                       f"does not count). Do not assume; ask them to reply \"confirm {ref}\" "
                       "in a new message if they want it, and drop it if they decline")
    return True, text


def same_turn(conn: Any, table: str, account: str, after_turn_id: int | None) -> int:
    """How many proposals of one kind were recorded in the same owner turn
    (any status). More than one: a bare yes cannot say which was meant."""
    if after_turn_id is None:
        return 0
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM {table} WHERE account=? AND after_turn_id=?",
        (account, int(after_turn_id))).fetchone()
    return int(row["n"])


def owner_said(conversations: Any, conversation_id: int | None, *needles: str) -> bool:
    """Whether the owner's latest message contains every needle
    (case-insensitive): for actions the owner starts themselves in chat."""
    _turn_id, text = latest_owner_turn(conversations, conversation_id)
    low = text.lower()
    return bool(text) and all(n.lower() in low for n in needles)


class Notices:
    """Text that CODE shows the owner at the end of the agent's reply: what
    exactly is waiting for their confirmation. Tools add; the chat service
    drains it after the turn and adds it to the reply verbatim. `key`
    replaces an earlier notice of the same key (a proposal that replaced
    another must not leave the old text on screen). `on_lost` withdraws the
    proposal if the turn dies before the notice could be shown."""

    def __init__(self) -> None:
        self._items: dict[str, tuple[str, Any]] = {}

    def add(self, text: str, key: str | None = None, on_lost: Any = None) -> None:
        if text:
            self._items[key or text] = (text, on_lost)

    def remove(self, key: str) -> None:
        self._items.pop(key, None)

    def drain(self) -> list[str]:
        items, self._items = self._items, {}
        return [text for text, _lost in items.values()]

    def lost(self) -> None:
        items, self._items = self._items, {}
        for _text, on_lost in items.values():
            if on_lost is not None:
                try:
                    on_lost()
                except Exception:  # noqa: BLE001, S110
                    pass
