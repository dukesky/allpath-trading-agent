from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values, set_key
from pydantic import Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Compactor reserves at least MIN_SUMMARY_RESERVE_TOKENS (600) off the cut
# target for the summary it's about to write, unconditionally (see
# agent/compact.py) -- a budget at or below that leaves no room for an actual
# conversation turn, so every single turn would force a summarization call.
# 2000 is comfortably above that floor without needing to know Compactor's
# internals to justify the number.
MIN_CONTEXT_BUDGET_TOKENS = 2000


def normalize_llm_provider(provider: str) -> str:
    """The single canonical reading of `LLM_PROVIDER`.

    `llm/factory.py` decides which client to build from it, and
    `web/setup_status.py` decides whether that provider's key is missing --
    if those two normalized the same string differently, the setup gate
    could call an install configured while the factory refused to build
    anything for it (or the reverse: a gate that never lets go). One
    function so they cannot drift.

    Case-folded only, deliberately not stripped: an `LLM_PROVIDER` with
    stray whitespace is a typo in `.env`, and reporting it as unknown --
    from both call sites, identically -- is more useful than silently
    accepting it in one place and not the other.
    """
    return provider.lower()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    alpaca_api_key: str = ""
    alpaca_secret_key: str = ""
    alpaca_paper: bool = True
    # Practice account (allpath_trade/broker/practice.py, V2 track C): on, the
    # `paper` account uses a built-in simulated broker with virtual cash and
    # needs no Alpaca account; the Alpaca keys, if any, are then unused. Off
    # (the default) is the behaviour before this setting existed. Set by the
    # setup wizard and by Settings -> Account. PRACTICE_STARTING_CASH is the
    # amount the practice account was last opened or reset with.
    practice_mode: bool = False
    practice_starting_cash: Decimal = Field(default=Decimal(100000), ge=100, le=10000000)
    db_path: Path = Path("allpath-trade.db")
    smtp_host: str = ""
    # 1-65535: the valid TCP port range -- 0 and negative values aren't a
    # port at all, and would surface as an opaque connection failure only
    # once email notifications are actually attempted.
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    notify_to: str = ""
    # Push notification channel via ntfy (https://ntfy.sh or self-hosted):
    # the full topic URL the app POSTs to, e.g. "https://ntfy.sh/my-topic".
    # Blank means the channel is not configured -- see build_notifier.
    ntfy_url: str = ""
    # Machine-readable event channel for an external executor agent
    # (notify/agent.py): every notification is POSTed as JSON to this URL
    # (a webhook, or a separate ntfy topic). Never carries message bodies or
    # approve links. Optional bearer token. .env-only, not on the settings
    # page.
    agent_webhook_url: str = ""
    agent_webhook_token: str = ""

    @field_validator("ntfy_url", "agent_webhook_url")
    @classmethod
    def _ntfy_url_needs_a_scheme(cls, v: str) -> str:
        # urllib.request.Request raises ValueError("unknown url type") for a
        # scheme-less URL -- and the settings-page hint literally says "paste
        # the topic URL here", so a value like "ntfy.sh/my-topic" (no
        # "https://") is the expected mistake, not an edge case. Catching it
        # here means the settings page rejects it with an inline error before
        # it ever reaches .env, instead of persisting a value that later
        # bricks the sentinel's send (undercounting the daily digest) and the
        # save-and-test POST (a 500 after the bad value was already saved).
        if v and not v.startswith(("http://", "https://")):
            raise ValueError("must be empty or start with http:// or https://")
        return v

    # Same class of brick Task 12 set out to prevent (see Finding 4 of the
    # Phase 5 final review): APScheduler's IntervalTrigger does not validate
    # positivity. 0 or a negative interval doesn't fail to schedule -- it
    # schedules a job that is perpetually overdue, so the sentinel pass runs
    # back-to-back in a hot loop against the broker, yfinance, and the
    # review-tier LLM. The type-only check the settings route already ran
    # (Settings(**candidate) before writing to disk) let a negative int
    # straight through; the constraint has to live on the field itself so
    # both the settings page and process startup are covered from one place.
    sentinel_interval_minutes: int = Field(default=60, ge=1)
    strategies_dir: Path = Path("strategies")
    llm_provider: str = "openrouter"
    openrouter_api_key: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    # LLM_PROVIDER=local (V2 track C): any server that speaks the OpenAI chat
    # API on the user's own machine or network, e.g. Ollama
    # (http://localhost:11434/v1) or LM Studio (http://localhost:1234/v1).
    # LLM_BASE_URL is its address; LLM_LOCAL_API_KEY is only for a server
    # that asks for one. Neither is read for any other provider.
    llm_base_url: str = ""
    llm_local_api_key: str = ""

    @field_validator("openrouter_api_key", "openai_api_key", "anthropic_api_key",
                     "llm_local_api_key")
    @classmethod
    def _strip_provider_key(cls, v: str) -> str:
        # A key pasted with a space or newline around it passed the wizard's
        # "Test it" (which strips) but failed every real call (401 "Missing
        # Authentication header"): strip it where settings are read, so the
        # test and the runtime use the same value.
        return v.strip() if isinstance(v, str) else v

    @field_validator("llm_base_url")
    @classmethod
    def _llm_base_url_needs_a_scheme(cls, v: str) -> str:
        if not v:
            return v
        stripped = v.strip().rstrip("/")
        parsed = urlsplit(stripped)
        if (parsed.scheme.lower() not in ("http", "https") or not parsed.netloc
                or any(ch.isspace() for ch in stripped)):
            raise ValueError(
                "must be empty or a URL with http:// or https:// and a host")
        return stripped

    chat_model: str = "anthropic/claude-sonnet-5.5"
    review_model: str = "anthropic/claude-haiku-4.5"
    # Consolidation decides what enters long-term memory; a bad call there
    # pollutes every later conversation, so it gets the strongest tier.
    memory_model: str = "anthropic/claude-opus-5.5"
    memory_dir: Path = Path("memory")
    context_budget_tokens: int = Field(default=60000, ge=MIN_CONTEXT_BUDGET_TOKENS)
    web_host: str = "127.0.0.1"
    web_port: int = 8791
    web_token: str = ""
    # Approve-by-link (Part A): opt-in. Empty (the default) means
    # notifications carry no links at all -- the sentinel only builds a
    # `/a/<id>?k=<token>` URL when this is set, since a link is only useful
    # if it points somewhere the user's phone can actually reach (not
    # 127.0.0.1, which is what web_host defaults to and is meaningless off
    # the machine the server runs on).
    web_base_url: str = ""

    @field_validator("web_base_url")
    @classmethod
    def _web_base_url_needs_a_scheme(cls, v: str) -> str:
        # Same shape as `_ntfy_url_needs_a_scheme` below: fail loudly on the
        # settings page (before writing to .env) rather than silently
        # building a broken link later. Trailing slash stripped once here so
        # every URL-builder downstream can just do f"{base}/a/{id}?k=..."
        # without checking for a double slash.
        #
        # M4: the scheme check is case-insensitive (a pasted "HTTPS://..."
        # is a perfectly valid URL that a case-sensitive `.startswith`
        # rejected) and requires a host beyond the scheme -- `urlsplit`
        # rather than `.startswith`, since "http://" alone previously
        # passed the old check and would have built a link to nowhere
        # (f"{base}/a/{id}?k=..." -> "http:///a/1?k=...").
        if not v:
            return v
        stripped = v.rstrip("/")
        parsed = urlsplit(stripped)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise ValueError(
                "must be empty or a URL with http:// or https:// and a host")
        return stripped
    daily_consolidation: bool = True
    consolidate_after_chat: bool = True
    # Phase 6: the after-close reflection session's own tool-call budget,
    # separate from a live chat's max_iters -- a reflection session runs
    # unattended (no user to say "keep going" past LIMIT_NOTICE), so it gets
    # its own cap rather than sharing whatever a chat session happens to use.
    reflection_max_iters: int = Field(default=12, ge=1)
    # I8: the reflection pass's WALL-CLOCK bound, the companion to the
    # tool-call budget above. `reflection_max_iters` caps how many provider
    # round-trips a pass may make, but says nothing about how long each one
    # takes -- 12 iterations that each sit near `llm_timeout_seconds`, plus
    # slow tool calls between them, is most of an hour for ONE account, and
    # the nightly chain runs every account in sequence. Checked between
    # iterations (reflect.py's `_DeadlineGuard`): once the budget is spent
    # the pass stops researching and is forced straight into the same
    # one-iteration wrap-up turn the iteration cap already triggers, so the
    # day still gets a real report rather than a `failed` row. 0 disables
    # the bound entirely (the pre-I8 behaviour). Not on the settings page,
    # same .env-only policy as REFLECTION_MAX_ITERS above.
    reflection_deadline_seconds: int = Field(default=1800, ge=0)
    # Gates the after-close reflection job the same way daily_consolidation
    # gates the consolidator -- not on the settings page yet, .env-only.
    daily_reflection: bool = True
    # Ops-hardening: both LLM SDK clients (anthropic_client.py,
    # openai_compat.py) are constructed with no explicit timeout, so a
    # genuinely hung HTTP call (not erroring -- hanging) falls back to each
    # SDK's own default (anthropic ~10min with retries; openai similar).
    # That's long enough to block the entire after-close chain (digest ->
    # reflection -> consolidation, all synchronous in one job) and every
    # sentinel tick behind it, since APScheduler's max_instances=1 means a
    # stuck job silently swallows every tick queued behind it -- the
    # heartbeat going stale becomes the only symptom. 180s is generous for
    # reflection's memory-tier calls (Opus, large prompts) while still being
    # finite; not on the settings page yet, same .env-only policy as
    # REFLECTION_MAX_ITERS. Floor of 10s guards against a value so low every
    # call would time out immediately.
    llm_timeout_seconds: int = Field(default=180, ge=10)
    # Two-week-autonomous-run experiment (spec 2026-08-26): reflection's own
    # revision proposals auto-apply through the normal applier when this is
    # on. .env-only by design -- flipping it is an experiment decision, not
    # a settings-page toggle a user should reach for casually. Since the
    # regime switch (spec 2026-10-25) this is only the FALLBACK for an account
    # with no regime set; the paper regime lives in the database.
    experiment_auto_apply_revisions: bool = False
    # Shadow override for the flag above; `None` means "no override" -- shadow
    # inherits experiment_auto_apply_revisions (same pattern as shadow_max_*).
    # Only consulted when no regime is stored for the account (allpath_trade/
    # regime.py): a paper regime in the database always wins.
    shadow_experiment_auto_apply_revisions: bool | None = None
    # Shadow daily check-in pilot (spec 2026-11-06-shadow-checkin-design.md):
    # after the nightly chain, ask the owner 1-3 questions on Telegram and keep
    # his answers as dated views that shadow's reflection must answer to.
    # Shadow-only by design -- there is no paper flag, because paper runs the
    # paper-2 study and a new human input channel would change what it
    # measures. .env-only, off by default.
    shadow_daily_checkin: bool = False
    # Concise chat replies: the chat agent leads with a one- or two-line
    # answer, then a short "why", details only on request (a system-prompt
    # note, agent/context.py CONCISE_REPLY_NOTE; nothing is truncated).
    # Telegram order threads: replying to a review card on Telegram talks to
    # the agent about that review (allpath_trade/order_threads.py); a reply
    # never approves or changes it. Both follow the shadow_* pattern: the
    # bare flag applies to every account, the shadow_ one (None = inherit)
    # overrides it for shadow -- read through `account_flag`. Off by
    # default; paper must stay off while its experiment runs. .env-only.
    concise_replies: bool = False
    shadow_concise_replies: bool | None = None
    telegram_order_threads: bool = False
    shadow_telegram_order_threads: bool | None = None
    # Decision brief on review cards (allpath_trade/card_brief.py): three
    # short lines (why, risk, plan) under the action line, written in the
    # same model call as the long analysis and stored on the review. Same
    # bare/shadow_ pattern as the two flags above, off by default; paper
    # must stay off while its experiment runs. .env-only.
    card_reason_brief: bool = False
    shadow_card_reason_brief: bool | None = None
    # Compact cards (allpath_trade/compact_cards.py): order cards lead with
    # the trade and the agent's verdict, then one sentence of why and risk;
    # notify-only messages are one plain sentence; strategy revisions show
    # a list of changes instead of a YAML diff. Card text only. Same
    # bare/shadow_ pattern, off by default; paper must stay off while its
    # experiment runs. .env-only.
    compact_cards: bool = False
    shadow_compact_cards: bool | None = None
    # Telegram card (Approve / Reject buttons) for each strategy revision a
    # nightly reflection proposed that is still pending after the auto-apply
    # step (reflect.py). Telegram only; off, a reflection revision sends no
    # notification of its own, as before. Same bare/shadow_ pattern, off by
    # default; paper must stay off while its experiment runs. .env-only.
    reflection_revision_cards: bool = False
    shadow_reflection_revision_cards: bool | None = None
    # Option holdings in the shadow ledger (allpath_trade/shadow_options.py):
    # the shadow chat agent gets tools to enter, mark and close out the long
    # options the owner holds at their real broker, and to record an option
    # trade they report. Holdings and marks only: the app never proposes or
    # queues an option order for shadow. Same bare/shadow_ pattern, off by
    # default; only meaningful for shadow (paper has no option ledger).
    option_holdings: bool = False
    shadow_option_holdings: bool | None = None
    # Language of what the agent sends the owner (allpath_trade/i18n.py):
    # chat replies, card text, rule messages, receipts, digest, check-in.
    # `en` (default) or `zh`. Tickers, numbers, rule ids, strategy YAML,
    # memory files and the web pages are never translated. The shadow_ one
    # (None = inherit) overrides it for shadow; paper must stay `en` while
    # its experiment runs. .env-only. (Named AGENT_LANGUAGE, not LANGUAGE:
    # that is a locale variable on most systems.)
    # Holdings sync (allpath_trade/holdings_sync.py): the chat agent can
    # compare the owner's real holdings (a screenshot, CSV or typed list they
    # send) with the shadow ledger and queue one reconciliation for their
    # confirmation. The app never connects to the brokerage. Same
    # bare/shadow_ pattern, off by default; only meaningful for shadow.
    # SHADOW_SYNC_STALE_DAYS: the evening check-in asks for a fresh
    # screenshot once the last sync is this old. .env-only.
    holdings_sync: bool = False
    shadow_holdings_sync: bool | None = None
    shadow_sync_stale_days: int = Field(default=7, ge=1)
    # Advisor for the owner's real account (allpath_trade/advisor.py), shadow.
    # PRE_TRADE_CONSULT: a stated intent to buy or sell triggers a structured
    # check (plan fit, size and cash after, distance to their own levels, the
    # recent move, impulse flags, a verdict floor) before anything else, and a
    # trade they report is booked at their own fill after one confirmation.
    # ACT_PROMPT_CARDS: a rule that fires is worded as a prompt to act at the
    # broker, with Done @ price / Skipped / Discuss buttons; an `auto`
    # strategy on that account is then dispatched as `confirm`, so the ledger
    # never changes before the owner acts. Same bare/shadow_ pattern, off by
    # default; paper must stay off while its experiment runs. .env-only.
    pre_trade_consult: bool = False
    shadow_pre_trade_consult: bool | None = None
    act_prompt_cards: bool = False
    shadow_act_prompt_cards: bool | None = None
    # AllPath V2, track B. Every flag below
    # follows the bare/shadow_ pattern (read through `account_flag`), is off
    # by default, and must stay off for paper while its study runs.
    # REFLECTION_DECISION_HISTORY: the reflection briefing lists the last 14
    # days of decisions (allpath_trade/decision_memory.py) and
    # propose_strategy_revision refuses a proposal the owner already
    # rejected, or that is still waiting, unless it says what changed.
    reflection_decision_history: bool = False
    shadow_reflection_decision_history: bool | None = None
    # REVISION_LIFECYCLE: a new reflection proposal replaces older pending
    # reflection proposals for the same strategy, and each one expires
    # (status `expired`) after REVISION_EXPIRY_TRADING_DAYS trading days.
    revision_lifecycle: bool = False
    shadow_revision_lifecycle: bool | None = None
    revision_expiry_trading_days: int = Field(default=3, ge=1, le=20)
    # REJECT_REASONS: after a Telegram Reject the owner can tap a reason
    # (Not now / Disagree with thesis / Too big / Other); the approve-link
    # page offers the same choice and a note. Stored on the review.
    reject_reasons: bool = False
    shadow_reject_reasons: bool | None = None
    # DECISION_CARDS: richer compact cards (thesis, position before/after,
    # what happened since the last decision, recommendation, what happens if
    # ignored, expiry). Only has an effect where COMPACT_CARDS is on too.
    decision_cards: bool = False
    shadow_decision_cards: bool | None = None
    # DAILY_BRIEF: a two-paragraph Telegram brief after the nightly
    # reflection (allpath_trade/day_brief.py).
    daily_brief: bool = False
    shadow_daily_brief: bool | None = None
    # CATCH_UP: after more than ~36 h away, the next brief / first reply
    # opens with "Since you last looked (N days): ...".
    catch_up: bool = False
    shadow_catch_up: bool | None = None
    # IMPULSE_GUARD: a chat trade request that contradicts the owner's plan
    # or the strategy's own rules is named before anything is drafted.
    # Advisory only; it never blocks.
    impulse_guard: bool = False
    shadow_impulse_guard: bool | None = None
    # DESK_CONTEXT: a Desk chat message carries the ticker/strategy selected
    # on screen as one bracketed line for the model (chat_service
    # .desk_context_note). PLAN_PROFILE or IMPULSE_GUARD also turn it on.
    desk_context: bool = False
    shadow_desk_context: bool | None = None
    # AllPath V2, track D. Same bare/shadow_
    # pattern, off by default, and off for paper while its study runs.
    # PLAN_PROFILE: the owner's long-term plan (allpath_trade/plan_profile.py)
    # -- horizon, goals, size limits, cash floor, the loss they can stand,
    # their own rules. Chat and the nightly reflection see it, every proposal
    # carries a one-line plan check (allpath_trade/plan_check.py), and the
    # agent can only PROPOSE a change to it; the owner confirms.
    plan_profile: bool = False
    shadow_plan_profile: bool | None = None
    # WEEKLY_REVIEW: once a week, one message and a web page per account
    # (allpath_trade/weekly_review.py): the account against the plan, the
    # owner's decisions and how the older ones turned out, what the agent
    # got wrong, habits, at most two suggestions.
    weekly_review: bool = False
    shadow_weekly_review: bool | None = None
    # LESSONS: dated lessons the owner accepted (allpath_trade/lessons.py),
    # shown to chat and the reflection; the owner can retire one.
    lessons: bool = False
    shadow_lessons: bool | None = None
    # HABITS: moments of a few fixed trading habits, found in code from the
    # owner's own decisions (allpath_trade/habits.py). The owner may choose
    # one to work on; it is mentioned when the moment comes again, in the
    # daily brief and in the weekly review. Reminds, never blocks.
    habits: bool = False
    shadow_habits: bool | None = None
    # MORNING_NOTE: one Telegram message before the open on trading days
    # (allpath_trade/morning_note.py) with at most three questions, answered
    # by a tap there or on the Desk. It replaces the evening Telegram brief
    # and check-in for the account. An answer is a recorded view or one of
    # the owner's own controls; it never places an order.
    morning_note: bool = False
    shadow_morning_note: bool | None = None
    agent_language: str = "en"
    shadow_agent_language: str | None = None

    @field_validator("agent_language", "shadow_agent_language")
    @classmethod
    def _known_language(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return v
        value = v.strip().lower()
        # `auto` (opt-in; the wizard writes it for a genuinely new install):
        # chat replies follow the language the owner writes in. Everything
        # else the app builds (cards, digests, receipts) stays English, as
        # with `en` (i18n.account_language reads `auto` as `en`).
        if value not in ("en", "zh", "auto"):
            raise ValueError("must be en, zh or auto")
        return value
    # Options trading gate: enable options trading when set. .env-only by
    # design -- options trading is an opt-in feature requiring deliberate
    # configuration, not a settings-page toggle.
    options_trading: bool = False
    # Drawdown circuit breaker: halt auto trading when equity falls this
    # fraction below its recorded peak. 0 disables the breaker entirely.
    drawdown_halt_pct: Decimal = Field(default=Decimal("0.15"), ge=0, lt=1)
    # Alpaca's TradingClient issues requests with NO socket timeout (see
    # docs/TODO.md's _broker_pool note) -- one hung call stalls a sentinel
    # tick silently. yfinance already defaults to 30s internally.
    broker_http_timeout_seconds: int = Field(default=30, ge=5)
    # Risk ceilings. These are the values `RiskGate` enforces on every order;
    # the defaults here are the ones `RiskLimits` has always carried, so an
    # unconfigured install behaves exactly as before. Each is a per-ACCOUNT
    # ceiling once resolved through `risk.gate.limits_for_account`: the bare
    # setting applies to every account, and a `shadow_`-prefixed override
    # takes precedence for the shadow account alone.
    #
    # Why shadow needs its own: shadow mirrors the user's REAL brokerage,
    # which is a different size and posture from the paper sandbox. A
    # $5,000 order cap is 5% of a $100k paper account but 1.7% of a $287k
    # mirrored one, and a 25% position ceiling is already breached at import
    # time by a real book whose largest holding is 43%. Shared limits would
    # reject every meaningful rebalancing order the agent proposes there.
    max_order_value: Decimal = Field(default=Decimal(5000), gt=0)
    max_position_weight: Decimal = Field(default=Decimal("0.25"), gt=0, le=1)
    max_options_weight: Decimal = Field(default=Decimal("0.10"), ge=0, le=1)
    max_daily_trades: int = Field(default=10, ge=1)
    min_cash_reserve: Decimal = Field(default=Decimal(0), ge=0)
    # TDSC red-team F2: extra tickers (comma list, e.g. "SPY,QQQ") that rule-
    # and agent-approved orders may trade on top of each account's active
    # strategy tickers. Empty (the default) = strategy tickers only. A
    # human-approved order (Pending page, approve link, Telegram, CLI) may
    # trade any symbol regardless. .env-only.
    trading_universe: str = ""
    # Shadow overrides. `None` (the default) means "no override" -- fall back
    # to the matching bare setting above; it is NOT the same as 0.
    shadow_max_order_value: Decimal | None = Field(default=None, gt=0)
    shadow_max_position_weight: Decimal | None = Field(default=None, gt=0, le=1)
    shadow_max_options_weight: Decimal | None = Field(default=None, ge=0, le=1)
    shadow_max_daily_trades: int | None = Field(default=None, ge=1)
    shadow_min_cash_reserve: Decimal | None = Field(default=None, ge=0)
    # Telegram chat channel (Task 1 of the Telegram plan): the bot token from
    # BotFather (@BotFather -> /newbot). Empty (the default) means the
    # channel is off -- no poller starts, no pairing is possible.
    telegram_bot_token: str = ""
    # Journal publisher: posts a daily digest of the PAPER account to your
    # public journal page (e.g. trading.all-path.com) after each trading
    # day's close. Empty publish_url = off -- no digest is ever built or
    # sent. .env-only by design, deliberately NOT on the settings page:
    # publishing your paper account's trades and reflections to a public
    # URL is a conscious .env decision, not something to flip casually from
    # the web UI.
    publish_url: str = ""
    publish_token: str = ""

    def trading_universe_tickers(self) -> frozenset[str]:
        """`trading_universe` parsed: upper-cased, blanks dropped (TDSC F2)."""
        return frozenset(t.strip().upper() for t in self.trading_universe.split(",")
                         if t.strip())

    @field_validator("publish_url")
    @classmethod
    def _publish_url_needs_a_scheme(cls, v: str) -> str:
        # Same shape as `_web_base_url_needs_a_scheme` above: fail loudly at
        # settings-load time on a scheme-less or host-less value rather than
        # let it reach urllib.request.Request later and raise there instead.
        if not v:
            return v
        stripped = v.rstrip("/")
        parsed = urlsplit(stripped)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise ValueError(
                "must be empty or a URL with http:// or https:// and a host")
        return stripped


def account_flag(settings: object, name: str, account: str) -> bool:
    """A per-account boolean feature flag: `shadow_<name>` when the account
    is shadow and that override is set, else the bare `<name>`. Read with
    getattr so a partial settings double (tests, older callers) counts as
    off."""
    if account == "shadow":
        override = getattr(settings, f"shadow_{name}", None)
        if override is not None:
            return bool(override)
    return bool(getattr(settings, name, False))


def describe_validation_error(exc: ValidationError) -> str:
    """One readable line per failing field, e.g. "sentinel_interval_minutes:
    Input should be greater than or equal to 1" -- shared by the settings
    route (pre-write validation, F1's sibling) and SettingsStore.load's own
    caller in cli.py (an already-on-disk value that was legal before a range
    constraint landed on it, per Finding 4)."""
    parts = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
    return "; ".join(parts)


class SettingsStore:
    """Single read/write path for local config. Backed by a .env file.

    Real environment variables still override file values when loading
    Settings (pydantic-settings behavior)."""

    def __init__(self, env_file: Path = Path(".env")) -> None:
        self.env_file = env_file

    def get(self, key: str) -> str | None:
        if not self.env_file.exists():
            return None
        return dotenv_values(self.env_file).get(key)

    def set(self, key: str, value: str) -> None:
        # quote_mode="always": values reach here from the settings page and may
        # contain spaces, '#', or '=' — unquoted, dotenv truncates or mangles them.
        self.env_file.touch(exist_ok=True)
        set_key(str(self.env_file), key, value, quote_mode="always")

    def load(self) -> Settings:
        return Settings(_env_file=self.env_file)
