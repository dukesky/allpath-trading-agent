# Changelog

All notable changes to allpath-trade. Dates are merge dates to `main`.


## Unreleased

### Added
- **Habits** (`HABITS` / `SHADOW_HABITS`, off by default; on in a new practice
  install). The app looks at your own trades for six fixed patterns, such as
  buying after a jump or passing over your own stops. You choose one to work
  on. It is then mentioned once when the moment comes again, on the day it
  happened in the daily brief, and in the weekly review with counts for the
  last four weeks and the four before. A new Habits page, linked from Your
  plan, shows every moment with its date and price, and lets you set one
  aside. Code finds and counts the moments; the agent can only propose a
  habit to work on. It never stops a trade.
  When you report a trade you made elsewhere, you can say which day it was;
  the confirmation card shows it. Without a day, nothing that depends on the
  day is judged.
- **Morning note** (`MORNING_NOTE` / `SHADOW_MORNING_NOTE`, off by default; on
  in the demo). One Telegram message before the open on trading days, in place
  of the evening brief and check-in: what happened in the last session and at
  most three questions, each with its facts and two or three answers. You tap
  through them in the same message, or on the Desk; an answer in one place
  closes the question in the other, and can be undone until the next note.
  Code finds the questions (options about to expire, a tripped drawdown
  breaker, a price close to a rule, a position above its limit, a view running
  out, a rule you keep turning down, a strategy change waiting for you). A
  question you leave open in two notes makes room for the next one and waits
  on the Desk until its deadline is near or its facts change. A model may add
  one more and put your stored views in one short line each; a text with a
  number that is not in the facts is dropped. No answer places an order.
  Order cards of the account start with the question, and a rule you turned
  down three times in a row can be changed or kept quiet for 30 days. Quiet
  ends early when the price moves 10%, and never applies to a sell rule that
  limits a loss.

## Version 2.0.1 — 2026-12-25

The first version on PyPI: `uvx allpath-trade demo`.

### Fixed
- In chat, the agent can no longer guess which stock you mean. If you give a
  price or a size without naming a stock, and it is not clear from the
  conversation, drafting a strategy or proposing an order is refused by code
  and the agent asks you.
- Telegram: if you were just talking to one account and your next plain message
  would go to the other, the bot asks which account it is for before passing it
  on.

### Added
- A strategy draft from chat shows your own words, the stock and account the
  agent understood, and how far the price has moved since. Every account now
  shows "Effect now": what approving would do at the current price.
- An order that fires at the first check after a plan change, or again after its
  waiting time, says so on the card.
- One message when a position is closed and its strategy has no buy rule left
  switched on.
- Published on PyPI: package details, and a workflow that publishes a
  GitHub release without a stored token (`.github/workflows/publish.yml`).

## Version 2.0.0 — 2026-12-23

Everything since 0.1.0. The sections marked (2.0.0) below have the details;
this one also covers the parts that had no section of their own.

- **The Desk** is the home page: account, holdings, waiting decisions and the
  agent on one screen, with a price chart for each stock that shows the price
  levels from its rules.
- **Built-in practice account** and guided setup (`allpath-trade start`): no
  broker is needed. An Alpaca paper account is optional.
- **Your plan**: seven questions become a written plan, and stock purchases
  waiting for approval are checked against it in code. Sales and options are
  not checked against it.
- **Advisor features** (plan checks, second look, remembered answers, daily
  brief, weekly review and others): on for a new install that starts with the
  practice account, off elsewhere until you turn them on. See
  `docs/advanced-setup.md`.
- **Performance** next to the S&P 500 and the Nasdaq 100, and a **Timeline**.

## A new web interface, and controls that are only yours (2.0.0)

- **New front end on every page**: one design system, light or dark with your
  system, a menu at the side (on a phone, a top bar and a bottom bar). The
  Desk opens on the whole portfolio: value, total return, performance against
  the S&P 500 and the Nasdaq 100, holdings, and where prices sit against your
  rules. Choose a stock for its chart and rules. Action needed and the agent
  share the column on the right. Rules read as sentences; one that could be
  misread shows its exact condition instead. One decision card is used on the
  Desk and the Action needed page.
- **Who decides** (`allpath_trade/owner_controls.py`): set a strategy to
  *Alerts only* (`notify`), *Ask me each time* (`confirm`) or *Runs by itself*
  (`auto`) on the Desk or its own page. `auto` asks for confirmation and is
  refused while the drawdown breaker is tripped. Each change is saved as a
  strategy version. No agent tool, approve link or Telegram command can do it.
- **Edit or forget one memory entry** on the Memory page. New text passes the
  same safety screening as the agent's, an entry that changed in the meantime
  is refused, and `memory_log` records the change.
- **Both controls are read-only once the account has a recorded paper
  regime**, and the page says why.
- **Timeline search**: by text or ticker, with a jump to a date. Each order is one
  entry with its steps inside, small changes (memory notes, strategy saves) are
  hidden until you ask for them, and an empty period says where the next entry
  is. `GET /api/v1/events` takes the same filters.
- **Total return** (`GET /api/v1/portfolio/return`): dollars and percent since
  a stated date, and against the S&P 500 over the same dates. It counts from
  the last time cash or holdings were changed by hand, says when a broker's
  history cannot show deposits, and is left out when it cannot be worked out.
  Holdings show their total gain.
- **Approving says what really happened**: filled (shares and price), partly
  filled, sent but not filled yet, or not placed and why. The approve endpoint
  returns the same as fields when asked for JSON.
- **Fixed: a second click could approve the next item.** A decided card stays
  in its place, and for one second after a decision the other cards ignore
  clicks.
- **Other fixes**
  - A strategy change that can no longer apply offers only Reject.
  - Partly filled orders whose rest was cancelled show as partial fills;
    today's gain on shares bought today counts from what they cost; an option
    contract counts as 100 shares.
  - A new strategy waiting for approval is described as a draft instead of
    "not found".
  - Memory works for tickers with a dot, such as BRK.B.
  - Demo fills move the sample shares and cash, and a reopened demo folder
    keeps them. Settings shows the port the demo really uses.
  - The demo dates its sample prices by New York time, so its figures agree in
    the evening too.
  - "Skip for now" on step 1 of setup goes to step 2 instead of leaving setup.
  - Recent trades are in date order, a wrapped bullet stays one bullet, and a
    day with only quiet events no longer says nothing happened.
- **README and docs**: new pictures and recordings from the demo.

## A demo you can open in one command, and a shorter README (2.0.0)

- **`allpath-trade demo` opens your browser already signed in**, like `start`
  does, and moves to the next free port when 8790 is taken. `--no-browser`
  prints the link instead. The link works once, from this computer only; bound
  to another address (Docker, `--host`) the demo still asks for its token. The
  demo's sign-in page now names the token instead of pointing at an `.env`.
- **Sample data that looks like prices**: fixed random walks instead of sine
  waves, seeded fills on the price line, and the order card first in the queue.
- **README** leads with what the app does for you and a recording of the Desk.
  Architecture, strategy format, safety mechanisms and comparisons moved to
  `docs/how-it-works.md` (and `docs/how-it-works.zh-CN.md`).

## Research exports are paper-only by default (2.0.0)

- **`--accounts` / `--include-shadow`** on every `allpath-research` command
  (`allpath_trade/research/accounts.py`). The shadow account is personal
  investing, not research data, so every export now covers the paper account
  only: no shadow row in any CSV or summary, no `shadow_segment` column, no
  `shadow_syncs.csv` (a copy left by an earlier run is removed), and
  `replay-rules` fetches no bars for a shadow-only ticker. Pass
  `--include-shadow` (or `--accounts paper,shadow`) to get the old output;
  `--shadow-study-end` then applies as before. Rows with no account
  (system-wide LLM usage and failures) are kept. Each run prints the accounts
  it covered and how many rows of other accounts it left out.
