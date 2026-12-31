from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Self

from pydantic import ValidationError

from allpath_trade import market_hours
from allpath_trade.broker.base import (
    OptionInstruction,
    OptionIntent,
    OrderIntent,
    OrderSide,
)
from allpath_trade.execution import (
    ExecutionError,
    ExecutionResult,
    Executor,
    OptionApprovalResult,
    close_underlying_options,
)
from allpath_trade.store.accounts import DEFAULT_ACCOUNT, is_valid_account

# Approve-by-link token lifetime (Part A): 24h from issue, per row.
TOKEN_TTL_SECONDS = 24 * 3600

# Alpaca's option venue rejects closed-market orders (incident 2026-08-28):
# an option_order approval attempted while the market is closed must leave
# the row pending rather than claim it and fail.
OPTION_MARKET_CLOSED_MESSAGE = (
    "market is closed — option orders can only be approved during regular "
    "hours (Mon–Fri 09:30–16:00 ET); the item is still pending")


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class ReviewHandle(int):
    """The review id `add()`/`add_strategy_revision()` hand back, extended
    with the plaintext single-use approval-link token minted for this row
    (`.token`) -- the ONLY place that plaintext ever exists; only its
    sha256 hash is persisted (see `_hash_token`/`consume_token`).

    Subclasses `int` rather than becoming a dataclass/tuple so this is a
    drop-in replacement for the bare `int` review id every existing caller
    (sentinel.py, order_sink.py, the whole test suite) already treats the
    return value as -- equality, dict/row `id` comparisons, sqlite3
    parameter binding, f-string interpolation, all still just work. Code
    that wants the token opts in explicitly via `.token`; everything else
    is unaffected by this class existing at all."""

    def __new__(cls, review_id: int, token: str | None = None) -> Self:
        obj = super().__new__(cls, review_id)
        obj.token = token
        return obj


class ReviewError(Exception):
    pass


class RevisionValidationError(ReviewError):
    """Raised by the revision applier (allpath_trade/agent/reflection_tools.py
    -- see `apply_revision_factory`) when an approved strategy_revision row
    fails one of its pre-write gates: an invalid strategy id, a
    since-deleted strategy file, the file's CURRENT text no longer matching
    the proposal's recorded base (spec §④: a second proposal drafted from
    the same base, approved after a sibling proposal already changed the
    file -- "校验不过则批准动作报错并保持 pending(用户可拒绝)"), or the
    proposed yaml itself failing strategy validation. The applier MUST
    raise this (and only this) before it writes anything to disk; see the
    loud comment in `_approve_revision` for why that ordering matters."""


def _json_default(value: object) -> str:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"not JSON serializable: {type(value)}")


def broker_kind(broker: object) -> str | None:
    """The broker an order is prepared for, as stored on the review
    (`queued_broker`): the broker's name, and for Alpaca whether it is the
    paper or the live endpoint. None when there is no broker."""
    name = getattr(broker, "name", None)
    if not name:
        return None
    if name == "alpaca":
        return "alpaca-paper" if getattr(broker, "is_paper", True) else "alpaca-live"
    return str(name)


_BROKER_WORDS = {"practice": "the practice account", "alpaca-paper": "the Alpaca paper account",
                 "alpaca-live": "the live Alpaca account", "shadow": "the Shadow account"}


def _broker_words(kind: str | None) -> str:
    return _BROKER_WORDS.get(str(kind), f"the {kind} account")


