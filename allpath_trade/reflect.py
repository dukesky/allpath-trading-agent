from __future__ import annotations

import json
import sys
import time as time_module
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any

from allpath_trade import card_brief, compact_cards, decision_memory, i18n
from allpath_trade.agent.compact import Compactor
from allpath_trade.agent.context import build_system_prompt, load_identity
from allpath_trade.agent.loop import AgentSession
from allpath_trade.agent.memory_tools import register_memory_tools
from allpath_trade.agent.readonly_tools import register_readonly_tools
from allpath_trade.agent.reflection_tools import register_reflection_tools
from allpath_trade.agent.tools import ToolRegistry, fence_external
from allpath_trade.config import Settings, account_flag
from allpath_trade.llm.base import LLMClient, LLMResponse
from allpath_trade.notify import events
from allpath_trade.notify.base import Notifier, send_report
from allpath_trade.notify.dispatch import push_telegram_review_queued
from allpath_trade.regime import effective_auto_apply
from allpath_trade.scheduler import ET, ts_to_et_date
from allpath_trade.store.accounts import DEFAULT_ACCOUNT
from allpath_trade.store.app_state import AppState
from allpath_trade.store.reviews import ReviewError, RevisionValidationError
from allpath_trade.store.views import ViewStore
from allpath_trade.strategy.auto_gate import auto_apply_holds
from allpath_trade.strategy.loader import StrategyValidationError, parse_strategy_text

# Per-account flag (config.account_flag): a Telegram card for each still-
# pending revision a nightly reflection proposed. See `_send_revision_cards`.
REVISION_CARDS_FLAG = "reflection_revision_cards"

# Seed-briefing hard caps (spec §②: "种子简报...全部 fence_external 围栏").
# Each is independent -- a chatty observation day can't starve the trades
# block, and vice versa. The per-block char cap is the last-resort backstop
# against any one block blowing past a sane prompt size; for the trades
# block it's the cap that actually *binds* in practice, not MAX_TRADES=30 --
# a 30-trade day with a rendered `reason` (up to 80 chars each, see
# _format_trade) plus the rest of a formatted line comfortably clears 2000
# chars. MAX_TRADE_CHARS is sized (3000) for the realistic 30-trade case;
# trades are already newest-first (TradeJournal.recent is `ORDER BY id
# DESC`), so tail-truncation still drops the oldest trades first, same as
# the plain char cap. The observations block gets its own truncation
# function (_cap_observation_chars) instead, because it's chronologically
# ordered oldest->newest and tail-truncation there would cut the newest
# (most relevant) rows.
MAX_TRADES = 30
MAX_TRADE_CHARS = 3000
MAX_TRADE_REASON_CHARS = 80
MAX_OBSERVATION_LINES = 50
MAX_BLOCK_CHARS = 2000
MAX_STRATEGY_CHARS = 3000
MAX_THESIS_CHARS = 300
MAX_SUMMARY_CHARS = 600

# Finding F4: one shared deadline for the whole day-change quote loop below
# (Reflector._positions_with_change), not a per-ticker timeout -- same
# precedent as web/routes/dashboard.py's QUOTES_BUDGET_SECONDS. Without it, a
# single hung `data.get_quote` call at 16:05 (Yahoo down, DNS wedged, ...)
# stalls not just this one position's day-change but the entire daily chain
# behind it: run_daily blocks, the sentinel's next tick can't start behind
# the same broker/data pool, and the reflection report itself is never
# written. Positions whose quote isn't fetched before the deadline lands
# render "n/a" (the same fallback an individual quote failure already used)
# rather than block indefinitely.
QUOTES_BUDGET_SECONDS = 10


def _monotonic() -> float:
    """Indirection over `time.monotonic` for I8's reflection deadline, so
    tests can drive it by hand (the dashboard's `_utcnow` pattern) instead
    of sleeping through a real 30-minute budget."""
    return time_module.monotonic()


# The text a deadline-expired iteration returns in place of a provider call
# (see _DeadlineGuard). Deliberately NOT a REPORT/SUMMARY-shaped string: it
# has to fail `_parse_report` so `_run` falls into exactly the same
# corrective-wrap-up branch AgentSession's own LIMIT_NOTICE already
# triggers, rather than needing a second, parallel wrap-up path.
DEADLINE_NOTICE = "(stopped: reflection time budget reached — wrapping up)"


class _DeadlineGuard:
    """Wraps this pass's LLMClient to give the reflection session a
    wall-clock bound (I8, `Settings.reflection_deadline_seconds`) alongside
    its tool-call bound.

    Why a wrapper and not a check inside AgentSession's loop: the loop is
    the SHARED agent machine (agent/loop.py, also driving live chat), and
    the deadline is a reflection-specific policy -- a chat session has a
    human watching it and no nightly chain queued behind it. `complete` is
    called exactly once per loop iteration, at the top, so checking here IS
    the "between iterations" check, and it also catches time burned by a
    slow TOOL round-trip, not just by the provider.

    Once expired, `complete` returns `DEADLINE_NOTICE` WITHOUT calling the
    provider: the iteration cap's own exit path (unparseable text -> one
    corrective wrap-up turn) is reused verbatim, so a timed-out pass still
    produces a real report. `_run` clears `enforcing` before that wrap-up
    turn -- the whole point of the deadline is to reach the wrap-up, so
    gating the wrap-up on the same expired deadline would turn every
    timeout into a `failed` row.

    Everything other than `complete` (`model`, and anything a future client
    exposes) forwards to the wrapped client via `__getattr__`."""

    def __init__(self, inner: LLMClient, deadline_seconds: int) -> None:
        self._inner = inner
        self._deadline = (_monotonic() + deadline_seconds
                          if deadline_seconds > 0 else None)
        self.enforcing = True
        self.expired = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def complete(self, messages: list[dict], tools: Any = None):
        if (self.enforcing and self._deadline is not None
                and _monotonic() >= self._deadline):
            self.expired = True
            return LLMResponse(text=DEADLINE_NOTICE)
        return self._inner.complete(messages, tools=tools)