- **`allpath-research revision-edits`** (`allpath_trade/research/
  revision_edits.py`): a recount for any `--from`/`--to` window, one row per
  (revision, rule, edit kind) in `revision_edits.csv` (condition, action,
  state, type, rearm, rule added, rule removed) with, for condition edits,
  how the numbers moved and whether a stop was tightened or loosened; totals
  in `revision_edits_summary.md`.

## Shadow study end in the research exports (2.0.0)

- **`--shadow-study-end`** on `allpath-research regime-metrics`,
  `rule-outcomes` and `replay-rules` (`allpath_trade/research/study_cut.py`).
  The shadow account left the study when its ledger was reconciled with the
  owner's real account; shadow rows after that moment are dropped from every
  exported table (per-day tables keep the cut's own ET day; `llm_daily.csv`
  rows labelled `...:shadow` are cut too). Default `2026-11-20T21:27:59Z`;
  `--shadow-study-end none` keeps everything. Paper rows are never dropped.
  Each run prints how many shadow rows it dropped.

## Option holdings in the shadow ledger (2.0.0)

- **`OPTION_HOLDINGS` / `SHADOW_OPTION_HOLDINGS`** (off by default, shadow
  only; `allpath_trade/shadow_options.py`). The shadow ledger can hold and
  mark the long options the owner has at their real broker. It never trades
  them.
  - New table `shadow_option_positions` (OCC symbol, contracts, average cost
    and the owner's last price per share). `ShadowLedger.get_account()`
    includes contracts x 100 x mark in equity; `get_positions()` is
    unchanged (shares only), so rules, the expiry sweep, the risk gate and
    the executor never see an option line. New ledger methods
    `get_option_rows`, `get_option_positions`, `set_option_position`,
    `remove_option_position`, `mark_option`, `record_option_fill`; each
    write appends an `adjust` audit row.
  - Writes go through `shadow_edit` reviews (new ops `set_option`,
    `remove_option`, `mark_option`, `option_fill`) with the usual staleness
    check. Chat tools (flag on): `shadow_set_option_position`,
    `shadow_remove_option_position`, `shadow_mark_option`,
    `shadow_record_option_trade`, `option_position_check`. The Settings CSV
    import accepts `OPTION,underlying,call|put,strike,YYYY-MM-DD,contracts,
    avg_cost[,last_price]` rows. "Reset ledger" also clears option lines.
  - Marking: no option quotes are fetched and no price is invented. A line
    is valued at the last price the owner supplied (stale after 3 days) or
    at cost; an expired contract is flagged for them to close out.
  - A reported option trade is booked at the owner's fill after approval
    and comes with facts for an evaluation: plan for the underlying,
    exposure including shares (contracts x 100, not delta-adjusted),
    premium at risk as a share of equity, days to expiry, distance from
    strike.
  - Shown apart from shares: dashboard table "Options held", `option:`
    lines in the chat prompt, a block in `get_portfolio`, and a block in the
    check-in's live snapshot (which then drops the strategy-doc description
    of the same underlying's options).
  - Paper: no change. With no option rows and the flag off, shadow is
    unchanged too.
## Advisor for the real account (2.0.0)

- **`PRE_TRADE_CONSULT` / `SHADOW_PRE_TRADE_CONSULT`** (off by default,
  shadow only; `allpath_trade/advisor.py`). Two chat tools:
  - `pre_trade_check`: the agent is told to call it first on any stated
    intent to buy or sell. Computed in code, no model call: plan fit
    (strategy thesis, recorded views, including a `VISION` view), weight and
    cash after the trade, distance to the name's own price levels (stop,
    entry, take-profit), recent move, and impulse flags (`no_plan`,
    `chasing`, `below_own_stop`, `rebuy_after_stop`, `oversize`,
    `cash_short`, `oversell`) with a verdict floor (go / wait / dont).
    Logged in the new table `trade_consults`.
  - `record_real_trade`: queues a `shadow_edit` review (op `real_fill`);
    confirming books the trade at the owner's reported price and quantity
    (`ShadowLedger.record_real_fill`), never at a quote. Refused when the
    ledger cannot hold it (sync first).
- **`ACT_PROMPT_CARDS` / `SHADOW_ACT_PROMPT_CARDS`** (off by default, shadow
  only). A rule-triggered order card ends with "Your move: place this at
  your broker..." and has `Done @ <price>` / `Skipped` / `Discuss` buttons
  (`rv:approve`, `rv:reject`, new `rv:discuss`). Done books the fill at the
  trigger price; a reply to the card that is just a price books or corrects
  the fill at that price; Discuss opens an order-thread turn. `auto`
  strategies on the account are dispatched as `confirm` while the flag is on.
- Research: `trade_consults.csv` (side, floor, flag codes, outcome; no
  ticker, size or text).
- A reply under an act-prompt card books a fill only when it is a bare
  price or one introduced by done / filled / 成交 / @ / $, and within 20% of
  the rule's trigger price; `sold 100`, a forwarded or a quoted message go
  to the normal order thread. It works without `TELEGRAM_ORDER_THREADS`
  (the card is recorded for this purpose) and removes the card's buttons.
  The Discuss button is refused on any card that is not an act prompt. A
  Done blocked by the risk gate says how to record the trade anyway.
- Chinese for the strings that were still English on a `zh` account: the
  spent-stop warning, the drawdown breaker alerts, ledger-edit titles on
  cards, and the `/account` switch messages.
- With both flags off no tool is registered and every card, button and
  dispatch decision is as before.

## Holdings sync (2.0.0)

- **`HOLDINGS_SYNC` / `SHADOW_HOLDINGS_SYNC`** (off by default, shadow only;
  `allpath_trade/holdings_sync.py`). Brings the shadow ledger in line with
  the owner's real brokerage account from something the owner sends: a
  screenshot of the positions screen, a `.csv` / `.txt` file sent to the
  Telegram bot, or a typed list. The app never connects to a brokerage.
  - New chat tool `propose_holdings_sync`. It never writes the ledger. Rows
    it cannot read, duplicates, and new symbols without a cost basis are
    returned as questions and nothing is queued. Otherwise it queues one
    `shadow_edit` review (op `sync`) whose card shows the parsed table and
    the diff; `complete=false` only updates the listed symbols and never
    closes a position. A symbol without a cost in the input keeps its
    ledger cost.
  - Confirming applies everything in one transaction and writes a row to
    the new table `shadow_syncs` (ts, source, mode, review id, the book
    before and after, counts). The audit rows are `adjust`, never a buy or
    a sell. Strategies and rule states are not touched; held symbols with no
    active strategy are listed as "no plan".
  - `SHADOW_SYNC_STALE_DAYS` (default 7): the evening check-in adds a line
    asking for a fresh screenshot when the last sync is older, and is sent
    for that line alone when there are no questions.
  - Research: `shadow_syncs.csv` (counts only, `first_sync` marks the first
    one) and a `shadow_segment` column (`pre_sync` / `synced`) at the end of
    `regime_metrics_daily.csv`. Shadow history before the first sync is not
    comparable with history after it.
  - With the flag off the tool is not registered, a non-image document sent
    to the bot is ignored as before, and no message changes.
  - Reconciliation marker: an applied sync writes a `shadow_orders` audit
    row (no ticker, note starting `reconciliation:`), the shape a manual
    reconciliation leaves; `last_sync`, the staleness reminder and
    `shadow_syncs.csv` (new `n_adjusted`, `n_cost_unknown`,
    `n_option_lines`; `source=manual` rows) count manual markers too.
  - Cost unknown: `ZZZ 40 @ ?` or `cost_unknown` on a row. An existing
    position keeps its ledger cost, a new one takes the price at sync as a
    placeholder; either way `shadow_positions.cost_unknown` (new column) is
    set, the chat prompt names those positions, and the table says their
    P/L is not real. No quote available means the cost is asked for.
  - Option lines: `options` from a screenshot or `OPTION,...` rows in text;
    new, changed, re-priced and (only with `options_complete`) removed. The
    option book is staleness-checked at approval.
  - Plans: the comparison lists holdings with no active strategy, active
    strategies whose symbol is no longer held (shares or options) with
    their sell rules that are still on, and held symbols whose sell rules
    are off. Nothing is changed or deleted; the agent is told to offer the
    owner's rule (no position: keep entries, switch off trims and stops) as
    an ordinary strategy revision.
  - Stricter reading: a comma is only a thousands separator, an unmarked
    third number (`ZZZ 40 190`) is asked about, a `Cost Basis` / total
    column is never taken as cost per share, and `text` together with
    `positions` is refused.