class ReviewQueue:
    """Service API for pending trigger reviews. The CLI today, the Web UI
    (Phase 5) and the agent (Phase 3) all operate this same interface."""

    def __init__(self, conn: sqlite3.Connection, executor: Executor | None,
                account: str = DEFAULT_ACCOUNT) -> None:
        # shadow-dual-active T5 carry: see TradeJournal's identical gate --
        # the web account cookie / Telegram /account command / CLI --account
        # flag now pass non-literal account strings through to this
        # constructor too.
        if not is_valid_account(account):
            raise ValueError(f"invalid account: {account!r}")
        # executor may be None for read-only usage (list/reject);
        # approve() requires one for order-kind rows.
        self._conn = conn
        self._executor = executor
        self._account = account
        # Phase 6: injected the same way as `executor` -- construction-time
        # for the common case, but strategy-revision approval is wired up
        # by Task 3's reflection machinery after the queue already exists
        # (mirrors how `_executor` itself is threaded through app.py), so a
        # setter is needed too. None until set: revision approvals fail
        # loudly (see `approve`) rather than silently no-op-ing.
        self._revision_applier: Callable[[str, str, str, str, bool], None] | None = None
        # shadow-dual-active T6: same injection pattern as `_revision_applier`
        # above, for `kind="shadow_edit"` rows -- wired once at startup (see
        # app.py's `_build_account_components`, shadow bundle only) with
        # `agent.shadow_tools.apply_shadow_edit_factory`'s built function.
        # `None` until set: a shadow_edit approval fails loudly (see
        # `_approve_shadow_edit`) rather than silently no-op-ing, same as an
        # unwired revision applier.
        self._shadow_edit_applier: Callable[[str, dict, object], None] | None = None
        # Telegram order threads: `fn(review_id, chat_id, message_id)` called
        # by notify/dispatch.py after a card is sent, so a reply to it can be
        # matched. Wired in app.py only for an account whose
        # TELEGRAM_ORDER_THREADS flag is on; None means cards are pushed
        # exactly as before.
        self._telegram_card_recorder: Callable[[int, str, int], None] | None = None
        # Compact cards (allpath_trade/compact_cards.py): True when
        # COMPACT_CARDS is on for this account, set once in app.py. The
        # places that build a card for one of this queue's reviews read it
        # here, since they all already hold the queue. Card text only.
        self.compact_cards: bool = False
        # AGENT_LANGUAGE (allpath_trade/i18n.py): app.py sets this account's
        # card language once at startup; "en" builds every card as before.
        self.language: str = "en"
        # ACT_PROMPT_CARDS (allpath_trade/advisor.py): app.py turns this on
        # for an account whose rule-trigger cards ask the owner to act at their
        # broker (Done / Skipped / Discuss). Off = cards as before.
        self.act_prompts: bool = False
        # Records an act-prompt card's Telegram message id when order threads
        # are off, so a reply with the fill price finds its card.
        self.act_card_recorder: Callable[[int, str, int], None] | None = None
        # `fn(new_yaml, strategy_id) -> str`: the sentinel's dry run of what
        # approving a strategy revision would do right now (compact cards
        # only; wired in app.py with the flag). None = the line is left out.
        self.revision_effect: Callable[[str, str], str] | None = None
        # V2 track B: record who resolved a row the agent resolved itself
        # (`mark_resolved_by`). Off = nothing written.
        self.record_resolver: bool = False
        # V2 track D (PLAN_PROFILE): proposals of this account carry a plan
        # check on their snapshot (allpath_trade/plan_check.py). Off = no
        # snapshot ever gains a key.
        self.plan_profile: bool = False
        # HABITS: this account's order cards may carry one line about the
        # habit the owner is working on (allpath_trade/habit_watch.py).
        self.habits: bool = False
        # MORNING_NOTE: this account's order cards put the question first and
        # offer two more buttons once a rule was turned down three times in a
        # row (allpath_trade/repeat_rules.py).
        self.morning_note: bool = False

    def set_telegram_card_recorder(self, fn: Callable[[int, str, int], None]) -> None:
        self._telegram_card_recorder = fn

    @property
    def telegram_card_recorder(self) -> Callable[[int, str, int], None] | None:
        return self._telegram_card_recorder

    def set_revision_applier(self, fn: Callable[[str, str, str, str, bool], None]) -> None:
        """Wire up the function that actually applies an approved strategy
        revision: `fn(strategy_id, new_yaml, expected_base_yaml, source,
        is_new)` -- `expected_base_yaml` is the file text the proposal was
        drafted against (snapshot["old_yaml"]), which the applier compares
        to the file's current-on-disk text to catch staleness (see
        `apply_revision_factory`). `source` is the row's own `source`
        column ("reflection" or "chat", see `add_strategy_revision`) --
        threaded through so the applier can branch its guards by proposer
        (spec §①: reflection keeps its authorization/status freeze; a
        user-initiated chat proposal doesn't). `is_new` is the row's own
        recorded `is_new` flag (see `add_strategy_revision`) -- threaded
        through so the applier's base check knows whether "the file must
        not exist" (a brand-new strategy) or "the file must exist and
        match byte-exact" (a revision, including a repair of a 0-byte/
        unparseable existing file, where `expected_base_yaml` is also `""`
        but the file is very much supposed to already be there). Task 3
        calls this once at startup with the real strategy-file writer."""
        self._revision_applier = fn

    def set_shadow_edit_applier(self, fn: Callable[[str, dict, object], None]) -> None:
        """Wire up the function that actually applies an approved shadow
        ledger edit: `fn(op, args, before)` -- `op` is one of "set_position"/
        "set_cash"/"remove_position"/"record_fill"/"import"/"reset", `args`
        is the tool call's own arguments, and `before` is the row's own
        recorded before-state snapshot (compared to the ledger's CURRENT
        state at approval time to detect staleness -- see
        `agent.shadow_tools.apply_shadow_edit_factory`, which builds the
        real function this points to). Only ever meaningful for the shadow
        account's own `ReviewQueue`; wired once at startup in app.py."""
        self._shadow_edit_applier = fn

    def _broker_kind(self) -> str | None:
        return broker_kind(getattr(self._executor, "broker", None))

    def broker_mismatch(self, row: sqlite3.Row) -> str | None:
        """The plain refusal when an order-kind row was prepared for another
        broker than the one this queue now trades on (a practice <-> Alpaca
        switch while the card was waiting), else None. NULL `queued_broker`
        (rows older than the column) and non-order rows are not restricted.
        Read-only: the approve-link and Telegram paths ask this before they
        spend the one-time link or strip the buttons."""
        if row["kind"] not in ("order", "option_order"):
            return None
        queued = row["queued_broker"] if "queued_broker" in row.keys() else None  # noqa: SIM118
        if not queued:
            return None
        now = self._broker_kind()
        if now is not None and now != queued:
            return (f"This was prepared for {_broker_words(queued)}, but the agent now trades "
                    f"on {_broker_words(now)}, so it was not placed. Reject it, and ask for a "
                    "new one if you still want it.")
        return None

    def _check_same_broker(self, row: sqlite3.Row) -> None:
        """Raise `broker_mismatch`'s refusal. Raised before the row is
        claimed, so it stays pending and can be rejected."""
        refusal = self.broker_mismatch(row)
        if refusal:
            raise ReviewError(refusal)

    def _issue_token(self) -> tuple[str, str, str]:
        """Mint a fresh single-use approval-link token for a row about to
        be inserted. Returns (plaintext, hash, expires_iso) -- the caller
        persists only the hash and expiry; the plaintext is handed back to
        `add`/`add_strategy_revision`'s own caller (via `ReviewHandle`) and
        never stored anywhere."""
        token = secrets.token_urlsafe(32)
        expires = (datetime.now(UTC) + timedelta(seconds=TOKEN_TTL_SECONDS)).isoformat()
        return token, _hash_token(token), expires

    def add(self, *, strategy_id: str, rule_id: str, ticker: str, rule_type: str,
            condition: str, action: str, snapshot: dict,
            intent: OrderIntent | None, source: str = "sentinel",
            conversation_id: int | None = None,
            risk_preview: str | None = None) -> ReviewHandle:
        token, token_hash, expires = self._issue_token()
        cur = self._conn.execute(
            "INSERT INTO pending_reviews (account, ts, strategy_id, rule_id, ticker,"
            " rule_type, condition, action, snapshot, intent, source,"
            " conversation_id, risk_preview, approval_token_hash, token_expires_ts,"
            " queued_broker)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self._account, datetime.now(UTC).isoformat(), strategy_id, rule_id, ticker,
             rule_type, condition, action,
             json.dumps(snapshot, default=_json_default),
             intent.model_dump_json() if intent else None, source,
             conversation_id, risk_preview, token_hash, expires, self._broker_kind()))
        self._conn.commit()
        return ReviewHandle(cur.lastrowid, token)

    def add_option_order(self, *, strategy_id: str, rule_id: str, ticker: str,
                         rule_type: str, condition: str, action: str,
                         snapshot: dict, instruction: OptionInstruction) -> ReviewHandle:
        """Queue an option trade from a confirm strategy for approval. `intent`
        holds the option INSTRUCTION, not a contract -- the contract is
        re-picked (buys) or positions re-read (closes) at approval time."""
        token, token_hash, expires = self._issue_token()
        cur = self._conn.execute(
            "INSERT INTO pending_reviews (account, ts, strategy_id, rule_id, ticker,"
            " rule_type, condition, action, snapshot, intent, source, kind,"
            " approval_token_hash, token_expires_ts, queued_broker)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self._account, datetime.now(UTC).isoformat(), strategy_id, rule_id,
             ticker, rule_type, condition, action,
             json.dumps(snapshot, default=_json_default),
             instruction.model_dump_json(), "sentinel", "option_order",
             token_hash, expires, self._broker_kind()))
        self._conn.commit()
        return ReviewHandle(cur.lastrowid, token)

    def add_strategy_revision(self, *, strategy_id: str, ticker: str, old_yaml: str,
                              new_yaml: str, diff: str, rationale: str,
                              conversation_id: int | None = None,
                              source: str = "reflection",
                              is_new: bool = False,
                              new_evidence: str | None = None) -> ReviewHandle:
        """Queue a proposed strategy revision for human approval. Shares
        `pending_reviews` with order reviews (a unified inbox, see Phase 6
        design §④) rather than a separate table -- so it has to fill the
        legacy order-shaped NOT NULL columns honestly rather than leaving
        them blank: `rule_id`/`rule_type`/`action` are fixed sentinel
        values identifying "this is a revision, not a rule trigger",
        `condition` carries a truncated rationale (there's no other
        free-text summary column to put it in), and `intent` is None since
        there is no order to execute.

        `source` distinguishes the proposer: `"reflection"` (default -- the
        automated agent) or `"chat"` (the user drafting via web/Telegram
        chat, spec §①). Persisted on the `source` column that already
        exists on `pending_reviews`; `_approve_revision` threads it through
        to the revision applier so it can branch its guards accordingly.

        `is_new` (default `False`) is an explicit flag for "this proposes a
        brand-new strategy, not a revision of an existing one" (spec §②):
        the applier's base check becomes "the file must not already exist"
        rather than a byte-for-byte match against a non-empty base.
        Deliberately its own flag rather than the earlier `old_yaml == ""`
        sentinel convention: a 0-byte (or otherwise unparseable) *existing*
        strategy file also legitimately reads back as `old_yaml == ""` --
        that's a repair proposal against a real file the applier must still
        require to be present, not a new-strategy proposal. Collapsing both
        into one sentinel meant a repair proposal against an empty file
        could never apply (the applier demanded the file NOT exist, forever
        wrong). Persisted on the snapshot (there's no dedicated column,
        same as every other revision field) so `_approve_revision` can read
        it back and thread it to the applier alongside `old_yaml` itself.

        `new_evidence` (REFLECTION_DECISION_HISTORY, allpath_trade/
        decision_memory.py): what the proposer says changed since the owner
        last turned the same proposal down. Stored on the snapshot only when
        given, so every other row's snapshot is exactly as before."""
        snapshot = {"old_yaml": old_yaml, "new_yaml": new_yaml,
                    "diff": diff, "rationale": rationale, "is_new": is_new}
        if new_evidence is not None:
            snapshot["new_evidence"] = new_evidence
        token, token_hash, expires = self._issue_token()
        cur = self._conn.execute(
            "INSERT INTO pending_reviews (account, ts, strategy_id, rule_id, ticker,"
            " rule_type, condition, action, snapshot, intent, source,"
            " conversation_id, kind, approval_token_hash, token_expires_ts)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self._account, datetime.now(UTC).isoformat(), strategy_id, "reflection", ticker,
             "revision", rationale[:200], "revise strategy",
             json.dumps(snapshot),
             None, source, conversation_id, "strategy_revision",
             token_hash, expires))
        self._conn.commit()
        return ReviewHandle(cur.lastrowid, token)

    def add_shadow_edit(self, *, op: str, ticker: str, action: str, args: dict,
                        before: object, after: object,
                        conversation_id: int | None = None,
                        source: str = "chat") -> ReviewHandle:
        """Queue a proposed shadow-ledger edit for human approval
        (shadow-dual-active T6, spec §④). Shares `pending_reviews` with
        order/strategy_revision rows -- same unified-inbox reasoning as
        `add_strategy_revision` (see its own docstring) -- so it fills the
        legacy order-shaped NOT NULL columns honestly rather than leaving
        them blank: `strategy_id` is always `""` (a shadow edit has no
        strategy), `rule_id`/`rule_type` are the fixed sentinel
        `"shadow_edit"`, `condition` carries the op name, and `action` is
        the human-readable title the caller (`agent/shadow_tools.py`)
        already built for this op ("Set position AAPL", "Correct fill
        #12", ...) -- rendered verbatim by `_review_card.html`, the same
        way an order row's own free-text `action` already is.

        `args`/`before`/`after` are the caller's own tool arguments and its
        read-only before/after ledger snapshot -- persisted together on
        `snapshot` so `_approve_shadow_edit` can re-read the CURRENT ledger
        state at approval time and compare it to `before` (staleness --
        same "校验不过则批准动作报错并保持 pending" contract as
        `_approve_revision`'s `old_yaml` check). This store layer never
        interprets any of the three: it has no idea what a ledger looks
        like, on purpose -- that knowledge lives entirely in
        `agent/shadow_tools.py`.

        Only valid on the shadow account's own queue instance -- there is
        no ledger on paper to edit at all -- so this raises `ReviewError`
        if called on any other account's `ReviewQueue`, the same
        fail-closed posture `approve()`'s kind allowlist takes for an
        unrecognized `kind`."""
        if self._account != "shadow":
            raise ReviewError(
                "shadow ledger edits are only valid on the shadow account")
        token, token_hash, expires = self._issue_token()
        cur = self._conn.execute(
            "INSERT INTO pending_reviews (account, ts, strategy_id, rule_id, ticker,"
            " rule_type, condition, action, snapshot, intent, source,"
            " conversation_id, kind, approval_token_hash, token_expires_ts)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self._account, datetime.now(UTC).isoformat(), "", "shadow_edit",
             ticker.strip().upper() if ticker else "", "shadow_edit", op, action,
             json.dumps({"op": op, "args": args, "before": before, "after": after},
                        default=_json_default),
             None, source, conversation_id, "shadow_edit", token_hash, expires))
        self._conn.commit()
        return ReviewHandle(cur.lastrowid, token)

    def supersede_pending_chat_revision(self, strategy_id: str, note: str, *,
                                        exclude_id: int | None = None) -> int | None:
        """Spec §③: a same-`strategy_id` chat proposal replaces (rather
        than piling up alongside) any earlier chat proposal that's still
        pending -- "改两轮很常见" (revising twice in one conversation is
        common). Marks every currently-pending `strategy_revision` row with
        `source='chat'` for this `strategy_id` as `status='superseded'`
        (a resolved status -- it sorts into "recent"/history the same way
        `rejected`/`approved` do, just with its own label), stamping
        `resolved_ts` and `resolution_note` (expected to name the
        replacing row, e.g. "replaced by #99") so the audit trail explains
        why it's gone from Pending without the user having acted on it.

        Deliberately scoped to `source='chat'`: a reflection proposal for
        the same strategy is a different proposer's independent judgment
        call (spec §③: "反思提案不受聊天提案影响、也不替换聊天提案") and
        is left untouched, as is any already-resolved chat row (only
        `status='pending'` rows are touched -- a rejected/approved/already-
        superseded row keeps its own resolution).

        Also clears the approval-link token (mirrors the M5 pattern in
        `_approve_order`/`reject`), so a stale approve-by-link email/
        Telegram notification for a superseded row can't be used even by
        accident -- belt-and-suspenders on top of `_token_ok` already
        gating on `status == "pending"`.

        Returns the id of the most recently created row that was
        superseded (there should ordinarily be at most one pending chat
        row per strategy, since each new one supersedes the last), or
        `None` if there was nothing pending to supersede.

        `exclude_id` (Important 2 fix, action_tools.py's `draft_strategy`):
        the caller now inserts the replacing row via `add_strategy_revision`
        BEFORE calling this (add-before-supersede, so a failed add never
        leaves a superseded orphan with nothing new in Pending -- see the
        comment at the call site). That just-inserted row is itself
        `status='pending'`, `source='chat'`, same `strategy_id` -- it would
        otherwise match this method's own WHERE clause and supersede
        itself. Pass its id here to exclude it from the UPDATE.

        Single UPDATE, `status='pending'` in the WHERE clause, no
        SELECT-then-UPDATE: an earlier version selected the candidate ids
        first and updated them by id in a second step, which left a window
        between the two where a concurrent `approve()` on one of those same
        ids could claim it (flip it to `approved`, run the applier, write
        the file) before this method's UPDATE ran -- which would then still
        relabel that row `superseded`, an audit trail that lies about a
        live strategy change having been silently discarded. Gating the
        UPDATE itself on `status='pending'` closes that window: rows an
        `approve()` claimed first simply no longer match and are left
        alone. The whole thing runs under `transaction()` so nothing else
        sharing this connection can interleave between the UPDATE and the
        follow-up SELECT that recovers the max id it actually touched."""
        # `strategy_id` is scoped per-account (Task 2: strategies/{account}/
        # directories), so the same id can legitimately exist in both
        # accounts -- the WHERE clauses below filter on `account` as well so
        # a chat proposal in one account never supersedes a same-named
        # strategy's pending proposal in the other.
        resolved_ts = datetime.now(UTC).isoformat()
        exclude_clause = " AND id != ?" if exclude_id is not None else ""
        params = ((resolved_ts, note, self._account, strategy_id)
                 + ((exclude_id,) if exclude_id is not None else ()))
        with self._conn.transaction():
            cur = self._conn.execute(
                "UPDATE pending_reviews SET status='superseded', resolved_ts=?,"
                " resolution_note=?, approval_token_hash=NULL, token_expires_ts=NULL"
                " WHERE kind='strategy_revision' AND source='chat'"
                " AND account=? AND strategy_id=? AND status='pending'" + exclude_clause,
                params)
            if cur.rowcount == 0:
                return None
            row = self._conn.execute(
                "SELECT MAX(id) AS max_id FROM pending_reviews"
                " WHERE kind='strategy_revision' AND source='chat'"
                " AND account=? AND strategy_id=? AND status='superseded'"
                " AND resolved_ts=? AND resolution_note=?",
                (self._account, strategy_id, resolved_ts, note)).fetchone()
        return row["max_id"]

    # --- AllPath V2 track B (allpath_trade/decision_memory.py) -------------
    # Every method below is only called by code behind a per-account flag
    # (REVISION_LIFECYCLE, REJECT_REASONS, REFLECTION_DECISION_HISTORY).

    def supersede_pending_reflection_revisions(self, strategy_id: str, note: str, *,
                                               exclude_id: int) -> list[int]:
        """REVISION_LIFECYCLE: the reflection twin of
        `supersede_pending_chat_revision`. Every still-pending reflection
        proposal for `strategy_id` other than `exclude_id` (the one just
        queued) becomes `superseded`, with `note` naming the replacement and
        its approval token cleared. Chat proposals are never touched. Same
        single-UPDATE-gated-on-pending shape, so a row an `approve()`
        claimed first is left alone. Returns the ids superseded."""
        resolved_ts = datetime.now(UTC).isoformat()
        with self._conn.transaction():
            ids = [int(r["id"]) for r in self._conn.execute(
                "SELECT id FROM pending_reviews WHERE kind='strategy_revision'"
                " AND source='reflection' AND account=? AND strategy_id=?"
                " AND status='pending' AND id != ?",
                (self._account, strategy_id, int(exclude_id)))]
            if not ids:
                return []
            self._conn.execute(
                "UPDATE pending_reviews SET status='superseded', resolved_ts=?,"
                " resolution_note=?, approval_token_hash=NULL, token_expires_ts=NULL"
                " WHERE kind='strategy_revision' AND source='reflection'"
                " AND account=? AND strategy_id=? AND status='pending' AND id != ?",
                (resolved_ts, note, self._account, strategy_id, int(exclude_id)))
            still = {int(r["id"]) for r in self._conn.execute(
                "SELECT id FROM pending_reviews WHERE account=? AND status='superseded'"
                " AND resolved_ts=? AND resolution_note=?",
                (self._account, resolved_ts, note))}
        return [i for i in ids if i in still]

    def merge_snapshot(self, review_id: int, extra: dict) -> None:
        """Add keys to a review's snapshot (V2 track D: `plan_check`, the
        cooling-off a chat order went through). Only ever called for an
        account with the matching flag on; existing keys are kept."""
        with self._conn.transaction() as conn:
            row = conn.execute(
                "SELECT snapshot FROM pending_reviews WHERE id=? AND account=?",
                (review_id, self._account)).fetchone()
            if row is None:
                return
            try:
                snapshot = json.loads(row["snapshot"] or "{}")
            except (TypeError, ValueError):
                return
            if not isinstance(snapshot, dict):
                return
            snapshot.update(extra)
            conn.execute("UPDATE pending_reviews SET snapshot=? WHERE id=? AND account=?",
                         (json.dumps(snapshot, default=_json_default), review_id,
                          self._account))

    def mark_resolved_by(self, review_id: int, who: str) -> None:
        """Bookkeeping only (see `record_resolver`)."""
        if not self.record_resolver:
            return
        self._conn.execute("UPDATE pending_reviews SET resolved_by=? WHERE id=? AND account=?",
                           (who, review_id, self._account))
        self._conn.commit()

    def set_expiry(self, review_id: int, expires_ts: str) -> None:
        """REVISION_LIFECYCLE: when this pending review expires unanswered."""
        self._conn.execute(
            "UPDATE pending_reviews SET expires_ts=? WHERE id=? AND account=?",
            (expires_ts, review_id, self._account))
        self._conn.commit()

    def expire_due(self, now: datetime, *, legacy_before: str | None = None,
                   note: str = "expired unanswered") -> list[int]:
        """REVISION_LIFECYCLE: every pending reflection revision of this
        account whose `expires_ts` has passed becomes `expired` (distinct
        from `rejected`: nobody said no). `legacy_before` (ISO) also expires
        pending reflection revisions queued before it that carry no expiry
        at all (rows from before the flag). Token cleared, same as a
        rejection. Returns the ids expired."""
        now_iso = now.astimezone(UTC).isoformat()
        clause = "(expires_ts IS NOT NULL AND expires_ts <= ?)"
        params: list = [now_iso]
        if legacy_before is not None:
            clause = f"({clause} OR (expires_ts IS NULL AND ts < ?))"
            params.append(legacy_before)
        where = ("kind='strategy_revision' AND source='reflection' AND account=?"
                 " AND status='pending' AND " + clause)
        with self._conn.transaction():
            ids = [int(r["id"]) for r in self._conn.execute(
                "SELECT id FROM pending_reviews WHERE " + where,
                (self._account, *params))]
            if not ids:
                return []
            marks = ",".join("?" for _ in ids)
            self._conn.execute(
                "UPDATE pending_reviews SET status='expired', resolved_ts=?,"
                " resolution_note=?, approval_token_hash=NULL, token_expires_ts=NULL"
                f" WHERE account=? AND status='pending' AND id IN ({marks})",
                (now_iso, note, self._account, *ids))
        return ids

    def record_reject_reason(self, review_id: int, reason: str | None,
                             text: str | None = None) -> bool:
        """REJECT_REASONS: why the owner rejected this review. Only a
        rejected row of this account is written; `reason` None keeps the
        stored code (used when only the free text arrives). Returns whether
        a row was written. Never changes the status."""
        sets, params = [], []
        if reason is not None:
            sets.append("reject_reason=?")
            params.append(reason)
        if text is not None:
            sets.append("reject_reason_text=?")
            params.append(text)
        if not sets:
            return False
        cur = self._conn.execute(
            f"UPDATE pending_reviews SET {', '.join(sets)}"
            " WHERE id=? AND account=? AND status='rejected'",
            (*params, review_id, self._account))
        self._conn.commit()
        return cur.rowcount > 0

    def resolved_since(self, since_iso: str) -> list[sqlite3.Row]:
        """Rows of this account resolved at or after `since_iso`, oldest
        first. Read-only."""
        return list(self._conn.execute(
            "SELECT * FROM pending_reviews WHERE account=? AND status != 'pending'"
            " AND resolved_ts IS NOT NULL AND resolved_ts >= ? ORDER BY resolved_ts, id",
            (self._account, since_iso)))

    def revisions_since(self, strategy_id: str, since_iso: str) -> list[sqlite3.Row]:
        """Every strategy revision of `strategy_id` in this account queued or
        resolved at or after `since_iso`, any status, oldest first. Read-only."""
        return list(self._conn.execute(
            "SELECT * FROM pending_reviews WHERE account=? AND kind='strategy_revision'"
            " AND strategy_id=? AND (ts >= ? OR resolved_ts >= ?) ORDER BY id",
            (self._account, strategy_id, since_iso, since_iso)))

    def revisions_for_ticker_since(self, ticker: str, since_iso: str) -> list[sqlite3.Row]:
        """Every strategy revision in this account for `ticker` (whatever
        strategy it belongs to) queued or resolved at or after `since_iso`,
        oldest first. Read-only (V2 track D: veto memory by ticker)."""
        return list(self._conn.execute(
            "SELECT * FROM pending_reviews WHERE account=? AND kind='strategy_revision'"
            " AND UPPER(ticker)=UPPER(?) AND (ts >= ? OR resolved_ts >= ?) ORDER BY id",
            (self._account, ticker, since_iso, since_iso)))

    def list(self, status: str | None = "pending") -> list[sqlite3.Row]:
        if status is None:
            return list(self._conn.execute(
                "SELECT * FROM pending_reviews WHERE account = ? ORDER BY id DESC",
                (self._account,)))
        return list(self._conn.execute(
            "SELECT * FROM pending_reviews WHERE status = ? AND account = ?"
            " ORDER BY id DESC",
            (status, self._account)))

    def get(self, review_id: int) -> sqlite3.Row:
        # Filtered by account: Task 1 keeps every store instance scoped to
        # its own account, so a foreign-account id reads back as "not
        # found" here -- same as it not existing at all. Row-bound approval
        # across the CURRENT view (spec: "批准永远作用于该行的账户") is
        # Task 5's job, via a lookup that isn't scoped to one instance.
        row = self._conn.execute(
            "SELECT * FROM pending_reviews WHERE id = ? AND account = ?",
            (review_id, self._account)).fetchone()
        if row is None:
            raise ReviewError(f"review {review_id} not found")
        return row

    def locate(self, review_id: int) -> tuple[str, sqlite3.Row] | None:
        """Find `review_id` regardless of which account it belongs to --
        deliberately UNSCOPED by `self._account` (`pending_reviews` is one
        shared table across both accounts, see `store/db.py`'s schema).

        This is the row-bound approval primitive (shadow-dual-active T5,
        spec: "批准永远作用于该行的账户,与当前界面选择无关"): every entry
        point that resolves a review by id from OUTSIDE its own account's
        context -- the web reviews page (any row could belong to either
        account once resolved actions are shown together), an `/a/<id>`
        approve-link click, a Telegram Approve/Reject button tap -- must
        call this FIRST to discover which account the row actually belongs
        to, then act through THAT account's own `ReviewQueue` instance (its
        own `.get`/`.approve`/`.reject`, still scoped by `account` as a
        second, belt-and-suspenders filter). Never act on a row through
        `self` here: this instance's own `_account` is irrelevant to what
        `locate` returns and must not be used to resolve it.

        Callable on ANY `ReviewQueue` instance regardless of that
        instance's own `account` -- the query below never references
        `self._account`. Returns `(account, row)`, or `None` if no row
        with this id exists at all -- including when the row's stored
        `account` column isn't one of `is_valid_account`'s known accounts.

        shadow-dual-active T5 review Minor: every caller of `locate` (the
        web reviews page, the `/a/<id>` approve-link, the Telegram
        Approve/Reject button) turns its `account` result straight into
        `c.accounts[account]` (`web/account_ctx.bundle_for`, or
        `telegram.py`'s own inline equivalent) with no further check --
        neither of those does `is_valid_account`-style validation, because
        every OTHER account string in the app already passed through a
        cookie/form/app_state gate that guarantees it. A row whose
        `account` column was hand-corrupted (or, in principle, written by a
        future migration bug) would reach that unguarded dict lookup and
        raise `KeyError`, a 500, instead of the uniform "not found" this id
        would already get if it didn't exist at all. Filtering here, at the
        one shared unscoped-lookup primitive, keeps every caller's existing
        "row not found" handling as the answer for that case too, without
        needing the same guard repeated at each call site."""
        row = self._conn.execute(
            "SELECT * FROM pending_reviews WHERE id = ?", (review_id,)).fetchone()
        if row is None or not is_valid_account(row["account"]):
            return None
        return row["account"], row

    def _token_ok(self, row: sqlite3.Row, token: str) -> bool:
        """No-oracle check: every failure mode (missing row handled by the
        caller, wrong status, no hash on the row -- legacy pre-migration
        rows, a wrong/garbled token, an expired one) returns the same
        `False` with no distinguishing signal. `hmac.compare_digest`
        against the hex digests (not the raw tokens) keeps the comparison
        constant-time without needing the attacker-controlled `token` to be
        a fixed length first."""
        if row["status"] != "pending":
            return False
        stored_hash = row["approval_token_hash"]
        if not stored_hash:
            return False
        if not hmac.compare_digest(stored_hash, _hash_token(token)):
            return False
        expires_raw = row["token_expires_ts"]
        if not expires_raw:
            return False
        try:
            expires = datetime.fromisoformat(expires_raw)
        except (TypeError, ValueError):
            return False
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        return datetime.now(UTC) < expires

    def validate_token(self, review_id: int, token: str) -> sqlite3.Row | None:
        """Read-only check for the GET confirmation page: does this
        (review_id, token) pair currently resolve to a live, pending,
        unexpired review? Returns the row when it does, else None -- never
        raises, so a missing/garbled review_id is indistinguishable from a
        wrong token to the caller (see `_token_ok`'s docstring)."""
        if not token:
            return None
        try:
            row = self.get(review_id)
        except ReviewError:
            return None
        return row if self._token_ok(row, token) else None

    def consume_token(self, review_id: int, token: str) -> sqlite3.Row | None:
        """Validate-and-burn for the POST approve/reject routes: the token
        is atomically cleared (single-use) in the same statement that
        re-checks it is still the row's live token and the row is still
        pending, so two concurrent submits of the same link can't both
        pass. Returns the pre-consumption row on success, else None.

        Clearing happens here -- before `approve()`/`reject()` ever runs --
        specifically so a `RevisionValidationError` (which rolls the row's
        `status` back to "pending", see `_approve_revision`) can't leave the
        link usable again: by the time that rollback happens, the hash is
        already gone, so the link is dead regardless of what `status`
        recovers to."""
        row = self.validate_token(review_id, token)
        if row is None:
            return None
        cur = self._conn.execute(
            "UPDATE pending_reviews SET approval_token_hash=NULL"
            " WHERE id=? AND approval_token_hash=? AND status='pending' AND account=?",
            (review_id, row["approval_token_hash"], self._account))
        self._conn.commit()
        if cur.rowcount == 0:
            return None
        return row

    def approve(self, review_id: int, *,
                by_agent: bool = False) -> ExecutionResult | OptionApprovalResult | None:
        # kind decides which of two claim-then-act paths runs; route reads
        # kind first (Phase 6) rather than duplicating the branch into every
        # caller (routes/reviews.py, sentinel.py, the review-agent tool).
        # Explicit allow-list (not an if/else fallthrough): an unrecognized
        # kind must fail closed rather than silently being treated as an
        # order and routed through the executor.
        row = self.get(review_id)
        if row["kind"] == "strategy_revision":
            # REVISION_LIFECYCLE: `expires_ts` is only ever set with that flag
            # on. Past it, the proposal has lapsed even if the nightly sweep
            # has not run yet: expire it now instead of applying it.
            expires = row["expires_ts"] if "expires_ts" in row.keys() else None  # noqa: SIM118
            if expires and row["status"] == "pending":
                try:
                    lapsed = datetime.fromisoformat(str(expires)) <= datetime.now(UTC)
                except ValueError:
                    lapsed = False
                if lapsed:
                    self._conn.execute(
                        "UPDATE pending_reviews SET status='expired', resolved_ts=?,"
                        " resolution_note='expired unanswered', approval_token_hash=NULL,"
                        " token_expires_ts=NULL WHERE id=? AND account=? AND status='pending'",
                        (datetime.now(UTC).isoformat(), review_id, self._account))
                    self._conn.commit()
                    raise ReviewError(
                        f"review {review_id} expired unanswered and can no longer be approved")
            return self._approve_revision(review_id)
        if row["kind"] in ("order", "option_order"):
            self._check_same_broker(row)
        if row["kind"] == "order":
            # TDSC red-team F2: `by_agent` is the review agent approving its
            # own order (auto regime, auto+soft rule). Such an order must stay
            # inside the ticker allowlist; a human approval may leave it.
            return self._approve_order(review_id, human_approved=not by_agent)
        if row["kind"] == "shadow_edit":
            return self._approve_shadow_edit(review_id)
        if row["kind"] == "option_order":
            return self._approve_option_order(review_id)
        raise ReviewError(f"unknown review kind: {row['kind']!r}")

    def _approve_order(self, review_id: int, *,
                       human_approved: bool = True) -> ExecutionResult:
        if self._executor is None:
            raise ReviewError("approve requires broker credentials (no executor)")
        # Fetch row first to check existence and intent before claiming
        row = self.get(review_id)
        if row["status"] != "pending":
            raise ReviewError(f"review {review_id} is {row['status']}, not pending")
        if not row["intent"]:
            raise ReviewError(f"review {review_id} has no executable intent")

        # Parse the intent BEFORE claiming: a corrupt intent must leave the
        # review pending (not stuck "approved" with nothing executed).
        try:
            intent = OrderIntent.model_validate_json(row["intent"])
        except (ValidationError, ValueError) as exc:
            raise ReviewError(
                f"review {review_id} has corrupt intent: {exc}") from exc

        # Atomically claim the review to prevent concurrent execution.
        # M5: also clears the approval-link token here -- this is the
        # in-app approve path (web/routes/reviews.py), which never goes
        # through consume_token, so without this the row's link would stay
        # live (and usable) after an in-app approval already resolved it.
        # Two independent kill switches (status != pending, and no token)
        # instead of relying on status alone.
        resolved_ts = datetime.now(UTC).isoformat()
        cur = self._conn.execute(
            "UPDATE pending_reviews SET status=?, resolved_ts=?,"
            " approval_token_hash=NULL, token_expires_ts=NULL "
            "WHERE id=? AND status=? AND account=?",
            ("approved", resolved_ts, review_id, "pending", self._account))
        self._conn.commit()
        if cur.rowcount == 0:
            # Someone else already claimed this review
            row = self.get(review_id)
            raise ReviewError(f"review {review_id} is {row['status']}, not pending")

        # Now execute and set execution_result
        try:
            result = self._executor.execute(intent, human_approved=human_approved)
        except ExecutionError as exc:
            self._conn.execute(
                "UPDATE pending_reviews SET execution_result=? WHERE id=? AND account=?",
                (json.dumps({"error": str(exc)}), review_id, self._account))
            self._conn.commit()
            raise
        self._conn.execute(
            "UPDATE pending_reviews SET execution_result=? WHERE id=? AND account=?",
            (result.model_dump_json(), review_id, self._account))
        self._conn.commit()
        return result

    def _approve_option_order(self, review_id: int) -> OptionApprovalResult:
        row = self.get(review_id)
        if row["status"] != "pending":
            raise ReviewError(f"review {review_id} is {row['status']}, not pending")
        try:
            instruction = OptionInstruction.model_validate_json(row["intent"] or "")
        except (ValidationError, ValueError) as exc:
            raise ReviewError(
                f"review {review_id} has corrupt option instruction: {exc}") from exc
        # Before claiming: a closed-market approval must leave the row pending
        # (Alpaca's option venue rejects closed-market orders -- incident
        # 2026-08-28).
        if not market_hours.is_us_market_open():
            raise ReviewError(OPTION_MARKET_CLOSED_MESSAGE)
        executor = self._executor
        if executor is None or getattr(executor, "options_backend", None) is None:
            raise ReviewError("approve requires the options backend "
                              "(options trading is disabled)")

        resolved_ts = datetime.now(UTC).isoformat()
        cur = self._conn.execute(
            "UPDATE pending_reviews SET status=?, resolved_ts=?,"
            " approval_token_hash=NULL, token_expires_ts=NULL "
            "WHERE id=? AND status=? AND account=?",
            ("approved", resolved_ts, review_id, "pending", self._account))
        self._conn.commit()
        if cur.rowcount == 0:
            row = self.get(review_id)
            raise ReviewError(f"review {review_id} is {row['status']}, not pending")

        snapshot = json.loads(row["snapshot"]) if row["snapshot"] else {}
        record: dict = {"op": instruction.op, "preview": snapshot.get("preview")}
        try:
            if instruction.op == "buy":
                result = self._run_option_buy(executor, instruction, record)
            else:
                result = self._run_option_close(executor, instruction)
        except ExecutionError as exc:
            record["error"] = str(exc)
            self._write_execution_result(review_id, record)
            raise
        record["summary"] = result.summary
        record["reasons"] = result.reasons
        record["results"] = [json.loads(r.model_dump_json()) for r in result.results]
        self._write_execution_result(review_id, record)
        return result

    def _write_execution_result(self, review_id: int, record: dict) -> None:
        self._conn.execute(
            "UPDATE pending_reviews SET execution_result=? WHERE id=? AND account=?",
            (json.dumps(record, default=_json_default), review_id, self._account))
        self._conn.commit()

    @staticmethod
    def _run_option_buy(executor, instruction: OptionInstruction,
                        record: dict) -> OptionApprovalResult:
        try:
            spot = executor.data.get_quote(instruction.underlying).price
            pick = executor.options_backend.pick_contract(
                instruction.underlying, instruction.right, instruction.min_dte,
                instruction.otm_pct, instruction.budget, spot)
        except Exception as exc:  # claimed; must surface as ExecutionError
            raise ExecutionError(f"could not re-price the option at approval: {exc}") from exc
        record["spot_at_approval"] = str(spot)
        if pick is None:
            record["picked"] = None
            return OptionApprovalResult(
                submitted=False,
                summary="no affordable option contract at approval — nothing bought")
        record["picked"] = json.loads(pick.model_dump_json())
        try:
            intent = OptionIntent(
                underlying=instruction.underlying, right=instruction.right,
                occ_symbol=pick.occ_symbol, side=OrderSide.BUY, qty=pick.qty,
                est_premium=pick.est_premium, reason=instruction.reason,
                strategy_id=instruction.strategy_id)
            res = executor.execute_option(intent)
        except ExecutionError:
            # Already the right shape (a placed-or-not-placed order status
            # `_approve_option_order`'s caller already knows how to record)
            # -- propagate unchanged.
            raise
        except Exception as exc:
            # Minor 5: this used to sit outside any try -- a non-
            # `ExecutionError` here (a bad `OptionIntent` construction, a
            # broker client raising something else entirely) left the row
            # "approved" with no `execution_result` at all and a bare 500
            # on the web. Wrapping it lets `_approve_option_order`'s
            # existing `except ExecutionError` handler record op/preview/
            # error for this row the same as every other failure mode.
            raise ExecutionError(
                f"option order failed after approval: {exc}") from exc
        if res.submitted:
            return OptionApprovalResult(
                submitted=True,
                summary=f"bought {pick.qty}x {pick.occ_symbol} (est. ${pick.est_premium:,.2f})",
                results=[res])
        reasons = list(res.decision.reasons)
        return OptionApprovalResult(
            submitted=False, summary="rejected by the risk gate: " + "; ".join(reasons),
            reasons=reasons, results=[res])

    @staticmethod
    def _run_option_close(executor, instruction: OptionInstruction) -> OptionApprovalResult:
        try:
            positions = executor.broker.get_positions()
        except Exception as exc:  # claimed; must surface as ExecutionError
            raise ExecutionError(f"could not read positions at approval: {exc}") from exc
        # Filter/parse/build/execute mechanics now live in the shared
        # close_underlying_options (execution.py) -- Sentinel._dispatch_
        # close_options used to duplicate this whole block almost line for
        # line. This method keeps only its own presentation: the "no
        # positions left" outcome and the "closed .../problems: ..."
        # summary text, unchanged from before the extraction.
        outcome = close_underlying_options(
            executor, instruction.underlying, positions,
            reason=instruction.reason, strategy_id=instruction.strategy_id)
        if not outcome.legs:
            return OptionApprovalResult(submitted=False,
                                        summary="no option positions left to close")
        closed: list[str] = []
        issues: list[str] = []
        results: list[ExecutionResult] = []
        for leg in outcome.legs:
            ticker = leg.position.ticker
            if leg.error is not None:
                # I1: `leg.error` covers every exception `execute_option`
                # (or building its `OptionIntent`) can raise for this leg,
                # including `ExecutionError` -- which `execute_option` can
                # raise even AFTER genuinely placing the order (an
                # unparseable response, a missing id; see its own
                # docstring). That's not the same as a risk-gate rejection
                # (handled below, via `leg.result`), which never places
                # anything -- so this leg's fate is honestly unknown, not
                # "not placed".
                issues.append(f"{ticker}: order status unknown — {leg.error}")
                continue
            results.append(leg.result)
            if leg.result.submitted:
                closed.append(f"{ticker} x{int(leg.position.qty)}")
            else:
                issues.append(f"{ticker}: " + "; ".join(leg.result.decision.reasons))
        pieces = []
        if closed:
            pieces.append("closed " + ", ".join(closed))
        if issues:
            pieces.append("problems: " + "; ".join(issues))
        return OptionApprovalResult(submitted=bool(closed), summary="; ".join(pieces),
                                    reasons=issues, results=results)

    def _approve_revision(self, review_id: int) -> None:
        # Mirrors `_approve_order`'s shape: reject up front (before touching
        # the row) if approval can't possibly succeed, fetch + status-check,
        # atomically claim, then act and record the outcome on the claimed
        # row.
        if self._revision_applier is None:
            raise ReviewError(
                "approve requires a revision applier (none configured)")
        row = self.get(review_id)
        if row["status"] != "pending":
            raise ReviewError(f"review {review_id} is {row['status']}, not pending")

        # Parse the snapshot BEFORE claiming: mirrors `_approve_order`'s
        # pre-claim intent parse (see the comment there). A malformed
        # snapshot must leave the review pending -- not stuck "approved"
        # with a NULL execution_result and no audit trail of what went
        # wrong. `old_yaml` is the base this proposal was drafted against --
        # threaded through to the applier so it can compare it to the
        # file's CURRENT text (Finding 1: the applier's own re-validation
        # is a pure function of already-validated args and can never
        # observe a file that changed underneath a stale sibling proposal).
        try:
            snapshot = json.loads(row["snapshot"])
            new_yaml = snapshot["new_yaml"]
            old_yaml = snapshot["old_yaml"]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ReviewError(
                f"review {review_id} has corrupt snapshot: {exc}") from exc
        # `.get(..., old_yaml == "")` rather than a bare `["is_new"]`: rows
        # inserted before `is_new` existed on the snapshot (pre-fix chat/
        # reflection rows already sitting in `pending_reviews`) fall back to
        # the old sentinel convention so they keep resolving exactly as they
        # did before this fix, instead of raising on a missing key.
        is_new = snapshot.get("is_new", old_yaml == "")

        # Atomically claim the review, same pattern as the order path
        # (including the M5 token-clearing -- see the comment there).
        resolved_ts = datetime.now(UTC).isoformat()
        cur = self._conn.execute(
            "UPDATE pending_reviews SET status=?, resolved_ts=?,"
            " approval_token_hash=NULL, token_expires_ts=NULL "
            "WHERE id=? AND status=? AND account=?",
            ("approved", resolved_ts, review_id, "pending", self._account))
        self._conn.commit()
        if cur.rowcount == 0:
            row = self.get(review_id)
            raise ReviewError(f"review {review_id} is {row['status']}, not pending")

        try:
            self._revision_applier(
                row["strategy_id"], new_yaml, old_yaml, row["source"], is_new)
        except RevisionValidationError:
            # Spec §④: a same-strategy proposal approved after an earlier
            # one already changed the file must fail revalidation without
            # getting stuck "approved" -- the row goes back to "pending" so
            # the user can still reject it.
            #
            # LOUD INVARIANT (Task 3's applier depends on this): validation
            # ALWAYS runs before any file write. RevisionValidationError
            # therefore only ever fires pre-write, so rolling this claim
            # back to "pending" is safe -- there is nothing on disk to
            # undo. If the applier is ever changed to validate *after*
            # writing, this rollback becomes unsafe and must be revisited.
            self._conn.execute(
                "UPDATE pending_reviews SET status=?, resolved_ts=?"
                " WHERE id=? AND account=?",
                ("pending", None, review_id, self._account))
            self._conn.commit()
            raise
        except Exception as exc:
            # Any other applier failure (e.g. a disk write / os.replace
            # failing AFTER validation already passed) is NOT safely
            # retryable -- the file may already be half-written -- so
            # unlike RevisionValidationError above, the claim stays
            # "approved" (already committed) with the failure recorded for
            # an auditable trail, mirroring the order path's
            # ExecutionError handling.
            self._conn.execute(
                "UPDATE pending_reviews SET execution_result=? WHERE id=? AND account=?",
                (json.dumps({"error": str(exc)}), review_id, self._account))
            self._conn.commit()
            raise
        # Success: a small non-null marker, not the order path's full
        # ExecutionResult JSON (there's no execution result for a file
        # write) -- keeps `execution_result` a reliable "has this row been
        # acted on" signal rather than leaving it ambiguously NULL.
        self._conn.execute(
            "UPDATE pending_reviews SET execution_result=? WHERE id=? AND account=?",
            (json.dumps({"applied": True}), review_id, self._account))
        self._conn.commit()

    def _approve_shadow_edit(self, review_id: int) -> None:
        # Mirrors `_approve_revision`'s shape exactly: reject up front if
        # approval can't possibly succeed, fetch + status-check, parse the
        # snapshot BEFORE claiming (a corrupt snapshot must leave the row
        # pending, not stuck "approved" with nothing applied), atomically
        # claim, then act and record the outcome on the claimed row.
        if self._shadow_edit_applier is None:
            raise ReviewError(
                "approve requires a shadow edit applier (none configured)")
        row = self.get(review_id)
        if row["status"] != "pending":
            raise ReviewError(f"review {review_id} is {row['status']}, not pending")

        try:
            snapshot = json.loads(row["snapshot"])
            op = snapshot["op"]
            args = snapshot["args"]
            before = snapshot["before"]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ReviewError(
                f"review {review_id} has corrupt snapshot: {exc}") from exc

        # Captured BEFORE the claim below clears them -- a stale-ledger
        # RevisionValidationError (unlike a corrupt-snapshot or "already
        # resolved" failure above) means nothing was actually written, so
        # this proposal is still exactly as approvable as it was a moment
        # ago; the rollback branch below restores these so the same
        # approve-by-link token still consumes on retry, instead of dying
        # here and forcing a brand-new proposal for what may be a purely
        # transient staleness race.
        token_hash = row["approval_token_hash"]
        token_expires = row["token_expires_ts"]

        resolved_ts = datetime.now(UTC).isoformat()
        cur = self._conn.execute(
            "UPDATE pending_reviews SET status=?, resolved_ts=?,"
            " approval_token_hash=NULL, token_expires_ts=NULL "
            "WHERE id=? AND status=? AND account=?",
            ("approved", resolved_ts, review_id, "pending", self._account))
        self._conn.commit()
        if cur.rowcount == 0:
            row = self.get(review_id)
            raise ReviewError(f"review {review_id} is {row['status']}, not pending")

        try:
            self._shadow_edit_applier(op, args, before)
        except RevisionValidationError:
            # Same rollback-to-pending contract as `_approve_revision`'s own
            # RevisionValidationError handling -- see the LOUD INVARIANT
            # comment there. `apply_shadow_edit_factory` guarantees every
            # staleness/bad-arg/ledger-ValueError check runs (and raises
            # this, and only this) before its own `conn.transaction()`
            # block ever opens, so there is nothing on the ledger to undo.
            #
            # Also restores the approval-link token captured above -- the
            # claim UPDATE just cleared it, but nothing actually applied, so
            # leaving it cleared would kill the approve link permanently
            # while the message ("re-propose") reads like the row is still
            # actionable. Restoring it means the SAME link still consumes on
            # a retry (e.g. once the ledger settles back to what the
            # proposal expected), rather than only a brand-new proposal
            # working.
            self._conn.execute(
                "UPDATE pending_reviews SET status=?, resolved_ts=?,"
                " approval_token_hash=?, token_expires_ts=?"
                " WHERE id=? AND account=?",
                ("pending", None, token_hash, token_expires, review_id, self._account))
            self._conn.commit()
            raise
        except Exception as exc:
            # Not safely retryable (a write may have partially landed even
            # though the applier's own transaction is meant to prevent
            # that) -- claim stays "approved" with the failure recorded,
            # mirroring the order/revision paths' own handling.
            self._conn.execute(
                "UPDATE pending_reviews SET execution_result=? WHERE id=? AND account=?",
                (json.dumps({"error": str(exc)}), review_id, self._account))
            self._conn.commit()
            raise
        self._conn.execute(
            "UPDATE pending_reviews SET execution_result=? WHERE id=? AND account=?",
            (json.dumps({"applied": True}), review_id, self._account))
        self._conn.commit()

    def attach_analysis(self, review_id: int, analysis_json: str) -> None:
        self._conn.execute(
            "UPDATE pending_reviews SET agent_analysis = ? WHERE id = ? AND account = ?",
            (analysis_json, review_id, self._account))
        self._conn.commit()

    def attach_brief(self, review_id: int, brief: dict) -> None:
        """Store an accepted decision brief (allpath_trade/card_brief.py).
        Display only: it never changes the row's status."""
        self._conn.execute(
            "UPDATE pending_reviews SET decision_brief = ? WHERE id = ? AND account = ?",
            (json.dumps(brief), review_id, self._account))
        self._conn.commit()

    def record_brief_drop(self, review_id: int, drop: dict | None) -> None:
        """Keep what the grounding check dropped from a decision brief (the
        raw text and the reason), or clear it with None. Evidence only: no
        card or page shows it and it never changes the row's status."""
        self._conn.execute(
            "UPDATE pending_reviews SET brief_drop = ? WHERE id = ? AND account = ?",
            (json.dumps(drop) if drop else None, review_id, self._account))
        self._conn.commit()

    def record_card_format(self, review_id: int, card_format: str) -> None:
        """Note which card layout this review's notification used
        (allpath_trade/compact_cards.py). Bookkeeping for the research
        exports: it never changes the row's status."""
        self._conn.execute(
            "UPDATE pending_reviews SET card_format = ? WHERE id = ? AND account = ?",
            (card_format, review_id, self._account))
        self._conn.commit()

    def record_card_lang(self, review_id: int, lang: str) -> None:
        """The language of the card sent for this review (AGENT_LANGUAGE,
        allpath_trade/i18n.py), recorded like `card_format`. Only written
        for a non-English card; NULL means English."""
        self._conn.execute(
            "UPDATE pending_reviews SET card_lang=? WHERE id=? AND account=?",
            (lang, review_id, self._account))
        self._conn.commit()

    def set_hold_reason(self, review_id: int, reason: str) -> None:
        """TDSC red-team F1: record why the auto regime left this revision
        for a human. Display only; the row stays pending and approvable."""
        self._conn.execute(
            "UPDATE pending_reviews SET hold_reason = ? WHERE id = ? AND account = ?",
            (reason, review_id, self._account))
        self._conn.commit()

    def reject(self, review_id: int, note: str = "") -> None:
        # Fetch row first to check existence
        row = self.get(review_id)
        if row["status"] != "pending":
            raise ReviewError(f"review {review_id} is {row['status']}, not pending")

        # Atomically claim the review to prevent concurrent execution (M5:
        # clears the approval-link token too -- see _approve_order's comment).
        resolved_ts = datetime.now(UTC).isoformat()
        cur = self._conn.execute(
            "UPDATE pending_reviews SET status=?, resolved_ts=?, resolution_note=?,"
            " approval_token_hash=NULL, token_expires_ts=NULL "
            "WHERE id=? AND status=? AND account=?",
            ("rejected", resolved_ts, note, review_id, "pending", self._account))
        self._conn.commit()
        if cur.rowcount == 0:
            # Someone else already claimed this review
            row = self.get(review_id)
            raise ReviewError(f"review {review_id} is {row['status']}, not pending")
