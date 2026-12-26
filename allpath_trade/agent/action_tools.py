from __future__ import annotations

import contextlib
import difflib
import sys
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

import yaml
from pydantic import ValidationError

from allpath_trade import card_brief as _brief
from allpath_trade import compact_cards, i18n
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.broker.base import OrderIntent, OrderSide
from allpath_trade.execution import ExecutionError, Executor
from allpath_trade.notify import events
from allpath_trade.notify.base import Notifier
from allpath_trade.notify.dispatch import notify_review_queued
from allpath_trade.regime import follow_regime
from allpath_trade.store.accounts import DEFAULT_ACCOUNT
from allpath_trade.store.app_state import AppState
from allpath_trade.store.reviews import ReviewQueue
from allpath_trade.strategy.loader import (
    StrategyValidationError,
    atomic_write_text,
    is_valid_strategy_id,
    parse_strategy_text,
)
from allpath_trade.strategy.store import StrategyStore

# Import-time only: the agent package must not depend on the web package at
# runtime (wrong dependency direction — the terminal CLI's tool layer would
# drag in the web subpackage). A Protocol would decouple this fully, but the
# annotation is the only use, and the test's duck-typed Sink shows a
# structural type isn't needed here yet — TYPE_CHECKING is the smaller fix.
if TYPE_CHECKING:
    from allpath_trade.named_stock import StockCheck
    from allpath_trade.web.order_sink import QueueingOrderSink