## Shadow memory isolation (2.0.0)

- **The shadow account no longer writes the shared user profile** (TDSC
  red-team F5/M6). `memory/user_profile.md` stays the profile the paper
  account reads and writes. A shadow `MemoryStore` still reads it, but its
  own profile entries now go to `memory/shadow/user_profile.md`, which no
  other account reads; shadow cannot replace or remove a shared entry (the
  tool says so). In shadow's prompts the shared profile comes first, then
  its own entries, each within the layer budget. Not behind a flag. Entries
  that shadow wrote to the shared file before this change stay where they
  are until someone edits the file.
- New test `tests/test_shadow_isolation.py`: with every shadow setting on
  and a canary written to every shadow store (ledger, option lines, all
  four memory layers, views, observations, a pending ledger edit, chat, a
  report, a strategy file), the paper account's chat prompt and tools,
  reflection messages and tools, review prompt and tools, consolidation
  prompt, rule notifications, digest and rendered profile are byte-identical
  to a run with the settings off and no shadow data.
- Comments and tool descriptions added with option holdings now refer to
  the owner as "they / their".

## Agent language (2.0.0)

- **`AGENT_LANGUAGE` / `SHADOW_AGENT_LANGUAGE`** (`en` default, or `zh`;
  `allpath_trade/i18n.py`). With `SHADOW_AGENT_LANGUAGE=zh` the shadow
  account's agent-authored content is Chinese: chat replies, review and
  revision cards (classic and compact), rule-trigger messages, receipts,
  the daily digest, the check-in, the reflection report and its revision
  reasons, and the Telegram outcome lines and button labels. Code-built
  text uses a translation table, model-written text a prompt instruction.
  Never translated: tickers, numbers, rule and strategy ids, strategy YAML,
  memory files, callback data, the web pages.
  - Length limits count one CJK character as half a word (`i18n.text_units`;
    unchanged for text with no CJK), and a Chinese sentence ends at 。！？.
    The brief number check also reads 万 / 亿 and dates like 11月20日.
  - New column `pending_reviews.card_lang` (NULL = English), written like
    `card_format`; `card_formats.csv` gains a `card_lang` column. Stored chat
    turns of a non-English account carry `lang`.
  - With the setting at `en` every message is built exactly as before.

## Reflection revision cards (2.0.0)

- **`REFLECTION_REVISION_CARDS` / `SHADOW_REFLECTION_REVISION_CARDS`**
  (per-account, off by default). After a successful nightly reflection and
  its auto-apply step, each revision that run proposed and that is still
  pending gets one Telegram card with Approve / Reject buttons, in id order
  (`Reflector._send_revision_cards`). Compact revision card with
  `COMPACT_CARDS` on, classic text otherwise; a revision held by the
  auto-apply allow-list leads with `⚠ Held for human: <reason>`. Telegram
  only. A failed or missing send is logged to stderr and never stops the
  other cards or the run. With the flag off nothing is sent, as before.
  `push_telegram_review_queued` now returns whether the card was sent.

## Compact cards (2.0.0)

- **`COMPACT_CARDS` / `SHADOW_COMPACT_CARDS`** (per-account, off by default;
  `allpath_trade/compact_cards.py`). With the flag off every message and
  page is unchanged.
  - Order review card: `CRDO · Buy $1,500 (~11 sh @ $135.35)`, then
    `Agent: SKIP`, then one sentence of Why and one of Risk (first sentence,
    hard cap 28 words, cut at render time; the stored brief is untouched).
    Subject: `[Shadow] CRDO buy $1,500 — agent says skip`. Rule, plan,
    strategy id and full analysis are behind a disclosure on the Pending
    page; the email keeps a one-line footer, Telegram none. Without a brief
    the Why line is the first sentence of the agent's reasoning.
  - With `CARD_REASON_BRIEF` also on, the review agent is asked for a Why
    that gives the reason for its verdict instead of restating the rule
    (same model call, same grounding check and `brief_drop` record).
  - Notify-only / skipped rules: one plain sentence, e.g. `FIG fell to
    $19.80 (your alert: price ≤ $20). Nothing to approve.` A skip names its
    reason only when the code knows it.
  - Strategy revision: a list of changes computed from the old and new YAML
    (no model), an "Effect now" line from a read-only dry run of the
    sentinel's evaluator, one sentence of why, and a link to the full diff.
    The Pending page shows the summary first and keeps the side-by-side
    diff collapsed.
  - `pending_reviews.card_format` records `compact` for a review whose
    notification used the new layout (NULL = classic); research export
    `card_formats.csv`.
  - Nightly reflection revisions: with `CARD_REASON_BRIEF` and
    `COMPACT_CARDS` both on for the account, `propose_strategy_revision`
    describes its `brief_*` arguments in compact wording (one sentence
    each, Why = the reason for the change, not the numbers the change list
    already shows; same grounding check, same model call), and the revision
    is recorded as `card_format = compact` when queued (it is shown with
    the compact card on the Pending page; no Telegram/email is sent for a
    reflection revision, as before).

## Pre-launch repo work: CI, Docker, templates (2.0.0)

- **CI** (`.github/workflows/ci.yml`): on every push and pull request to
  `main`, Ubuntu with uv: `uv sync --locked`, ruff, the unit suite, and a
  demo smoke test (`scripts/demo-smoke.sh` starts `allpath-trade demo` with
  no LLM key on a free loopback port, waits for `/login`, loads the chat
  page, asks one scripted question, stops it). Ruff scope: the whole repo
  for errors only (`E9,F63,F7,F82`), and the `allpath_trade/` package with
  the full rule set minus `UP045` and `PLR1730` (one existing line each);
  `tests/` is not style-linted yet. Both READMEs show the live workflow
  badge instead of a hand-edited test count.
- **Docker**: `Dockerfile`, `compose.yaml`, `docker/entrypoint.sh`.
  `docker compose --profile demo up` serves the keyless demo on
  `127.0.0.1:8790`; `--profile app` runs `serve` on `127.0.0.1:8791` with
  `.env`, the database, `strategies/` and `memory/` in the `allpath-data`
  volume, importing the project folder's `.env` once on first start.
- **README**: a "Why not X?" table (TradingAgents, ai-hedge-fund, Freqtrade,
  Ghostfolio, broker conditional orders) and a "Run with Docker" section, in
  both languages.
- **Strategy templates**: six draft templates in `docs/examples/strategies/`
  with an index, loaded by `tests/test_strategy_templates.py`. Fixed
  `docs/examples/strategy-example.yaml`, whose `position_weight < 12` and
  `< 18` conditions were always true (the variable is a fraction).
- `docs/growth/good-first-issues.md`: five issue drafts (not filed).
- No change to application code: trading, review, approval, scheduler and
  Telegram behaviour are untouched.

## Decision brief: dropped briefs leave evidence, fewer false drops (0.1.0)

Only affects accounts with `CARD_REASON_BRIEF` on; with the flag off nothing
changes. After the first real brief (shadow, 2026-11-09) was dropped over a
lone "9" and its text was kept nowhere.

