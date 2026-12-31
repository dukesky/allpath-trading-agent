from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL DEFAULT 'paper',  -- shadow-dual-active T1: which pipeline
    ts TEXT NOT NULL,                -- UTC ISO-8601
    ticker TEXT NOT NULL,
    side TEXT NOT NULL,
    qty TEXT,
    notional TEXT,
    status TEXT NOT NULL,            -- rejected | error | submitted | filled | ...
    reason TEXT NOT NULL,            -- human-readable intent reason
    strategy_id TEXT,
    risk_reasons TEXT NOT NULL DEFAULT '[]',  -- JSON list
    broker_order_id TEXT
);

-- shadow-dual-active T2 (carried from T1 review): `account` is a plain
-- column here, not part of a constraint SQLite can't ALTER in place (unlike
-- `reports`'s UNIQUE or `rule_states`'s PRIMARY KEY) -- version numbers are
-- never required to be unique across rows, so a legacy DB just gets the
-- column ALTERed + backfilled 'paper' below, no table rebuild needed.
CREATE TABLE IF NOT EXISTS strategy_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL DEFAULT 'paper',
    strategy_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    ts TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL
);

-- shadow-dual-active T1: PK includes `account` so the same (strategy_id,
-- rule_id) can be independently armed/triggered per account -- paper and
-- shadow strategy dirs can both define a strategy called e.g. "growth"
-- (Task 2: strategies/{account}/) with rules that must not share state.
-- Legacy on-disk DBs still have the old 2-column PK; `_rebuild_rule_states`
-- below rebuilds them into this shape (SQLite can't ALTER a PRIMARY KEY).
CREATE TABLE IF NOT EXISTS rule_states (
    account TEXT NOT NULL DEFAULT 'paper',
    strategy_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    state TEXT NOT NULL,
    updated_ts TEXT NOT NULL,
    PRIMARY KEY (account, strategy_id, rule_id)
);

-- Every rule fire (re-arming or not): drives rearm cooldown/daily caps
-- (spec 2026-09-26-rule-rearm-design.md) and records when each rule fired.
CREATE TABLE IF NOT EXISTS rule_fires (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL DEFAULT 'paper',
    strategy_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rule_fires_rule
    ON rule_fires (account, strategy_id, rule_id, ts);

-- Shadow daily check-in pilot (spec 2026-11-06-shadow-checkin-design.md):
-- the owner's dated views, and the questions each night's check-in asked.
CREATE TABLE IF NOT EXISTS views (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    ts TEXT NOT NULL,
    subject TEXT NOT NULL,
    stance TEXT NOT NULL,
    horizon TEXT NOT NULL,
    conviction TEXT NOT NULL,
    invalidation TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'checkin',
    expires_ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_views_account_expiry ON views (account, expires_ts);
CREATE TABLE IF NOT EXISTS checkins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    et_date TEXT NOT NULL,
    ts TEXT NOT NULL,
    questions TEXT NOT NULL,
    telegram_message_id INTEGER,
    UNIQUE (account, et_date)
);

-- Telegram order threads (TELEGRAM_ORDER_THREADS / SHADOW_TELEGRAM_ORDER_
-- THREADS, allpath_trade/order_threads.py). `telegram_cards`: which review a
-- sent card message belongs to, so a Telegram reply-to can be matched.
-- `order_thread_messages`: the ledger of every human message on a thread
-- (who, when, which card/review, the text as received), read by the TDSC
-- research exports. Empty unless the flag is on for an account.
CREATE TABLE IF NOT EXISTS telegram_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    review_id INTEGER NOT NULL,
    chat_id TEXT NOT NULL,
    telegram_message_id INTEGER NOT NULL,
    ts TEXT NOT NULL,
    UNIQUE (chat_id, telegram_message_id)
);
CREATE TABLE IF NOT EXISTS order_thread_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    ts TEXT NOT NULL,
    review_id INTEGER NOT NULL,
    card_message_id INTEGER NOT NULL,
    telegram_message_id INTEGER,
    chat_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    text TEXT NOT NULL,
    forwarded INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_order_thread_messages_review
    ON order_thread_messages (account, review_id);

-- Paper-study regime switches (spec 2026-10-25-regime-switch-design.md).
CREATE TABLE IF NOT EXISTS regime_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    account TEXT NOT NULL,
    regime TEXT NOT NULL,
    by TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    strategies_flipped INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS pending_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL DEFAULT 'paper',  -- shadow-dual-active T1
    ts TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    ticker TEXT NOT NULL,
    rule_type TEXT NOT NULL,
    condition TEXT NOT NULL,
    action TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    intent TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    resolved_ts TEXT,
    resolution_note TEXT,
    execution_result TEXT,
    kind TEXT NOT NULL DEFAULT 'order'  -- 'order' | 'strategy_revision' (Phase 6)
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL DEFAULT 'paper',  -- shadow-dual-active T1
    started_ts TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'chat'  -- 'chat' | 'reflection' (Phase 6)
);

CREATE TABLE IF NOT EXISTS conversation_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL,
    ts TEXT NOT NULL,
    message TEXT NOT NULL
);

-- shadow-dual-active T6 review (C1): `account` scopes the memory change
-- audit trail the same way it scopes `observations`. Without it the web
-- Memory page's Changes tab (routes/memory.py -> MemoryStore.recent_log)
-- rendered the OTHER account's `after` text -- the full note body -- to
-- whichever account was being viewed. No constraint to rebuild here, so a
-- plain ALTER in `_MIGRATIONS` backfills legacy rows 'paper'.
CREATE TABLE IF NOT EXISTS memory_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL DEFAULT 'paper',
    ts TEXT NOT NULL,
    layer TEXT NOT NULL,
    key TEXT,
    action TEXT NOT NULL,
    before TEXT,
    after TEXT
);

