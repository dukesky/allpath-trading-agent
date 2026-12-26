"""Chat tools for HABITS: read the owner's habits, propose a focus or ending
one, report a no. The findings and counts come from code; whether the owner
confirmed is read from their own message (owner_confirm.py). The model can
neither set a focus nor add, change or dismiss a moment."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from allpath_trade import habit_words, habits, i18n, owner_confirm
from allpath_trade.agent.tools import ToolRegistry, fence_external
from allpath_trade.habit_store import HabitError, HabitStore

i18n.register({
    "Habit proposal {id}, not set yet: work on “{name}”.":
        "习惯提议 {id}，尚未设定：改进“{name}”。",
    "Habit proposal {id}, not done yet: stop working on “{name}”.":
        "习惯提议 {id}，尚未生效：不再跟进“{name}”。",
    "This takes the place of “{name}”.": "它会取代你现在的“{name}”。",
    "Reply \"confirm habit {id}\" if you want this, or say no. You can also decide on the "
    "Habits page.":
        "想这样做就回复“确认习惯 {id}”，或者直接说不要。也可以在 Habits 页面上决定。",
})

HABITS_NOTE = """\

## The owner's habits
The app looks at the owner's own decisions and finds moments of six fixed
trading habits, in code. get_habits gives the findings, the counts and the
habit they chose to work on.
- Never state a finding, a count or a date that get_habits or a tool result
  did not give. You cannot add, change or dismiss a moment; the owner can
  mark one "does not count" on the Habits page.
- Nothing is "a bad habit" of theirs unless they chose to work on it. Say
  what happened, not what kind of investor they are. Do not scold, do not
  praise on a few moments, and never say a habit cost or made money.
- When they want to work on one, or to stop, call propose_habit_focus or
  propose_end_habit_focus. It takes effect only when they confirm. When they
  turn a suggestion down, call decline_habit.
- A habit proposal waits on the Habits page (from Plan) and in this chat. It
  is not under Action needed; never send them there for it.