class _TokenTally:
    """Counts input + output tokens over every call of one reflection run --
    session turns, the corrective turn and compactions alike -- for
    `reports.tokens_used` (TDSC R5). Forwards everything else to the client."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.total = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def complete(self, messages: list[dict], tools: Any = None):
        response = self._inner.complete(messages, tools=tools)
        self.total += int(response.input_tokens or 0) + int(response.output_tokens or 0)
        return response


_TRUNCATION_NOTE = "\n... (truncated)"
_FRONT_TRUNCATION_NOTE = "... (older observations truncated)\n"

# Reproduces the literal REPORT/SUMMARY template from REFLECTION_INSTRUCTIONS
# and names the one failure mode that actually recurs: a bare `SUMMARY` line
# is required -- not "## SUMMARY", not "SUMMARY:". This is the one nudge a
# reflection session gets before the run is recorded as failed.
CORRECTIVE_PROMPT = (
    "Your last message did not end with the exact REPORT/SUMMARY structure "
    "this pass requires. Reproduce it now, exactly, nothing else:\n\n"
    "REPORT\n"
    "<Day summary>\n"
    "<Per-strategy check>\n"
    "<Lessons>\n"
    "<Proposals>\n"
    "SUMMARY\n"
    "<3-5 plain sentences suitable for a phone push notification>\n\n"
    "The line containing only the word SUMMARY -- a bare line, not "
    "\"## SUMMARY\" or \"SUMMARY:\" -- marks where the report ends and the "
    "notification text begins. Both sections are required and must be "
    "non-empty."
)

REFLECTION_INSTRUCTIONS = """\
## Daily reflection

You are now running the end-of-day reflection pass, not a live chat with the
user. Nobody is watching this in real time -- the Reports page replays the
transcript afterward, and only a short push-notification summary goes out
immediately. You have no order tool and no way to apply anything yourself:
every conclusion you act on goes through memory_update (curated memory) or
propose_strategy_revision (queued for the user's approval on the Pending
page) -- you are advisory only.

A deterministic seed briefing appears in the first user message below: every
active strategy's thesis and rules, today's trades, today's observations,
today's position day-changes, and the pending queue, each fenced as
external content. Start from those known facts; spend your tool calls
investigating what looks off, not re-deriving what the briefing already
told you.

Your job for today:
1. Review the day against each active strategy's stated thesis and rules
   (list_strategies / read_strategy / get_bars / get_quote / web_search /
   get_portfolio / list_pending_reviews / session_search / memory_read are
   all available).
2. When you reach a durable conclusion worth remembering -- a lesson
   learned, a pattern confirmed or broken -- write it with memory_update.
   Only your own concise conclusions; never paste external content
   verbatim.
3. When a strategy's real-world behavior measurably diverges from its
   stated assumption, propose a fix with propose_strategy_revision,
   including your rationale. Do not propose a revision just because you
   can -- only when something is measurably off.

You have a limited number of tool calls for this pass -- budget them, and
leave enough turns to write the final report.

When you are done, your FINAL message must end with EXACTLY this structure
and nothing after it:

REPORT
<Day summary>
<Per-strategy check>
<Lessons>
<Proposals>
SUMMARY
<3-5 plain sentences suitable for a phone push notification>

The line containing only the word SUMMARY marks where the report ends and
the notification text begins -- both sections are required and must be
non-empty.