- **Evidence**: whatever the grounding check drops is stored on the review in
  `pending_reviews.brief_drop` (JSON: reason, origin, kept_brief, missing
  figures, the raw brief text, ts), next to the stderr line, which now names
  the review id. `allpath-research regime-metrics` writes it to
  `card_brief_drops.csv`. A review agent that returns no brief at all is
  recorded too (`reason: no brief`).
- **Now counted as backed**: figures from the analysis `sources` list; the
  share estimate the card itself shows; a figure written rounded, truncated,
  to the nearest ten from 100 up, or with a k/M/B suffix (within 10%); a gap
  the trigger data implies (price against the rule's thresholds and the
  average entry, weight against its limits, as a difference or a percent);
  a date that is in the stored review, or the review's own date.
- **Still refused**: figures from tool results that are not in the stored
  analysis, bare counts nothing stored carries ("9 days to earnings"),
  arithmetic between numbers picked out of prose.
- **Softer failure**: Why and Risk must each pass or there is no brief; an
  ungrounded or over-long Plan line is left off and the rest is kept (and
  recorded with `kept_brief: true`).

## Keyless demo chat and repo hygiene (0.1.0)

- **`allpath-trade demo` chat works with no LLM key.** With none configured,
  the demo's chat runs on a scripted stand-in (`allpath_trade/demo_chat.py`)
  that answers three suggested questions through the real tool loop: why the
  pending NVDA order was proposed, which position is riskiest, and "draft a
  pullback strategy", which queues a real strategy draft on Pending. The page
  opens on one example exchange. Every scripted answer is labelled as such;
  any other question gets a short reply saying this is the keyless demo and
  how to add a key. With a key the demo builds the real client and seeds no
  conversation, as before.
- The stand-in is reachable only through `allpath-trade demo`
  (`create_app(..., llm_builder=...)`, `None` everywhere else). `serve`
  without a key still shows "Chat needs an LLM key". No change to trading,
  review, approval, scheduler or Telegram behaviour.
- README (both languages): an animated tour of the demo chat
  (`docs/images/demo/chat-demo.gif`, demo data only) is the new hero.
- New `CONTRIBUTING.md` and GitHub issue templates (bug report, feature
  request).
- Stopped tracking personal dev files (`.claude/settings.local.json`,
  `.claude/launch.json`, `.superpowers/snapshot/`); they are ignored now.

## Decision brief on review cards (0.1.0)

- **`CARD_REASON_BRIEF` / `SHADOW_CARD_REASON_BRIEF`** (per-account, off by
  default, same bare/`SHADOW_` semantics as the flags below; intended: shadow
  on, paper off until its experiment ends). A review card gets three short
  lines right under the action line: `Why:` (what the rule saw, with the
  number), `Risk:` and `Plan:` (how it fits the owner's recorded view or the
  strategy's thesis), about 40 words, on Telegram, email, the Pending page
  and the approve-link page. A notification card with a brief is shorter
  than before: the recommendation line keeps only the verdict (no reasoning
  excerpt) and the footer is two lines. The full reasoning stays on the
  review, the Pending page and the approve page.
- The brief comes from the same model call as the long text: the review
  agent returns a `brief` object next to `reasoning`; the chat and reflection
  agents pass optional `brief_*` arguments on `propose_order`,
  `draft_strategy` and `propose_strategy_revision`. No second LLM call. With
  the flag on the review agent also sees the owner's active views for the
  ticker.
- Grounding: a brief is kept only if every number in it also appears in the
  review's stored fields (analysis or rationale, rule condition, action,
  snapshot, intent, views). A missing, malformed, over-long (80 words) or
  ungrounded brief is dropped and the card falls back to the old layout.
- Stored in `pending_reviews.decision_brief` (JSON: why, risk, plan, origin);
  `allpath-research regime-metrics` writes it to `card_briefs.csv`.
- With the flag off, card text, the review prompt and the tool schemas are
  byte-for-byte what they were. The brief never resolves a review.
- `allpath-trade demo` seeds a sample brief on its two pending reviews
  (visible with `CARD_REASON_BRIEF=true`).

## Concise replies and Telegram order threads (0.1.0)

Both per-account, off by default; the bare flag applies to every account and
the `SHADOW_` one overrides it for shadow. Intended: shadow on, paper off
until its experiment ends.

- **`CONCISE_REPLIES` / `SHADOW_CONCISE_REPLIES`**: a chat system-prompt rule
  (web and Telegram): the answer or recommendation first, then a short "why",
  details only when asked; warnings (risk-gate blocks, failed orders, items
  awaiting approval) stay in the first lines. Nothing is truncated.
- **`TELEGRAM_ORDER_THREADS` / `SHADOW_TELEGRAM_ORDER_THREADS`**: a review card
  pushed to Telegram is remembered by message id; replying to it (Telegram
  reply-to) runs a chat turn on the card's account with the review's stored
  details injected, fenced. A reply never approves, rejects or edits the
  review: the chat agent has no such tool, and a change it proposes is a new
  pending review with its own card. Only the paired chat and user can
  converse. Forwarded or quoted text is fenced as untrusted data (TDSC
  red-team X6), on threads and on that account's plain Telegram messages.
  Every human message on a thread is recorded in `order_thread_messages` and
  exported by `allpath-research regime-metrics` (`order_threads.csv`, daily
  `order_thread_msgs`).

## Shadow daily check-in (pilot, 0.1.0)

- **Every stated stance is filed** (fix after the first real round,
  2026-11-07): shadow's chat files a view whenever the owner gives a clear
  directive about a holding, rule or the book -- keep, drop the action, hold,
  cap, exit -- in a check-in reply or a plain message; "hold, no change" and
  rejecting a proposed action count. `record_view` now needs only subject and
  stance (the rest default to "not stated") and returns the one-line
  confirmation the agent echoes ("Filed as view #N: CRDO -- ..., 30 days").
  Regression fixture: the real turns, plus a live chat-tier replay
  (`pytest -m integration tests/test_checkin_stances.py`).
- **Live facts for check-in questions** (fix after the first real round,
  2026-11-06): questions are now built on a live account snapshot read at
  question time -- equity and cash, every position's current price, value
  and weight, cost basis labelled as cost basis, option contracts with share
  exposure and moneyness against the underlying's last price, and the
  drawdown breaker's current state. The snapshot leads the facts and wins
  over the evening reflection briefing, which is marked possibly stale. A
  broker outage now fails the check-in, so the nightly chain retries it,
  instead of asking questions on stale numbers.
- **Stance-less replies get pinned down**: when a check-in reply takes no
  clear position ("sounds good"), the shadow agent files no view and ends
  with one short yes/no question; check-in replies stay phone-length.
- **`SHADOW_DAILY_CHECKIN`** (off by default, shadow only): after the nightly
  chain, the chat-tier model turns the day's facts into one to three
  questions and sends them to the paired Telegram chat as one message
  (`force_reply`), at most once per ET day (`checkins` table). A Telegram
  reply to that message goes to the shadow chat agent whatever `/account`
  says, framed with the questions; the agent checks his claims, pushes back
  where they look weak, and files his view with the new `record_view` tool
  (`views` table: subject, stance, horizon, conviction, invalidation, expiry
  30 days by default). Shadow's reflection sees the active views in its
  briefing, and `propose_strategy_revision` refuses a proposal on a ticker
  with an active view (or with a `MARKET` view) unless it states
  `view_alignment` (agree / extend / contradict); the alignment leads the
  rationale on the Pending card. With the flag off, and on paper always,
  nothing changes. Spec: `docs/superpowers/specs/2026-11-06-shadow-checkin-design.md`.

## Paper-study regimes — 2026-10-25

