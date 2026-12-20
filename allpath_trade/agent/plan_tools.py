"""Chat tools for the owner's long-term plan (PLAN_PROFILE, V2 track D).

Registered only on a chat whose account has the flag on. The agent can read
the plan, PROPOSE an edit, and report the owner's confirmation; whether the
owner really confirmed is decided by `owner_confirm.confirmed_later`, not by
the model. There is no tool that writes the plan directly."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from allpath_trade import owner_confirm
from allpath_trade.agent.tools import ToolRegistry, fence_external
from allpath_trade.plan_profile import CHANGE_KEYS, PlanError, PlanStore, plan_lines

_CHANGES_HELP = (
    "An object with any of: horizon (text), horizon_years (number), goals (full list) or "
    "add_goals / remove_goals (lists), max_position_weight (e.g. \"10%\"), position_limits "
    "({\"NVDA\": \"15%\"}; null removes), themes ({\"ai\": [\"NVDA\", \"MSFT\"]}; null removes), "
    "theme_limits ({\"ai\": \"30%\"}), target_allocation ({\"cash\": \"10%\", \"ai\": \"40%\"}), "
    "cash_floor_weight (\"5%\") or cash_floor_value (\"5000\"), max_loss (their words), "
    "max_loss_pct (\"20%\"), involvement (hands_on | balanced | hands_off), involvement_note, "
    "add_rules (list of {kind, text, days?, count?, loss_pct?} with kind one of "
    "no_add_to_loser, rebuy_wait_days, max_buys_per_week, text), remove_rules (list of rule "
    "ids). Use the owner's own words for every text.")


def register_plan_tools(registry: ToolRegistry, *, plans: PlanStore, conversations: Any,
                        conversation_id: int | None,
                        on_changed: Callable[[], None] | None = None,
                        on_edits_changed: Callable[[], None] | None = None,
                        broker: Any = None, data: Any = None, conn: Any = None,
                        notify_owner: Callable[..., None] | None = None,
                        lang: str = "en", queue: Any = None, limits: Any = None,
                        strategies: Any = None, first_run: bool = False) -> None:
    # `notify_owner` (ChatService.notices.add): code shows the owner the
    # exact changes of an edit at the end of the reply. Without it nothing
    # can be confirmed in chat (the Plan page button still works).

    # `first_run`: the first conversation (onboarding.interview_active) is
    # on. An edit proposed then is stored with the plain reason the owner
    # reads ("From your answers in our first conversation."), whatever the
    # model wrote; real-model walk 5 got "New user's first plan setup,
    # answered via onboarding Q&A." on the Plan page.

    # `on_edits_changed`: an edit was proposed or dropped in this turn; the
    # chat prompt's plan status (plan_profile.status_line) is rebuilt after
    # the turn. `on_changed`: the plan itself was saved.
    def _edits_changed() -> None:
        if on_edits_changed is not None:
            try:
                on_edits_changed()
            except Exception:  # noqa: BLE001 — the edit is recorded either way
                pass

    def _current() -> str:
        profile = plans.get()
        if profile is None or profile.is_empty():
            return "The owner has not written a plan yet."
        return "The plan as saved now:\n" + fence_external("\n".join(plan_lines(profile)))

    def get_plan() -> str:
        text = _current()
        open_edits = plans.edits("proposed")
        if open_edits:
            text += "\nEdits waiting for the owner's confirmation: " + "; ".join(
                f"#{e['id']} ({'; '.join(e['summary'][:3])})" for e in open_edits)
        return text

    def propose_plan_edit(changes: Any = None, reason: str = "") -> str:
        try:
            if first_run:
                from allpath_trade.plan_profile import FIRST_RUN_REASON

                reason = FIRST_RUN_REASON
            edit = plans.propose_edit(
                changes, reason=reason or "", source="chat",
                conversation_id=conversation_id,
                after_turn_id=owner_confirm.mark(conversations, conversation_id))
        except PlanError as exc:
            return f"error: {exc}"
        _edits_changed()
        lines = "\n".join(f"- {line}" for line in edit["summary"])
        if notify_owner is not None:
            # One key: an edit that replaces another replaces its notice too.
            notify_owner(plan_edit_notice(edit, lang), key="plan_edit",
                         on_lost=lambda: plans.decline_edit(edit["id"], via="never shown"))
        return (f"Plan edit #{edit['id']} is recorded but NOT saved. It would change:\n{lines}\n"
                "The owner is shown exactly these lines under your reply, with how to "
                "confirm. Say in a sentence why you propose it; do not restate it differently "
                "and do not say the plan was updated. Only after they confirm in a later "
                f"message, call confirm_plan_edit with edit_id={edit['id']}. They can also "
                "accept or decline it on the Plan page.")

    def confirm_plan_edit(edit_id: Any = None) -> str:
        if isinstance(edit_id, bool):
            return "error: edit_id must be a number"
        try:
            plans.expire_stale()
            edit = plans.get_edit(int(edit_id))
        except (TypeError, ValueError, OverflowError):
            return "error: edit_id must be a number"
        if edit is None:
            return f"error: no plan edit #{edit_id}"
        if edit["status"] != "proposed":
            return f"error: plan edit #{edit_id} is already {edit['status']}"
        if notify_owner is None:
            return "not saved: the owner confirms this on the Plan page."
        if edit["after_turn_id"] is None:
            # Proposed outside chat (the import): the owner has not been
            # shown it in this conversation yet. Show it first.
            plans.stamp_edit(edit["id"], owner_confirm.mark(conversations, conversation_id),
                             conversation_id)
            notify_owner(plan_edit_notice(edit, lang), key="plan_edit",
                         on_lost=lambda: plans.unstamp_edit(edit["id"]))
            return (f"not saved: the owner has not seen plan edit #{edit['id']} in chat yet. "
                    "It is shown to them under your reply now; call this again after they "
                    "confirm in a later message.")
        ok, why = owner_confirm.confirmed_later(
            conversations, conversation_id, edit["after_turn_id"],
            proposed_in=edit["conversation_id"], ref=str(edit["id"]),
            kind="plan",
                clash=owner_confirm.id_clash(plans._conn, plans.account, "plan", edit["id"]),  # noqa: SLF001
                need_ref=owner_confirm.needs_number(
                plans._conn, plans.account, edit["after_turn_id"]))  # noqa: SLF001
        if not ok:
            return f"not saved: {why}."
        try:
            _profile, lines = plans.accept_edit(edit["id"], via="chat")
        except PlanError as exc:
            return f"error: {exc}"
        if on_changed is not None:
            try:
                on_changed()
            except Exception:  # noqa: BLE001 — the plan is saved either way
                pass
        return (f"Saved: plan edit #{edit['id']} is now part of the owner's plan ("
                + "; ".join(lines) + f").\n{_current()}\nThis is newer than the plan in your "
                "system prompt; use this one.")

    def decline_plan_edit(edit_id: Any = None) -> str:
        if isinstance(edit_id, bool):
            return "error: edit_id must be a number"
        try:
            done = plans.decline_edit(int(edit_id), via="chat")
        except (TypeError, ValueError):
            return "error: edit_id must be a number"
        if done:
            _edits_changed()
        return (f"Plan edit #{edit_id} dropped; the plan is unchanged." if done
                else f"error: no open plan edit #{edit_id}")

    def plan_size(ticker: str = "") -> str:
        from allpath_trade import plan_check

        symbol = str(ticker or "").strip().upper()
        if not symbol:
            return "error: ticker is required"
        profile = plans.get()
        # Buys already waiting count, as they do in the plan check of the
        # order this size is for (plan_check.check_order).
        waiting = plan_check.waiting_buys(queue, data=data) if queue is not None else None
        size = plan_check.allowed_size(profile, broker=broker, data=data, ticker=symbol,
                                       waiting=waiting)
        # `limits` (the account's safety limits, RiskLimits): the size
        # reported is then the smaller of the plan and those limits.
        safety = (plan_check.safety_rooms(limits, broker=broker, ticker=symbol)
                  if limits is not None else None)
        text = plan_check.size_text(size, profile, conn=conn, account=plans.account,
                                    broker=broker, safety=safety)
        # A strategy (active, or a draft waiting) that can buy this ticker
        # too: said from code, so the agent need not remember it.
        also = plan_check.strategy_buys(symbol, strategies=strategies, queue=queue)
        return f"{text}\n{also}" if also else text

    t = "string"
    if broker is not None:
        registry.register(
            "plan_size",
            "How much more of a ticker the owner's own plan allows right now, and which "
            "limit decides it (per-name limit, theme limit, cash floor), computed from the "
            "live account. Call it whenever the owner asks to buy or add, and tell them the "
            "size and the reason. When they already named a size, propose the order in the "
            "same turn without asking again.",
            {"type": "object", "properties": {"ticker": {"type": t}}, "required": ["ticker"]},
            plan_size)
    registry.register(
        "get_plan",
        "Read the owner's long-term plan as saved now (horizon, goals, size limits, cash "
        "floor, the loss they can stand, their own rules) and any edit waiting for their "
        "confirmation.",
        {"type": "object", "properties": {}}, get_plan)
    registry.register(
        "propose_plan_edit",
        "Propose a change to the owner's long-term plan. This never saves anything: it "
        "records the edit and returns exactly what would change, for you to show the owner. "
        "It is saved only when they confirm. " + _CHANGES_HELP,
        {"type": "object", "properties": {
            "changes": {"type": "object",
                        "description": "Fields to change: " + ", ".join(CHANGE_KEYS)},
            "reason": {"type": t, "description": "Why, in one line (what the owner said)."}},
         "required": ["changes"]},
        propose_plan_edit)
    registry.register(
        "confirm_plan_edit",
        "Save a plan edit the owner has confirmed. Call it only after the owner, shown the "
        "exact changes, said yes in a later message. The system checks their message itself "
        "and refuses if they have not confirmed.",
        {"type": "object", "properties": {"edit_id": {"type": "integer"}},
         "required": ["edit_id"]},
        confirm_plan_edit)
    registry.register(
        "decline_plan_edit",
        "Drop a plan edit the owner declined. The plan stays as it is.",
        {"type": "object", "properties": {"edit_id": {"type": "integer"}},
         "required": ["edit_id"]},
        decline_plan_edit)


from allpath_trade import i18n as _i18n  # noqa: E402

_i18n.register({
    "Proposed change to your plan (plan edit {id}) — not saved yet:":
        "对你的计划的修改提议（计划修改 {id}）——尚未保存：",
    "Reply \"confirm\" to save it, or say no. You can also decide on the Plan page.":
        "回复“确认”即可保存，或者直接说不要。也可以在 Plan 页面上决定。",
    "Reply \"confirm {id}\" to save it, or say no. You can also decide on the Plan page.":
        "回复“确认 {id}”即可保存，或者直接说不要。也可以在 Plan 页面上决定。",
})


def plan_edit_notice(edit: dict, lang: str = "en", *, numbered: bool = True) -> str:
    """What code shows the owner for one proposed edit: its own summary
    lines, verbatim, and how to confirm."""
    head = _i18n.tr(lang, "Proposed change to your plan (plan edit {id}) — not saved yet:",
                    id=edit["id"])
    how = (_i18n.tr(lang, "Reply \"confirm {id}\" to save it, or say no. You can also decide "
                          "on the Plan page.", id=edit["id"]) if numbered else
           _i18n.tr(lang, "Reply \"confirm\" to save it, or say no. You can also decide on "
                          "the Plan page."))
    return "\n".join([head, *(f"• {line}" for line in edit["summary"]), how])