-- shadow-dual-active T4 CRITICAL carry (from T1's review): `account` scopes
-- every read/write here (memory/observations.py's ObservationLog) so a
-- shadow-account observation can never be picked up by paper's daily
-- consolidation/reflection window queries, or vice versa. Was UNIQUE-free
-- before, so a plain ALTER (see _MIGRATIONS) is enough -- no rebuild needed.
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL DEFAULT 'paper',
    ts TEXT NOT NULL,
    source TEXT NOT NULL,
    subject TEXT,
    text TEXT NOT NULL
);

-- shadow-dual-active T4 CRITICAL carry (from T1's review): `account` (last
-- column, UNINDEXED) scopes every row so a shadow chat turn or observation
-- can never surface in paper's session_search results (memory/search.py)
-- -- straight into the paper agent's context, the exact leak class T1's
-- review flagged. Appended LAST (not inserted before subject/content) so
-- SessionSearch.query's `snippet(search_index, 3, ...)` column-index call
-- -- 0=kind, 1=ref_id, 2=subject, 3=content -- keeps pointing at `content`
-- unchanged. FTS5 has no ALTER TABLE ADD COLUMN in the sqlite3 version this
-- app targets, so an existing on-disk table needs the same rebuild
-- treatment as `reports`/`rule_states` below -- see `_rebuild_search_index`.
CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(
    kind UNINDEXED, ref_id UNINDEXED, subject, content, account UNINDEXED
);

-- Tiny key-value table for process-level facts that don't belong in any
-- append-only journal (observations) or one-row-per-entity table
-- (rule_states). The sentinel heartbeat is the first tenant: one row,
-- overwritten on every pass, so it stays invisible to consolidation instead
-- of accumulating an hourly row forever. See AppState (store/app_state.py).
CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT
);

-- Daily reflection reports (Phase 6). One row per (account, ET trading day);
-- the UNIQUE(account, date) constraint is also how the reflection scheduler
-- stays idempotent across process restarts -- see ReportStore. Was
-- UNIQUE(date) alone before shadow-dual-active T1 -- `_rebuild_reports`
-- below migrates a legacy on-disk table into this shape (SQLite can't ALTER
-- a UNIQUE constraint in place); a fresh install gets this shape directly
-- via CREATE TABLE IF NOT EXISTS.
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL DEFAULT 'paper',
    date TEXT NOT NULL,
    body TEXT NOT NULL,
    summary TEXT NOT NULL,
    conversation_id INTEGER,
    model TEXT NOT NULL DEFAULT '',
    tokens_used INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ok',
    created_at TEXT NOT NULL,
    UNIQUE (account, date)
);

-- LLM usage + cost-estimate panel (store/llm_usage.py). One row per
-- completed LLM call, written from the single `_RecordingClient` choke
-- point in llm/factory.py's `build_llm` -- see that module's docstring.
CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    tier TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    purpose TEXT NOT NULL DEFAULT ''
);

-- Ops 2026-11-06: one row per FAILED LLM call through the same recording
-- choke point (llm/factory.py's _RecordingClient). `error_class` is
-- llm/health.py's classify_llm_error: credits | auth | rate_limit | other.
-- `detail` is the provider's error text, truncated; it never carries a key.
CREATE TABLE IF NOT EXISTS llm_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    tier TEXT NOT NULL,
    model TEXT NOT NULL,
    error_class TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);

-- shadow-dual-active T3: ShadowLedger's own tables (broker/shadow.py).
-- Deliberately have NO `account` column, unlike every table above --
-- these tables ARE the shadow account's ledger (there is one shadow
-- account, so there is nothing to dimension by), not a shared table a
-- second account's rows could leak into. New tables land straight in
-- SCHEMA (not _MIGRATIONS) per the house convention: CREATE TABLE IF NOT
-- EXISTS already covers both a fresh install and an existing on-disk DB
-- that predates this table, with no ALTER step needed.
CREATE TABLE IF NOT EXISTS shadow_positions (
    ticker TEXT PRIMARY KEY,
    qty TEXT NOT NULL,
    avg_cost TEXT NOT NULL,
    last_price TEXT,
    last_price_ts TEXT,
    updated_ts TEXT NOT NULL,
    -- Holdings sync: 1 when the owner's brokerage shows no cost for this
    -- position (a transfer). `avg_cost` is then a placeholder and the
    -- position's P/L must not be quoted as real.
    cost_unknown INTEGER NOT NULL DEFAULT 0
);

-- Single-row table (CHECK id=1) holding shadow cash. INSERT ... ON
-- CONFLICT(id) DO UPDATE is how ShadowLedger both creates and updates it,
-- so there is no separate "initialize the ledger" step.
CREATE TABLE IF NOT EXISTS shadow_cash (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    cash TEXT NOT NULL,
    updated_ts TEXT NOT NULL
);

-- Every submit_order call appends a row here, filled or rejected alike
-- (rejections carry their reason in `note`, no fill_price/filled_at) --
-- this table is the shadow account's full audit trail. `side='adjust'`
-- rows (written by ShadowLedger's ledger-mutation helpers: set_position,
-- set_cash, remove_position, record_fill -- Task 6's applier, never
-- reachable from the agent directly) are also appended here for the same
-- audit-trail reason, but are excluded from get_order/get_orders (Broker
-- interface methods, side IN ('buy','sell') only) since they aren't
-- orders the user submitted through the trading flow.
CREATE TABLE IF NOT EXISTS shadow_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    ticker TEXT NOT NULL,
    side TEXT NOT NULL,
    qty TEXT,
    notional TEXT,
    status TEXT NOT NULL,
    fill_price TEXT,
    filled_at TEXT,
    note TEXT NOT NULL DEFAULT ''
);

