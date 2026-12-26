from __future__ import annotations

import sys
from datetime import UTC, datetime
from decimal import Decimal

from allpath_trade import compact_cards, i18n
from allpath_trade.broker.base import Broker, OrderIntent
from allpath_trade.data.base import DataSource
from allpath_trade.notify import events
from allpath_trade.notify.base import Notifier
from allpath_trade.notify.dispatch import notify_review_queued
from allpath_trade.risk.gate import RiskGate
from allpath_trade.store.accounts import DEFAULT_ACCOUNT, is_valid_account
from allpath_trade.store.app_state import AppState
from allpath_trade.store.journal import TradeJournal
from allpath_trade.store.reviews import ReviewQueue


class QueueingOrderSink:
    """Turns an agent's order proposal into a pending review.

    The web chat cannot block on a y/N prompt, and it must never reach the
    executor itself. Queueing keeps one approval path — the same one the
    sentinel uses — so a proposal survives a closed tab or a restart, and the
    risk gate stays the single chokepoint before the broker."""

    def __init__(self, queue: ReviewQueue, gate: RiskGate, broker: Broker,
                 data: DataSource, journal: TradeJournal,
                 conversation_id: int | None = None,
                 notifier: Notifier | None = None,
                 app_state: AppState | None = None,
                 telegram_bot_token: str = "", web_base_url: str = "",
                 account: str = DEFAULT_ACCOUNT, strategies: object = None) -> None:
        if not is_valid_account(account):
            raise ValueError(f"invalid account: {account!r}")
        self.queue = queue
        self.gate = gate
        self.broker = broker
        self.data = data
        self.journal = journal
        self.conversation_id = conversation_id
        # shadow-dual-active T7: which account this chat's order proposals
        # belong to -- threaded into events.review_queued for the
        # `[Paper]`/`[Shadow]` subject prefix and, for shadow, the
        # "if approved, you'll place it yourself" clause.
        self.account = account
        # Notification wiring (all optional, default off/None): a chat order
        # proposal now goes through the same shared notify_review_queued
        # choke point (notify/dispatch.py) as sentinel.py's soft-rule
        # triggers and action_tools.py's chat strategy drafts, so it reaches
        # email/ntfy (when a notifier is configured) and the paired
        # Telegram chat with Approve/Reject buttons (when paired) --
        # neither existed for this call site before. Every caller that
        # doesn't pass these (every existing test) gets the exact same
        # "no notification at all" behavior as before this feature existed.
        self.notifier = notifier
        self.app_state = app_state
        self.telegram_bot_token = telegram_bot_token
        self.web_base_url = web_base_url
        # V2 track D: the account's strategies, for the decision-card context
        # of a chat order (thesis, target). Only read where DECISION_CARDS is
        # on for the queue's account; None just leaves those lines out.
        self.strategies = strategies
        self.last_review_id: int | None = None

    def propose(self, intent: OrderIntent, brief: dict | None = None,
                brief_drop: dict | None = None, cooloff: dict | None = None) -> str:
        """`brief` is an already-accepted decision brief
        (allpath_trade/card_brief.py), or None: stored on the review and
        shown on its card. `brief_drop` is what its check dropped, kept on
        the review as evidence. Both None leaves everything as it was.
        `cooloff` (IMPULSE_GUARD, allpath_trade/impulse_guard.py) is the
        cooling-off the owner confirmed for this order; it is stamped on the
        review so the card can say so."""
        preview = self._preview(intent)
        review_id = self.queue.add(
            strategy_id="", rule_id="", ticker=intent.ticker,
            rule_type="chat", condition="proposed in conversation",
            action=intent.reason,
            snapshot={"proposed_ts": datetime.now(UTC).isoformat(),
                      **({"cooloff": cooloff} if cooloff else {})},
            intent=intent, source="chat",
            conversation_id=self.conversation_id, risk_preview=preview)
        self.last_review_id = int(review_id)
        from allpath_trade import plan_check

        plan_line = also = ""
        if plan_check.enabled(self.queue):  # PLAN_PROFILE (V2 track D)
            check = plan_check.record_order(
                self.queue, int(review_id), broker=self.broker, data=self.data,
                ticker=intent.ticker, side=intent.side.value, qty=intent.qty,
                notional=intent.notional)
            plan_line = plan_check.line(check)
            if intent.side.value == "buy":
                also = plan_check.strategy_buys(intent.ticker, strategies=self.strategies,
                                                queue=self.queue)
        if brief or brief_drop:
            from allpath_trade import card_brief

            brief = card_brief.store(
                self.queue, int(review_id), card_brief.Checked(brief, "", brief_drop),
                log="order_sink")
        habit_lines: list[str] = []
        if getattr(self.queue, "habits", False) is True and self.strategies is not None:
            from allpath_trade import habit_watch  # HABITS

            habit_lines = habit_watch.on_card(self.queue, review_id, habit_watch.note_for(
                self.queue, broker=self.broker, strategies=self.strategies, data=self.data,
                ticker=intent.ticker, side=intent.side.value))
            if habit_lines:
                also = "\n".join(x for x in (also, habit_watch.TOLD) if x)
        self._notify_queued(review_id, intent, brief,
                            **({"notes": habit_lines} if habit_lines else {}))
        return (f"queued for the user's approval (#{review_id}). "
                f"Risk pre-check: {preview}"
                + (f"\n{plan_line}\nTell the owner this plan check in one line."
                   if plan_line else "")
                + (f"\n{also}" if also else ""))

    def _notify_queued(self, review_id: int, intent: OrderIntent,
                       brief: dict | None = None, notes: list[str] | None = None) -> None:
        # Best-effort, never breaks the proposal: the row above is already
        # committed by the time this runs, same reasoning as
        # action_tools.py's `_notify_chat_draft_queued`. Not gated on any
        # per-strategy `notify_email` field -- there is no strategy doc here
        # (this is a bare chat order proposal), so it always attempts the
        # email/ntfy leg when a notifier is configured, matching
        # action_tools.py's own "never silenceable" chat-draft notification.
        try:
            approve_url = events.approve_link(self.web_base_url, review_id)
            subject, body = events.review_queued(
                account=self.account, review_id=review_id, ticker=intent.ticker,
                action=intent.reason, strategy_id="", approve_url=approve_url,
                brief=brief, **({"notes": notes} if notes else {}),
                **({"compact": {"side": intent.side.value, "notional": intent.notional,
                                "qty": intent.qty, "source": "chat",
                                **self._decision_kw(review_id, intent)}}
                   if compact_cards.enabled(self.queue) else {}),
                **i18n.lang_kw(self.queue))
            notify_review_queued(
                queue=self.queue, notifier=self.notifier, app_state=self.app_state,
                telegram_bot_token=self.telegram_bot_token, review_id=review_id,
                subject=subject, body=body, account=self.account)
        except Exception as exc:  # noqa: BLE001 — see docstring above
            print(f"[order_sink] chat order notification failed: {exc}",
                  file=sys.stderr)

    def _decision_kw(self, review_id: int, intent: OrderIntent) -> dict:
        """DECISION_CARDS: the same decision context a rule-triggered order
        card carries (thesis, position before/after, what happened since the
        owner's last decision, the plan check), for a chat order. {} with
        the flag off: the card is built exactly as before."""
        from allpath_trade import decision_cards

        if not decision_cards.enabled(self.queue):
            return {}
        try:
            doc = None
            if self.strategies is not None:
                doc = next((d for d in self.strategies.load_all()
                            if d.position.ticker.upper() == intent.ticker.upper()), None)
            try:
                price = self.data.get_quote(intent.ticker).price
            except Exception:  # noqa: BLE001 — the position line falls back or drops
                price = None
            return {"price": price, "decision": decision_cards.order_decision(
                self.queue, broker=self.broker, doc=doc, ticker=intent.ticker,
                review_id=int(review_id), side=intent.side.value, qty=intent.qty,
                notional=intent.notional, price=price)}
        except Exception as exc:  # noqa: BLE001 — the card goes out without it
            print(f"[order_sink] decision card context failed for #{int(review_id)}: {exc}",
                  file=sys.stderr)
            return {}

    def _preview(self, intent: OrderIntent) -> str:
        """Dry-run the risk gate so the card can say whether this would pass.

        Advisory only — the real gate runs again inside Executor at approval
        time, against fresh account state. A failure here (bad quote, broker
        timeout) must never stop the proposal from being queued: a user who
        can't see a pre-check is inconvenienced, a proposal that silently
        never reaches the queue is a lost instruction."""
        try:
            # Mirrors Executor.execute: a notional-sized intent needs no quote
            # at all (order_value comes straight from intent.notional), so
            # skip the network call for the common chat case and keep it
            # immune to quote-fetch flakiness.
            price = (self.data.get_quote(intent.ticker).price
                     if intent.qty is not None else Decimal(0))
            decision = self.gate.check(
                intent, account=self.broker.get_account(),
                positions=self.broker.get_positions(),
                trades_today=self.journal.trades_today(),
                is_paper=self.broker.is_paper, price=price,
                # A chat order only ever executes on a human approval, which
                # may trade outside the ticker allowlist (TDSC F2).
                human_approved=True)
        except Exception as exc:  # noqa: BLE001 — a failed preview must not block the proposal
            # Log so a persistent programming error (wrong attribute, bad
            # signature) is diagnosable from process output rather than by
            # reading rows out of SQLite — the fail-open path is silent
            # otherwise, which is how this bug survived once before.
            print(f"[order_sink] risk preview failed for {intent.ticker}: {exc}",
                  file=sys.stderr)
            return f"could not be checked ({exc})"
        if decision.approved:
            return "passes"
        return "would be rejected: " + "; ".join(decision.reasons)