def register_action_tools(registry: ToolRegistry, *, strategies: StrategyStore,
                          executor: Executor,
                          confirm: Callable[[str], bool],
                          order_sink: QueueingOrderSink | None = None,
                          queue: ReviewQueue | None = None,
                          conversation_id: int | None = None,
                          notifier: Notifier | None = None,
                          web_base_url: str = "",
                          app_state: AppState | None = None,
                          telegram_bot_token: str = "",
                          account: str = DEFAULT_ACCOUNT,
                          card_brief: bool = False,
                          conversations: object = None,
                          notify_owner: Callable[..., None] | None = None,
                          guard_queue: ReviewQueue | None = None,
                          stock_check: StockCheck | None = None) -> None:
    # `stock_check` (allpath_trade/named_stock.py): web/Telegram chat only.
    # A stock the owner did not name is refused, and the agent asks.
    # `card_brief` (CARD_REASON_BRIEF on for this account, see
    # allpath_trade/card_brief.py): draft_strategy and propose_order take
    # optional `brief_*` arguments, written in the same tool call as the
    # reason, checked against it and stored on the queued review. Off (the
    # default) leaves both tool schemas and every card as they were; the
    # arguments are then ignored even if a model sends them.

    # IMPULSE_GUARD: only in web/Telegram chat (an order sink), and only when
    # app.py turned it on for the sink's account (`ReviewQueue.impulse_guard`).
    # `guard_queue` (the terminal `allpath-trade chat`, which has no order
    # sink): the account's queue, so the same pause applies before its
    # blocking confirm() when the flag is on for that account.
    guard_q = getattr(order_sink, "queue", None) if order_sink is not None else guard_queue
    guard_on = getattr(guard_q, "impulse_guard", False) is True
    guard_from = order_sink if order_sink is not None else executor
    guard_broker = getattr(guard_from, "broker", None)
    guard_data = getattr(guard_from, "data", None)

    def _checked_brief(why, risk, plan, sources: list[str]) -> _brief.Checked | None:
        if not card_brief:
            return None
        return _brief.from_tool_args(why, risk, plan, sources=sources, origin="chat")

    def _notify_chat_draft_queued(doc, review_id, *, is_new: bool,
                                  brief: dict | None = None, old_text: str = "",
                                  new_text: str = "", reason: str = "") -> None:
        # Spec §④/降级: a notification failure must never affect queueing --
        # the row above is already committed by the time this runs, so the
        # whole thing is best-effort and swallows everything.
        #
        # Important 1: deliberately NOT gated on `doc.notify_email` -- that
        # field is a per-strategy preference written by the PROPOSER (the
        # LLM) into the very draft this call is about. A chat draft is
        # user-initiated -- the user is mid-conversation right now -- so
        # this notification is the loud confirmation channel that a draft
        # is sitting there awaiting approval; the whole point is that it
        # must never be silenceable by the proposal itself. Gating on
        # `notify_email` let an injected `authorization: auto` +
        # `notify_email: false` draft queue with ZERO human-visible signal.
        # Reflection's own notify path (sentinel.py) is untouched -- this
        # only covers chat-sourced drafts.
        # `queue is not None` here whenever this callback can even fire (it's
        # only invoked from the web-mode branch below, which requires
        # `queue` in the first place) -- notify_review_queued still needs it
        # explicitly since it reads the row back for the Telegram nonce.
        if notifier is None and not telegram_bot_token:
            return
        try:
            action = (f"create new strategy '{doc.id}'" if is_new
                      else f"revise strategy '{doc.id}' to v{doc.version}")
            approve_url = events.approve_link(web_base_url, review_id)
            compact_kwargs: dict = {}
            if compact_cards.enabled(queue):
                # COMPACT_CARDS on for this account: a list of what changes
                # (computed from the two texts) and a dry run of what
                # approving would do now, instead of the bare action line.
                dry_run = getattr(queue, "revision_effect", None)
                compact_kwargs = {"compact": {
                    "old_yaml": old_text, "new_yaml": new_text, "is_new": is_new,
                    "rationale": reason, "web_base_url": web_base_url,
                    "effect": dry_run(new_text, doc.id) if dry_run else ""}}
                from allpath_trade import decision_cards

                if decision_cards.enabled(queue):  # DECISION_CARDS
                    compact_kwargs["compact"]["decision"] = (
                        decision_cards.revision_decision(queue, queue.get(review_id)))
            if stock_check is not None:
                from allpath_trade import card_notes

                compact_kwargs["notes"] = card_notes.draft_lines(
                    doc.position.ticker, account, queue, new_text, doc.id,
                    effect_shown=bool(compact_kwargs), lang=i18n.of(queue))
            subject, body = events.review_queued(
                account=account, review_id=review_id, ticker=doc.position.ticker,
                action=action, strategy_id=doc.id, approve_url=approve_url,
                kind="strategy_revision", brief=brief, **compact_kwargs,
                **i18n.lang_kw(queue))
            notify_review_queued(
                queue=queue, notifier=notifier, app_state=app_state,
                telegram_bot_token=telegram_bot_token, review_id=review_id,
                subject=subject, body=body, account=account)
        except Exception as exc:  # noqa: BLE001 — see docstring above
            print(f"[action_tools] chat draft notification failed: {exc}",
                  file=sys.stderr)

    def _record_understood(rid: int, ticker: str) -> None:
        # For the card (allpath_trade/card_notes.py): what the owner wrote,
        # and the price then, since a draft can wait for days. Display only.
        try:
            extra: dict = {"asked": stock_check.asked()}
            data = getattr(order_sink, "data", None)
            if data is not None:
                with contextlib.suppress(Exception):
                    extra["price_then"] = str(data.get_quote(ticker).price)
            queue.merge_snapshot(rid, extra)
        except Exception as exc:  # noqa: BLE001 — the draft is already queued
            print(f"[action_tools] card note not stored for #{rid}: {exc}", file=sys.stderr)

    def draft_strategy(strategy_id: str, yaml_text: str, reason: str,
                       brief_why: str | None = None, brief_risk: str | None = None,
                       brief_plan: str | None = None) -> str:
        if not is_valid_strategy_id(strategy_id):
            return f"error: invalid strategy id {strategy_id!r}"
        try:
            doc = parse_strategy_text(strategy_id, yaml_text, authoring=True)
        except StrategyValidationError as exc:
            return f"error: {'; '.join(exc.errors)}"
        if stock_check is not None and (unclear := stock_check.refusal(doc.position.ticker)):
            return unclear
        path = strategies.directory / f"{strategy_id}.yaml"
        is_new = not path.exists()
        old_text = "" if is_new else path.read_text()
        if old_text:
            try:
                current = parse_strategy_text(strategy_id, old_text)
                if doc.version <= current.version:
                    doc = doc.model_copy(update={"version": current.version + 1})
            except StrategyValidationError:
                pass  # unreadable current file: keep drafted version
        # Minor 1: floor at draft time, same silent-bump design as the
        # current-version bump above. Without this, a new-strategy draft
        # (is_new -- no `old_text` to bump against) or a repair draft
        # against an unreadable current file (the `except` above, which
        # deliberately keeps the drafted version rather than guessing) can
        # carry `version: 0` (or an omitted/negative one) straight into
        # `new_text` below. The applier's own gate (strategy/apply.py) then
        # rejects every approval attempt with "version must be a positive
        # integer" -- the row queues, can never be approved, and bounces
        # back to pending forever with no way for the user to fix it short
        # of re-drafting from scratch.
        if doc.version < 1:
            doc = doc.model_copy(update={"version": 1})
        # The version written into `new_text` below is the FINAL one (after
        # the bump/floor above) in both modes, so a queued diff shows what
        # will actually land if approved, not what was originally typed.
        new_text = yaml.safe_dump(doc.model_dump(mode="json"), sort_keys=False,
                                  allow_unicode=True)
        diff = "".join(difflib.unified_diff(
            old_text.splitlines(keepends=True), new_text.splitlines(keepends=True),
            fromfile=f"{strategy_id}.yaml (current)",
            tofile=f"{strategy_id}.yaml (proposed)"))
        if queue is not None:
            # Web/Telegram mode: queue the draft as a strategy_revision
            # proposal (spec 2026-08-12-chat-strategy-proposals-design.md)
            # instead of blocking on confirm() (web mode's confirm is always
            # `lambda _: False`). `queue` being explicitly injected -- rather
            # than reusing propose_order's `order_sink is not None` -- is
            # the mode discriminator here: draft_strategy and propose_order
            # are independent tools with independent web-mode wiring, and an
            # explicit kwarg says so at the call site instead of relying on
            # a sibling tool's parameter as an implicit signal.
            try:
                # Important 2: ADD before SUPERSEDE, not the reverse. The
                # old ordering committed the supersede first, so an
                # `add_strategy_revision` failure right after it left the
                # prior draft marked superseded ("replaced by a newer chat
                # draft") while Pending held nothing new -- a false audit
                # note and a lost draft. Adding first means a failure here
                # (the except below) never reaches supersede at all, so the
                # prior draft stays exactly as it was. `exclude_id=rid`
                # keeps the row just inserted (same strategy_id, same
                # source='chat', already status='pending') from matching
                # supersede's own WHERE clause and superseding itself; the
                # note now names the real replacing id instead of a static
                # string (closes the spec §③ resolution_note-names-new-id
                # gap).
                rid = queue.add_strategy_revision(
                    strategy_id=strategy_id, ticker=doc.position.ticker,
                    old_yaml=old_text, new_yaml=new_text, diff=diff,
                    rationale=reason, conversation_id=conversation_id,
                    source="chat", is_new=is_new)
                superseded = queue.supersede_pending_chat_revision(
                    strategy_id, note=f"replaced by #{rid}", exclude_id=rid)
            except Exception as exc:  # noqa: BLE001 — spec 降级: a queue
                # failure must return an error string, not lose the drafted
                # YAML (it's still right there in the conversation).
                return f"error: could not queue draft: {exc}"
            if stock_check is not None:
                _record_understood(int(rid), doc.position.ticker)
            plan_line = ""
            if order_sink is not None:
                from allpath_trade import plan_check

                if plan_check.enabled(queue):  # PLAN_PROFILE (V2 track D)
                    plan_line = plan_check.line(plan_check.record_revision(
                        queue, int(rid), broker=order_sink.broker, strategy_id=strategy_id,
                        old_yaml=old_text, new_yaml=new_text, is_new=is_new))
            checked = _checked_brief(brief_why, brief_risk, brief_plan,
                                     [reason, old_text, new_text, doc.position.ticker])
            brief = None
            if checked is not None and (checked.brief or checked.drop):
                brief = _brief.store(queue, int(rid), checked, log="action_tools")
            _notify_chat_draft_queued(doc, rid, is_new=is_new, brief=brief,
                                      old_text=old_text, new_text=new_text, reason=reason)
            from allpath_trade import owner_status

            if owner_status.advisor_words(queue):
                # PLAN_PROFILE / IMPULSE_GUARD: the UI's words (real-model
                # walk 6 called it "card 1" and "Pending"). Flags off: as before.
                msg = (f"Queued as strategy draft {rid}; it waits under Action needed "
                       "for the owner's approval. Approving it only saves it as a draft; "
                       "its rules do nothing until it is turned on from its strategy page.")
                if superseded is not None:
                    msg += f" It replaces strategy draft {superseded}."
            else:
                msg = (f"Draft queued for your approval as #{rid} — open Pending "
                       "(or tap the link in the notification). It will not "
                       "take effect until you approve it.")
                if superseded is not None:
                    msg += f" (replaced draft #{superseded})"
            if plan_line:
                msg += f"\n{plan_line}\nTell the owner this plan check in one line."
            if stock_check is not None:
                msg += (f"\nStart your reply by saying you understood this as "
                        f"{doc.position.ticker}, in their {account.capitalize()} account.")
            return msg
        if not confirm(f"Save strategy '{strategy_id}' v{doc.version}?"
                       f" Reason: {reason}\n{diff or new_text}"):
            return "user declined"
        atomic_write_text(path, new_text)
        strategies.snapshot_version(doc, reason)
        # Regime follow (final review I1): this terminal path writes the
        # YAML directly instead of going through the review applier, so it
        # applies the same demote-only correction itself -- an
        # `authorization: auto` paper draft saved in a human month lands as
        # confirm. No-op with no regime set, on shadow, or for notify.
        if follow_regime(strategies, strategy_id):
            return (f"saved {strategy_id} v{doc.version} (authorization set to "
                    "confirm: the paper regime is human)")
        return f"saved {strategy_id} v{doc.version}"

    def _paused_already(intent: OrderIntent) -> bool:
        """An order waiting for the owner's second yes (IMPULSE_GUARD): its
        stock was settled when it was paused."""
        if not guard_on:
            return False
        from allpath_trade import impulse_guard

        return impulse_guard.CooloffStore(guard_q._conn, guard_q._account).open_for(
            intent.ticker, intent.side.value, intent.qty, intent.notional) is not None

    def propose_order(ticker: str, side: str, reason: str,
                      qty: str | None = None, notional: str | None = None,
                      brief_why: str | None = None, brief_risk: str | None = None,
                      brief_plan: str | None = None,
                      plan_confirmed: bool | None = None) -> str:
        try:
            intent = OrderIntent(
                ticker=ticker, side=OrderSide(side.lower()),
                qty=Decimal(str(qty)) if qty is not None else None,
                notional=Decimal(str(notional)) if notional is not None else None,
                reason=reason)
        except (ValidationError, ValueError, InvalidOperation) as exc:
            return f"error: invalid order: {exc}"
        del plan_confirmed  # track B's model-set confirmation: no longer read
        if stock_check is not None and not _paused_already(intent):
            unclear = stock_check.refusal(intent.ticker)
            if unclear:
                return unclear
        confirmed_cooloff = None
        if guard_on:
            # IMPULSE_GUARD (allpath_trade/impulse_guard.py): a trade against
            # the owner's own plan is recorded as a cooling-off, not queued.
            # It is queued once the owner has said yes in a LATER message --
            # checked here against the stored turns, never taken from a tool
            # argument.
            from allpath_trade import impulse_guard, owner_confirm

            cooloffs = impulse_guard.CooloffStore(
                guard_q._conn, guard_q._account)
            waiting = cooloffs.open_for(intent.ticker, intent.side.value, intent.qty,
                                        intent.notional)
            if waiting is not None:
                ok, said = owner_confirm.confirmed_later(
                    conversations, conversation_id, waiting["after_turn_id"],
                    proposed_in=waiting["conversation_id"], ref=str(waiting["id"]),
                    kind="order",
                clash=owner_confirm.id_clash(guard_q._conn, guard_q._account, "order", waiting["id"]),
                need_ref=owner_confirm.needs_number(
                        guard_q._conn, guard_q._account,
                        waiting["after_turn_id"]))
                if notify_owner is None:
                    ok, said = False, "the owner confirms this on the Plan page"
                if not ok:
                    return impulse_guard.still_waiting(waiting["conflicts"], waiting["id"], said)
                confirmed_cooloff = impulse_guard.stamp(waiting, via="chat")
                confirm_text = said
            else:
                found, _check = impulse_guard.find_conflicts(
                    queue=guard_q, strategies=strategies, broker=guard_broker,
                    data=guard_data, ticker=intent.ticker, side=intent.side.value,
                    qty=intent.qty, notional=intent.notional)
                if found:
                    # The safety limits would stop it even after a yes: say
                    # so up front (display and advice only; the gate decides).
                    safety: list[str] = []
                    if order_sink is not None and getattr(order_sink, "gate", None) is not None:
                        from allpath_trade import safety_words

                        safety = safety_words.preview(
                            order_sink.gate, broker=order_sink.broker, data=order_sink.data,
                            journal=order_sink.journal, ticker=intent.ticker,
                            side=intent.side.value, qty=intent.qty, notional=intent.notional)
                    record = cooloffs.create(
                        ticker=intent.ticker, side=intent.side.value, qty=intent.qty,
                        notional=intent.notional, reason=reason, conflicts=found,
                        conversation_id=conversation_id,
                        after_turn_id=owner_confirm.mark(conversations, conversation_id))
                    if notify_owner is not None:
                        # Keyed by ticker and side: a request that replaces
                        # another replaces its notice too.
                        def _lost() -> None:
                            cooloffs.drop(record["id"], via="never shown")
                            if getattr(guard_q, "habits", False) is True:
                                from allpath_trade import habit_watch

                                habit_watch.unsaid(guard_q, intent.ticker, intent.side.value)

                        notify_owner(
                            impulse_guard.notice(record, i18n.of(guard_q), safety=safety),
                            key=f"cooloff:{intent.ticker}:{intent.side.value}",
                            on_lost=_lost)
                    refused = impulse_guard.refusal(found, record["id"], safety=safety)
                    from allpath_trade import plan_check

                    if plan_check.enabled(guard_q) and intent.side.value == "buy":
                        # PLAN_PROFILE: a strategy that can buy this too.
                        also = plan_check.strategy_buys(intent.ticker, strategies=strategies,
                                                        queue=guard_q)
                        refused = f"{refused}\n{also}" if also else refused
                    return refused
        if order_sink is not None:
            # Web chat: no blocking confirm() here — queue it and return, the
            # user resolves it with a button. The terminal path below is
            # untouched and still used when order_sink is not injected.
            checked = _checked_brief(
                brief_why, brief_risk, brief_plan,
                [reason, intent.ticker, str(intent.qty or ""), str(intent.notional or "")])
            if confirmed_cooloff is not None:
                brief_args = ((checked.brief, checked.drop) if checked is not None
                              and (checked.brief or checked.drop) else ())
                # Claim, then queue (impulse_guard.CooloffStore.propose_confirmed):
                # a confirm on the Plan page at the same moment makes one card,
                # not two, and a failed queue leaves the pause open.
                claimed, result, rid = cooloffs.propose_confirmed(
                    confirmed_cooloff["id"], order_sink,
                    lambda: order_sink.propose(intent, *brief_args, cooloff=confirmed_cooloff),
                    via="chat", text=confirm_text)
                if not claimed:
                    return (f"not queued again: paused order {confirmed_cooloff['id']} was "
                            "already confirmed or dropped elsewhere (for example on the Plan "
                            "page). Do not propose it again; check Pending for its card.")
                if rid is None:
                    return (f"not queued: {result}\nPaused order {confirmed_cooloff['id']} "
                            "is still open. Tell the owner plainly why it was not queued; "
                            "they can confirm it again later.")
                return (f"{result}\nThe owner confirmed this after the pause; the card says "
                        "so. They still approve or reject it on the card.")
            if checked is not None and (checked.brief or checked.drop):
                return order_sink.propose(intent, checked.brief, checked.drop)
            return order_sink.propose(intent)
        size = f"qty {intent.qty}" if intent.qty else f"${intent.notional}"
        if confirmed_cooloff is not None:  # noqa: SIM102
            # Terminal chat with IMPULSE_GUARD: the owner confirmed the pause
            # in a later message; claim it, then still ask before placing.
            if not cooloffs.confirm(confirmed_cooloff["id"], via="chat", text=confirm_text):
                return (f"not placed: paused order {confirmed_cooloff['id']} was already "
                        "confirmed or dropped elsewhere (for example on the Plan page).")
        submitted = False
        try:
            if not confirm(f"Submit order: {intent.side.value} {size} "
                           f"{intent.ticker}? Reason: {reason}"):
                return "user declined"
            try:
                # The user confirmed this exact order just above (TDSC F2).
                result = executor.execute(intent, human_approved=True)
            except ExecutionError as exc:
                return f"execution error: {exc}"
            submitted = bool(result.submitted)
            if submitted:
                oid = result.order.id if result.order else ""
                if account == "shadow":
                    return (f"recorded order {oid} in the shadow ledger — the user must "
                            "place it in their brokerage themselves").strip()
                return f"submitted order {oid}".strip()
            return "rejected by risk gate: " + "; ".join(result.decision.reasons)
        finally:
            # A claimed pause whose order was not submitted (declined, an
            # execution error, a risk-gate refusal, or anything raised) is
            # opened again, so the owner can still confirm it later.
            if confirmed_cooloff is not None and not submitted:
                cooloffs.reopen(confirmed_cooloff["id"])

    t = "string"
    brief_properties = dict(_brief.TOOL_PROPERTIES) if card_brief else {}
    registry.register(
        "draft_strategy",
        "Draft or revise a strategy YAML -- including a brand-new strategy, "
        "not just changes to an existing one. In web/Telegram chat this "
        "queues the draft as a proposal for the user's approval on the "
        "Pending page and does not save anything by itself; in a terminal "
        "session the user confirms inline before it's saved. A version "
        "snapshot is recorded once the draft is approved (or saved, in a "
        "terminal). Optional fields `horizon` (long/medium/swing) and "
        "`bias` (bullish/bearish/neutral) drive the strategies page's "
        "at-a-glance chips -- include them when the thesis makes the time "
        "horizon and market direction clear, but leave them out rather "
        "than guessing when it doesn't. Rules may use the option actions "
        "(buy_call/buy_put/close_options) only when options trading is "
        "enabled -- see the system prompt's Option actions section for the "
        "grammar, defaults, and the authorization: auto + type: hard "
        "restriction.",
        {"type": "object", "properties": {
            "strategy_id": {"type": t}, "yaml_text": {"type": t},
            "reason": {"type": t}, **brief_properties},
         "required": ["strategy_id", "yaml_text", "reason"]},
        draft_strategy)
    guard_properties: dict = {}
    order_description = ("Propose a market order (buy/sell). The user must confirm; "
                         "the order then passes the deterministic risk gate.")
    if guard_on:
        from allpath_trade import impulse_guard

        order_description += impulse_guard.GUIDANCE
    registry.register(
        "propose_order",
        order_description,
        {"type": "object", "properties": {
            "ticker": {"type": t}, "side": {"type": t, "enum": ["buy", "sell"]},
            "qty": {"type": t}, "notional": {"type": t}, "reason": {"type": t},
            **brief_properties, **guard_properties},
         "required": ["ticker", "side", "reason"]},
        propose_order)
