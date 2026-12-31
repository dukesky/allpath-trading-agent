from __future__ import annotations

import re
import sys
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial

from allpath_trade import i18n
from allpath_trade.agent.action_tools import register_action_tools
from allpath_trade.agent.attachments import (
    IMAGE_UNSUPPORTED_REPLY,
    ImageAttachment,
    display_for,
)
from allpath_trade.agent.compact import Compactor
from allpath_trade.agent.context import (
    CONCISE_REPLY_NOTE,
    build_system_prompt,
    load_identity,
)
from allpath_trade.agent.loop import AgentSession
from allpath_trade.agent.memory_tools import register_memory_tools
from allpath_trade.agent.readonly_tools import register_readonly_tools
from allpath_trade.agent.tools import ToolRegistry, fence_external
from allpath_trade.config import account_flag
from allpath_trade.llm.base import LLMImageUnsupported
from allpath_trade.llm.health import failure_kind, friendly_llm_notice, is_llm_error_notice
from allpath_trade.store.accounts import DEFAULT_ACCOUNT, is_valid_account
from allpath_trade.web.order_sink import QueueingOrderSink

SNAPSHOT_TTL_SECONDS = 30 * 60


class ChatService:
    """One conversation, forever -- for ONE account.

    The user never picks or creates a session — the process resumes the latest
    conversation and the Compactor keeps it inside the context budget. The
    system-prompt snapshot is frozen for cache stability, so it is rebuilt once
    it is older than SNAPSHOT_TTL_SECONDS; a long-lived server would otherwise
    reason about yesterday's positions.

    This object is shared by every request in the process FOR ITS ACCOUNT --
    shadow-dual-active T5: `web/app.py`'s `create_app` builds one instance per
    entry in `store.accounts.ACCOUNTS` (`app.state.chat_services`), each
    reading its account's own bundle (queue/strategies/memory/conversations)
    through `self.holder.get()` + `account_ctx.bundle_for` at `_build()` time
    -- separate conversation history, separate memory context, separate
    pending queue, per account; the personal-profile memory layer and every
    genuinely process-wide object (LLM client config, notifier, app_state)
    are still shared, since `bundle_for` returns the SAME `Components` object
    for the paper account and `MemoryStore.path_for("profile", ...)` always
    resolves to the shared root file regardless of account (see
    `memory/store.py`). `_turn_lock` serializes anything that mutates the
    underlying AgentSession's history (a chat turn, or an out-of-band note
    like an approval) so two concurrent requests can never interleave writes
    to the same in-memory list — the second waits for the first to finish
    rather than racing it. Each account's ChatService has its OWN
    `_turn_lock`/`_session` -- a long-running shadow turn never blocks a
    concurrent paper one, matching the two pipelines' general "own everything,
    isolated" design."""

    def __init__(self, holder, account: str = DEFAULT_ACCOUNT,
                 llm_builder: Callable | None = None) -> None:
        if not is_valid_account(account):
            raise ValueError(f"invalid account: {account!r}")
        self.holder = holder
        self.account = account
        # Only `allpath-trade demo` passes one (demo_chat.build_demo_llm:
        # the real client with a key, a scripted one without). None, the
        # default for `serve` and everything else, means llm.factory.build_llm.
        self._llm_builder = llm_builder
        self._lock = threading.Lock()
        self._turn_lock = threading.Lock()
        self._session: AgentSession | None = None
        self._built_at = 0.0
        self.activity: list[str] = []
        self._mirror: Callable[[str, str, str], None] | None = None
        self._lang = "en"
        # V2 Track A: the live-turn feed. `bus` (web/bus.py) is set by
        # create_app; None (tests that build a bare ChatService) means no
        # events, exactly the old behaviour. `_turn` is the in-flight turn,
        # read by the stream's listener and by `in_flight()`; only ever set
        # and cleared under `_turn_lock`.
        self.bus = None
        self._turn: dict | None = None
        # V2 track D (owner_confirm.Notices): what code shows the owner at
        # the end of a reply when a tool recorded something for them to
        # confirm. Only track D tools ever add to it; empty = reply untouched.
        from allpath_trade.owner_confirm import Notices

        self.notices = Notices()
        # Set by the Telegram poller for a forwarded or quoted message: the
        # stored turn is marked as not the owner's own plain words.
        self.next_turn_not_plain = False
        self._rebuild_after_turn = False
        self.last_failure: str | None = None
        # What finish_first_session(outcome="completed") runs on completion
        # (the plan import, PLAN_PROFILE only), kept so code can end the
        # interview the same way when the model does not (`_after_turn`).
        self._interview_on_complete: Callable[[], str] | None = None

    def _stock_check(self, c, b, store, conversation_id: int):
        """allpath_trade/named_stock.py for this conversation. Off during
        the first conversation, where the agent is asked to suggest."""
        from allpath_trade.named_stock import StockCheck

        def known() -> set[str]:
            tickers = {d.position.ticker for d in b.strategies.load_all(status=None, errors=[])}
            try:
                tickers |= {p.ticker for p in b.broker.get_positions()}
            except Exception as exc:  # noqa: BLE001 -- the strategies are enough
                print(f"[chat] holdings not read for the stock check: {exc}", file=sys.stderr)
            return tickers

        return StockCheck(lambda: store.recent_turns(conversation_id), known, self.account,
                          skip=lambda: _interview_active(c.app_state, self.account))

    def _rebuild_when_turn_ends(self) -> None:
        self._rebuild_after_turn = True

    def _stale(self) -> bool:
        age = datetime.now(UTC).timestamp() - self._built_at
        return age > SNAPSHOT_TTL_SECONDS

    def invalidate(self) -> None:
        """Discard the cached session so the next `session()` call rebuilds
        via `_build()`, which re-resolves everything (LLM client, tools,
        prompt) through `self.holder.get()` -- picking up whatever Components
        a settings save just installed.

        This object is now constructed once at app startup and shared with
        the Telegram poller (Task 3), so a settings save can no longer just
        replace `app.state.chat_service` with a fresh instance the way the
        old lazy-`_service()` reset did (`request.app.state.chat = None`) --
        that would leave the poller holding a stale, orphaned ChatService
        while the web route got a new one, splitting the shared turn lock
        and conversation the whole hoist-to-startup design exists to keep
        unified. Invalidating just the cached session preserves identity
        while still forcing the next turn to pick up new config."""
        with self._lock:
            self._session = None

    def session(self) -> AgentSession:
        with self._lock:
            if self._session is None or self._stale():
                self._session = self._build()
                self._built_at = datetime.now(UTC).timestamp()
            return self._session

    def _build(self) -> AgentSession:
        from allpath_trade.llm.factory import build_llm
        from allpath_trade.web.account_ctx import bundle_for

        if self._llm_builder is not None:
            build_llm = self._llm_builder
        c = self.holder.get()
        # `b` is this ChatService's own account bundle -- for the paper
        # account this IS `c` itself (see account_ctx.bundle_for's
        # docstring), so nothing about paper's existing single-account
        # behavior changes. `store`/`registry`/the system prompt below all
        # read from `b`, not `c`, for every account-scoped store -- LLM
        # client config, the notifier, and app_state are still read off `c`
        # (genuinely process-wide, shared by both accounts' pipelines).
        b = bundle_for(c, self.account)
        store = b.conversations
        conversation_id = store.latest() or store.start()

        registry = ToolRegistry()
        register_readonly_tools(registry, data=c.data, broker=b.broker,
                                journal=b.journal, strategies=b.strategies,
                                queue=b.queue)
        register_memory_tools(registry, memory=b.memory, search=b.search)
        register_action_tools(
            registry, strategies=b.strategies, executor=b.executor,
            confirm=lambda _prompt: False,
            order_sink=QueueingOrderSink(
                b.queue, b.gate, b.broker, c.data, b.journal, conversation_id,
                notifier=c.notifier, app_state=c.app_state,
                telegram_bot_token=c.settings.telegram_bot_token,
                web_base_url=c.settings.web_base_url, account=self.account,
                strategies=b.strategies),
            # `queue` (not `order_sink`) is draft_strategy's own web-mode
            # discriminator -- see action_tools.py's register_action_tools
            # docstring comment for why the two tools don't share one
            # signal. `conversation_id` is the same stable per-session id
            # order_sink above was built with (store.latest()/start() a few
            # lines up); this is the ChatService's ONE per-request build
            # site, so passing it directly here is as fresh as a callable
            # indirection would be, with none of the extra machinery.
            queue=b.queue, conversation_id=conversation_id,
            notifier=c.notifier, web_base_url=c.settings.web_base_url,
            app_state=c.app_state, telegram_bot_token=c.settings.telegram_bot_token,
            account=self.account,
            # IMPULSE_GUARD: the stored turns, so the owner's confirmation of
            # a paused order is read from what they wrote (owner_confirm.py).
            conversations=store, notify_owner=self.notices.add,
            stock_check=self._stock_check(c, b, store, conversation_id),
            # Decision brief on review cards (allpath_trade/card_brief.py):
            # optional brief_* tool arguments, only with the flag on.
            **({"card_brief": True}
               if account_flag(c.settings, "card_reason_brief", self.account) else {}))
        if self.account == "shadow":
            # shadow-dual-active T6: registered ONLY on the shadow account's
            # own ChatService -- paper's chat build (self.account == "paper")
            # never reaches this branch, so paper's registry has no
            # shadow_set_position/set_cash/remove_position/record_fill tools
            # at all, not merely unused ones. `b.broker` for this account IS
            # the ShadowLedger instance (see app.py's `_build_broker`).
            # `conversation_id_fn` re-reads the same stable id `order_sink`
            # above was built with -- a plain closure, not a mutable ref,
            # since this whole registry is rebuilt fresh on every
            # `ChatService._build` call anyway.
            from allpath_trade.agent.shadow_tools import register_shadow_tools

            register_shadow_tools(
                registry, ledger=b.broker, queue=b.queue,
                conversation_id_fn=lambda: conversation_id,
                confirm=lambda _prompt: False,
                notifier=c.notifier, web_base_url=c.settings.web_base_url,
                app_state=c.app_state,
                telegram_bot_token=c.settings.telegram_bot_token)

        option_holdings = (self.account == "shadow"
                           and account_flag(c.settings, "option_holdings", self.account))
        if option_holdings:
            # Option holdings (allpath_trade/shadow_options.py): enter, mark and
            # close out the long options the owner holds; never trade them.
            from allpath_trade.agent.shadow_tools import register_shadow_option_tools

            register_shadow_option_tools(
                registry, ledger=b.broker, queue=b.queue, data=c.data,
                strategies=b.strategies, conversation_id_fn=lambda: conversation_id,
                notifier=c.notifier, web_base_url=c.settings.web_base_url,
                app_state=c.app_state,
                telegram_bot_token=c.settings.telegram_bot_token)

        holdings_sync = (self.account == "shadow"
                         and account_flag(c.settings, "holdings_sync", self.account))
        if holdings_sync:
            # Holdings sync: one tool that compares what the owner sent with
            # the ledger and queues a reconciliation for their confirmation.
            from allpath_trade.holdings_sync import register_holdings_sync_tool

            register_holdings_sync_tool(
                registry, ledger=b.broker, queue=b.queue, strategies=b.strategies,
                conversation_id_fn=lambda: conversation_id, data=c.data,
                notifier=c.notifier, web_base_url=c.settings.web_base_url,
                app_state=c.app_state,
                telegram_bot_token=c.settings.telegram_bot_token)

        consult = (self.account == "shadow"
                   and account_flag(c.settings, "pre_trade_consult", self.account))
        if consult:
            # Pre-trade consult: the code-computed check the agent must run on
            # any stated intent to trade, and the record of a real fill.
            from allpath_trade.advisor import register_advisor_tools
            from allpath_trade.store.views import ViewStore as _Views

            register_advisor_tools(
                registry, ledger=b.broker, data=c.data, queue=b.queue,
                strategies=b.strategies, views=_Views(c.conn, self.account), conn=c.conn,
                settings=c.settings, conversation_id_fn=lambda: conversation_id,
                account=self.account, notifier=c.notifier,
                web_base_url=c.settings.web_base_url, app_state=c.app_state,
                telegram_bot_token=c.settings.telegram_bot_token,
                notify_owner=self.notices.add)

        plan_on = account_flag(c.settings, "plan_profile", self.account)
        if plan_on:
            # PLAN_PROFILE (allpath_trade/plan_profile.py, V2 track D): read
            # the owner's plan, propose an edit, report their confirmation.
            from allpath_trade.agent.plan_tools import register_plan_tools
            from allpath_trade.plan_profile import PlanStore

            register_plan_tools(
                registry, plans=PlanStore(c.conn, self.account), conversations=store,
                conversation_id=conversation_id, on_changed=self.invalidate,
                on_edits_changed=self._rebuild_when_turn_ends,
                notify_owner=self.notices.add, lang=i18n.of(b.queue),
                broker=b.broker, data=c.data, conn=c.conn, queue=b.queue,
                limits=getattr(getattr(b, "gate", None), "limits", None),
                strategies=getattr(b, "strategies", None),
                first_run=_interview_active(c.app_state, self.account))

        lessons_on = account_flag(c.settings, "lessons", self.account)
        if lessons_on:
            # LESSONS (allpath_trade/lessons.py, V2 track D): propose a lesson,
            # report the owner's answer, retire one at their request.
            from allpath_trade.agent.lesson_tools import register_lesson_tools
            from allpath_trade.lessons import LessonStore

            register_lesson_tools(
                registry, lessons=LessonStore(c.conn, self.account), conversations=store,
                conversation_id=conversation_id, notify_owner=self.notices.add,
                on_changed=self.invalidate, lang=i18n.of(b.queue))

        habits_on = account_flag(c.settings, "habits", self.account)
        if habits_on:
            # HABITS (allpath_trade/habits.py): read what code found, propose
            # a focus or ending one, report the owner's answer.
            from allpath_trade.agent.habit_tools import register_habit_tools
            from allpath_trade.habit_store import HabitStore

            register_habit_tools(
                registry, store=HabitStore(c.conn, self.account), conversations=store,
                conversation_id=conversation_id, notify_owner=self.notices.add,
                on_changed=self.invalidate, lang=i18n.of(b.queue))

        morning_note_on = account_flag(c.settings, "morning_note", self.account)
        checkin = morning_note_on or (
            self.account == "shadow" and c.settings.shadow_daily_checkin)
        if checkin:
            # Shadow check-in pilot (spec 2026-11-06-shadow-checkin-design.md):
            # shadow-only and flag-gated, so with the flag off -- and on paper
            # always -- the registry and prompt are exactly what they were.
            from allpath_trade.agent.view_tools import register_view_tools
            from allpath_trade.store.views import ViewStore

            register_view_tools(registry, views=ViewStore(c.conn, self.account))

        # AGENT_LANGUAGE=auto: chat replies follow the owner's language.
        # Passed only when set, so every other install makes the old call.
        auto = {"reply_language": "auto"} if _reply_language(c.settings, self.account) == "auto" else {}
        prompt = build_system_prompt(
            identity=load_identity(), broker=b.broker, journal=b.journal,
            strategies=b.strategies, queue=b.queue, memory=b.memory,
            account=self.account, **i18n.lang_kw(b.queue), **auto)
        # AGENT_LANGUAGE: recorded on each stored turn (like card_format on a
        # review), so the research exports can separate the conditions.
        self._lang = i18n.of(b.queue)
        if checkin:
            from allpath_trade.checkin import CHECKIN_CHAT_NOTE

            if morning_note_on:  # the note asks, not the evening check-in
                from allpath_trade.morning_note import CHAT_NOTE as CHECKIN_CHAT_NOTE

            prompt = f"{prompt}\n{CHECKIN_CHAT_NOTE}"
        from allpath_trade.named_stock import WHICH_STOCK_NOTE

        prompt = f"{prompt}\n{WHICH_STOCK_NOTE}"
        # Per-account flags (config.account_flag), off by default: with both
        # off the prompt is byte-for-byte what it was -- paper's live
        # experiment depends on that.
        if option_holdings:
            from allpath_trade.shadow_options import OPTION_HOLDINGS_CHAT_NOTE

            prompt = f"{prompt}\n{OPTION_HOLDINGS_CHAT_NOTE}"
        if consult:
            from allpath_trade.advisor import PRE_TRADE_CHAT_NOTE

            prompt = f"{prompt}\n{PRE_TRADE_CHAT_NOTE}"
        if holdings_sync:
            from allpath_trade.holdings_sync import HOLDINGS_SYNC_CHAT_NOTE

            prompt = f"{prompt}\n{HOLDINGS_SYNC_CHAT_NOTE}"
        if plan_on:
            from allpath_trade.plan_profile import PlanStore, prompt_section

            plans = PlanStore(c.conn, self.account)
            prompt = f"{prompt}\n{prompt_section(plans.get(), plans)}"
        if plan_on or account_flag(c.settings, "impulse_guard", self.account):
            from allpath_trade.impulse_guard import TRADE_REQUEST_NOTE

            prompt = f"{prompt}\n{TRADE_REQUEST_NOTE}"
        if lessons_on:
            from allpath_trade import lessons as _lessons

            prompt = (f"{prompt}\n"
                      f"{_lessons.prompt_section(_lessons.LessonStore(c.conn, self.account))}")
        if habits_on:
            from allpath_trade.agent import habit_tools

            prompt = f"{prompt}\n{habit_tools.prompt_section(HabitStore(c.conn, self.account))}"
        if account_flag(c.settings, "telegram_order_threads", self.account):
            from allpath_trade.order_threads import ORDER_THREAD_CHAT_NOTE

            prompt = f"{prompt}\n{ORDER_THREAD_CHAT_NOTE}"
        if account_flag(c.settings, "concise_replies", self.account):
            prompt = f"{prompt}\n{CONCISE_REPLY_NOTE}"
        # V2 track C: the first conversation with a new user. Only while the
        # setup wizard's interview is active (allpath_trade/onboarding.py);
        # on every other install nothing is added to the prompt or the tools.
        from allpath_trade import onboarding

        self._interview_on_complete = None
        interview_note = onboarding.interview_prompt_note(
            c.app_state, self.account, b.broker,
            limits=getattr(getattr(b, "gate", None), "limits", None))
        if interview_note:
            prompt = f"{prompt}\n{interview_note}"
            on_complete = None
            if plan_on:
                # V2 integration: the finished interview becomes a proposed
                # plan edit the owner confirms (on /plan or in chat).
                def on_complete(_b=b, _store=store, _cid=conversation_id) -> str:
                    from allpath_trade import owner_confirm
                    from allpath_trade.plan_profile import PlanStore, import_interview

                    plans = PlanStore(c.conn, self.account)
                    if plans.edits(status=None, limit=1):
                        # The model already proposed the plan from the
                        # answers (walks 5 and 6): no second draft of it.
                        return ""
                    result = import_interview(plans, _b.memory)
                    if result["status"] != "proposed":
                        return ""
                    edit = plans.get_edit(result["edit_id"])
                    plans.stamp_edit(edit["id"], owner_confirm.mark(_store, _cid), _cid)
                    self.notices.add(onboarding.plan_draft_notice(edit), key="plan_edit",
                                     on_lost=lambda: plans.unstamp_edit(edit["id"]))
                    return onboarding.PLAN_DRAFT_TOOL_NOTE.format(id=edit["id"])
            onboarding.register_interview_tool(
                registry, app_state=c.app_state, on_finish=self._rebuild_when_turn_ends,
                on_complete=on_complete)
            self._interview_on_complete = on_complete
        # Finding 8: flush durable preferences to curated memory before the
        # older half of the conversation is dropped from context (see
        # Compactor's docstring on on_before_compact). Under Phase 5's
        # one-conversation-forever design there is no "end of chat" here to
        # hang consolidation off of the way cli.py's cmd_chat does -- this
        # hook is the only backstop against losing a preference the user
        # stated once and never repeated. No-op when no LLM is configured
        # (b.consolidator is None in that case) -- this account's own
        # consolidator, not the other account's.
        # F2: `propagate=True` -- see cli.py's cmd_chat for why. Without it,
        # a failed flush here reads to Compactor as an ordinary success and
        # the older messages get summarized and dropped right after the
        # flush meant to preserve them just failed.
        # PLAN_PROFILE / IMPULSE_GUARD: what is waiting for the owner and
        # what was decided lately, read by code. It ends the prompt and is
        # rebuilt at the start of every turn (`send`), so it is always now.
        refresh_prompt = None
        if plan_on or account_flag(c.settings, "impulse_guard", self.account):
            from allpath_trade import owner_status

            base_prompt = prompt

            def refresh_prompt(_conn=c.conn, _plans=plan_on) -> str:
                return f"{base_prompt}\n{owner_status.section(_conn, self.account, plans=_plans)}"

            prompt = refresh_prompt()
        compactor = Compactor(
            build_llm(c.settings, tier="memory", usage_store=c.llm_usage), store,
            budget_tokens=c.settings.context_budget_tokens,
            on_before_compact=(
                partial(b.consolidator.run_post_chat, propagate=True)
                if b.consolidator is not None else None))
        session = AgentSession(
            build_llm(c.settings, tier="chat", usage_store=c.llm_usage),
            registry, prompt, store=store, conversation_id=conversation_id,
            compactor=compactor, on_tool=self._on_tool)
        if refresh_prompt is not None:
            session.refresh_prompt = refresh_prompt
        return session

    # -- V2 Track A: live turn events ---------------------------------------

    def _emit(self, kind: str, **data) -> None:
        bus = self.bus
        turn = self._turn
        if bus is None:
            return
        try:
            bus.publish({"type": kind, "account": self.account,
                         "turn_id": turn["id"] if turn else None, **data})
        except Exception as exc:  # noqa: BLE001 -- the feed must never break a turn
            print(f"[warning] chat event publish failed: {exc}", file=sys.stderr)

    def _delta_sink(self):
        if self._turn is None or self.bus is None:
            return None
        return lambda text: self._emit("chat.delta", text=text)

    def _on_llm_call(self) -> None:
        if self._turn is not None:
            self._turn["calls"] += 1
            self._emit("chat.thinking", step=self._turn["calls"])

    def _on_tool(self, call) -> None:
        self.activity.append(call.name)
        if self._turn is not None:
            self._turn["tools"].append(call.name)
            self._emit("chat.tool", name=call.name, summary=_tool_summary(call.arguments))

    def in_flight(self) -> dict | None:
        """The running turn, if any: `{"id", "text", "source", "tools"}`."""
        turn = self._turn
        if turn is None:
            return None
        return {"id": turn["id"], "text": turn["text"], "source": turn["source"],
                "tools": list(turn["tools"])}

    def context_sharing(self) -> bool:
        """Whether a Desk send's `context` (the selected ticker/strategy) is
        passed to the model: only for an account with DESK_CONTEXT,
        PLAN_PROFILE or IMPULSE_GUARD on. Off, the context is ignored
        entirely."""
        try:
            settings = self.holder.get().settings
        except Exception:  # noqa: BLE001 -- no components: nothing is shared
            return False
        return any(account_flag(settings, flag, self.account)
                   for flag in ("desk_context", "plan_profile", "impulse_guard"))

    def send(self, text: str, source: str = "web",
             images: list[ImageAttachment] | None = None,
             context: dict | None = None, turn_id: str | None = None,
             kickoff: bool = False) -> str:
        """`images` (setup-wizard T5) ride this ONE turn: run_turn holds them
        on the session (`_pending_images`, cleared in a `finally`) and never
        puts them on the message dict at all -- `loop._with_images` injects
        them into the throwaway list built for each `llm.complete` call. So
        nothing durable, and nothing that reads history even mid-turn -- the
        conversation table, the FTS index, `messages()`, the compactor, this
        method's mirror hook -- ever sees bytes.

        `LLMImageUnsupported` is the one LLM error this method answers for
        itself: it means the configured chat model has no vision input at
        all, which the user can fix (a different CHAT_MODEL) or work around
        (type the positions). run_turn deliberately lets it propagate
        rather than folding it into the generic "(llm error: ...)" notice,
        so the reply is recorded here through the session's own append --
        the turn shows up in history like any other, on this page and in
        the mirror. Every other LLMError keeps the existing notice path
        (run_turn returns it as the reply text).

        `kickoff` (only `/onboarding/interview/start` passes it): this is the
        app's opening message of the first conversation. If the model does
        not answer it, the exchange is removed again and the interview goes
        back to not started (onboarding.after_turn), so it can be started
        once the model works and its context starts clean. `last_failure`
        is the plain failure kind of the turn (llm/health.failure_kind), or
        None when the model answered."""
        with self._turn_lock:
            self.activity = []
            self._turn = {"id": turn_id or uuid.uuid4().hex[:12],
                          "text": display_for(images, text),
                          "source": source, "tools": [], "calls": 0}
            self._emit("chat.start", text=self._turn["text"], source=source)
            reply = None
            # What the live feed (`chat.done`, web clients only) shows. The
            # same as `reply` unless the model did not answer: then the plain
            # line plus `failed`, as history_payload gives it. `reply` itself
            # -- returned, mirrored to Telegram, stored -- never changes.
            web_reply = None
            web_failed = None
            discarded = False
            try:
                session = self.session()
                extra = {"source": source}
                if self.next_turn_not_plain:
                    self.next_turn_not_plain = False
                    # Bookkeeping only (never sent to the model): read by
                    # owner_confirm.py and named_stock.py.
                    extra["not_plain"] = True
                if self._lang != "en":
                    extra["lang"] = self._lang
                # Only an account with a V2 advisor flag on shares the Desk
                # selection; otherwise `context` is ignored and the turn (model
                # input and stored row) is exactly what the /chat page sends.
                note = desk_context_note(context) if context and self.context_sharing() else ""
                model_text = text
                if note:
                    # V2 Track A: what the user is looking at on the Desk
                    # rides the model's copy of the message only; the
                    # transcript (`display`) shows exactly what they typed.
                    model_text = f"{text}\n\n{note}"
                    extra["display"] = text
                    extra["ui_context"] = {k: v for k, v in (context or {}).items()
                                           if k in ("ticker", "strategy_id")}
                # Streaming (web/llm_stream.py) wraps the session's client for
                # this turn only, so `session.llm` is the plain client again
                # the moment the turn ends.
                from allpath_trade.web.llm_stream import StreamingLLM

                plain_llm = session.llm
                if self.bus is not None:
                    session.llm = StreamingLLM(plain_llm, listener=self._delta_sink,
                                               on_call=self._on_llm_call)
                refresh = getattr(session, "refresh_prompt", None)
                if refresh is not None:
                    # What is waiting / was decided, as the app says it now.
                    try:
                        session.system_prompt = refresh()
                    except Exception as exc:  # noqa: BLE001 -- keep the last one
                        print(f"[chat] status section not refreshed: {exc}", file=sys.stderr)
                self.notices.drain()  # nothing left over from an earlier turn
                self.last_failure = None
                mark = (session.store.last_turn_id(session.conversation_id)
                        if kickoff and getattr(session, "store", None) is not None
                        and session.conversation_id is not None else None)
                try:
                    reply = session.run_turn(model_text, extra=extra, images=images)
                except LLMImageUnsupported:
                    reply = IMAGE_UNSUPPORTED_REPLY
                    session._append({"role": "assistant", "content": reply})
                finally:
                    session.llm = plain_llm
                web_reply, web_failed = _web_reply(reply)
                if getattr(session, "last_error", None) is not None:
                    self.last_failure = failure_kind(session.last_error)
                    # The person sees a plain line (web/api/chat.py); the
                    # log keeps only the kind (details are in llm_failures).
                    print(f"[chat] {self.account}: the AI model did not answer "
                          f"({self.last_failure})", file=sys.stderr)
                discarded = self._after_turn(session, kickoff=kickoff, mark=mark)
                # A notice the model already copied into its reply is not
                # shown twice (real-model walk 3: the "Paused, not queued"
                # block appeared twice in one reply).
                shown = [n for n in self.notices.drain()
                         if not _already_in(reply, n)]
                if shown:
                    # Code, not the model, tells the owner what is waiting
                    # for their confirmation (plan edit, paused order, lesson).
                    notice = "\n\n".join(shown)
                    session._append({"role": "assistant", "content": notice,
                                     "kind": "owner_notice"})
                    reply = f"{reply}\n\n{notice}" if reply else notice
                    web_reply = f"{web_reply}\n\n{notice}" if web_reply else notice
            except Exception as exc:
                # A turn that died never showed the owner what its tools
                # recorded for confirmation: withdraw those items.
                self.notices.lost()
                self._emit("chat.error", message=str(exc))
                raise
            finally:
                if self._rebuild_after_turn:
                    # The interview ended during this turn: rebuild the
                    # session (without its instructions) now that the turn's
                    # reply is stored, not mid-turn -- a history read in
                    # between would otherwise cache a session that misses
                    # the closing reply.
                    self._rebuild_after_turn = False
                    self.invalidate()
                if reply is not None:
                    done = {"reply": web_reply, "tools": self._turn["tools"]}
                    if web_failed is not None:
                        done["failed"] = web_failed
                    self._emit("chat.done", **done)
                self._turn = None
        # The mirror gets the placeholder-prefixed text, the same string the
        # transcript shows -- never the bytes, and never a bare "" for an
        # images-only message.
        if discarded:
            return reply  # the failed opening turn is gone: nothing to mirror
        mirror_text = display_for(images, text)
        # Mirroring happens after `_turn_lock` is released (the `with` block
        # above has already exited) -- Task 5's mirror fn does its own
        # thread-pool submit for the actual Telegram HTTP call, but even the
        # synchronous dispatch here must not extend the lock hold, or a
        # slow/hanging mirror would add latency to every web chat turn and
        # block the Telegram poller's own next `send()` behind it.
        self._call_mirror(source, mirror_text, reply)
        return reply

    def _after_turn(self, session: AgentSession, *, kickoff: bool,
                    mark: int | None) -> bool:
        """First-run bookkeeping after a turn (allpath_trade/onboarding.py).
        A no-op on an install that never went through a first setup. Returns
        True when the turn was the failed opening of the first conversation
        and has been removed."""
        from allpath_trade import onboarding

        try:
            app_state = getattr(self.holder.get(), "app_state", None)
            if app_state is None or not onboarding.interview_allowed(app_state):
                return False
            onboarding.after_turn(app_state, self.account, self.last_failure,
                                  kickoff=kickoff)
            if self.last_failure is None and not kickoff:
                self._finish_interview_if_done(app_state)
            if not (kickoff and self.last_failure and mark is not None):
                return False
            session.store.discard_turns_after(session.conversation_id, mark)
            self._rebuild_after_turn = True  # the cached history still has it
            return True
        except Exception as exc:  # noqa: BLE001 -- bookkeeping must never break a turn
            print(f"[warning] first-run bookkeeping failed: {exc}", file=sys.stderr)
            return False

    def _finish_interview_if_done(self, app_state) -> None:
        """End the first conversation in code once its work is visibly done
        (onboarding.interview_work_done), exactly as the model's
        finish_first_session(outcome="completed") would: the plan import
        and its notice (PLAN_PROFILE, only if no plan edit exists yet), and a
        rebuild after this turn so the interview note leaves the prompt."""
        from allpath_trade import onboarding
        from allpath_trade.web.account_ctx import bundle_for

        c = self.holder.get()
        b = bundle_for(c, self.account)
        if not onboarding.interview_work_done(app_state, self.account, c.conn, b.memory):
            return
        onboarding.finish_interview(app_state, on_complete=self._interview_on_complete,
                                    on_finish=self._rebuild_when_turn_ends)

    def set_mirror(self, fn: Callable[[str, str, str], None] | None) -> None:
        """Registers the hook `send`/`note_resolution` call after a turn
        completes, as `fn(source, user_text, reply)`. Direction (push to
        Telegram only for web-sourced turns) is Task 5's `_mirror_to_telegram`
        policy, not this class's concern -- ChatService just fires the hook
        for every source and lets the fn decide. No mirror registered (the
        default) means zero behavior change from pre-Task-4 ChatService.

        `fn=None` clears a previously registered hook -- `_stop_telegram`
        (Finding 3) calls this on shutdown so a mirror hook never outlives
        the executor/queue it was closed over."""
        self._mirror = fn

    def _call_mirror(self, source: str, text: str, reply: str) -> None:
        if self._mirror is None:
            return
        try:
            self._mirror(source, text, reply)
        except Exception as exc:  # noqa: BLE001 — a mirror failure must never
            # surface as a broken chat turn; the turn already completed and
            # the reply already went to the caller by the time this runs.
            print(f"[warning] chat mirror failed: {exc}", file=sys.stderr)

    def messages(self) -> list[dict]:
        return list(self.session().history)

    def demo_prompts(self) -> tuple[str, ...]:
        """Suggested prompts of the keyless demo's scripted model
        (allpath_trade/demo_chat.py). Empty for every real LLM client."""
        return tuple(getattr(self.session().llm, "suggested_prompts", ()))

    def note_resolution(self, line: str, source: str = "web") -> None:
        """Record an out-of-band event (an approval, a fill) in the transcript
        so the agent sees it on its next turn.

        `line` (built in reviews.py's `_echo_resolution`) can carry a
        user-supplied reject note or a raw broker exception message -- text
        this process didn't originate and can't fully trust. A bare
        `"[system] "` text prefix would itself be exactly the kind of
        forgeable marker that matters here: a `[system]`-looking line
        smuggled inside a reject note would read to the model as a second,
        indistinguishable system event. `fence_external` is the same
        machinery already used to
        wall off tool output and consolidation transcripts (readonly_tools.py,
        memory/consolidate.py) -- it neutralizes any embedded fence-breakout
        attempt and tells the model not to treat the contents as instructions,
        so a forged marker inside `line` can't impersonate a real one. The
        unfenced `line` is kept as `display` purely for the human-facing
        transcript (see _chat_messages.html), which renders it distinctly
        from a message the user actually typed rather than showing the raw
        fence.

        Shares `_turn_lock` with `send()`: an approval clicked mid-turn must
        not append into the history while `run_turn` is iterating over it.
        That does mean an approve/reject click during a long-running turn
        waits for the whole turn to finish before the redirect returns --
        state is safe either way (the queue row is committed before this is
        ever called), but the browser hangs for the duration. Left as is:
        the alternative (an out-of-band queue flushed independently of
        `_turn_lock`) trades a UI stall for new interleaving cases this
        module was written specifically to rule out."""
        with self._turn_lock:
            session = self.session()
            session._append({"role": "user", "content": fence_external(line),
                             "kind": "system_note", "display": line})
            # The web feed shows the note in plain words (display only; the
            # stored note above and the mirror below keep `line` as is).
            from allpath_trade.web.note_words import kinds_for_service, note_display

            self._emit("chat.note", text=note_display(line, kinds_for_service(self)))
        # An approval receipt is part of the full record the user chose to
        # mirror (spec §④) -- same hook as send(), fired after the lock.
        # `source` defaults to "web" (the web reviews flow, the original and
        # still most common caller) but a Telegram button-tap resolution
        # (telegram.py's `_resolve_review_callback`) passes source="telegram"
        # so the mirror's direction policy (`_mirror_to_telegram`, which
        # no-ops for source != "web") doesn't push a second, redundant copy
        # of the outcome back into the same Telegram chat that already got
        # the immediate in-channel tap feedback. No agent reply accompanies
        # a resolution note, so `reply` is the empty string; the mirror fn
        # decides what (if anything) to do with that.
        self._call_mirror(source, line, "")