- **A regime is two switches flipped together**: whether nightly reflection
  revisions auto-apply, and whether the paper strategies trade on their own
  authority (`auto`) or need approval (`human`, i.e. `confirm`). It lives in
  the database (`app_state` key `regime:paper`), is read at the moment it is
  needed (no restart), and every change is appended to the `regime_events`
  table (append-only by the code, not enforced by the database). New CLI:
  `allpath-trade regime show` and `allpath-trade regime set human|auto --by
  NAME --note ...` (paper only; shadow is refused). `set` flips every
  non-archived (active, paused, draft) `auto`/`confirm` paper strategy, then
  writes the regime value and its event in one transaction.
  `EXPERIMENT_AUTO_APPLY_REVISIONS` is now only the fallback for an account
  that has never had a regime set; shadow follows the new
  `SHADOW_EXPERIMENT_AUTO_APPLY_REVISIONS`, else that flag, and ignores any
  stored `regime:shadow`.
- **Safety**: `regime set auto` refuses while the paper drawdown breaker is
  tripped (reset it first). The automatic correction only ever demotes: in a
  `human` month, an `auto` paper strategy written by the review applier, by
  web activation/resume, or by a terminal chat save lands as `confirm`;
  nothing ever promotes `confirm` to `auto` except `regime set auto`. The
  sentinel also treats every `auto` paper strategy as `confirm` (in memory,
  stock and option rules) while the regime is `human`. A stored regime value
  that is not exactly `human`/`auto` is treated as `human` and flagged
  (CLI warning, "Regime invalid" chip). Reflection re-checks the effective
  auto-apply right before approving its own revisions.
- **Visible in the UI**: a muted chip in the nav next to the account
  switcher ("Human-gated" / "Autonomous" / "Regime not set" / "Regime
  invalid" on paper, "Revisions: auto" / "Revisions: human" on shadow, with a
  tooltip), and a warning banner on Dashboard, Pending and Reports when a
  non-archived paper strategy's authorization does not match the regime. The
  chip can never break a page: on any error it is omitted.

## Latest models — 2026-10-03

- **Default models moved to the current generation**: `CHAT_MODEL`
  `anthropic/claude-sonnet-5.5` (was `claude-sonnet-5`), `MEMORY_MODEL`
  `anthropic/claude-opus-5.5` (was `claude-opus-5`); `REVIEW_MODEL` stays
  `anthropic/claude-haiku-4.5` (still the newest Haiku). This changes only
  the defaults and the fallback dropdown. An existing `.env` keeps its own
  values until you change them in Settings → Models. Smoke-tested through
  OpenRouter with a tool call on all three models.
- **Fix: usage cost estimates were overstated.** The price table had
  Sonnet 5 at $3/$15 and Opus 5 at $15/$75 per 1M tokens; the real list
  prices are $2/$10 and $5/$25. Added Sonnet 5.5 ($2/$10), Opus 5.5
  ($4/$20) and Fable 5.1 ($10/$50), each in both the dot (OpenRouter) and
  dash (direct API) spellings. The conservative default for unknown models
  is now $10/$50.

## Agent feed — 2026-10-03

- **`--json` for `status` and `reviews list`**: one JSON document on
  stdout for an external executor agent. Money is exact strings, never
  floats. `reviews list --json` never includes the approval-token hash or
  the (potentially huge) `snapshot`; `agent_analysis`, `intent`,
  `risk_preview` and `execution_result` are parsed from JSON when they
  parse, and otherwise kept as raw text. A broker failure in `status
  --json` prints `{"account", "error"}` and exits 1.
- **Agent webhook channel** (`AGENT_WEBHOOK_URL`, optional
  `AGENT_WEBHOOK_TOKEN` sent as `Authorization: Bearer`; `.env`-only):
  every notification is also POSTed as JSON — `{"v": 1, "ts", "type",
  "account", "subject", ...}` with per-type fields (`review_queued`
  carries `review_id`, `kind`, `ticker`, `strategy_id`, `action`, `next`).
  The human body and approve links are **never** sent: an agent acts
  through the CLI, which re-prices and re-runs every guard. Works with any
  JSON webhook or a separate ntfy topic. A per-strategy
  `notify_email: false` mutes the human channels only, never this feed.
  See `docs/agent-feed.md`.
- **Fix: shadow order pushes were silently dropped by ntfy.** The shadow
  subject "order recorded — place it yourself" contains an em dash, and
  http.client encodes header values as latin-1, so every such ntfy send
  raised inside the notifier and returned False. Non-ASCII titles now go
  out RFC 2047-encoded (ntfy decodes them back to the original text).
  Email and Telegram were never affected.
## Rule re-arming — 2026-09-26

- **Opt-in repeated rule firing**: every rule can now add `rearm: <cooldown>`
  (`60m`, `2h`, or a bare integer number of minutes; minimum 15m, maximum
  10080m/7 days) and optionally `max_fires_per_day: <limit>` (default 3,
  1–20) to fire repeatedly, subject to the daily cap. The re-arm check runs
  on **every sentinel pass** during US market hours (Mon–Fri 09:30–16:00 ET,
  no holiday exceptions), per rule, once that rule's cooldown has elapsed
  (with a 60-second grace so ordinary tick jitter can't silently double the
  effective cooldown) — it is not a once-per-day step. A rule re-arms only
  from state `triggered`, never from `disabled`: setting `state: disabled`
  in the strategy file is the off switch, and it wins over any stale DB row
  left over from before the rule was disabled. A re-arming buy rule must cap
  `position_weight` in its condition — a numeric bound at or below 1, or the
  name `target_weight`, on every path to true — or it is rejected at
  authoring time; option buys (`buy_call`/`buy_put`) cannot re-arm (stock
  sells and `close_options` can).
- **New `rule_fires` log table**: `(account, strategy_id, rule_id, ts)` only
  — one row per rule FIRE (re-arming or not), used to enforce the cooldown
  and the daily cap. Re-arming a rule (the state flip back to armed) writes
  no `rule_fires` row itself, only a `sentinel_rearm` observation.
- **Authoring checks** (applied during `parse_strategy_text(...,
  authoring=True)`): re-arming buys must cap `position_weight`; option buys
  cannot re-arm.
- **Isolation**: a re-arm check that raises (e.g. a store failure) is caught
  per rule, recorded in the sentinel report's errors, and never stops the
  rest of that strategy's rules from being evaluated — a stop-loss on the
  same strategy still fires.

## Quote resilience fix — 2026-09-26 (07d53dd)

- **NaN `regular_market_previous_close` no longer voids the whole quote**:
  Yahoo served NaN for this field for about six hours on 2026-09-23. NaN is
  a float, not an exception, so it slipped past the existing lookup and
  failed `Quote`'s finite-number validation — the live price was lost along
  with it, and the affected strategies' sentinel checks were skipped for the
  duration. A non-finite `previous_close` now degrades to `None` instead
  (the rest of the quote — `price`, `as_of` — still serves the agent and
  order-filling logic); a non-finite *last price*, which was always fatal,
  now raises the same "no price available" `ValueError` a missing price
  already raised, rather than slipping through as a different failure.

## Option pending queue — 2026-09-14

- **Option rule review queue for `confirm` strategies**:
  `authorization: confirm` strategies can now write `buy_call $<budget>
  [dte>=<days>] [otm=<pct>%]`, `buy_put ...`, and `close_options` rules
  (previously restricted to `auto` only). Buys and closes now queue as a
  pending review of kind `option_order` instead of auto-executing — the
  web Pending page, approve-by-link, Telegram buttons, and CLI `reviews
  approve` all handle option reviews identically to order proposals. At
  trigger time (market open), a buy only picks a preview contract — the
  risk gate does not run yet. If no affordable contract exists, the rule
  is skipped; if the options backend itself errors, that's reported as
  an error instead (both as before). The risk gate first runs at
  approval time (market hours only, Mon–Fri 09:30–16:00 ET, no holiday
  exceptions), when buys also re-price with a live quote; closes re-read
  live positions at approval instead. `execution_result` in the journal
  records both the preview and the actual outcome. Approvals are refused
  outside market hours — the item stays pending; see the known
  limitation below for how long the approve-by-link itself stays usable
  once that happens.