-- Option holdings of the shadow ledger (OPTION_HOLDINGS / SHADOW_OPTION_
-- HOLDINGS, allpath_trade/shadow_options.py): long option lines the owner
-- holds at their real broker. Holdings and marks only -- nothing here is ever
-- traded by the app. `symbol` is the OCC symbol; `avg_cost` and `last_price`
-- are per share (x100 per contract); `last_price` is the last price the
-- owner supplied (NULL = none yet: valued at cost), never a quote.
CREATE TABLE IF NOT EXISTS shadow_option_positions (
    symbol TEXT PRIMARY KEY,
    underlying TEXT NOT NULL,
    contracts TEXT NOT NULL,
    avg_cost TEXT NOT NULL,
    last_price TEXT,
    last_price_ts TEXT,
    updated_ts TEXT NOT NULL
);

-- Holdings sync (HOLDINGS_SYNC / SHADOW_HOLDINGS_SYNC, allpath_trade/
-- holdings_sync.py): one row per applied reconciliation of the shadow ledger
-- with the owner's real account -- when, by whom, from what input, and the
-- whole book before and after. This is what tells a sync apart from a trade
-- and marks, for the research exports, where "ledger = real account" starts.
CREATE TABLE IF NOT EXISTS shadow_syncs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    account TEXT NOT NULL DEFAULT 'shadow',
    source TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'full',
    by TEXT NOT NULL DEFAULT 'owner',
    review_id INTEGER,
    token TEXT NOT NULL DEFAULT '',
    before TEXT NOT NULL,
    after TEXT NOT NULL,
    n_new INTEGER NOT NULL DEFAULT 0,
    n_closed INTEGER NOT NULL DEFAULT 0,
    n_qty_changed INTEGER NOT NULL DEFAULT 0,
    n_cost_changed INTEGER NOT NULL DEFAULT 0,
    cash_changed INTEGER NOT NULL DEFAULT 0,
    n_cost_unknown INTEGER NOT NULL DEFAULT 0,
    n_option_lines INTEGER NOT NULL DEFAULT 0
);

-- Pre-trade consult (PRE_TRADE_CONSULT / SHADOW_PRE_TRADE_CONSULT,
-- allpath_trade/advisor.py): one row per `pre_trade_check` the chat agent
-- ran on a trade the owner said they wanted to make -- what, the impulse/risk
-- flags the code raised, the verdict floor, and whether a real fill was
-- recorded afterwards (`outcome`). No free text.
CREATE TABLE IF NOT EXISTS trade_consults (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    account TEXT NOT NULL,
    ticker TEXT NOT NULL,
    side TEXT NOT NULL,
    qty TEXT,
    price TEXT,
    value TEXT,
    flags TEXT NOT NULL DEFAULT '[]',
    floor TEXT NOT NULL,
    conversation_id INTEGER,
    outcome TEXT
);

-- One row per ET calendar day, upserted both by get_account (every read,
-- best-effort) and (eventually) a nightly job -- see ShadowLedger.
CREATE TABLE IF NOT EXISTS shadow_equity_daily (
    date TEXT PRIMARY KEY,
    equity TEXT NOT NULL,
    cash TEXT NOT NULL
);

-- AllPath V2 track D. Five tables of its own;
-- each stays empty for an account whose track D flags are off.
-- The owner's long-term plan (allpath_trade/plan_profile.py), one row per
-- account, and the edits proposed to it. An edit is applied only when the
-- owner confirms it.
CREATE TABLE IF NOT EXISTS plan_profiles (
    account TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    updated_ts TEXT NOT NULL,
    data TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plan_edits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    ts TEXT NOT NULL,
    source TEXT NOT NULL,            -- 'chat' | 'interview' | 'web'
    conversation_id INTEGER,
    after_turn_id INTEGER,           -- the owner's latest chat turn when proposed
    changes TEXT NOT NULL,
    summary TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    base_version INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'proposed',  -- proposed|accepted|declined|replaced|expired
    resolved_ts TEXT,
    resolved_via TEXT,
    applied_version INTEGER
);

-- A chat order that conflicts with the plan waits here until the owner
-- confirms it in a later message (allpath_trade/impulse_guard.py).
CREATE TABLE IF NOT EXISTS trade_cooloffs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    ts TEXT NOT NULL,
    conversation_id INTEGER,
    after_turn_id INTEGER,
    ticker TEXT NOT NULL,
    side TEXT NOT NULL,
    qty TEXT,
    notional TEXT,
    reason TEXT NOT NULL DEFAULT '',
    conflicts TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',      -- open|confirmed|dropped|expired
    resolved_ts TEXT,
    resolved_via TEXT,
    confirm_text TEXT,
    review_id INTEGER
);

-- Lessons the owner accepted (allpath_trade/lessons.py), each tied to the
-- decision or event it came from.
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    ts TEXT NOT NULL,
    text TEXT NOT NULL,
    source_ref TEXT NOT NULL DEFAULT '',      -- 'review:42' | 'weekly:2026-12-18' | 'trade:7' | ''
    source_note TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL,                     -- 'weekly' | 'agent' | 'owner'
    conversation_id INTEGER,
    after_turn_id INTEGER,
    status TEXT NOT NULL DEFAULT 'proposed',  -- proposed|active|declined|retired|expired
    resolved_ts TEXT,
    resolved_via TEXT,
    retired_ts TEXT,
    retired_via TEXT
);