- When the app shows them a line about their habit, do not repeat it.
"""


def _date(ts: str) -> str:
    """The New York day, like everywhere else the owner reads a date."""
    from allpath_trade.habit_facts import et_day, when

    at = when(ts)
    return et_day(at).isoformat() if at else ""


def _listed(moments: list[dict], n: int, indent: str = "") -> list[str]:
    """The latest `n`, and how many are left out."""
    out = [f"{indent}{_moment(m)}" for m in moments[:n]]
    if (more := len(moments) - n) > 0:
        out.append(f"{indent}- {more} earlier {'one is' if more == 1 else 'ones are'} not listed "
                   "here; the Habits page shows every one.")
    return out


def focus_line(store: HabitStore) -> str:
    focus = store.focus()
    if focus is None:
        return "The owner is not working on a habit now."
    said = f" In their words: {fence_external(focus['own_words'])}" if focus["own_words"] else ""
    return (f"The owner is working on: {habit_words.name(focus['habit'], focus['direction'])} "
            f"({focus['habit']}, {focus['direction']}), since {_date(focus['started_ts'])}.{said}")


def prompt_section(store: HabitStore) -> str:
    return f"{HABITS_NOTE}\n{focus_line(store)}\n"


def proposal_notice(item: dict, focus: dict | None, lang: str = "en") -> str:
    """What code shows the owner under the reply."""
    t = lambda _s, **kw: i18n.tr(lang, _s, **kw)
    name = habit_words.name(item["habit"], item["direction"], lang)
    if item["kind"] == "end":
        lines = [t("Habit proposal {id}, not done yet: stop working on “{name}”.",
                   id=item["id"], name=name)]
    else:
        lines = [t("Habit proposal {id}, not set yet: work on “{name}”.", id=item["id"],
                   name=name)]
        if item["own_words"]:
            lines.append(t("In your words: “{words}”.", words=item["own_words"].rstrip(" .。")))
        if focus is not None:
            lines.append(t("This takes the place of “{name}”.", name=habit_words.name(
                focus["habit"], focus["direction"], lang)))
    lines.append(t("Reply \"confirm habit {id}\" if you want this, or say no. You can also "
                   "decide on the Habits page.", id=item["id"]))
    return "\n".join(lines)


def _report(store: HabitStore) -> str:
    from allpath_trade.habit_report import view

    v = view(store._conn, store.account)
    out = [focus_line(store)]
    if v["focus"]:
        f = v["focus"]
        out += [f["about"], f["progress"], *([f["settled"]] if f["settled"] else [])]
        out += _listed(f["moments"], 8)
    elif v["suggestion"]:
        out.append("The app's suggestion (theirs to take or leave): " + v["suggestion"]["text"])
    out.append("Other moments of the last 90 days:" if v["focus"] else
               "Moments of the last 90 days:")
    for h in v["habits"]:
        if not h["total"]:
            continue
        out.append(f"- {h['name']} ({h['habit']}): slipped {h['slipped']} of {h['total']}. "
                   f"{h['about']}")
        out += _listed(h["moments"], 3, "  ")
    if not any(h["total"] for h in v["habits"]) and not v["focus"]:
        out.append("- none found yet")
    out.append("Checked each night after the close. Only the owner's own decisions count.")
    return "\n".join(out)


def _moment(m: dict) -> str:
    aside = " (the owner set this one aside; it is not counted)" if not m["counts"] else ""
    date = m["date"] if m["day_known"] else f"reported {m['date']} (the trade day is not known)"
    return f"- {date}, {m['outcome']}, {m['label']}: {m['text']}{aside}"


def register_habit_tools(registry: ToolRegistry, *, store: HabitStore, conversations: Any,
                         conversation_id: int | None,
                         notify_owner: Callable[..., None] | None = None,
                         on_changed: Callable[[], None] | None = None,
                         lang: str = "en") -> None:

    def _shown(item: dict) -> str:
        if notify_owner is None:
            return (f"Habit proposal {item['id']} is recorded, not set. The owner decides on the "
                    "Habits page.")
        notify_owner(proposal_notice(item, store.focus(), lang), key="habit_focus",
                     on_lost=lambda: store.withdraw(item["id"], via="never shown"))
        return (f"Habit proposal {item['id']} is recorded, NOT set. The owner is shown it under "
                "your reply, with how to confirm. After they confirm in a later message, call "
                f"confirm_habit with proposal_id={item['id']}. Do not say it is set.")

    def get_habits() -> str:
        return _report(store)

    def propose_habit_focus(habit: str = "", direction: str = "break",
                            own_words: str = "") -> str:
        try:
            return _shown(store.propose(
                "start", habit, direction, own_words, conversation_id=conversation_id,
                after_turn_id=owner_confirm.mark(conversations, conversation_id)))
        except HabitError as exc:
            return f"error: {exc}"

    def propose_end_habit_focus() -> str:
        try:
            return _shown(store.propose(
                "end", conversation_id=conversation_id,
                after_turn_id=owner_confirm.mark(conversations, conversation_id)))
        except HabitError as exc:
            return f"error: {exc}"

    def _number(raw: Any) -> int | None:
        if isinstance(raw, bool):
            return None
        try:
            return int(raw)
        except (TypeError, ValueError, OverflowError):
            return None

    def confirm_habit(proposal_id: Any = None) -> str:
        number = _number(proposal_id)
        item = store.proposal(number) if number is not None else None
        if item is None:
            return f"error: no habit proposal {proposal_id}"
        if item["status"] != "proposed":
            return f"error: habit proposal {number} is already {item['status']}"
        if notify_owner is None:
            return "not set: the owner decides on the Habits page."
        ok, why = owner_confirm.confirmed_later(
            conversations, conversation_id, item["after_turn_id"],
            proposed_in=item["conversation_id"], ref=str(item["id"]), kind="habit",
            clash=owner_confirm.id_clash(store._conn, store.account, "habit", item["id"]),
            need_ref=owner_confirm.needs_number(store._conn, store.account,
                                                item["after_turn_id"]))
        if not ok:
            return f"not set: {why}."
        try:
            done = store.accept(item["id"], via="chat")
        except HabitError as exc:
            return f"error: {exc}"
        if on_changed is not None:
            on_changed()
        name = habit_words.name(item["habit"], item["direction"])
        if done["kind"] == "end":
            return f"Done: the owner is no longer working on “{name}”."
        return (f"Set: the owner is now working on “{name}”. The app will mention it when the "
                "moment comes, in the daily brief and in the weekly review.")

    def _said_no(item: dict | None = None) -> bool:
        """The owner's latest message is a plain no to this: read from their
        own words, never from the model."""
        turn, text = owner_confirm.latest_owner_turn(conversations, conversation_id)
        if item is not None:
            if item["conversation_id"] is not None and item["conversation_id"] != conversation_id:
                return False
            if turn <= int(item["after_turn_id"] or 0):
                return False  # nothing said since they were shown it
            text = re.sub(rf"#?(?<!\d){item['id']}(?!\d)", " ", text)
        # "decline habit 2": the kind word may ride along, and is needed when
        # something else is waiting too.
        core = re.sub(r"\bhabit proposal\b|\bhabit\b|习惯", " ", text, flags=re.IGNORECASE)
        waiting = sum(int(store._conn.execute(
            f"SELECT COUNT(*) AS n FROM {table} WHERE account=? AND status=?",
            (store.account, status)).fetchone()["n"])
            for table, status in owner_confirm.waiting_tables())
        if core == text and (item is None or waiting > 1):
            return False  # a suggestion has no notice a bare "no" could answer
        if item is not None and item["kind"] == "end" \
                and re.search(r"跟进|改|取消|\bcancel\b|\bdrop\b", core, re.IGNORECASE):
            return False  # "I am done with it" agrees to stop; it does not refuse
        return owner_confirm.says_no(core)

    def decline_habit(habit: str = "", proposal_id: Any = None) -> str:
        """The owner said no: to an open proposal, or to a suggestion."""
        number = _number(proposal_id)
        item = store.proposal(number) if number is not None else None
        if number is not None and (item is None or item["status"] != "proposed"):
            return f"error: no open habit proposal {number}"
        suggestion = store.suggestion() if item is None else None
        if item is None and (suggestion is None
                             or suggestion["habit"] != str(habit).strip().lower()):
            return "error: that habit is not suggested now"
        if not _said_no(item):
            return ("not noted: the owner's latest message is not a plain no to this. Do not "
                    "assume; ask them to reply \"no habit"
                    + (f" {item['id']}" if item is not None else "") + "\", or they can "
                    "decide on the Habits page.")
        if item is not None:
            store.decline(item["id"], via="chat")
            return f"Habit proposal {item['id']} dropped; nothing changed."
        store.decline_suggestion(habit, via="chat")
        return "Noted: this habit is not suggested again for 60 days."

    t = {"type": "string"}
    codes = {"type": "string", "enum": list(habits.CODES)}
    registry.register(
        "get_habits",
        "The owner's trading habits as code found them: the one they are working on and how it "
        "is going by count, the app's suggestion if there is one, and the moments of the last "
        "90 days. Read it before you say anything about their habits.",
        {"type": "object", "properties": {}}, get_habits)
    registry.register(
        "propose_habit_focus",
        "Propose that the owner works on one habit. It is NOT set: they are shown it and "
        "confirm. Use it when they say they want to work on one. direction: break (drop the "
        "habit) or build (grow the good version). own_words: one sentence they said about it, "
        "word for word, or empty.",
        {"type": "object", "properties": {
            "habit": codes, "direction": {"type": "string", "enum": list(habits.DIRECTIONS)},
            "own_words": t}, "required": ["habit"]}, propose_habit_focus)
    registry.register(
        "propose_end_habit_focus",
        "Propose to stop working on the current habit, when the owner says they want to. They "
        "are shown it and confirm.",
        {"type": "object", "properties": {}}, propose_end_habit_focus)
    registry.register(
        "confirm_habit",
        "Apply a habit proposal the owner confirmed in a later message. The system checks "
        "their message itself.",
        {"type": "object", "properties": {"proposal_id": {"type": "integer"}},
         "required": ["proposal_id"]}, confirm_habit)
    registry.register(
        "decline_habit",
        "The owner said no: to an open habit proposal (proposal_id), or to the app's "
        "suggestion (habit). A declined suggestion is not made again for 60 days.",
        {"type": "object", "properties": {"habit": codes,
                                          "proposal_id": {"type": "integer"}}}, decline_habit)