_CONTEXT_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


def _interview_active(app_state, account: str) -> bool:
    """Whether the first conversation (allpath_trade/onboarding.py) is on
    for this account; False on any install that never had one."""
    from allpath_trade import onboarding

    try:
        return bool(app_state is not None
                    and onboarding.interview_prompt_note(app_state, account))
    except Exception:  # noqa: BLE001
        return False


def _reply_language(settings, account: str) -> str:
    """The raw AGENT_LANGUAGE for `account` (`shadow_agent_language` wins on
    shadow when set), lower-cased; "" when unset."""
    value = getattr(settings, "shadow_agent_language", None) if account == "shadow" else None
    if not value:
        value = getattr(settings, "agent_language", "") or ""
    return str(value).strip().lower()


def _already_in(reply: str | None, notice: str) -> bool:
    """Whether `notice` already stands in `reply`, ignoring whitespace and
    the bullet style a model may have changed while copying it."""
    def norm(text: str) -> str:
        text = re.sub(r"[\u2022*\-]\s+", "", str(text))
        return " ".join(text.split()).lower()

    body = norm(notice)
    return bool(reply) and bool(body) and body in norm(reply)


def _web_reply(reply: str | None) -> tuple[str | None, str | None]:
    """`(text, failed)` for the web feed: AgentSession's "(llm error: ...)"
    notice becomes the plain line and its failure kind (llm/health.py);
    anything else passes through with `failed=None`."""
    if is_llm_error_notice(reply):
        return friendly_llm_notice(reply), failure_kind(reply)
    return reply, None