-- The weekly review (allpath_trade/weekly_review.py): the facts computed in
-- code, the prose the model wrote around them, and the text that was sent.
CREATE TABLE IF NOT EXISTS weekly_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    week_end TEXT NOT NULL,
    ts TEXT NOT NULL,
    facts TEXT NOT NULL,
    prose TEXT NOT NULL DEFAULT '{}',
    text TEXT NOT NULL,
    prose_status TEXT NOT NULL DEFAULT '',    -- 'model' | 'fallback: <why>'
    sent_ts TEXT,
    UNIQUE (account, week_end)
);

-- HABITS (allpath_trade/habits.py): one row per moment a habit could have
-- happened, kept or slipped, found in code from the owner's own decisions.
-- `ref` points at the decision ('trade:12' | 'review:40'); a repeated scan
-- updates the row it already wrote. `counts` = 0: the owner said this one
-- does not count.
CREATE TABLE IF NOT EXISTS habit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    habit TEXT NOT NULL,
    ref TEXT NOT NULL,
    ts TEXT NOT NULL,                         -- when the decision happened (UTC)
    ticker TEXT NOT NULL,
    outcome TEXT NOT NULL,                    -- 'kept' | 'slipped'
    facts TEXT NOT NULL DEFAULT '{}',
    catalogue INTEGER NOT NULL,               -- habits.VERSION that judged it
    counts INTEGER NOT NULL DEFAULT 1,
    found_ts TEXT NOT NULL,
    UNIQUE (account, habit, ref)
);