Write the whole report and its SUMMARY in English. Both are published to a
public journal page read in English, and the SUMMARY is the push
notification text.
"""


def _et_date(now: datetime | None) -> str:
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(ET).date().isoformat()


def _et_day_bounds_utc(et_date: str) -> tuple[str, str]:
    """UTC ISO bounds of the ET calendar day `et_date`, used only as a cheap
    SQL-level pre-filter (`ObservationLog.window`'s `since_iso`/`until_iso`)
    -- the exact per-row cut still happens with `ts_to_et_date`."""
    d = date.fromisoformat(et_date)
    start_et = datetime.combine(d, time.min, tzinfo=ET)
    end_et = datetime.combine(d, time.max, tzinfo=ET)
    return start_et.astimezone(UTC).isoformat(), end_et.astimezone(UTC).isoformat()


def _parse_report(text: str) -> tuple[str, str] | None:
    """Split on the LAST line that is exactly "SUMMARY" (spec §②). Both the
    report body and the summary must be non-empty, or the transcript doesn't
    actually carry the required structure and this is a parse failure.

    The stored body also has the leading `REPORT` marker line -- and any
    preamble before it (e.g. a stray "Sure, here you go.") -- stripped, so
    `reports.body` starts at the actual report content. This keys off the
    LAST bare `REPORT` line, symmetric with the SUMMARY split. When no
    `REPORT` line is present at all, parsing stays lenient: a message that
    goes straight into report content with a valid SUMMARY split still
    stores -- the parse contract only strictly requires the SUMMARY line."""
    lines = text.splitlines()
    idx = None
    for i, line in enumerate(lines):
        if line.strip() == "SUMMARY":
            idx = i
    if idx is None:
        return None
    report_lines = lines[:idx]
    report_idx = None
    for i, line in enumerate(report_lines):
        if line.strip() == "REPORT":
            report_idx = i
    if report_idx is not None:
        report_lines = report_lines[report_idx + 1:]
    body = "\n".join(report_lines).strip()
    summary = "\n".join(lines[idx + 1:]).strip()
    if not body or not summary:
        return None
    return body, summary


def _cap_chars(text: str, limit: int = MAX_BLOCK_CHARS) -> str:
    """Tail-truncate: keeps the FRONT of `text`, drops the end. Correct for
    every block except observations -- trades are newest-first, strategies
    aren't recency-ordered at all, so preserving the front is the right
    default in both cases."""
    if len(text) <= limit:
        return text
    return text[: max(limit - len(_TRUNCATION_NOTE), 0)] + _TRUNCATION_NOTE


def _cap_observation_chars(text: str, limit: int = MAX_BLOCK_CHARS) -> str:
    """Front-truncate whole lines: keeps the END of `text`, drops the start.
    Observations are chronologically ordered oldest->newest (see
    Reflector._observations_today); on overflow the newest rows -- the
    afternoon and close, exactly what the reflection exists to review --
    must survive, not the stale morning tail that `_cap_chars` would keep."""
    if len(text) <= limit:
        return text
    lines = text.split("\n")
    budget = limit - len(_FRONT_TRUNCATION_NOTE)
    while lines and len("\n".join(lines)) > budget:
        lines.pop(0)
    return _FRONT_TRUNCATION_NOTE + "\n".join(lines)


def _format_trade(t: dict) -> str:
    # Carry-forward from the Task 1 review: "submitted, fill pending" must
    # key off filled_avg_price IS NULL, not filled_qty -- TradeJournal.record
    # always writes filled_qty as a string ("0" included), so filled_qty is
    # never NULL even for a not-yet-filled order; filled_avg_price is the
    # column that's genuinely NULL until a fill is observed.
    size = t.get("qty") or t.get("notional") or "?"
    if t.get("filled_avg_price") is None:
        fill = "submitted, fill pending"
    else:
        fill = f"filled {t.get('filled_qty')} @ {t.get('filled_avg_price')}"
        # Fill-honesty round: append the actual execution time when known,
        # after the existing "filled qty @ price" text (not interleaved
        # with it) so callers still matching that exact substring keep
        # working. filled_at can be absent on rows journaled before this
        # column existed, or if a refresh hasn't landed yet -- degrade to
        # the plain fill line rather than claim a time we don't have.
        filled_at = str(t.get("filled_at") or "")[:19]
        if filled_at:
            fill += f" at {filled_at}"
    line = (f"{str(t.get('ts', ''))[:19]} {t.get('side')} {t.get('ticker')} "
            f"size={size} status={t.get('status')} {fill} "
            f"strategy={t.get('strategy_id') or '-'}")
    reason = str(t.get("reason") or "")[:MAX_TRADE_REASON_CHARS]
    if reason:
        line += f" reason={reason}"
    return line


def _format_observation(o: dict) -> str:
    subject = o.get("subject") or "-"
    return f"{str(o.get('ts', ''))[:19]} [{o.get('source')}/{subject}] {o.get('text')}"


def _format_position(p: dict) -> str:
    note = f" ({p['note']})" if p.get("note") else ""
    return (f"{p.get('ticker')} qty={p.get('qty')} "
            f"avg_entry={p.get('avg_entry_price', 'n/a')} "
            f"day_change={p.get('day_change', 'n/a')}{note}")


def _format_strategy(s: dict) -> str:
    """One strategy's thesis and rules -- the fields build_system_prompt's
    own per-strategy line omits (id/status/rule-states only, see
    agent/context.py:45-49). Without this block the model can only learn a
    strategy's actual thesis/conditions/actions/target via a read_strategy
    tool call, spending part of the 12-call session budget per strategy."""
    thesis = (s.get("thesis") or "").strip()
    if len(thesis) > MAX_THESIS_CHARS:
        thesis = thesis[:MAX_THESIS_CHARS] + "..."
    lines = [(f"{s.get('id')} [{s.get('status')}] {s.get('name')} "
              f"target={s.get('target', 'n/a')}")]
    if thesis:
        lines.append(f"  thesis: {thesis}")
    rules = s.get("rules") or []
    if rules:
        for r in rules:
            lines.append(f"  {r.get('condition')} -> {r.get('action')} "
                         f"[{r.get('state')}]")
    else:
        lines.append("  no rules")
    return "\n".join(lines)


def _format_target(position: Any) -> str:
    """Renders a `strategy.model.PositionPlan`'s target as a display string.
    `_has_target`'s model validator (strategy/model.py) guarantees exactly
    one of `target_weight`/`target_value` is set."""
    if position.target_weight is not None:
        return f"{position.target_weight * 100:.1f}%"
    if position.target_value is not None:
        return f"${position.target_value}"
    return "n/a"


def build_briefing(*, et_date: str, trades: list[dict], observations: list[dict],
                   positions: list[dict], pending_counts: dict[str, int],
                   strategies: list[dict] | None = None,
                   account: str = DEFAULT_ACCOUNT,
                   views: list[dict] | None = None,
                   decisions: list[str] | None = None,
                   plan: list[str] | None = None) -> str:
    """Pure, deterministic seed briefing -- no LLM, no I/O. `trades` /
    `observations` / `positions` / `strategies` are already-fetched plain
    dicts (the Reflector does the DB/broker/data-source/YAML reads); this
    function only formats and caps them. Each block is
    `fence_external`-wrapped independently (spec §②: "全部 fence_external
    围栏") since every value inside ultimately traces back to model-authored
    strings (trade `reason`, observation `text`, strategy `thesis`) or a
    remote price feed -- data, not instructions.

    `account` defaults to `DEFAULT_ACCOUNT` ("paper") so every existing
    direct-format test that predates the shadow account keeps passing
    unchanged; the Reflector's own `_build_briefing` always passes its
    bundle's real account explicitly. Rendered plainly in the header, not
    fenced -- unlike the blocks below it never traces back to model- or
    feed-authored content, it's a fact this function itself is asserting."""
    strategies_block = "\n".join(_format_strategy(s) for s in (strategies or []))
    strategies_block = strategies_block or "no active strategies"

    trades_block = "\n".join(_format_trade(t) for t in trades[:MAX_TRADES])
    trades_block = trades_block or "no trades today"

    obs_block = "\n".join(
        _format_observation(o) for o in observations[:MAX_OBSERVATION_LINES])
    obs_block = obs_block or "no observations today"

    pos_block = "\n".join(_format_position(p) for p in positions)
    pos_block = pos_block or "no open positions"

    pending_block = "\n".join(
        f"{kind}: {count}" for kind, count in sorted(pending_counts.items()))
    pending_block = pending_block or "no pending items"

    sections = [
        f"# Daily reflection seed briefing -- {et_date}",
        f"Account: {account}",
        "\n## Strategies (thesis & rules)",
        fence_external(_cap_chars(strategies_block, MAX_STRATEGY_CHARS)),
        "\n## Today's trades",
        fence_external(_cap_chars(trades_block, MAX_TRADE_CHARS)),
        "\n## Today's observations",
        fence_external(_cap_observation_chars(obs_block)),
        "\n## Positions (day change)",
        fence_external(_cap_chars(pos_block)),
        "\n## Pending queue (by kind)",
        fence_external(_cap_chars(pending_block)),
    ]
    if views is not None:  # shadow check-in pilot; absent means byte-identical
        from allpath_trade.checkin import views_briefing_section

        sections += views_briefing_section(views)
    if decisions is not None:  # REFLECTION_DECISION_HISTORY; absent = byte-identical
        sections += decisions
    if plan is not None:  # PLAN_PROFILE (V2 track D); absent = byte-identical
        sections += plan
    return "\n".join(sections)


@dataclass(kw_only=True)
class Reflector:
    """Runs the after-close daily reflection: the full-capability agent
    machine (readonly + memory + reflection tools, same AgentSession as the
    chat) bounded by a tool-call cap, seeded with a deterministic briefing.

    `components` carries the whole component bag (conversations live off
    `components.conn`, reports off `components.reports`, journal/
    observations/broker/data/strategies/queue/memory for the tools and
    briefing) rather than listing each dependency individually -- Task 5
    constructs exactly one Reflector, in exactly one place, so there's no
    second call site that would benefit from a narrower constructor, and the
    bag is the same one every other daily job (Consolidator, the digest)
    already takes.
    """

    llm: LLMClient
    # shadow-dual-active T4: an `app.AccountComponents` bundle (one
    # account's own broker/journal/queue/strategies/memory/observations/
    # search/conn) -- duck-typed rather than importing that type here (see
    # class docstring) to avoid a reflect.py <-> app.py import cycle. Only
    # `.reports .conn .conversations .journal .observations .search .broker
    # .data .strategies .queue .memory` are ever read.
    components: Any
    settings: Settings
    # Optional, defaulting to None, so Task 4's tests (which construct a
    # Reflector with no notifier at all) keep passing unchanged. None means
    # "don't push" -- app.py only ever wires a real one in once an LLM is
    # actually configured, but a dead notification channel must never be
    # able to break the reflection run itself (see _run's use of it below).
    notifier: Notifier | None = None

    def run_daily(self, now: datetime | None = None) -> str:
        et_date = _et_date(now)
        reports = self.components.reports
        # Idempotency FIRST, before touching the LLM, the conversation
        # store, or anything else -- a process restarted twice in one ET
        # trading day (or a re-invoked headless `run`) must never spend a
        # second LLM call, let alone produce a second reports row that
        # would violate the `date` UNIQUE constraint.
        # I9: `exists_ok`, not `exists` -- a `status="failed"` row (see
        # `_fail`: LLM down, or output unparseable twice) records an
        # ATTEMPT, not a result. Guarding on bare existence let one bad
        # 16:05 minute lock the account out of reflection for the whole
        # calendar day, with nothing to retry into; `ReportStore.add`'s
        # UPSERT is what lets the retry replace that row.
        if reports.exists_ok(et_date):
            return f"already ran ({et_date})"
        return self._run(et_date)

    def _run(self, et_date: str) -> str:
        c = self.components
        # shadow-dual-active T4: `c.conversations` is already this
        # account's own ConversationStore (built once in app.py's per-
        # account bundle), not a fresh unscoped instance constructed here
        # -- constructing a bare `ConversationStore(c.conn)` would default
        # to the paper account regardless of which account this Reflector
        # actually belongs to.
        conversations = c.conversations
        conversation_id = conversations.start(kind="reflection")

        registry = ToolRegistry()
        register_readonly_tools(registry, data=c.data, broker=c.broker,
                                journal=c.journal, strategies=c.strategies,
                                queue=c.queue)
        # search=c.search (this account's own SessionSearch, built in
        # app.py) so session_search -- advertised right in
        # REFLECTION_INSTRUCTIONS's tool list -- actually exists in the
        # registry (mirrors web/chat_service.py's wiring) AND stays scoped
        # to this account: a bare `SessionSearch(c.conn)` would default to
        # paper and leak the other account's turns/observations into this
        # session's search results. Without registering it at all, the
        # first call the model makes to it burns an iteration on
        # "error: unknown tool" out of the 12-call session budget.
        register_memory_tools(registry, memory=c.memory, search=c.search)
        # Experiment mode (spec 2026-08-26): collect the plain-int review ids
        # THIS run's own session proposes, so the success path below can
        # auto-approve exactly those rows -- never a stale row queued by an
        # earlier run or by a chat proposal. Whether to auto-apply is the
        # account's EFFECTIVE flag (regime.effective_auto_apply: its regime
        # from app_state if set, else the shadow override, else
        # Settings.experiment_auto_apply_revisions), read now so a regime
        # switch needs no restart. AccountComponents carries no app_state, so
        # wrap its connection (AppState is only a view over it). `on_proposed`
        # stays None (the default) when the flag is off, so a non-experiment
        # run allocates nothing extra and behaves exactly as before.
        proposed_rids: list[int] = []
        auto_apply = effective_auto_apply(
            AppState(c.conn), self.settings, c.account)
        # REFLECTION_REVISION_CARDS on for this account: the same list also
        # feeds `_send_revision_cards` after the auto-apply step. Off, the
        # collector is wired exactly as before.
        revision_cards = account_flag(self.settings, REVISION_CARDS_FLAG, c.account)
        decision_history = account_flag(self.settings, decision_memory.HISTORY_FLAG,
                                        c.account)
        lifecycle = account_flag(self.settings, decision_memory.LIFECYCLE_FLAG, c.account)
        if lifecycle:
            self._sweep_expired()
        views = self._views()
        register_reflection_tools(
            registry, strategies=c.strategies, queue=c.queue,
            on_proposed=(proposed_rids.append if auto_apply or revision_cards
                         else None),
            views_for=views.relevant if views is not None else None,
            # Decision brief on review cards (allpath_trade/card_brief.py):
            # optional brief_* tool arguments, only with the flag on.
            **({"card_brief": True}
               if account_flag(self.settings, "card_reason_brief", c.account) else {}),
            # Compact cards on as well: the same arguments in their compact
            # wording (one sentence each, the reason rather than the numbers).
            **({"compact_brief": True}
               if account_flag(self.settings, "card_reason_brief", c.account)
               and account_flag(self.settings, "compact_cards", c.account) else {}),
            # V2 track B (allpath_trade/decision_memory.py): veto memory and
            # the revision lifecycle, each only with its flag on.
            **({"decision_history": True} if decision_history else {}),
            **({"lifecycle_days": self._lifecycle_days()} if lifecycle else {}),
            # V2 track D (allpath_trade/plan_check.py): a plan check on every
            # proposal, only with PLAN_PROFILE on.
            **({"plan_broker": c.broker}
               if account_flag(self.settings, "plan_profile", c.account) else {}))

        identity = load_identity()
        base_prompt = build_system_prompt(
            identity=identity, broker=c.broker, journal=c.journal,
            strategies=c.strategies, queue=c.queue, memory=c.memory,
            # Important 1: the Reflector always knows its own account (this
            # bundle) -- pass it so the system prompt carries the
            # paper/shadow section (agent/context.py's ACCOUNT_NOTES),
            # never omitted here the way an as-yet-unwired chat caller
            # might leave it.
            account=c.account, **i18n.lang_kw(c.queue))
        system_prompt = f"{base_prompt}\n{REFLECTION_INSTRUCTIONS}"
        # AGENT_LANGUAGE: the report and SUMMARY of a non-English account are
        # written in its language (it overrides the English line above; the
        # public journal only ever publishes the paper account).
        system_prompt += i18n.language_note(i18n.of(c.queue))
        if views is not None:
            from allpath_trade.checkin import VIEWS_REFLECTION_NOTE

            system_prompt = f"{system_prompt}\n{VIEWS_REFLECTION_NOTE}"
        if decision_history:
            system_prompt = f"{system_prompt}\n{decision_memory.DECISION_HISTORY_NOTE}"
        if account_flag(self.settings, "daily_brief", c.account):
            from allpath_trade.day_brief import REFLECTION_BRIEF_NOTE

            system_prompt = f"{system_prompt}\n{REFLECTION_BRIEF_NOTE}"
        if account_flag(self.settings, "plan_profile", c.account):
            from allpath_trade.plan_profile import PLAN_REFLECTION_NOTE

            system_prompt = f"{system_prompt}\n{PLAN_REFLECTION_NOTE}"
        if account_flag(self.settings, "lessons", c.account):
            from allpath_trade.lessons import LESSONS_REFLECTION_NOTE

            system_prompt = f"{system_prompt}\n{LESSONS_REFLECTION_NOTE}"

        tally = _TokenTally(self.llm)
        compactor = Compactor(tally, conversations,
                              budget_tokens=self.settings.context_budget_tokens)
        # I8: the session talks to the provider THROUGH the deadline guard;
        # the compactor deliberately does not (a compaction is bookkeeping
        # the pass needs to keep its own history coherent, and handing it a
        # DEADLINE_NOTICE in place of a summary would corrupt the stored
        # conversation, not shorten the night).
        guard = _DeadlineGuard(tally, self.settings.reflection_deadline_seconds)
        session = AgentSession(
            guard, registry, system_prompt, store=conversations,
            conversation_id=conversation_id,
            max_iters=self.settings.reflection_max_iters, compactor=compactor)

        briefing = self._build_briefing(et_date)
        text = session.run_turn(briefing)

        if text.startswith("(llm error:"):
            # The LLM is down -- a corrective retry would just be a second
            # doomed call. Fail immediately, one call spent.
            return self._fail(et_date, conversation_id,
                              f"reflection failed: {text}", tally.total)

        parsed = _parse_report(text)
        if parsed is None:
            # Covers both an ordinary malformed final message and the
            # LIMIT_NOTICE cap-hit text (spec §②: cap-hit still gets the one
            # corrective turn -- the transcript already holds the analysis,
            # the corrective turn just asks for it to be reproduced in the
            # required shape).
            #
            # max_iters is per-run_turn on AgentSession, but the tool-call
            # budget the spec describes is per-SESSION -- without capping it
            # here, a cap-hit on the first turn would hand the corrective
            # retry a second fresh `reflection_max_iters`, silently doubling
            # the session's real budget. The corrective turn's only job is
            # to extract/reformat what the transcript already holds, not to
            # do more research, so one iteration is always enough.
            session.max_iters = 1
            # I8: the wrap-up turn is exempt from the wall-clock deadline
            # -- reaching it is the entire point of the deadline, and a
            # pass that timed out has an even better reason than a
            # cap-hit one to be asked for the report the transcript
            # already holds. One iteration, so the exemption can't extend
            # the night by more than a single provider call.
            guard.enforcing = False
            text = session.run_turn(CORRECTIVE_PROMPT)
            if text.startswith("(llm error:"):
                return self._fail(
                    et_date, conversation_id,
                    f"reflection failed: llm error on corrective turn: {text}",
                    tally.total)
            parsed = _parse_report(text)
        if parsed is None:
            return self._fail(et_date, conversation_id,
                              "reflection failed: unparseable report", tally.total)

        body, summary = parsed
        # ntfy payload insurance: reports.add's summary becomes the push
        # notification body (Task 5/7 wiring) -- cap it defensively here so
        # a verbose model response can never blow past a sane push size.
        summary = summary[:MAX_SUMMARY_CHARS]
        report_id = c.reports.add(
            date=et_date, body=body, summary=summary,
            conversation_id=conversation_id, model=getattr(self.llm, "model", ""),
            # TDSC R5: input + output tokens of every call this run made, as
            # the provider reported them (0 for a client that reports none).
            tokens_used=tally.total, status="ok")
        # Experiment mode: only on the success path, and only AFTER the
        # report row is durably stored above -- a `_fail` run returns before
        # reaching this line, so it never auto-applies anything, and a crash
        # between the report write and this call just leaves the row
        # pending for a human, same as today.
        if auto_apply and proposed_rids:
            # I4 (regime-switch final review): re-read the effective flag
            # right before approving -- the run can take many minutes, and a
            # `regime set human` issued meanwhile must win. Still auto: apply.
            # Not any more: leave this run's rows pending and say why.
            if effective_auto_apply(AppState(c.conn), self.settings, c.account):
                held = self._auto_apply_revisions(proposed_rids)
                if held:
                    # TDSC F1: the notification names what waits for a human
                    # and why. The stored report itself is left as written.
                    note = ("Held for human review: " + "; ".join(held))[:600]
                    summary = f"{summary}\n{note}"
                    body = f"{body}\n\n{note}"
            else:
                c.observations.add(
                    "reflection_auto_apply",
                    f"revision(s) {', '.join(f'#{rid}' for rid in proposed_rids)} "
                    "NOT auto-applied: revision auto-apply was switched off "
                    "during the run (regime changed); left pending for human "
                    "review")
        if self.notifier is not None:
            # Only a stored "ok" report notifies -- a "failed" one (LLM
            # down, or unparseable output twice, see _fail) does NOT push:
            # the Reports page already shows it as failed, there is nothing
            # actionable for the user to act on at 4am, and paging them for
            # a broken-LLM night would just be noise they'd learn to ignore.
            subject, full_body = events.daily_report(
                account=c.account, date=et_date, summary=summary, body=body,
                **i18n.lang_kw(c.queue))
            # Push failure must never fail the *run* -- the report is
            # already durably stored above; a dead notification channel is
            # a notify-layer problem, not a reflection-layer one. The bool
            # is intentionally ignored beyond this one stderr line, same
            # convention as every other notifier caller in this codebase
            # (e.g. notify/email.py, notify/ntfy.py).
            if not send_report(self.notifier, subject, summary, full_body):
                print(f"[reflection] notification failed ({et_date})",
                     file=sys.stderr)
        # MORNING_NOTE: the note asks about them in the morning instead.
        if revision_cards and proposed_rids and not account_flag(
                self.settings, "morning_note", c.account):
            self._send_revision_cards(proposed_rids)
        return f"ok: report #{report_id} ({et_date})"

    def _send_revision_cards(self, rids: list[int]) -> None:
        """REFLECTION_REVISION_CARDS: one Telegram card with Approve / Reject
        buttons for each revision THIS run proposed that is still pending
        now, after the auto-apply step (so a revision the auto regime
        applied gets none, and one it held for a human gets a card that
        says why). In id order. Telegram only: the report email already
        lists the night's revisions.

        The card is the compact revision card when COMPACT_CARDS is on for
        the account, else the classic revision text. It goes through the
        same push as every other review card, so the buttons resolve it
        through `ReviewQueue.approve()/reject()` and order-thread replies
        work. Nothing here approves, holds or changes a review. One card
        failing never stops the others or the run."""
        c = self.components
        app_state = AppState(c.conn)
        for rid in sorted(set(rids)):
            try:
                row = dict(c.queue.get(rid))
                if row["status"] != "pending" or row["kind"] != "strategy_revision":
                    continue
                subject_body = self._revision_card(row)
                sent = push_telegram_review_queued(
                    queue=c.queue, app_state=app_state,
                    telegram_bot_token=self.settings.telegram_bot_token,
                    review_id=rid, body=subject_body[1], account=c.account)
                if sent:
                    card_format = getattr(subject_body[1], "card_format", None)
                    if card_format and row.get("card_format") != card_format:
                        c.queue.record_card_format(rid, card_format)
                elif self.settings.telegram_bot_token:
                    print(f"[reflection] revision card for #{rid} was not sent "
                          "(Telegram not paired, or the send failed)", file=sys.stderr)
            except Exception as exc:  # noqa: BLE001 — one card must not stop the rest
                print(f"[reflection] revision card for #{rid} failed: {exc}",
                      file=sys.stderr)

    def _revision_card(self, row: dict) -> tuple[str, str]:
        """`events.review_queued` for a pending reflection revision row."""
        c = self.components
        snapshot = json.loads(row["snapshot"] or "{}")
        new_yaml = snapshot.get("new_yaml", "")
        strategy_id = row["strategy_id"]
        action = f"revise strategy '{strategy_id}'"
        try:
            version = parse_strategy_text(strategy_id, new_yaml).version
            action = f"{action} to v{version}"
        except StrategyValidationError:
            pass  # the classic line just leaves the version off
        brief = (card_brief.load(row.get("decision_brief"))
                 if account_flag(self.settings, card_brief.FLAG, c.account) else None)
        compact_kwargs: dict = {}
        if account_flag(self.settings, compact_cards.FLAG, c.account):
            dry_run = getattr(c.queue, "revision_effect", None)
            compact_kwargs = {"compact": {
                "old_yaml": snapshot.get("old_yaml", ""), "new_yaml": new_yaml,
                "is_new": bool(snapshot.get("is_new")),
                "rationale": snapshot.get("rationale", ""),
                "web_base_url": self.settings.web_base_url,
                "hold_reason": row.get("hold_reason") or "",
                "effect": dry_run(new_yaml, strategy_id) if dry_run else ""}}
            from allpath_trade import decision_cards

            if decision_cards.enabled(c.queue):  # DECISION_CARDS
                compact_kwargs["compact"]["decision"] = decision_cards.revision_decision(
                    c.queue, row)
        return events.review_queued(
            account=c.account, review_id=int(row["id"]), ticker=row["ticker"],
            action=action, strategy_id=strategy_id, kind="strategy_revision",
            brief=brief, **compact_kwargs, **i18n.lang_kw(c.queue))

    def _fail(self, et_date: str, conversation_id: int, reason: str,
              tokens_used: int = 0) -> str:
        self.components.reports.add(
            date=et_date, body=reason, summary="",
            conversation_id=conversation_id, model=getattr(self.llm, "model", ""),
            tokens_used=tokens_used, status="failed")
        return reason

    def _auto_apply_revisions(self, rids: list[int]) -> list[str]:
        """Experiment mode (spec 2026-08-26): approve the revision rows THIS
        run just queued, through the exact applier chain a human approval
        uses -- every guard (freeze, byte-exact base, version monotonicity)
        still decides. A guard rejection leaves the row pending, same as
        today, and the paper trail lands in observations either way.

        TDSC red-team F1: before approving, the diff must stay on the
        auto-apply allow-list (strategy/auto_gate.py). A revision that
        retargets the ticker, removes or loosens an exit, adds a rule or
        raises size is held: it stays pending exactly as under the human
        regime, its card shows the reason (`hold_reason`), and an observation
        records it ("revision #N for X held for human: ..."), so the B'
        phase can count demotions. Returns one "#N strategy: reasons" line
        per held row, for the report notification."""
        c = self.components
        held: list[str] = []
        for rid in rids:
            try:
                row = dict(c.queue.get(rid))
            except ReviewError:
                continue  # superseded/vanished between propose and now
            if row["status"] != "pending" or row["kind"] != "strategy_revision":
                continue
            strategy_id = row["strategy_id"]
            reasons = self._auto_apply_holds(row)
            if reasons:
                reason = "; ".join(reasons)
                c.queue.set_hold_reason(rid, reason)
                c.observations.add(
                    "reflection_auto_apply",
                    f"revision #{rid} for {strategy_id} held for human: {reason}. "
                    "Not auto-applied (auto-apply allow-list); left pending",
                    subject=row["ticker"])
                held.append(f"#{rid} {strategy_id}: {reason}")
                continue
            try:
                c.queue.approve(rid)
                try:
                    c.queue.mark_resolved_by(rid, "agent")  # no-op unless recorded (V2)
                except Exception as exc:  # noqa: BLE001 — bookkeeping after a real approval
                    print(f"[reflection] could not mark #{rid} as agent-applied: {exc}",
                          file=sys.stderr)
            except (RevisionValidationError, ReviewError) as exc:
                c.observations.add(
                    "reflection_auto_apply",
                    f"revision #{rid} for {strategy_id} NOT auto-applied "
                    f"({exc}); left pending for human review",
                    subject=row["ticker"])
                continue
            warning = c.strategies.rearm_warning(strategy_id)
            c.observations.add(
                "reflection_auto_apply",
                f"revision #{rid} for {strategy_id} auto-applied "
                f"(experiment mode).{warning}",
                subject=row["ticker"])
        return held

    @staticmethod
    def _auto_apply_holds(row: dict) -> list[str]:
        """TDSC F1: why this revision row may not apply unattended (empty =
        it may). A base or proposal that does not parse is held."""
        try:
            snapshot = json.loads(row["snapshot"] or "{}")
            old_yaml, new_yaml = snapshot.get("old_yaml", ""), snapshot["new_yaml"]
        except (ValueError, KeyError, TypeError) as exc:
            return [f"could not read the revision ({exc})"]
        if snapshot.get("is_new"):
            return ["proposes a new strategy"]
        sid = row["strategy_id"]
        try:
            old_doc = parse_strategy_text(sid, old_yaml)
        except StrategyValidationError:
            return ["no parseable base strategy to compare against"]
        try:
            new_doc = parse_strategy_text(sid, new_yaml)
        except StrategyValidationError as exc:
            return [f"proposal does not parse ({exc})"]
        return auto_apply_holds(old_doc, new_doc)

    def briefing(self, et_date: str) -> str:
        """Tonight's deterministic seed briefing, for other after-close
        steps that want the same fact sheet (the shadow daily check-in)."""
        return self._build_briefing(et_date)

    def _views(self) -> ViewStore | None:
        """The owner's views ledger when the shadow check-in pilot applies
        to this account (spec 2026-11-06-shadow-checkin-design.md), else
        None -- paper never, and shadow only with SHADOW_DAILY_CHECKIN on.
        MORNING_NOTE files the owner's answers there too, so it reads them
        for whichever account has it on."""
        c = self.components
        if account_flag(self.settings, "morning_note", c.account):
            return ViewStore(c.conn, c.account)
        if c.account != "shadow" or not self.settings.shadow_daily_checkin:
            return None
        return ViewStore(c.conn, c.account)

    def _lifecycle_days(self) -> int:
        return int(getattr(self.settings, "revision_expiry_trading_days", 3) or 3)

    def _sweep_expired(self) -> None:
        """REVISION_LIFECYCLE: expire due reflection proposals before the
        briefing is built, so tonight's pass sees them as expired."""
        c = self.components
        try:
            expired = decision_memory.sweep(c.queue, trading_days=self._lifecycle_days())
        except Exception as exc:  # noqa: BLE001 — bookkeeping must not stop the run
            print(f"[reflection] expiry sweep failed: {exc}", file=sys.stderr)
            return
        if expired:
            c.observations.add(
                "revision_lifecycle",
                "revision(s) " + ", ".join(f"#{i}" for i in expired)
                + " expired unanswered")

    def _decisions(self) -> list[str] | None:
        """REFLECTION_DECISION_HISTORY: the "Recent decisions" briefing
        section, or None (flag off: the briefing is exactly as before)."""
        c = self.components
        if not account_flag(self.settings, decision_memory.HISTORY_FLAG, c.account):
            return None
        try:
            resolved, waiting = decision_memory.decisions(c.queue)
        except Exception as exc:  # noqa: BLE001 — a briefing must never raise
            print(f"[reflection] decision history unavailable: {exc}", file=sys.stderr)
            return None
        return decision_memory.decisions_section(resolved, waiting)

    def _plan(self) -> list[str] | None:
        """PLAN_PROFILE: the "owner's plan" briefing section (the plan, and
        where the account stands against it), or None with the flag off."""
        c = self.components
        if not account_flag(self.settings, "plan_profile", c.account):
            return None
        try:
            from allpath_trade import plan_check
            from allpath_trade.plan_profile import PlanStore, briefing_section

            profile = PlanStore(c.conn, c.account).get()
            section = briefing_section(profile)
            standing = plan_check.standing_lines(plan_check.account_findings(
                profile, broker=c.broker, conn=c.conn, account=c.account))
            if standing:
                section += ["\n## The account against the plan (computed now)",
                            fence_external("\n".join(standing))]
            return section
        except Exception as exc:  # noqa: BLE001 — a briefing must never raise
            print(f"[reflection] plan section unavailable: {exc}", file=sys.stderr)
            return None

    def _lessons(self) -> list[str] | None:
        """LESSONS: the lessons the owner accepted, or None with the flag off."""
        c = self.components
        if not account_flag(self.settings, "lessons", c.account):
            return None
        try:
            from allpath_trade import lessons

            return lessons.briefing_section(lessons.LessonStore(c.conn, c.account))
        except Exception as exc:  # noqa: BLE001 — a briefing must never raise
            print(f"[reflection] lessons section unavailable: {exc}", file=sys.stderr)
            return None

    def _build_briefing(self, et_date: str) -> str:
        views = self._views()
        decisions = self._decisions()
        plan = self._plan()
        learned = self._lessons()
        if learned is not None:  # rides the same optional tail as the plan section
            plan = (plan or []) + learned
        return build_briefing(
            et_date=et_date,
            strategies=self._strategies_today(),
            trades=self._trades_today(et_date),
            observations=self._observations_today(et_date),
            positions=self._positions_with_change(),
            pending_counts=self._pending_counts(),
            account=self.components.account,
            views=views.active() if views is not None else None,
            **({"decisions": decisions} if decisions is not None else {}),
            **({"plan": plan} if plan is not None else {}))

    def _strategies_today(self) -> list[dict]:
        try:
            errors: list[str] = []
            docs = self.components.strategies.load_all(status=None, errors=errors)
        except Exception:  # noqa: BLE001 — a briefing must never raise
            return []
        result = []
        for d in docs:
            result.append({
                "id": d.id, "name": d.name, "status": d.status.value,
                "target": _format_target(d.position), "thesis": d.thesis,
                "rules": [{"condition": r.condition, "action": r.action,
                          "state": r.state.value} for r in d.rules]})
        return result

    def _trades_today(self, et_date: str) -> list[dict]:
        try:
            # journal.recent orders newest-first; a fetch window well above
            # MAX_TRADES so a busy day's true "today" rows aren't lost to an
            # older row from a previous day sitting in between (there
            # shouldn't be one, but the window costs nothing to keep wide).
            rows = self.components.journal.recent(limit=500)
        except Exception:  # noqa: BLE001 — a briefing must never raise
            return []
        todays = [dict(r) for r in rows if ts_to_et_date(r["ts"]) == et_date]
        return todays[:MAX_TRADES]

    def _observations_today(self, et_date: str) -> list[dict]:
        try:
            start_utc, end_utc = _et_day_bounds_utc(et_date)
            # `window` fetches newest-first and pushes both bounds into SQL
            # (Task 4 review finding #2) -- `observations.recent`'s
            # oldest-first `ORDER BY id ASC LIMIT` would silently drop the
            # newest rows on a day with more than `limit` observations,
            # losing exactly the afternoon/close window the reflection
            # exists to review.
            rows = self.components.observations.window(start_utc, end_utc, limit=5000)
        except Exception:  # noqa: BLE001 — a briefing must never raise
            return []
        todays = [dict(r) for r in rows if ts_to_et_date(r["ts"]) == et_date]
        # `window` returns newest-first; reverse to chronological order for
        # display, then keep the newest MAX_OBSERVATION_LINES.
        todays.reverse()
        return todays[-MAX_OBSERVATION_LINES:]

    def _positions_with_change(self) -> list[dict]:
        try:
            positions = self.components.broker.get_positions()
        except Exception as exc:  # noqa: BLE001 — a briefing must never raise
            return [{"ticker": "n/a", "qty": "n/a", "avg_entry_price": "n/a",
                    "day_change": "n/a", "note": f"positions unavailable: {exc}"}]
        result = []
        # F4: one shared deadline for this whole loop -- see
        # QUOTES_BUDGET_SECONDS' module comment. Checked before each
        # get_quote call, not just once up front: a position already past
        # the deadline never starts a new call at all, it renders "n/a"
        # immediately, same as an individual quote failure.
        deadline = time_module.monotonic() + QUOTES_BUDGET_SECONDS
        for p in positions:
            day_change = "n/a"
            if time_module.monotonic() < deadline:
                try:
                    q = self.components.data.get_quote(p.ticker)
                    if q.previous_close:
                        pct = (q.price - q.previous_close) / q.previous_close * 100
                        day_change = f"{pct:+.2f}%"
                except Exception:  # noqa: BLE001 — one bad quote must not fail the briefing
                    day_change = "n/a"
            result.append({
                "ticker": p.ticker, "qty": str(p.qty),
                "avg_entry_price": str(p.avg_entry_price), "day_change": day_change})
        return result

    def _pending_counts(self) -> dict[str, int]:
        try:
            rows = self.components.queue.list()
        except Exception:  # noqa: BLE001 — a briefing must never raise
            return {}
        counts: dict[str, int] = {}
        for row in rows:
            kind = row["kind"] or "order"
            counts[kind] = counts.get(kind, 0) + 1
        return counts