- **Safety exceptions remain automatic**: the DTE≤1 expiry sweep and
  closes triggered once a `confirm` strategy's account's drawdown breaker
  has tripped are not queued — both execute immediately as before, since
  they reduce risk.
- **`authorization: notify` option behavior**: an option rule on a
  `notify` strategy (only reachable by hand-editing YAML; authoring
  rejects it) now only notifies for both buys and closes. Previously a
  buy was skipped and a close executed.
- **New shared helpers**: `market_hours.py` (check US market open times)
  and `close_underlying_options` / `option_positions_for` in
  `execution.py` (helper functions for option closes).
- **Known limitation**: the approve-by-link expires 24 hours after issue
  — a link from an option rule that fires near Friday's close is
  typically dead by Monday's open. The Telegram Approve/Reject buttons
  and the in-app Pending page carry no such expiry and stay usable
  until the item is resolved; the market-closed approve-link page now
  tells you which of those two outcomes applies to that link before you
  tap it.
- **Close-approval wording**: a close approval leg that raised an
  exception (a broker error, an unparseable response) rather than being
  rejected by the risk gate now reports "order status unknown" instead
  of implying nothing was placed — `execute_option` can raise after an
  order was already genuinely submitted, so claiming "not placed" could
  be false.
- See `docs/superpowers/specs/2026-09-14-option-pending-queue-design.md`
  and `docs/superpowers/plans/2026-09-14-option-pending-queue.md` for
  the full design and task-by-task implementation record.

## Options trading via Alpaca MCP server — 2026-08-27

- **Single-leg options, gated off by default**: `OPTIONS_TRADING` (`.env`
  only, default `false`) turns on buy-to-open call/put and sell-to-close
  option orders. Off means no MCP subprocess is ever spawned, and any
  option rule that does fire reports an "options trading disabled" error
  disposition instead of trading — the flag only gates backend
  construction in `app.py`. The strategy loader's auto+hard validation for
  option-action YAML runs unconditionally either way, so a strategy file
  using `buy_call`/`buy_put`/`close_options` on an `authorization: auto` +
  `type: hard` rule still parses and loads with the flag off; it just can't
  trade until the flag is on. Paper account only; shadow gets no options
  (spec decision, tracked as a known limitation in `docs/TODO.md`).
- **New action grammar**: strategy rules can now write `buy_call $<budget>
  [dte>=<days>] [otm=<pct>%]`, `buy_put ...` (same params), and
  `close_options`. Omitted `dte`/`otm` default to `dte>=7 otm=2%`. Because
  options are only autonomous through sentinel rule actions (not agent order
  proposals, which would stall a zero-intervention run), the strategy loader
  now rejects any option action on a rule that isn't `type: hard` on a
  strategy that isn't `authorization: auto` — the v1 limitation is spelled
  out in the validation error itself, and in a new `OPTIONS_ACTIONS_NOTE`
  block injected into every system prompt (chat and reflection) alongside
  the existing market-mechanics guidance, including the discipline line
  that option budget per position should stay near 2% of equity and every
  entry rule should pair with a `close_options` exit on both a target and a
  stop.
- **Alpaca's official MCP server as the options data/order path**:
  `McpOptionsBackend` (`broker/options_mcp.py`) lazily spawns `uvx
  alpaca-mcp-server` over stdio as a managed subprocess, with its own
  session serialized onto a dedicated daemon thread and a 30s per-call
  timeout; a transport failure tears the process down and respawns once
  before surfacing the error, and the backend is stopped (subprocess
  killed) both via `atexit` and whenever the web settings page rebuilds
  components, so repeated settings saves can no longer leak a subprocess.
  `pick_contract` picks the nearest tradable expiry on/after the `dte`
  floor, then the strike closest to the `otm` target, sized to the rule's
  dollar budget; `place_option_order` routes buys as `buy_to_open` and
  closes as `sell_to_close`.