-- The habit the owner chose to work on. At most one row per account has no
-- `ended_ts`.
CREATE TABLE IF NOT EXISTS habit_focus (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    habit TEXT NOT NULL,
    direction TEXT NOT NULL,                  -- 'break' | 'build'
    own_words TEXT NOT NULL DEFAULT '',
    started_ts TEXT NOT NULL,
    started_via TEXT NOT NULL,                -- 'web' | 'chat'
    ended_ts TEXT,
    ended_how TEXT,                           -- 'done' | 'stopped' | 'switched'
    ended_via TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS habit_focus_one ON habit_focus (account)
    WHERE ended_ts IS NULL;

-- What the agent proposed in chat (start or end a focus) and suggestions the
-- owner turned down. Nothing here takes effect until the owner says so.
CREATE TABLE IF NOT EXISTS habit_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,                       -- 'start' | 'end'
    habit TEXT NOT NULL,
    direction TEXT NOT NULL DEFAULT 'break',
    own_words TEXT NOT NULL DEFAULT '',
    conversation_id INTEGER,
    after_turn_id INTEGER,
    status TEXT NOT NULL DEFAULT 'proposed',  -- proposed|accepted|declined|expired
    resolved_ts TEXT,
    resolved_via TEXT
);
-- MORNING_NOTE (allpath_trade/morning_note.py): one row per matter the owner
-- is asked about, kept across days. Text is in the account's language.
CREATE TABLE IF NOT EXISTS asks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    topic TEXT NOT NULL,                      -- closed list, morning_asks.TOPICS
    subject TEXT NOT NULL,
    ticker TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    why TEXT NOT NULL DEFAULT '[]',           -- JSON list of fact lines
    said TEXT NOT NULL DEFAULT '',            -- what the owner said before
    options TEXT NOT NULL DEFAULT '[]',       -- JSON list of answers
    facts TEXT NOT NULL DEFAULT '{}',         -- JSON, compared before a tap counts
    sig TEXT NOT NULL DEFAULT '',             -- a new value is a material change
    news TEXT NOT NULL DEFAULT '',            -- that change in words
    changed TEXT NOT NULL DEFAULT '',         -- why an answered ask is back
    due TEXT,                                 -- ET date
    stake REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',      -- open|answered|snoozed|expired
    answer TEXT NOT NULL DEFAULT '',
    answer_label TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL DEFAULT '',
    short TEXT NOT NULL DEFAULT '',           -- the answer in a few words
    undo TEXT,                                -- JSON; NULL when it has no undo
    view_id INTEGER,
    snooze_until TEXT,
    note_date TEXT NOT NULL DEFAULT '',       -- the note that was current then
    created_ts TEXT NOT NULL,
    asked_ts TEXT,
    shown INTEGER NOT NULL DEFAULT 0,         -- how many notes had it on show
    shown_on TEXT NOT NULL DEFAULT '',        -- the last of them
    resolved_ts TEXT,
    resolved_via TEXT,
    UNIQUE (account, topic, subject)
);
-- "Do not ask about this rule for 30 days". The strategy file is untouched.
CREATE TABLE IF NOT EXISTS quiet_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    ts TEXT NOT NULL,
    until_ts TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    ticker TEXT NOT NULL,
    rule_text TEXT NOT NULL,                  -- "condition -> action" then
    price TEXT NOT NULL,                      -- ends early 10% away from this
    skipped INTEGER NOT NULL DEFAULT 0,
    logged_on TEXT NOT NULL DEFAULT '',
    ended_ts TEXT,
    ended_why TEXT
);
"""


_MIGRATIONS = [
    "ALTER TABLE pending_reviews ADD COLUMN agent_analysis TEXT",
    "ALTER TABLE conversations ADD COLUMN summary TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE conversations ADD COLUMN summarized_through INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE pending_reviews ADD COLUMN source TEXT NOT NULL DEFAULT 'sentinel'",
    "ALTER TABLE pending_reviews ADD COLUMN conversation_id INTEGER",
    "ALTER TABLE pending_reviews ADD COLUMN risk_preview TEXT",
    "ALTER TABLE trades ADD COLUMN filled_qty TEXT",
    "ALTER TABLE trades ADD COLUMN filled_avg_price TEXT",
    "ALTER TABLE conversations ADD COLUMN kind TEXT NOT NULL DEFAULT 'chat'",
    "ALTER TABLE pending_reviews ADD COLUMN kind TEXT NOT NULL DEFAULT 'order'",
    "ALTER TABLE trades ADD COLUMN filled_at TEXT",
    # Approve-by-link (see ReviewQueue.add/consume_token): only a sha256
    # hash of the single-use token is ever persisted, never the plaintext.
    # NULL on both columns means "no link was ever issued for this row" --
    # true for every row inserted before this migration, and the only state
    # that must always fail closed in ReviewQueue._token_ok.
    "ALTER TABLE pending_reviews ADD COLUMN approval_token_hash TEXT",
    "ALTER TABLE pending_reviews ADD COLUMN token_expires_ts TEXT",
    # shadow-dual-active T1: account dimension. Plain ALTER + DEFAULT is
    # enough for these four -- legacy rows (all pre-dating the shadow
    # account) backfill 'paper' for free via the column default, exactly
    # like the `kind` backfills above. `reports` and `rule_states` ALSO
    # need a constraint that SQLite can't ALTER in place (a UNIQUE key and
    # a PRIMARY KEY respectively) -- those columns are added here too, but
    # the constraint fix is a separate table-rebuild step; see
    # `_rebuild_reports`/`_rebuild_rule_states` below.
    "ALTER TABLE trades ADD COLUMN account TEXT NOT NULL DEFAULT 'paper'",
    "ALTER TABLE pending_reviews ADD COLUMN account TEXT NOT NULL DEFAULT 'paper'",
    "ALTER TABLE conversations ADD COLUMN account TEXT NOT NULL DEFAULT 'paper'",
    "ALTER TABLE reports ADD COLUMN account TEXT NOT NULL DEFAULT 'paper'",
    "ALTER TABLE rule_states ADD COLUMN account TEXT NOT NULL DEFAULT 'paper'",
    # shadow-dual-active T2 (carried from T1 review): strategy_versions was
    # keyed on strategy_id alone -- after the strategies/{account}/
    # directory split (this task), a same-id strategy in each account would
    # otherwise share one version history, the same leak class as the
    # rule_states PK T1 fixed. No table rebuild needed here (see the SCHEMA
    # comment above `strategy_versions`): plain ALTER + DEFAULT backfills
    # every legacy row 'paper', exactly like the four T1 columns above.
    "ALTER TABLE strategy_versions ADD COLUMN account TEXT NOT NULL DEFAULT 'paper'",
    # shadow-dual-active T4 CRITICAL carry: plain ALTER is enough for
    # `observations` (no constraint to rebuild, see the SCHEMA comment
    # above it) -- legacy rows backfill 'paper' via the column default,
    # same pattern as the T1 four-column block above. `search_index`
    # (FTS5) needs the rebuild treatment instead; see
    # `_rebuild_search_index` below.
    "ALTER TABLE observations ADD COLUMN account TEXT NOT NULL DEFAULT 'paper'",
    # shadow-dual-active T6 review (C1): same plain-ALTER treatment for
    # `memory_log` -- see the SCHEMA comment above it. Every legacy row was
    # written before the shadow account existed, so 'paper' is the correct
    # backfill, and the Changes tab stops showing one account the other's
    # note text.
    "ALTER TABLE memory_log ADD COLUMN account TEXT NOT NULL DEFAULT 'paper'",
    # TDSC red-team F1: why the auto regime left a reflection revision for a
    # human (strategy/auto_gate.py), shown on its Pending card. NULL = not
    # held (every pre-existing row, and every human-regime row).
    "ALTER TABLE pending_reviews ADD COLUMN hold_reason TEXT",
    # Decision brief (allpath_trade/card_brief.py): JSON {why, risk, plan,
    # origin}, written only when CARD_REASON_BRIEF is on for the row's
    # account. NULL = no brief; the card keeps its old layout.
    "ALTER TABLE pending_reviews ADD COLUMN decision_brief TEXT",
    # What the grounding check dropped from a model-written brief, and why
    # (JSON: reason, origin, kept_brief, missing, raw, ts). NULL = nothing
    # was dropped. Never shown on a card; for drop-rate analysis.
    "ALTER TABLE pending_reviews ADD COLUMN brief_drop TEXT",
    # Which card layout the review's notification used: 'compact'
    # (allpath_trade/compact_cards.py, COMPACT_CARDS on for the account) or
    # NULL for the classic card. For the research exports.
    "ALTER TABLE pending_reviews ADD COLUMN card_format TEXT",
    # AGENT_LANGUAGE (allpath_trade/i18n.py): the language of the card that
    # was sent for this review, recorded like card_format. NULL = English.
    "ALTER TABLE pending_reviews ADD COLUMN card_lang TEXT",
    # Holdings sync (allpath_trade/holdings_sync.py): see the column's own
    # comment in SCHEMA. Existing rows read 0 (cost known).
    "ALTER TABLE shadow_positions ADD COLUMN cost_unknown INTEGER NOT NULL DEFAULT 0",
    # AllPath V2 track B (allpath_trade/decision_memory.py). All NULL unless
    # the matching flag is on for the row's account: why the owner rejected
    # a review (REJECT_REASONS: not_now | thesis | too_big | other, plus
    # their own words), and when a reflection revision expires
    # (REVISION_LIFECYCLE). NULL expires_ts = never expires.
    "ALTER TABLE pending_reviews ADD COLUMN reject_reason TEXT",
    "ALTER TABLE pending_reviews ADD COLUMN reject_reason_text TEXT",
    "ALTER TABLE pending_reviews ADD COLUMN expires_ts TEXT",
    # 'agent' when the review agent resolved the row on its own (auto
    # strategy, soft rule). Written only for an account with a V2 track B
    # reading flag on (ReviewQueue.record_resolver); NULL otherwise.
    "ALTER TABLE pending_reviews ADD COLUMN resolved_by TEXT",
    # Which broker an order card was prepared for ('practice',
    # 'alpaca-paper', 'alpaca-live', 'shadow', ...), written when an order
    # is queued; approving it on a different one is refused (a practice <->
    # Alpaca switch in between). NULL = every row queued before this
    # column existed: no restriction, exactly as before.
    "ALTER TABLE pending_reviews ADD COLUMN queued_broker TEXT",
]

# LOUD REMINDER for whoever adds the next account-scoped (or any other)
# column to `reports` or `rule_states`: both tables have been rebuilt at
# least once already (`_rebuild_reports`/`_rebuild_rule_states` below)
# because SQLite cannot ALTER a UNIQUE/PRIMARY KEY constraint in place. Each
# rebuild function hand-writes its own full DDL (CREATE TABLE ..._v2 with
# every column spelled out) and its own explicit column list for the
# INSERT ... SELECT copy. Adding a column ONLY to `_MIGRATIONS` (the ALTER
# list above) is not enough for these two tables on a fresh install that
# still needs a rebuild for some OTHER, still-unmigrated reason -- and
# adding a column only to SCHEMA's CREATE TABLE IF NOT EXISTS is not enough
# for an existing on-disk DB that goes through the rebuild path. Any new
# column on `reports` or `rule_states` must be added in ALL THREE places:
# SCHEMA's CREATE TABLE, the matching `_rebuild_*` function's CREATE TABLE
# ..._v2 + INSERT column list, AND (if it needs backfilling on a DB that
# predates the rebuild too) a plain ALTER in `_MIGRATIONS` above, run before
# the rebuild so the rebuild's SELECT can read it. Forgetting one of the
# three is silent: the column will exist on SOME on-disk databases and not
# others, depending on exactly which migration path a given install took.


class LockedConnection:
    """Serializes access to one sqlite connection.

    `serve` runs the web app and the sentinel scheduler in a single process,
    so two threads write to this database. Most writes in this codebase are a
    single statement followed by a commit, which per-statement locking
    (`execute`/`commit` each take the lock separately) already covers. A few
    writes span more than one statement — a record plus its FTS index entry —
    and those go through `transaction()` instead, which holds the lock across
    the whole scope so another thread's commit can't land in between. A
    single-user app has nothing to gain from write concurrency beyond that."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._lock = threading.RLock()
        self._txn_depth = 0

    @property
    def row_factory(self):
        return self._conn.row_factory

    @row_factory.setter
    def row_factory(self, value) -> None:
        self._conn.row_factory = value

    def execute(self, sql: str, parameters=()):
        with self._lock:
            cur = self._conn.execute(sql, parameters)
            # Materialize now: the caller may iterate the cursor after another
            # thread has taken the lock and started writing.
            return _Rows(cur)

    def executemany(self, sql: str, seq):
        with self._lock:
            return _Rows(self._conn.executemany(sql, seq))

    def executescript(self, script: str):
        with self._lock:
            return _Rows(self._conn.executescript(script))

    def commit(self) -> None:
        with self._lock:
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def transaction(self):
        """Hold the lock across several statements and commit them together.

        Most writes here are one statement plus a commit, which `execute` and
        `commit` already serialize. A few write two rows that must land as a
        unit — a record plus its FTS index entry — and those must not have
        another thread's commit interleaved between them.

        On failure, only the statements issued inside this block are undone.
        `conn.rollback()` would roll back the *whole* shared connection,
        including another thread's write that is sitting uncommitted because
        it released the lock between its `execute()` and `commit()` calls
        (every store does this) — that write would vanish out from under it
        while its caller still believes the following `commit()` succeeded,
        since sqlite3 captures `rowcount`/`lastrowid` at execute time, before
        either thread's commit runs. A `SAVEPOINT`, scoped to this block via
        `ROLLBACK TO`/`RELEASE`, undoes only what this block did. Savepoint
        names are keyed by nesting depth (the lock is an `RLock`, so a
        `transaction()` can legitimately nest on the same thread) so an inner
        rollback can't target an outer savepoint by name collision. Only the
        outermost call commits; a nested call's `RELEASE` on its own
        savepoint is enough."""
        with self._lock:
            depth = self._txn_depth
            self._txn_depth += 1
            savepoint = f"txn_sp_{depth}"
            try:
                self._conn.execute(f"SAVEPOINT {savepoint}")
                try:
                    yield self
                except BaseException:
                    self._conn.execute(f"ROLLBACK TO {savepoint}")
                    self._conn.execute(f"RELEASE {savepoint}")
                    raise
                self._conn.execute(f"RELEASE {savepoint}")
                if depth == 0:
                    self._conn.commit()
            finally:
                self._txn_depth -= 1


