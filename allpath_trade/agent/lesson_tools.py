"""Chat tools for the owner's lessons (LESSONS, V2 track D6). The agent can
propose a lesson and report the owner's answer; whether the owner accepted,
or asked to retire one, is read from their own message (owner_confirm.py),
never taken from the model."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from allpath_trade import i18n, owner_confirm
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.lessons import LessonError, LessonStore

i18n.register({
    "Proposed lesson (#{id}) — not saved yet:": "经验提议（#{id}）——尚未保存：",
    "From: {source}": "来源：{source}",
    "Reply \"confirm\" to keep it, or say no. You can also decide on the Plan page.":
        "回复“确认”即可保留，或者直接说不要。也可以在 Plan 页面上决定。",
    "Reply \"confirm {id}\" to keep it, or say no. You can also decide on the Plan page.":
        "回复“确认 {id}”即可保留，或者直接说不要。也可以在 Plan 页面上决定。",
})

def lesson_notice(item: dict, lang: str = "en", *, numbered: bool = True) -> str:
    lines = [i18n.tr(lang, "Proposed lesson (#{id}) — not saved yet:", id=item["id"]),
             f"• {item['text']}"]
    if item.get("source_label"):
        lines.append(i18n.tr(lang, "From: {source}", source=item["source_label"]))
    lines.append(
        i18n.tr(lang, "Reply \"confirm {id}\" to keep it, or say no. You can also decide on "
                      "the Plan page.", id=item["id"]) if numbered else
        i18n.tr(lang, "Reply \"confirm\" to keep it, or say no. You can also decide on the "
                      "Plan page."))
    return "\n".join(lines)


_RETIRE_EN = re.compile(
    r"^(?:please |pls |ok |okay |yes )?(?:retire|remove|drop|delete|forget|scrap) (?:the |my )?"
    r"lesson (?:number |no |#)?(\d+)(?: please)?$")
_RETIRE_ZH = re.compile(r"^(?:请|麻烦)?(?:删除|撤销|去掉|作废|取消)第?(\d+)?[条个]?(?:经验|教训)(\d+)?$")


def _asks_to_retire(said: str, lesson_id: int) -> bool:
    """The owner's message is a request to retire exactly this lesson and
    nothing else: "retire lesson 3", "删除经验 3". Anything with a negation,
    or about something else that merely contains the words, is not."""
    text = " ".join(re.sub(r"[^\w\u4e00-\u9fff#]+", " ", str(said).lower()).split())
    m = _RETIRE_EN.match(text)
    if m:
        return int(m.group(1)) == lesson_id
    m = _RETIRE_ZH.match(text.replace(" ", ""))
    if m and (m.group(1) or m.group(2)):
        return int(m.group(1) or m.group(2)) == lesson_id
    return False


def register_lesson_tools(registry: ToolRegistry, *, lessons: LessonStore, conversations: Any,
                          conversation_id: int | None,
                          notify_owner: Callable[..., None] | None = None,
                          on_changed: Callable[[], None] | None = None,
                          lang: str = "en") -> None:

    def _changed() -> None:
        if on_changed is not None:
            try:
                on_changed()
            except Exception:  # noqa: BLE001
                pass

    def propose_lesson(text: str = "", source_ref: str = "", source_note: str = "") -> str:
        try:
            item = lessons.propose(
                text, source_ref=source_ref, source_note=source_note, origin="agent",
                conversation_id=conversation_id,
                after_turn_id=owner_confirm.mark(conversations, conversation_id))
        except LessonError as exc:
            return f"error: {exc}"
        if notify_owner is not None:
            notify_owner(lesson_notice(item, lang), key=f"lesson:{item['id']}",
                         on_lost=lambda: lessons.decline(item["id"], via="never shown"))
        return (f"Lesson #{item['id']} is recorded but NOT saved. The owner is shown it under "
                "your reply, with how to keep it. After they confirm in a later message, call "
                f"confirm_lesson with lesson_id={item['id']}. Do not say it was saved.")

    def confirm_lesson(lesson_id: Any = None) -> str:
        if isinstance(lesson_id, bool):
            return "error: lesson_id must be a number"
        try:
            item = lessons.get(int(lesson_id))
        except (TypeError, ValueError, OverflowError):
            return "error: lesson_id must be a number"
        if item is None:
            return f"error: no lesson #{lesson_id}"
        if item["status"] != "proposed":
            return f"error: lesson #{lesson_id} is already {item['status']}"
        if notify_owner is None:
            return "not saved: the owner accepts this on the Plan page."
        if item["after_turn_id"] is None:
            # Proposed outside chat (the weekly review): show it here first.
            lessons.stamp(item["id"], owner_confirm.mark(conversations, conversation_id),
                          conversation_id)
            notify_owner(lesson_notice(item, lang), key=f"lesson:{item['id']}",
                         on_lost=lambda: lessons.unstamp(item["id"]))
            return (f"not saved: the owner has not seen lesson #{item['id']} in chat yet. It "
                    "is shown under your reply now; call this again after they confirm.")
        ok, why = owner_confirm.confirmed_later(
            conversations, conversation_id, item["after_turn_id"],
            proposed_in=item["conversation_id"], ref=str(item["id"]),
            kind="lesson",
                clash=owner_confirm.id_clash(lessons._conn, lessons.account, "lesson", item["id"]),  # noqa: SLF001
                need_ref=owner_confirm.needs_number(
                lessons._conn, lessons.account, item["after_turn_id"]))  # noqa: SLF001
        if not ok:
            return f"not saved: {why}."
        try:
            saved = lessons.accept(item["id"], via="chat")
        except LessonError as exc:
            return f"error: {exc}"
        _changed()
        return f"Saved: lesson #{saved['id']} is now one of the owner's lessons: {saved['text']}"

    def decline_lesson(lesson_id: Any = None) -> str:
        if isinstance(lesson_id, bool):
            return "error: lesson_id must be a number"
        try:
            done = lessons.decline(int(lesson_id), via="chat")
        except (TypeError, ValueError, OverflowError):
            return "error: lesson_id must be a number"
        return (f"Lesson #{lesson_id} dropped; nothing was saved." if done
                else f"error: no proposed lesson #{lesson_id}")

    def retire_lesson(lesson_id: Any = None) -> str:
        if isinstance(lesson_id, bool):
            return "error: lesson_id must be a number"
        try:
            item = lessons.get(int(lesson_id))
        except (TypeError, ValueError, OverflowError):
            return "error: lesson_id must be a number"
        if item is None or item["status"] != "active":
            return f"error: no active lesson #{lesson_id}"
        # Only on the owner's own request: their latest plain message has to
        # ask for it and point at this lesson (its number, or its words).
        _turn, said = owner_confirm.latest_owner_turn(conversations, conversation_id)
        if not _asks_to_retire(said, int(lesson_id)):
            return ("not retired: only the owner retires a lesson. Their latest message does "
                    f"not ask to retire lesson #{lesson_id}. They can say \"retire lesson "
                    f"{lesson_id}\" or use the Plan page.")
        lessons.retire(item["id"], via="chat")
        _changed()
        return f"Retired lesson #{item['id']} at the owner's request: {item['text']}"

    t = "string"
    registry.register(
        "propose_lesson",
        "Propose one short lesson about the owner's own investing habits, tied to the "
        "decision or event it comes from. It is NOT saved: the owner is shown it and decides. "
        "One or two plain sentences in the owner's language; about what they do, never a "
        "forecast. Use it when the owner draws a conclusion in chat, or asks you to remember "
        "one.",
        {"type": "object", "properties": {
            "text": {"type": t},
            "source_ref": {"type": t, "description": "review:<id>, trade:<id>, cooloff:<id> "
                                                     "or weekly:<YYYY-MM-DD>"},
            "source_note": {"type": t, "description": "A few words on what happened."}},
         "required": ["text", "source_ref"]},
        propose_lesson)
    registry.register(
        "confirm_lesson",
        "Save a proposed lesson the owner accepted in a later message. The system checks "
        "their message itself.",
        {"type": "object", "properties": {"lesson_id": {"type": "integer"}},
         "required": ["lesson_id"]}, confirm_lesson)
    registry.register(
        "decline_lesson", "Drop a proposed lesson the owner declined.",
        {"type": "object", "properties": {"lesson_id": {"type": "integer"}},
         "required": ["lesson_id"]}, decline_lesson)
    registry.register(
        "retire_lesson",
        "Retire one of the owner's lessons, only when the owner asks for it in their latest "
        "message. The system checks their message itself.",
        {"type": "object", "properties": {"lesson_id": {"type": "integer"}},
         "required": ["lesson_id"]}, retire_lesson)