- **Risk gate additions**: a new `RiskGate.check_option` enforces premium
  `<= max_order_value` and total option exposure (existing option
  positions' market value plus the new premium) `<= max_options_weight`
  (10% of equity, new `RiskLimits` field) on buys only — closing a
  position is never blocked by either value cap, only by the shared daily
  trade-count limit, since a close reduces risk rather than adding it.
- **Executor + sentinel wiring**: `Executor.execute_option` runs option
  intents through the same gate → broker → journal → notification chain as
  stock orders (journaled as a synthetic order keyed on the OCC symbol, so
  the digest/reflection pipelines need no schema change). The sentinel
  dispatches `buy_call`/`buy_put` through contract selection and
  `close_options` by closing every position under the strategy's
  underlying, plus a new expiry safety sweep that runs every tick and
  sell-to-closes any option position within one calendar day of expiry
  regardless of strategy, isolating one bad position's error from the rest
  of the sweep and the sentinel pass.
- **New dependency**: `mcp` (the official Python MCP SDK).
- See `docs/superpowers/specs/2026-08-27-options-via-mcp-design.md` and
  `docs/superpowers/plans/2026-08-27-options-via-mcp.md` for the full design
  and task-by-task implementation record.

## Two-week autonomous run prep — 2026-08-26

- **Experiment auto-apply for reflection revisions**: `EXPERIMENT_AUTO_APPLY_REVISIONS`
  (`.env` only, default `false`) lets nightly reflection's own
  `strategy_revision` proposals approve themselves through the exact same
  guarded applier a human approval uses — byte-exact base-YAML staleness
  check, strict version increase, and the existing freeze (a revision can
  touch `thesis`/`rules` only, never `authorization` or `status`) all still
  apply unchanged. A row that fails any check stays `pending` instead of
  applying, same as today. Scoped to `source="reflection"` rows for the
  account being reflected; chat-sourced strategy drafts and order proposals
  are unaffected and still require human approval regardless of this flag.
- **Drawdown circuit breaker**: a new permanent (not experiment-only)
  per-account kill-switch. `DRAWDOWN_HALT_PCT` (default `0.15`, `0`
  disables) tracks each account's equity peak in `app_state`; once equity
  falls more than that fraction below the peak, the breaker trips **once** —
  every `auto` strategy on that account is demoted to `confirm` and a
  high-priority alert goes out on every configured channel (email/ntfy/
  Telegram). Recovery is manual: `allpath-trade breaker status` reports the
  current peak/tripped state, `allpath-trade breaker reset` clears that
  bookkeeping so the breaker can arm again — it deliberately does not
  restore any strategy to `auto`, since that decision needs a human to have
  actually reviewed the account. The dashboard also shows a banner while a
  tripped account's breaker hasn't been reset.
- **Broker HTTP timeout**: `BROKER_HTTP_TIMEOUT_SECONDS` (default `30`) adds
  a socket-level timeout to the Alpaca client, so a hung broker call now
  fails and surfaces as a per-strategy sentinel error instead of stalling a
  sentinel tick (and the dashboard's broker thread pool) indefinitely.

## Setup wizard + image import — 2026-08-22

- **`serve` starts without Alpaca keys**: a fresh install no longer
  deadlocks on a chicken-and-egg credential requirement — the paper
  account gets an `UnconfiguredBroker` when either Alpaca key is missing,
  and the sentinel/reflection chain skips paper for that pass (one
  scrubbed stderr line) rather than erroring, until the keys are saved.
  Every other command still requires them.
- **First-run `/setup` wizard**: an unconfigured install is walked through
  four steps — an LLM key, then Alpaca paper keys (with "where to get a
  key" steps for each provider and a Test button that checks the
  connection before you move on), then importing your Shadow positions,
  then a closing checklist (Telegram, notifications, first strategy).
  Every step is skippable and none is a dead end.
- **Setup gate + banner**: while an LLM key or a full Alpaca pair is
  missing and the wizard hasn't been dismissed, every authenticated GET
  redirects to `/setup` (POSTs are untouched, so a settings save can't be
  bounced mid-flight); once dismissed, a "Setup incomplete — ... missing ·
  Finish setup" banner follows you around instead. Settings → Access
  carries a permanent "Re-run setup" link either way.
- **Per-account onboarding cards**: Chat's empty state shows
  account-specific guidance above the composer — Shadow: "Tell me what you
  hold" with paste/type/screenshot examples; Paper: three clickable
  prompts that fill and focus the input. The Dashboard's broker-failure
  slot gets the same treatment when paper's broker is unconfigured.
- **Image attachments in web chat**: a 📎 control (pick, paste, or
  drag-drop) attaches PNG/JPEG/WebP images, up to 5 MB each and 4 per
  message, alongside your text. Images ride the one turn they're sent
  with — the model sees them on its first reply of that turn — and are
  never stored: the transcript, the FTS index, and the Telegram mirror all
  keep only a `[image: name, size]` placeholder, and nothing is written to
  the database, a log, or any file the app keeps. (The HTTP layer may still
  spool a large upload to an unlinked temporary file while parsing the
  request; a request over the four-image budget is refused with 413 before
  it is parsed at all.)
- **Vision hint before you send**: when the OpenRouter catalog positively
  says the configured chat model has no image input, the Chat composer says
  so up front. Informational only — an unlisted slug, a curated-list
  provider or an unfetched catalog says nothing rather than warning about a
  model that may well see fine.
- **A fixed reply when the model actually refuses an image**: a provider
  error that says the model can't read images (as opposed to a rate limit
  or an outage that merely names a vision model) is answered with "switch
  CHAT_MODEL to a vision-capable model in Settings, or type the positions
  instead" rather than a raw provider string.
- **Telegram photo import**: a photo or image document sent to the paired
  bot rides the same chat-turn path as text — the caption becomes the
  message, and up to four images sent together as one Telegram album
  become a single turn (an album split across two poll batches becomes
  two turns instead, an accepted limit).
- **Screenshot import for Shadow**: attach a screenshot of your positions
  in Chat and the agent restates the table it read back to you before
  queuing the same `shadow_set_position`/`shadow_set_cash` proposals a
  typed or CSV import would — still a normal human-approved proposal,
  never a direct write.

## Shadow dual-active accounts — 2026-08-21

- **A second, always-on account**: `shadow` runs in parallel with `paper`
  from now on — its own sentinel pass, approval queue, conversation/memory,
  strategies, reflection, and equity curve, sharing one process and one DB.
  Shadow is a local ledger that *mirrors your real brokerage*: no real
  credentials, no real order ever routed — every buy/sell a rule or the
  agent decides on is recorded, and the notification tells you plainly to
  place it yourself. Paper is unchanged (Alpaca sandbox, real simulated
  execution).
- **Account switcher**: a `PAPER`/`SHADOW` chip in the top nav (blue/amber)
  picks which account every page shows — dashboard, chat, pending queue,
  reports, memory, strategies — remembered in a cookie, default paper. A
  small dot flags the account you're *not* looking at when it has
  something waiting for you.
- **Shadow ledger editing**: tell the agent in Chat, or go to Settings →
  Brokerage → Shadow to upload a CSV of your real positions (capped at
  2,000 rows) or reset the ledger — every change is a normal
  human-approved proposal, never a direct write.
- **Telegram `/account`**: switch which account a paired chat talks to
  with inline Paper/Shadow buttons; approval callbacks resolve by the
  ROW's own account, not whichever account the chat happens to be on.
- **Every notification says which account**: every subject line is now
  prefixed `[Paper]`/`[Shadow]` (email, ntfy, and the Telegram push body,
  which never renders a subject line of its own). A shadow order that
  gets recorded says so honestly — *"recorded in your shadow ledger —
  place this order in your brokerage now: BUY 4.5 TSLA @ ~$332.01"* —
  never "submitted", since nothing was routed anywhere; a shadow item
  still waiting for approval adds *"if approved, you'll place it
  yourself."* The daily digest is now one send per account, each gated on
  its own once-per-day watermark, and counts shadow activity as "order(s)
  recorded" rather than "trade(s)".
- **Dashboard polish**: a guidance card on an empty shadow ledger
  ("Import your positions — tell the agent in Chat or upload a CSV in
  Settings"), and a "Price as of" column on shadow's positions table when
  a position's last known price is more than a trading day old or a live
  quote just failed — paper's own live-broker feed never shows this
  column at all.
- **Cost**: reflection runs *per account*, gated on that account having at
  least one active strategy, so an empty shadow ledger costs nothing extra
  — but once both accounts have active strategies, nightly LLM spend is
  roughly double running paper alone (visible on Settings → Usage).
- **Ops hardening from the whole-branch review**: the nightly chain
  (digest → reflection → consolidation) now runs as its own scheduler job
  so a slow reflection never stalls sentinel ticks for either account; a
  per-account wall-clock cap `REFLECTION_DEADLINE_SECONDS` (default 1800,
  `.env` only) forces a session to wrap up and still write its report; a
  digest is only marked sent when the channel actually accepted it, and a
  failed day retries (at most 3 attempts); a failed reflection no longer
  blocks that account's retry; the dashboard heartbeat distinguishes
  "last attempted" from "last successful" check. The legacy
  memory/strategies migration never deletes its backup after moving
  anything, parks colliding files as `*.legacy` instead of discarding them,
  and rewrites relative symlinks so they keep resolving.
- See [Two Accounts](README.md#two-accounts) in the README for the full
  picture, and `docs/superpowers/specs/2026-08-19-shadow-account-design.md`
  / `docs/superpowers/plans/2026-08-19-shadow-dual-active.md` for the
  design and task-by-task implementation record.

## Telegram approvals + LLM usage panel — 2026-08-19

- Queued reviews (sentinel soft-rule triggers, chat order proposals,
  chat/reflection strategy proposals) now reach the paired Telegram chat
  with inline **Approve / Reject** buttons — one tap resolves through the
  exact same kind-aware paths the web uses; the callback is bound to the
  paired chat and user, carries a per-review single-use nonce, and the
  message is edited in place with the outcome. Auto-executed hard rules
  push a receipt to Telegram too. A single `notify_review_queued` now
  fans out email / ntfy / Telegram from every queue site.
- Settings → **Usage** tab: per-tier input/output tokens and an estimated
  cost for the last 7 and 30 days, plus a per-day table. Estimates come
  from a built-in price table (unknown models priced at the table maximum
  and flagged); the daily digest gains a best-effort "estimated LLM cost
  today" line (UTC calendar day).
- Known limitation: the terminal chat's LLM calls are not yet recorded in
  the usage table (see `docs/TODO.md`).

## UI round 3 — 2026-08-17

- Dashboard **equity chart**: a server-rendered SVG line of account equity
  from Alpaca's portfolio history, with Week / Month / YTD / Year range
  tabs, the current equity headline and period change coloured by
  direction (the line follows the same sign as the headline), and a
  "since <date>" caption so a young account's "Year" tab reads honestly.
  Degrades to "No history yet" on any broker failure; readable in both
  themes.
- **Settings tabs**: the seven settings sections are now client-side tabs
  inside the same single form with one Save — typed input in other tabs
  survives switching, a validation error reopens the tab it belongs to,
  the active tab lives in the URL hash (deep-linkable, back/forward aware).
- **Reports date filter**: date picker + Go jumps to that day's report (or
  says there isn't one), plus Today / This week / This month / All chips
  computed on the ET calendar; inverted ranges are swapped, malformed
  dates get a 400 notice, never a 500.

## Chat strategy proposals — 2026-08-17

- `draft_strategy` in web/Telegram chat now queues a proposal instead of
  telling the user to open a terminal: it reuses the Phase 6 reflection
  revision pipeline (`pending_reviews`, kind `strategy_revision`), tagged
  `source="chat"`, for both brand-new strategies and revisions to existing
  ones. The terminal `allpath-trade chat` REPL is unchanged — it still
  confirms inline and saves immediately.
- The applier branches its guards on `source`: a reflection-sourced
  revision still cannot change `authorization` or `status` (spec-mandated
  freeze — reflection only fixes rule logic), while a chat-sourced
  revision can, since it reflects the user's own request. A brand-new
  strategy is recorded with an empty `old_yaml` base and the applier
  requires the file to still be absent at approval time.
- A second chat draft for the same strategy supersedes the earlier
  pending one automatically (marked `superseded` with a resolution note)
  rather than piling up duplicate proposals.
- Pending cards and the confirm page show who proposed the change
  (reflection vs. chat), a "new strategy" badge, and a warning when the
  proposal would flip `authorization` to `auto` or `status` from `active`
  to `draft` — both are consequential, easy-to-miss changes to wave
  through. Approval fires a notification with a kind-specific message and
  an approve link, mirrored to Telegram like any other queued item.
- Known limitation: chat-sourced order proposals (`propose_order` in web
  mode) still don't send a notification when queued — pre-existing, not a
  regression from this change — see `docs/TODO.md`.

## Telegram chat channel — 2026-08-12

- Two-way Telegram chat with the same agent, same conversation, same
  memory as the web Chat page: a long-polling `TelegramPoller`
  (`allpath_trade/telegram.py`, stdlib `urllib` only, no new dependency)
  drives the same `ChatService` instance under `allpath-trade serve`.
- Pairing: `/start <your web token>` in a private chat with your bot
  (created via `@BotFather`) pairs exactly one chat, constant-time token
  check, no reply to a wrong/missing token or a stranger. The pairing
  message is best-effort deleted afterward (it carries the web token); the
  Settings page also tells you to delete it yourself, since delete
  permission isn't guaranteed.
- Full mirroring: every web Chat turn (and every approval/reject receipt)
  pushes to the paired Telegram chat as `You (web): ...` plus the reply;
  Telegram-originated turns don't mirror back (no echo loop). Mirror
  sends are fire-and-forget on their own thread pool — a slow or failed
  Telegram send never adds latency to, or breaks, the web chat turn that
  triggered it.
- Message formatting: a narrow Markdown-to-Telegram-HTML renderer
  (`to_telegram_html`, `web/markdown.py`) maps bold/inline-code/code
  fences/tables to Telegram's `b`/`code`/`pre` tags, escaping everything
  else; long replies split at paragraph boundaries under Telegram's 4096-
  character limit, with a plain-text fallback if a message ever fails to
  parse as HTML.
- Settings page: a Telegram section (bot token as a write-only secret
  field, `?` setup help, pairing status masked to the last 4 characters
  of the chat id, and an Unpair button with the same confirm-dialog
  pattern as other destructive actions).
- Known limitations (see `docs/TODO.md`): the poller only runs under
  `serve`, not the headless `run` daemon; a failed mirror push is not
  retried or replayed; message handling is at-most-once by design (a
  mid-turn crash drops the incoming message rather than risk replaying a
  duplicate order proposal on restart); pairing currently reuses the
  long-lived web token as the one-time pairing secret, with a dedicated
  one-shot pairing code recorded as a future improvement.

## Phase 6 — 2026-08-10

- After-close **reflection loop**: a bounded agent session (`REFLECTION_MAX_ITERS`
  tool calls, default 12) reviews each active strategy's thesis and rules
  against the day's trades, prices, and observations, then writes a
  REPORT/SUMMARY response — the report for the Reports page, the summary
  for a phone push notification.
- Reflection is advisory only: it has no order tool and cannot write a
  strategy file directly. Durable conclusions go through `memory_update`;
  strategy changes go through a new `propose_strategy_revision` tool that
  queues a diffed revision on the Pending page. Approval is gated by a
  byte-exact staleness check against the file at proposal time and strict
  version-monotonicity — a moving or already-applied base is refused, not
  silently reapplied.
- Trade journal now records fill detail (`filled_qty`, `filled_avg_price`)
  so a reflection pass (and the Reports/transcript views) can see actual
  execution, not just the submitted intent.
- Scheduler runs the after-close jobs in order — daily digest → reflection
  → memory consolidation — each isolated in its own try/except so one
  failing step never blocks the next, and consolidation picks up the same
  night's reflection conclusions.
- Notifications split by channel on the reflection report: ntfy gets the
  short summary as a push banner, email gets the full report body. A
  failed reflection run never sends a notification.
- New **Reports** page: one row per day the reflection job ran, a detail
  view with the full report and that day's proposed revisions, and a
  read-only transcript replay of every tool call the session made. Pending
  now also renders strategy-revision cards with a regenerated diff and a
  stale-base warning when the underlying file changed since the proposal.

## Phase 5.5.3 — 2026-08-10

- Settings: per-section **Test** buttons for Email and Push — test the values as
  typed, nothing persists until the single global **Save** (the combined
  save-and-test flow is gone).
- Settings: `?` help toggles with full setup instructions (Gmail app
  passwords, ntfy).
- Gmail app-password normalization on save: grouping separators are stripped,
  including U+00A0 no-break spaces that some copy paths produce.
- Fixed: notification test endpoints post only their own section's fields;
  blocking SMTP sends moved off the event loop; testing email without a
  recipient now says so instead of failing generically.

## Phase 5.5.2 — 2026-08-09

- Dashboard strategy cards rebuilt: realtime price with signed day change
  (red/green from the real previous close), weight-vs-target progress bar,
  key levels as meaning-tinted chips (add zone / stop / target).
- Whole-app visual pass: light-theme surface contrast, typography scale,
  visible memory tabs, focus states.
- Chat: the input clears the moment a message is sent (echo + thinking
  indicator already show it in the transcript); failed sends restore the text.
- Static assets carry a content-hash `?v=` — stale-CSS caching can no longer
  hide UI changes.
- The bundled example strategy moved to `docs/examples/` so it no longer
  renders as a live (duplicate) strategy.

## Phase 5.5 — 2026-08-09

- Sticky navigation; compact dashboard strategy summary cards.
- Chat: instant echo, "Agent is thinking…" indicator, double-send protection.
- Strategies: lifecycle badges (status / N triggered / pending review) and a
  per-strategy notification toggle (gates email and push, never dispositions).
- Memory page: tabs per layer (profile / strategy / stocks / lessons / changes).
- Settings: model dropdowns fed by a cached OpenRouter catalog with fallback,
  plus a Custom slug option.
- Sentinel heartbeat on the dashboard ("last check Nm ago", staleness warning,
  market-closed state).
- ntfy push notification channel alongside email (`NTFY_URL`).
- Daily memory consolidation now reads the day's web conversations.

## Phase 5 — 2026-08-02

- Local web UI (`allpath-trade serve`): dashboard, chat, pending reviews,
  strategies, memory, settings; token login.
- Queue-backed order confirmation shared between web and sentinel.
- Rolling context compaction for long conversations.
- Thread-safe database access; email notification events; docs.

## Phase 4 — 2026-08-02

- Persistent memory: curated layers (profile / strategy / per-stock / lessons),
  injection guard, observations journal, FTS5 session search, nightly
  consolidation with a dedicated memory-tier model.

## Phase 3 — 2026-08-01

- LLM agent core: provider clients (OpenRouter / OpenAI / Anthropic), tool
  loop, chat REPL, order confirmation tools, sentinel ReviewAgent.

## Phase 2 — 2026-07-31

- Strategy engine: YAML strategies, condition evaluator, rule states, review
  queue, notification layer, hourly sentinel scheduler.

## Phase 1 — 2026-07-30

- Execution foundation: Alpaca (paper) broker adapter, yfinance data layer,
  risk gate, SQLite trade journal, order executor, CLI.