class _Rows:
    """A materialized cursor: rows are read eagerly, `lastrowid`/`rowcount`
    are captured, so nothing depends on the cursor staying valid once another
    thread takes the connection lock.

    Eager fetch is safe for every statement this codebase issues through
    `execute`/`executemany`/`executescript`: INSERT, UPDATE, and DDL cursors
    have no result set, and `sqlite3` returns `[]` from `fetchall()` on those
    rather than raising (verified empirically against this project's
    sqlite3/Python version). `lastrowid` and `rowcount` are read off the
    cursor before fetching, and neither value changes as a result of
    fetching, so capture order is not load-bearing here — it is kept
    first-then-fetch anyway as the more obviously correct order.

    `fetchone()`/`fetchall()` share one position like the real cursor: a
    `fetchall()` after some `fetchone()` calls returns only the remaining
    rows. `__iter__` does not — it always walks the full materialized list
    regardless of `_pos`, diverging from `sqlite3.Cursor` (whose iterator and
    `fetchone`/`fetchall` share position). No call site in this codebase
    interleaves iteration with `fetchone`/`fetchall` on the same cursor, so
    this has not mattered in practice; fix `__iter__` to consume from
    `_pos` too if a future caller needs that."""

    def __init__(self, cursor: sqlite3.Cursor) -> None:
        self.lastrowid = cursor.lastrowid
        self.rowcount = cursor.rowcount
        self._rows = cursor.fetchall()
        self._pos = 0

    def fetchone(self):
        if self._pos >= len(self._rows):
            return None
        row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetchall(self) -> list:
        rows = self._rows[self._pos:]
        self._pos = len(self._rows)
        return rows

    def __iter__(self):
        return iter(self._rows)