def desk_context_note(context: dict | None) -> str:
    """One bracketed line telling the model what the user has selected on
    the Desk, or "" when nothing usable is selected. Both values are
    re-validated here (a ticker shape, a strategy id the loader accepts), so
    nothing free-form from the browser reaches the prompt."""
    if not context:
        return ""
    from allpath_trade.strategy.loader import is_valid_strategy_id

    ticker = str(context.get("ticker") or "").strip().upper()
    sid = str(context.get("strategy_id") or "").strip()
    parts = []
    if ticker and _CONTEXT_TICKER.match(ticker):
        parts.append(f"ticker {ticker}")
    if sid and is_valid_strategy_id(sid):
        parts.append(f"strategy {sid}")
    if not parts:
        return ""
    return (f"[Desk context: the user has {' and '.join(parts)} selected on screen."
            " Use it only if the message is about it.]")


def _tool_summary(arguments: dict | None, limit: int = 80) -> str:
    """A short, display-only hint of a tool call's arguments for the live
    step list -- the identifying ones first, nothing long."""
    if not arguments:
        return ""
    keys = ("ticker", "strategy_id", "query", "layer", "key", "days")
    picked = [f"{k}={arguments[k]}" for k in keys if k in arguments
              and isinstance(arguments[k], str | int | float)]
    text = ", ".join(picked)
    return text if len(text) <= limit else text[: limit - 1] + "…"
