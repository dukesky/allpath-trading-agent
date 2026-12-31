# Advanced setup

The [README quick start](../README.md#set-it-up-for-real) is the whole setup for most people: `uv run allpath-trade start`, then three short steps in the browser (an AI model, the built-in practice account, a first conversation). This page is for everything beyond that.

## `start` and `serve`

| Command | Use it when | What it does |
|---|---|---|
| `uv run allpath-trade start` | You sit at the computer the app runs on. | Listens on this computer only (`127.0.0.1`), moves to the next free port if 8791 is taken, and opens your browser on a one-time link that signs you in. `--no-browser` prints the link instead; `--port N` picks the port. |
| `uv run allpath-trade serve` | The app runs on a home server or all day in the background. | Listens on `WEB_HOST`:`WEB_PORT` (default `127.0.0.1:8791`), prints the access token on the first start, and never opens a browser. You sign in with the token (`WEB_TOKEN` in `.env`). |

Both run the same app: the web pages, the price watcher (sentinel), the nightly reflection, memory consolidation and the Telegram bridge all live in that one process. Run only one of them at a time in a folder.

## The practice account and Alpaca paper

A new install uses the built-in **practice account** (`PRACTICE_MODE=true`, set by the setup wizard): virtual cash you choose, orders filled by the app at the latest Yahoo Finance quote (free, can be a few minutes behind), kept in `allpath-trade-practice.db` next to the main database. Nothing is sent to a broker. An order you approve outside market hours is filled at the last available price.

An **Alpaca paper account** is an optional upgrade: a free simulated account run by the broker Alpaca. Create one at [alpaca.markets](https://app.alpaca.markets/paper/dashboard/overview), switch its dashboard to Paper Trading, generate keys, save them under Settings → Account, then press "Switch to my Alpaca paper account". The practice account is kept and you can switch back. Options strategies need Alpaca paper with options level 2 or higher and `OPTIONS_TRADING=true`.

Neither is real money. The software has no path to a live brokerage account: the risk gate refuses any order to a non-paper broker.

## AI model providers

`LLM_PROVIDER` is `openrouter` (default), `anthropic`, `openai`, or `local`. The wizard and Settings → AI model write it for you, with a default model for each of the three jobs (talking with you, the second opinion when a rule fires, the nightly review and memory).

`local` is any server that speaks the OpenAI chat API on your own machine or network: set `LLM_BASE_URL` (Ollama: `http://localhost:11434/v1`, LM Studio: `http://localhost:1234/v1`) and a model name. `LLM_LOCAL_API_KEY` is only for a server that asks for a key. The model must support tool calling; small models give weaker advice.




## Prerequisites

- Python ≥ 3.11 and [uv](https://docs.astral.sh/uv/)
- One AI model: a key from [OpenRouter](https://openrouter.ai/keys) (default), [Anthropic](https://console.anthropic.com/settings/keys) or [OpenAI](https://platform.openai.com/api-keys), or a local OpenAI-compatible server. Pay as you go; chat and the nightly reflection are the main costs.
- Optional: a free [Alpaca paper trading account](https://app.alpaca.markets/paper/dashboard/overview) (enable options level ≥ 2 for options strategies). Without one, the built-in practice account is used.
- SQLite built with FTS5 (standard in official Python ≥ 3.11 builds)

## Installation

```bash
git clone https://github.com/dukesky/allpath-trading-agent.git
cd allpath-trading-agent
uv sync
```

## Run

```bash
uv run allpath-trade serve
```

Open `http://localhost:8791`, sign in with the access token (printed on the first start and stored as `WEB_TOKEN` in `.env`), and follow the setup wizard if the install is new. To reach it from your phone on the same network: `uv run allpath-trade serve --host 0.0.0.0` (only on a network you trust — there is no built-in HTTPS).

The sentinel, nightly reflection, memory consolidation, and Telegram bridge all run inside this one process.

## Run with Docker

No Python or uv on your machine: use Docker instead. Both services publish on `127.0.0.1` only.

```bash
docker compose --profile demo up     # keyless demo on http://localhost:8790, sign in with: demo
```

```bash
docker compose --profile app up -d   # your own install on http://localhost:8791
```

```bash
docker compose --profile app logs app   # the access token is printed here on the first start
```

The `app` profile keeps `.env`, the SQLite database, `strategies/` and `memory/` in the `allpath-data` volume, so they survive rebuilds. It is paper trading by default, like any install. If the project folder has a `.env` when the container first starts, it is copied into the volume once; after that the copy in the volume is the one the app and the setup wizard use, so later edits to the host file are not picked up (change settings in the web UI instead). Different ports: `ALLPATH_PORT=8800 docker compose --profile app up -d` (`ALLPATH_DEMO_PORT` for the demo). The demo profile stores nothing.

## Verify from the terminal

```bash
uv run allpath-trade status    # account, positions, recent journal
uv run allpath-trade chat      # talk to the agent in a REPL
```

## Advisor features

These change how the advisor behaves. A new install has them all on if you
choose the practice account during the first setup. An install that existed
before V2, one that uses Alpaca keys, or one switched to the practice account
later has them off until you set them to `true` in `.env` and restart. On a
practice install you can also switch each one in Settings, under "Advisor
features".

Put `SHADOW_` in front of a name to set it for the Shadow account only.

| Variable | Name in Settings | What it does |
|---|---|---|
| `PLAN_PROFILE` | Your plan | Keep a written plan (horizon, limits, the loss you can stand) and check stock purchases and strategy changes against it. Sales and options are not checked against its limits. |
| `IMPULSE_GUARD` | Second look | Pause a trade you ask for in chat when it goes against your plan, until you confirm it. |
| `DESK_CONTEXT` | Share the open stock | When you message the advisor from the Desk, tell it which stock and strategy you have open. |
| `LESSONS` | Lessons | Keep the lessons you accept and remind the advisor of them. |
| `WEEKLY_REVIEW` | Weekly review | A short look back at your week, your plan and your decisions, every Friday. |
| `DAILY_BRIEF` | Daily brief | A two-paragraph summary after each trading day, sent on Telegram once you connect it. |
| `CATCH_UP` | Catch-up | After a few days away, start with what happened while you were gone. |
| `DECISION_CARDS` | Decision cards | Proposals show the thesis, the position before and after, and what happens if you do nothing. |
| `COMPACT_CARDS` | Short cards | Proposals lead with the trade and the advisor's view in a few lines. Decision cards need this. |
| `REFLECTION_DECISION_HISTORY` | Remember my answers | The nightly review remembers what you rejected and does not ask again without new facts. |
| `REVISION_LIFECYCLE` | Tidy proposals | A newer proposal for a strategy replaces the older one, and unanswered ones expire after a few days. |
| `REJECT_REASONS` | Reject reasons | When you reject something you can say why in one tap, so the advisor learns from it. |
| `HABITS` | Habits | Find patterns in your own decisions, let you choose one to work on, and mention it when the moment comes again. |
| `MORNING_NOTE` | (`.env` only) | One Telegram message before the open on trading days: what happened, and at most three questions you answer with a tap, there or on the Desk. See below. |

With `MORNING_NOTE` on for an account:

- The note goes out from 09:00 New York time, once per trading day, and is
  tried again until 12:00 (the very first note of an account until 20:00, so
  you see one on the day you turn it on). After that the reason is logged and
  the questions wait on the Desk. It knows the regular market holidays, not one-off closures.
- That account's evening Telegram brief and check-in stop, and strategy changes
  the nightly review proposes wait for the note instead of arriving as evening
  cards. A change you drafted in chat joins the note once it has waited a day.
  The review itself, the email digest and the day pages do not change.
- An answer is kept as your view for the next nightly review, or uses a control
  you already have (reset the drawdown breaker, quiet a rule, approve or reject
  a strategy change). It never places an order. Every answer except an approved
  or rejected change can be undone until the next note; a breaker reset not
  once the breaker has gone on again.
- A question shown in two notes without an answer makes room for others. It
  stays on the Desk, and comes back into the note within three days of its
  deadline or when its facts change.
- Order cards start with the question. From the third time in a row you turn
  down the same rule, its card also offers to change the rule or keep it quiet
  for 30 days. A sell rule that limits a loss always asks.

## Key configuration (`.env`)

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | openrouter | `openrouter`, `anthropic`, `openai`, or `local` (an OpenAI-compatible server of your own; needs `LLM_BASE_URL`) |
| `LLM_BASE_URL` / `LLM_LOCAL_API_KEY` | — | Address of the local model server, and its key if it asks for one. Only read when `LLM_PROVIDER=local` |
| `PRACTICE_MODE` | false | The agent trades on the built-in practice account (virtual cash, simulated fills) instead of Alpaca paper. The setup wizard turns it on when you choose the practice account |
| `PRACTICE_STARTING_CASH` | 100000 | The virtual cash the practice account was last opened or reset with |
| `SENTINEL_INTERVAL_MINUTES` | 60 | Sentinel cadence during market hours |
| `OPTIONS_TRADING` | false | Enable the options backend (spawns the Alpaca MCP server) |
| `DRAWDOWN_HALT_PCT` | 0.15 | Circuit-breaker threshold; 0 disables |
| `EXPERIMENT_AUTO_APPLY_REVISIONS` | false | Reflection's own revisions auto-apply (bounded-experiment use); only a fallback once a paper regime is set with `allpath-trade regime set` |
| `SHADOW_EXPERIMENT_AUTO_APPLY_REVISIONS` | — (inherit) | Shadow-only override of the flag above; unset means shadow follows `EXPERIMENT_AUTO_APPLY_REVISIONS` |
| `SHADOW_DAILY_CHECKIN` | false | Shadow-only pilot: after the nightly chain, ask the owner 1–3 questions on Telegram; replies become dated views that shadow's reflection must answer to (no paper equivalent) |
| `CONCISE_REPLIES` / `SHADOW_CONCISE_REPLIES` | false / — (inherit) | Chat replies (web and Telegram) lead with a one- or two-line answer, then a short "why"; details only on request. A system-prompt rule, nothing is truncated. The `SHADOW_` flag overrides the bare one for the shadow account |
| `TELEGRAM_ORDER_THREADS` / `SHADOW_TELEGRAM_ORDER_THREADS` | false / — (inherit) | Reply (Telegram reply-to) to a review card to talk to the agent about that review, with its context injected. A reply never approves or changes the order: only the card's buttons do, and a change the agent proposes becomes a new card. Forwarded or quoted text is fenced as untrusted; each thread message is recorded in `order_thread_messages` |
| `CARD_REASON_BRIEF` / `SHADOW_CARD_REASON_BRIEF` | false / — (inherit) | Review cards (Telegram, email, the Action needed page, the approve-link page) show a three-line decision brief under the action line: **Why** (what the rule saw, with the number), **Risk**, and **Plan** (how it fits your recorded view or the strategy's thesis). The agent writes it in the same model call as its long analysis, so there is no extra LLM cost; a brief whose numbers are not in the stored analysis is dropped and the card keeps its old layout. On a notification card with a brief the recommendation line keeps only the verdict and the footer is shortened; the full analysis stays on the Action needed page. The `SHADOW_` flag overrides the bare one for the shadow account |
| `COMPACT_CARDS` / `SHADOW_COMPACT_CARDS` | false / — (inherit) | Cards you can decide on in seconds. Order cards (Telegram, email/ntfy, the Action needed page) put the trade and the agent's verdict on the first two lines, then one sentence of **Why** and one of **Risk**; the rule, the plan, the strategy id and the full analysis move behind a disclosure on the Action needed page. Notify-only and skipped-rule messages become one plain sentence. A strategy revision shows a list of what changes (computed from the old and new YAML in code), what approving would do right now (a read-only dry run of the rule evaluator) and one sentence of why; the YAML diff stays on the Action needed page, collapsed. Card text only: no extra LLM call, and approval, routing and the risk gate are unchanged. Works best with `CARD_REASON_BRIEF` on for the same account. The `SHADOW_` flag overrides the bare one for the shadow account |
| `REFLECTION_REVISION_CARDS` / `SHADOW_REFLECTION_REVISION_CARDS` | false / — (inherit) | After the nightly reflection, each strategy revision it proposed that is still pending (not auto-applied) gets one Telegram card with Approve / Reject buttons, in id order: the compact revision card when `COMPACT_CARDS` is on for the account, else the classic text. A revision the auto regime held for a human says why on its card. Telegram only (the nightly report already lists the revisions); approval logic is unchanged. Off, a reflection revision sends no notification of its own. The `SHADOW_` flag overrides the bare one for the shadow account |
| `OPTION_HOLDINGS` / `SHADOW_OPTION_HOLDINGS` | false / — (inherit) | Shadow only. The shadow ledger can hold long option positions (underlying, call/put, strike, expiry, contracts, average cost per share, x100) in `shadow_option_positions`, and shadow equity includes their value. Entered only through the confirmed ledger-edit path: the chat tools `shadow_set_option_position`, `shadow_mark_option`, `shadow_remove_option_position`, `shadow_record_option_trade` (a trade you report, booked at your fill, cash moved by contracts x 100 x price, with the facts for an evaluation) and `option_position_check`, or `OPTION,underlying,call|put,strike,YYYY-MM-DD,contracts,avg_cost[,last_price]` rows in the Settings CSV import. No option quotes are fetched: a line is valued at the last price you supplied (flagged stale after 3 days) or at cost; an expired contract is flagged, not dropped. Option lines are never part of the broker's position list, so no rule, expiry sweep or order path sees them, and the agent is told never to propose an option trade. Shown apart from shares on the dashboard, in the chat prompt, `get_portfolio` and the check-in. The flag gates the chat tools and prompt note; option rows that exist are always valued and shown |
| `AGENT_LANGUAGE` / `SHADOW_AGENT_LANGUAGE` | en / — (inherit) | Language of what the agent sends the owner: `en`, `zh` or `auto` (chat replies follow the language you write in; everything else stays English). With `zh`, that account's chat replies, review-card text (Why / Risk / plan, rule-trigger wording, change lists), receipts, daily digest, check-in, reflection report and Telegram button labels are Chinese. Tickers, numbers, rule ids, strategy YAML, memory files, button callback data and the web pages stay as they are. Code-built text comes from a translation table (`allpath_trade/i18n.py`), model-written text from a prompt instruction; card length limits count one Chinese character as half a word. The language of each sent card is recorded in `pending_reviews.card_lang`. The `SHADOW_` setting overrides the bare one for the shadow account |
| `HOLDINGS_SYNC` / `SHADOW_HOLDINGS_SYNC`, `SHADOW_SYNC_STALE_DAYS` | false / — (inherit), 7 | Shadow only. The chat agent gets one tool, `propose_holdings_sync`, that compares your real holdings with the shadow ledger: from a screenshot of the positions screen (read by the vision-capable chat model), a `.csv` / `.txt` file sent to the Telegram bot, or a typed list (`NVDA 40 @ 182.5, cash 12000`). It never writes: unreadable rows, duplicates and new symbols without a cost basis come back as questions; otherwise one review is queued whose card shows the parsed table and the diff (new, closed, quantity or cost changed, cash, holdings with no active strategy), and the ledger changes only when you confirm. Option lines sync too (from the screenshot or `OPTION,...` rows; removed only when the input is declared to show all of them). A cost the brokerage does not show is entered as "cost unknown" (`ZZZ 40 @ ?`): a placeholder cost and a flag on the position, never a guess. Numbers are read strictly (a decimal comma, an unmarked third number or a "Cost Basis" total column is asked about or ignored). Each applied sync is recorded in `shadow_syncs` (when, source, before, after) and leaves a `reconciliation:` marker row in `shadow_orders`. Strategies and stops are untouched; the comparison lists holdings with no plan, plans without a position (with the sell rules still on) and held symbols whose stops are off, for you to decide. The app never connects to a brokerage. With `SHADOW_DAILY_CHECKIN` on, the evening check-in asks for a fresh screenshot once the last sync is `SHADOW_SYNC_STALE_DAYS` old |
| `PRE_TRADE_CONSULT` / `SHADOW_PRE_TRADE_CONSULT` | false / — (inherit) | Shadow only. When you tell the shadow chat you want to buy or sell something, the agent must first call `pre_trade_check`, which computes in code (no model call): whether a plan exists for the name (strategy thesis, your recorded views), position weight and cash after the trade against the limits, distance to that name's own stop / entry / take-profit levels, the day / 5-session / 20-session move, and the impulse flags `no_plan`, `chasing` (±5% same-day move), `below_own_stop`, `rebuy_after_stop` (a stop fired within 5 days), `oversize`, `cash_short`, `oversell`. The flags give a verdict floor (go / wait / dont) the agent may tighten but not loosen. `record_real_trade` books a trade you report at your own fill price and quantity, after one confirmation card; it never uses a quote. Each consult is logged in `trade_consults` (no free text) |
| `ACT_PROMPT_CARDS` / `SHADOW_ACT_PROMPT_CARDS` | false / — (inherit) | Shadow only. A rule that fires (stop, entry zone, take-profit) is worded as a prompt to act at your broker, and its Telegram card has `Done @ <trigger price>` / `Skipped` / `Discuss` buttons on the existing review callbacks. Done books the fill at the price on the button; replying to the card with a number (`135.10`, `done 135.1`) books that price, or corrects it after Done; the number must be within 20% of the trigger price, and a forwarded or quoted message never counts; Skipped leaves the ledger unchanged; Discuss starts a chat turn about the card. With the flag on, an `auto` strategy on that account is dispatched as `confirm` (the file is not changed), so nothing is booked before you act |
| `DAILY_REFLECTION` | true | Nightly reflection pass |
| `CHAT_MODEL` / `REVIEW_MODEL` / `MEMORY_MODEL` | — | Per-tier model choice, any OpenAI-compatible or Anthropic provider |