def _table_sql(conn: LockedConnection, table: str) -> str | None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (table,)).fetchone()
    return row["sql"] if row is not None else None


def _table_has_column(conn: LockedConnection, table: str, column: str) -> bool:
    """Exact column-name check via `PRAGMA table_info`, not a substring
    search over the table's stored CREATE statement text. Used by
    `_rebuild_search_index` below (shadow-dual-active T4 review, Minor 5):
    a plain `"account" in sql` guard is one stray word away from a false
    positive (e.g. a future column, index name, or even a comment
    containing the literal substring "account" would short-circuit the
    rebuild as already-done without actually adding the column). PRAGMA
    table_info works on FTS5 virtual tables the same as ordinary ones --
    they register their declared columns there too -- so this is a strict
    improvement with no new caveats, verified against a populated legacy
    `search_index` in tests/test_db_migrations.py. `table` is always one of
    this module's own hardcoded constants, never external input, so an
    f-string is safe here -- PRAGMA doesn't accept bound parameters for the
    table name at all."""
    return any(row["name"] == column
              for row in conn.execute(f"PRAGMA table_info({table})"))


def _rebuild_reports(conn: LockedConnection) -> None:
    """Table-rebuild for `reports`: SQLite has no `ALTER TABLE ... ADD
    CONSTRAINT`, so the old UNIQUE(date) key can't become UNIQUE(account,
    date) in place. Guarded by inspecting the table's own stored CREATE
    TABLE text (`sqlite_master.sql`) for the new constraint, rather than a
    sentinel row or a PRAGMA count, because that text is unambiguous and
    can't drift out of sync with what's actually enforced -- if it's
    there, the rebuild already happened (or this is a fresh install, where
    `CREATE TABLE IF NOT EXISTS` above created the new shape directly and
    this is a genuine no-op). Idempotent across restarts: run once on a
    legacy DB, forever a no-op after.

    Must run AFTER the `account` column ALTER above (also idempotent) --
    the copy step below reads that column, so on a legacy DB it needs to
    already exist (backfilled 'paper' by the ALTER's DEFAULT)."""
    sql = _table_sql(conn, "reports")
    if sql is None or "UNIQUE (account, date)" in sql:
        return
    with conn.transaction():
        conn.execute(
            "CREATE TABLE reports_v2 ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " account TEXT NOT NULL DEFAULT 'paper',"
            " date TEXT NOT NULL,"
            " body TEXT NOT NULL,"
            " summary TEXT NOT NULL,"
            " conversation_id INTEGER,"
            " model TEXT NOT NULL DEFAULT '',"
            " tokens_used INTEGER NOT NULL DEFAULT 0,"
            " status TEXT NOT NULL DEFAULT 'ok',"
            " created_at TEXT NOT NULL,"
            " UNIQUE (account, date))")
        try:
            conn.execute(
                "INSERT INTO reports_v2 (id, account, date, body, summary,"
                " conversation_id, model, tokens_used, status, created_at)"
                " SELECT id, account, date, body, summary, conversation_id,"
                " model, tokens_used, status, created_at FROM reports")
        except sqlite3.IntegrityError as exc:
            # A DB old enough to predate even the UNIQUE(date) constraint
            # can hold two rows for one date, which the new UNIQUE(account,
            # date) key rejects. Say WHICH dates rather than surfacing a
            # bare "UNIQUE constraint failed" out of `connect()` -- the
            # savepoint rollback leaves every original row intact, so the
            # user can delete the duplicate they don't want and restart.
            dupes = ", ".join(sorted(
                row["date"] for row in conn.execute(
                    "SELECT date FROM reports GROUP BY account, date"
                    " HAVING COUNT(*) > 1")))
            raise RuntimeError(
                "cannot migrate `reports`: duplicate rows for"
                f" {dupes or 'an unknown date'} — delete the extra report"
                " row(s) for those dates and restart") from exc
        conn.execute("DROP TABLE reports")
        conn.execute("ALTER TABLE reports_v2 RENAME TO reports")


def _rebuild_rule_states(conn: LockedConnection) -> None:
    """Table-rebuild for `rule_states`: the PRIMARY KEY must become
    (account, strategy_id, rule_id) so the same strategy/rule id armed in
    both `paper` and `shadow` (Task 2: each account gets its own strategy
    directory, so ids CAN collide) tracks independent state instead of one
    account's ON CONFLICT upsert silently overwriting the other's row.
    SQLite can't ALTER a PRIMARY KEY in place, hence the rebuild. Same
    guard shape as `_rebuild_reports` -- inspect the stored CREATE TABLE
    text, no-op if already the new shape (rebuilt already, or a fresh
    install that got it directly from SCHEMA)."""
    sql = _table_sql(conn, "rule_states")
    if sql is None or "PRIMARY KEY (account, strategy_id, rule_id)" in sql:
        return
    with conn.transaction():
        conn.execute(
            "CREATE TABLE rule_states_v2 ("
            " account TEXT NOT NULL DEFAULT 'paper',"
            " strategy_id TEXT NOT NULL,"
            " rule_id TEXT NOT NULL,"
            " state TEXT NOT NULL,"
            " updated_ts TEXT NOT NULL,"
            " PRIMARY KEY (account, strategy_id, rule_id))")
        conn.execute(
            "INSERT INTO rule_states_v2 (account, strategy_id, rule_id,"
            " state, updated_ts)"
            " SELECT account, strategy_id, rule_id, state, updated_ts"
            " FROM rule_states")
        conn.execute("DROP TABLE rule_states")
        conn.execute("ALTER TABLE rule_states_v2 RENAME TO rule_states")


def _rebuild_search_index(conn: LockedConnection) -> None:
    """Table-rebuild for `search_index` (FTS5): shadow-dual-active T4
    CRITICAL carry-forward from T1's review. FTS5 tables can't gain a
    column via `ALTER TABLE ... ADD COLUMN` the way `observations` just
    did above, so this mirrors `_rebuild_reports`/`_rebuild_rule_states`'s
    approach: create a new virtual table with the extra `account` column,
    copy every existing row into it (backfilled 'paper' -- the only
    account that could have pre-existing rows), drop the old table, rename
    the new one into place. `account` lands as the LAST column so
    `SessionSearch.query`'s `snippet(search_index, 3, ...)` column-index
    call -- 0=kind, 1=ref_id, 2=subject, 3=content -- keeps pointing at
    `content` unchanged; see the SCHEMA comment above the CREATE VIRTUAL
    TABLE for the full rationale.

    Guarded the same way as the other two rebuilds: inspect the table's
    own stored CREATE TABLE text for the new column name (FTS5 virtual
    tables register in `sqlite_master` as type='table', same as ordinary
    tables), so a second call -- or a fresh install that already got the
    new shape straight from SCHEMA -- is a strict no-op. Idempotent across
    restarts and verified against a populated legacy index (see
    tests/test_db_migrations.py)."""
    sql = _table_sql(conn, "search_index")
    if sql is None or _table_has_column(conn, "search_index", "account"):
        return
    with conn.transaction():
        conn.execute(
            "CREATE VIRTUAL TABLE search_index_v2 USING fts5("
            "kind UNINDEXED, ref_id UNINDEXED, subject, content,"
            " account UNINDEXED)")
        conn.execute(
            "INSERT INTO search_index_v2 (kind, ref_id, subject, content, account)"
            " SELECT kind, ref_id, subject, content, 'paper' FROM search_index")
        conn.execute("DROP TABLE search_index")
        conn.execute("ALTER TABLE search_index_v2 RENAME TO search_index")


class MigrationError(RuntimeError):
    """The database could not be brought up to the schema this code needs.
    Raised at startup (`connect`) so a half-migrated database never runs."""


# Tables the code depends on that older databases do not have (SCHEMA creates
# them with IF NOT EXISTS); checked after migrating, with every column the
# ALTERs in _MIGRATIONS add.
_REQUIRED_TABLES = ("plan_profiles", "plan_edits", "trade_cooloffs", "lessons",
                    "weekly_reviews", "habit_events", "habit_focus", "habit_proposals",
                    "asks", "quiet_rules")


def _added_column(stmt: str) -> tuple[str, str] | None:
    words = stmt.split()
    if len(words) >= 6 and [w.upper() for w in words[:2]] == ["ALTER", "TABLE"] \
            and [w.upper() for w in words[3:5]] == ["ADD", "COLUMN"]:
        return words[2], words[5]
    return None


def _verify_schema(conn: LockedConnection, errors: list[str]) -> None:
    missing = []
    for table in _REQUIRED_TABLES:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                        (table,)).fetchone() is None:
            missing.append(f"table {table}")
    columns: dict[str, set[str]] = {}
    for stmt in _MIGRATIONS:
        added = _added_column(stmt)
        if added is None:
            continue
        table, column = added
        if table not in columns:
            columns[table] = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns[table]:
            missing.append(f"column {table}.{column}")
    if missing:
        detail = f" Errors while migrating: {'; '.join(errors)}." if errors else ""
        raise MigrationError(
            "The database is not fully migrated; refusing to start. Missing: "
            f"{', '.join(missing)}.{detail} Restore a backup or fix the database, "
            "then start again.")


def _migrate(conn: LockedConnection) -> None:
    errors: list[str] = []
    for stmt in _MIGRATIONS:
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                errors.append(f"{stmt!r}: {exc}")
            # else: the column already exists -- the expected, idempotent case
    # Constraint rebuilds run after the plain ALTERs above so the `account`
    # column they depend on is already backfilled on a legacy DB.
    _rebuild_reports(conn)
    _rebuild_rule_states(conn)
    _rebuild_search_index(conn)
    _verify_schema(conn, errors)


def connect(path: Path | str) -> LockedConnection:
    # check_same_thread=False: APScheduler runs jobs on worker threads, not
    # the thread that built the connection, and `serve` (Phase 5) adds a
    # second writer (the web app). LockedConnection below serializes all
    # access through one lock rather than handing each thread its own
    # connection: every store already takes a `conn` object, single-statement-
    # then-commit is the universal write pattern here, and a single-user app
    # gains nothing from write concurrency. WAL mode plus a busy timeout
    # covers the reader side (readers no longer block on a writer's
    # transaction). The CLI's one-shot commands run in separate processes, so
    # there is no cross-process contention beyond what WAL already handles.
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    locked = LockedConnection(conn)
    locked.executescript(SCHEMA)
    _migrate(locked)
    return locked
