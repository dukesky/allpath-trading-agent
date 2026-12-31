# How AllPath works

The detail behind the [README](../README.md): architecture, strategy format, safety mechanisms and comparisons. To install it, start with the README; for servers, Docker and every setting, see [Advanced setup](advanced-setup.md).

> Built during the [Alpaca AI Trading Agents Hackathon](https://lablab.ai/ai-hackathons/alpaca-ai-trading-agents-hackathon) (Aug 28 – Sep 4, 2026). The screenshots under [System at a Glance](#system-at-a-glance) come from that live competition account: a fresh $100k paper account run with no human intervention. See [The Live Autonomous Run](#the-live-autonomous-run).

- [Why not X?](#why-not-x)
- [Why AllPath](#why-allpath)
- [System at a Glance](#system-at-a-glance)
- [Architecture](#architecture)
- [The Strategy System](#the-strategy-system)
- [The Trading Loop](#the-trading-loop)
- [Options Trading via Alpaca's MCP Server](#options-trading-via-alpacas-mcp-server)
- [The Autonomy Ladder](#the-autonomy-ladder)
- [Nightly Reflection & Self-Revision](#nightly-reflection--self-revision)
- [The Memory System](#the-memory-system)
- [Safety Model](#safety-model)
- [Notifications](#notifications)
- [Surfaces: Web, Telegram, CLI](#surfaces-web-telegram-cli)
- [Two Accounts: Paper & Shadow](#two-accounts-paper--shadow)
- [The Live Autonomous Run](#the-live-autonomous-run)
- [Project Structure](#project-structure)
- [Roadmap](#roadmap)
- [Development](#development)

## Why not X?

Honest answer: for several jobs, one of these is the better tool. The table says what each is better at and where AllPath differs. Descriptions of the other projects come from their own READMEs and docs as of 2026-11-13; they move fast, so check them yourself.

| If you want... | Use | What it is better at | Where AllPath differs |
|---|---|---|---|
| A team of LLM analysts debating one ticker, with backtests | [TradingAgents](https://github.com/TauricResearch/TradingAgents) | Multi-agent research (analysts, bull/bear researchers, trader, risk team, portfolio manager), many model providers, backtesting over a ticker and date grid. Its README calls it a framework "designed for research purposes"; approved orders go to a simulated exchange. | AllPath is one agent in a long-running loop on a brokerage account (Alpaca paper by default): rules are watched by code between conversations, and orders wait in an approval queue. AllPath has no backtester. |
| To study how LLM "investor" agents decide, with paper funds and backtests | [ai-hedge-fund](https://github.com/virattt/ai-hedge-fund) | A terminal app with paper-trading funds on a fake-money ledger, an approval step, a kill switch and backtesting against a benchmark. Its README says it is for educational purposes and "does not actually make any trades". | AllPath connects to a broker account and keeps running: scheduled rule checks, Telegram/email approval cards, a nightly reflection, and memory you can read as markdown. No fund backtests. |
| An automated crypto bot with backtesting and optimisation | [Freqtrade](https://github.com/freqtrade/freqtrade) | A mature crypto trading bot written in Python: many spot and futures exchanges, dry-run mode, backtesting, hyperparameter optimisation, FreqAI machine learning, Telegram and web UI control. | AllPath is for US stocks (and options) held for weeks to months. Strategies are YAML you write by talking to the agent, each with its own autonomy level. No crypto, no backtesting, no parameter optimisation. |
| To track what you own across brokers | [Ghostfolio](https://github.com/ghostfolio/ghostfolio) | Portfolio tracking for stocks, ETFs and crypto on multiple platforms: performance over time, portfolio composition, static risk analysis, import and export. Its README describes tracking and analysis, not placing orders. | AllPath's Shadow account also mirrors holdings you enter by hand, but as input for an agent that proposes actions. As a tracker it is much thinner than Ghostfolio. The two fit together. |
| A stop, a bracket or a trailing stop on one position | Your broker's conditional orders (for example [Alpaca's order types](https://docs.alpaca.markets/docs/orders-at-alpaca)) | Stop, stop-limit, bracket, OCO, OTO and trailing-stop orders are handled by the broker, need no software of yours running, and a trailing stop tracks the high-water mark. AllPath's rule language cannot express a true trailing stop. | A broker order is one fixed instruction. AllPath adds the layer above it: a written thesis per position, rules that depend on portfolio weight, an agent that explains each trigger and asks first, a risk gate on every order, and nightly revisions you approve. AllPath checks rules on a schedule (hourly by default) while it is running, so use broker stops as well when a stop must hold without it. |

What AllPath is for: a personal, self-hosted assistant that stays connected to one brokerage account, remembers what you told it in files you can read, and puts every order through a deterministic risk gate and (unless you choose otherwise per strategy) your approval.

## Why AllPath

Most LLM trading projects stop at *"here's my analysis."* Most algorithmic frameworks execute code but cannot reason, remember, or explain themselves. **AllPath** closes the loop:

| Capability | Description |
|---|---|
| **Conversational strategy co-creation** | The agent interviews you, researches live prices and news, and drafts strategies as readable YAML — thesis in prose, entry/exit rules as deterministic expressions |
| **Autonomous monitoring & execution** | A scheduled sentinel evaluates every rule with plain code (no LLM cost); triggers execute through a risk gate, queue for approval, or just notify — per-strategy, your choice |
| **Options, natively** | Strategies can buy calls/puts and close option positions; contract selection and order routing go through Alpaca's official MCP server |
| **Self-evolution** | A nightly reflection session reviews the day against every thesis, writes lessons to memory, re-arms spent triggers, and proposes (or, in experiment mode, applies) strategy revisions |
| **Layered memory** | User profile, strategy history, per-stock dossiers, distilled lessons — curated markdown a human can read and audit, consolidated nightly |
| **Habits** (optional) | Code checks your own buys, sells and answered stops against six fixed patterns, using the price, cost and strategy text of that moment, and skips any moment where a fact is missing. You choose one habit; it is mentioned before the next such trade, in the daily brief and in the weekly review, by count and never as a claim about returns |
| **Morning note** (optional) | One Telegram message before the open: what happened, and at most three questions with concrete answers, found and worded from facts by code. Answer with a tap there or on the Desk; an answer is a view the next review has to respect, or one of your own controls, never an order. A quiet day says so |
| **Defense in depth** | Deterministic risk gate, account-level drawdown circuit breaker, option expiry sweep, market-hours guards, byte-exact revision staleness checks — none of it bypassable by the model |
| **Fully self-hosted** | Your keys, your data, your machine. SQLite + markdown on disk; no external services beyond your LLM provider and your brokerage |

It runs as the Python package **`allpath-trade`**: one process hosts the web UI, the scheduler, the Telegram bridge, and the agent.

## System at a Glance

<table>
<tr>
<td width="50%"><img src="images/demo/strategies.png" alt="Strategies page: three sample strategies, each with who decides, its weight against the target, the nearest rule, and the price on a scale between its stop, buy and take-profit levels"></td>
<td width="50%"><img src="images/demo/chat.png" alt="Agent page: a scripted demo answer explains why an NVDA order was proposed"></td>
</tr>
<tr>
<td align="center"><sub><b>Strategies</b> — who decides, the nearest rule and what is waiting, for each strategy; behind each one is a YAML document with its version history</sub></td>
<td align="center"><sub><b>Agent</b> — the same agent on web and Telegram; drafts and orders become approval cards, never direct writes</sub></td>
</tr>
<tr>
<td width="50%"><img src="images/demo/reports.png" alt="One nightly report: day summary, a check of each strategy, lessons, and a proposed change waiting for approval"></td>
<td width="50%"><img src="images/demo/memory.png" alt="Memory page, Lessons tab: one entry open for editing, with Edit and Forget"></td>
</tr>
<tr>
<td align="center"><sub><b>Nightly reports</b> — every nightly reflection: day summary, per-strategy check, lessons, revision proposals, and a replay of every tool call</sub></td>
<td align="center"><sub><b>Memory</b> — profile / strategies / stock dossiers / lessons, tabbed; edit or forget any single entry, and every change is logged</sub></td>
</tr>
</table>

## Architecture

```mermaid
flowchart TB
    subgraph Surfaces
        WEB["Web UI<br/>(FastAPI + htmx)"]
        TG["Telegram bot"]
        CLI["CLI / REPL"]
    end

    subgraph Agent["Agent core (LLM)"]
        CHAT["Chat agent<br/>research · draft_strategy · propose_order"]
        REVIEW["ReviewAgent<br/>analyzes soft-rule triggers"]
        REFLECT["Nightly Reflection<br/>lessons · re-arm · revisions"]
    end

    subgraph Engine["Deterministic engine (no LLM)"]
        SENTINEL["Sentinel<br/>evaluates YAML rules every hour"]
        BREAKER["Drawdown circuit breaker<br/>15% from peak → halt"]
        GATE["Risk gate<br/>caps · exposure · cash reserve"]
        EXEC["Executor<br/>the ONLY path to a broker"]
    end

    subgraph Brokers["Market access"]
        ALPACA["alpaca-py<br/>stocks"]
        MCP["Alpaca MCP server<br/>option chains + option orders"]
        YF["yfinance quotes"]
    end

    subgraph State["Local state"]
        YAML["Strategy YAML + versions"]
        MEM["Memory (markdown ×4 layers)"]
        DB["SQLite: journal · queue ·<br/>conversations · observations"]
    end

    WEB --> CHAT
    TG --> CHAT
    CLI --> CHAT
    CHAT -- "proposals (approval-gated)" --> DB
    SENTINEL --> BREAKER
    SENTINEL -- "hard rules" --> GATE
    SENTINEL -- "soft rules" --> REVIEW --> GATE
    GATE --> EXEC
    EXEC --> ALPACA
    EXEC -- "options" --> MCP
    SENTINEL --> YF
    SENTINEL --> YAML
    REFLECT --> MEM
    REFLECT -- "revisions" --> YAML
    EXEC --> DB
```

Three loops share one process:

1. **Conversation loop** (on demand) — you talk; the agent researches with live tools; anything touching money or strategy files becomes an approval-queue proposal.
2. **Sentinel loop** (every 60 minutes during market hours by default, configurable) — deterministic rule evaluation at zero LLM cost. Hard rules execute with no model in the path; soft rules wake a cheap ReviewAgent to research before deciding.
3. **Reflection loop** (nightly, after close) — a bounded agent session reviews the day, updates memory, re-arms burned triggers, and proposes strategy revisions.

Design documents live in [`docs/superpowers/specs/`](superpowers/specs/), implementation plans in [`docs/superpowers/plans/`](superpowers/plans/) — the project is built spec-first and the whole paper trail is in the repo.

## The Strategy System

A strategy is one YAML file: a **thesis** (prose — why this position exists) plus **rules** (machine-checkable expressions). This is the live NVDA strategy from the competition account, drafted entirely by the agent:

```yaml
name: NVDA short-term momentum swing (post-earnings breakout)
status: active
authorization: auto          # notify | confirm | auto
thesis: >
  Post-earnings momentum: Q2 EPS $2.22 beat, data-center +117% YoY,
  guidance above street. Long leg of a semis-vs-software pair against
  a CRM put hedge. Holding period 1-5 days.
position: {ticker: NVDA, target_weight: 6%}
rules:
  - {id: entry-momentum, type: hard,
     condition: "position_weight == 0 and price < 232",
     action: "buy $3000"}
  - {id: entry-call, type: hard,
     condition: "position_weight > 0 and position_weight < 0.06 and price < 232",
     action: "buy_call $1500 dte>=5 otm=3%"}
  - {id: take-profit, type: hard, condition: "price > 246", action: "sell all"}
  - {id: take-profit-options, type: hard, condition: "price > 246", action: "close_options"}
  - {id: stop-loss, type: hard, condition: "price < 217", action: "sell all"}
  - {id: stop-loss-options, type: hard, condition: "price < 217", action: "close_options"}
```

**Rule conditions** are evaluated by a whitelist-AST expression evaluator (no `eval`) over a small context: `price`, `position_qty`, `position_weight`, `avg_entry_price`, `pnl_pct`, `target_weight`.

**Actions** are a closed grammar:

| Action | Meaning |
|---|---|
| `buy $3000` / `buy to target_weight` | Notional stock buy |
| `sell all` / `sell 50%` / `sell $2000` | Stock exit |
| `buy_call $1500 dte>=10 otm=3%` | Buy call options: budget, min days-to-expiry, percent out-of-the-money (defaults `dte>=7`, `otm=2%`) |
| `buy_put $1500 dte>=5 otm=3%` | Buy puts — directional or as a hedge leg |
| `close_options` | Sell-to-close every option position on this underlying |

**Rule types**: `hard` rules execute deterministically (stop-losses cannot fail because a model or API is down); `soft` rules wake the ReviewAgent to research current conditions first. **One-shot semantics**: a fired rule burns to `triggered` and never silently re-arms — re-arming is an explicit act (yours, or the nightly reflection's).

Every change to a strategy file is versioned with its rationale. Strategy-parse validation enforces safety invariants at authoring time — e.g. option actions require `authorization: auto` + hard rules, and any strategy with option entries must carry `close_options` exit rules.

<p align="center">
  <img src="images/demo/strategy-detail.png" alt="One strategy: where the price sits, who decides when a rule fires, the rules as sentences with their state, the thesis, and versions" width="860">
</p>

## The Trading Loop

What happens when a rule fires, end to end:

1. **Sentinel** (deterministic, scheduled) fetches quotes for each active strategy's underlying, builds the evaluation context, and checks every armed rule. Option rules are skipped—left armed—outside US market hours, so a trigger can never burn into a venue rejection overnight.
2. **Dispatch by (rule type × authorization)**:
   - `auto` + hard → execute now.
   - `auto` + soft → the **ReviewAgent** (a cheap model with read-only research tools) analyzes the trigger and approves or skips it, with its reasoning attached.
   - `confirm` → queued under **Action needed** with the ReviewAgent's analysis attached; you approve on web/Telegram (inline buttons) or via a tokenized approve-by-link from the push notification.
   - `notify` → you get a notification; nothing else happens.
3. **Option actions** resolve a concrete contract at trigger time through the MCP server (see below); stock actions become notional orders.
4. **Risk gate** — deterministic checks no model can bypass: per-order value cap, resulting position weight cap, total options exposure cap, cash reserve, daily trade cap. Sells and closes are never blocked by value caps — reducing risk is always allowed.
5. **Executor** submits through the broker layer, polls the fill, and journals everything — order, decision, reasons, fill price, timestamps — into SQLite.
6. **Notification receipt** goes to every configured channel, including for autonomous executions ("it traded without me" is exactly when you want to hear about it).

<p align="center">
  <img src="images/demo/pending.png" alt="Action needed page: an NVDA order with its rule and the agent's analysis, and a stop change proposed by the nightly review, each with Approve and Reject" width="860">
</p>

## Options Trading via Alpaca's MCP Server

Options support is built on **[Alpaca's official MCP server](https://github.com/alpacahq/alpaca-mcp-server)** — the agent's option-chain queries and option orders speak MCP, while stock routing stays on `alpaca-py`:

```
sentinel rule "buy_call $1500 dte>=10 otm=3%" fires
   │
   ├─ McpOptionsBackend (persistent `uvx alpaca-mcp-server` subprocess, stdio)
   │     get_option_contracts  → expirations ≥ today+dte, calls only
   │     nearest expiry, strike closest to spot × 1.03
   │     get_option_latest_quote → ask price
   │     qty = floor($1500 / (ask × 100))
   │
   ├─ RiskGate.check_option    → premium ≤ per-order cap,
   │                             total option exposure ≤ 10% of equity,
   │                             cash reserve, shared daily trade cap
   │
   └─ place_option_order (MCP) → buy_to_open, market, day
         → journal, fill poll, notification receipt
```

Engineering details that matter for reliability:

- The MCP server runs as a **managed subprocess** — lazily spawned, watchdogged with a per-spawn ownership handle, one automatic respawn on transport failure, 30-second call timeouts, and clean teardown on exit and on settings-driven rebuilds. A hung MCP call cannot wedge the sentinel.
- **Deterministic contract selection** — the LLM never picks strikes freehand; it writes intent parameters (budget, DTE floor, OTM percent) and plain code resolves the contract.
- **Expiry safety sweep** — any held option with ≤ 1 day to expiry is closed automatically during market hours; positions never ride into exercise/assignment.
- **Honest failure** — a broker response that carries no order id is journaled as an *error* and notified, never mistaken for a fill. (This guard exists because we hit exactly that failure live — a pre-market submission — on competition day one, and the system now refuses to be silently wrong.)
- Scope is deliberately conservative in v1: **single-leg long options only** (buy calls/puts, sell-to-close). No naked writing, no multi-leg spreads. Hedging is expressed as buying puts on the opposite leg.

## The Autonomy Ladder

Autonomy in AllPath is **per-strategy, explicit, and graduated** — not a global switch:

| Tier | Trigger behavior | Who decides |
|---|---|---|
| `notify` | You get a push; nothing executes | You, out of band |
| `confirm` *(default)* | Queued under Action needed with agent analysis attached | You, one tap |
| `auto` + soft rule | ReviewAgent researches, then approves or skips | A cheap LLM, journaled |
| `auto` + hard rule | Executes immediately through the risk gate | Plain code |

Promoting a strategy to `auto` is guarded everywhere: proposal cards warn loudly, the nightly reflection is *frozen out* of changing authorization at all, and the web app asks for confirmation. The owner sets the tier in the web app, on the Desk or the strategy's page (*Alerts only*, *Ask me each time*, *Runs by itself*); no agent tool, approve link or Telegram command can. While the drawdown breaker is tripped, `auto` is refused. Once an account has a recorded paper regime (a running experiment), this control and the memory controls below are read-only. For fully unattended operation, two more layers back it up:

- **Drawdown circuit breaker** — account equity is peak-tracked every sentinel pass; a configurable drawdown from peak (default **15%**) trips once: every `auto` strategy is demoted to `confirm`, a high-priority alert goes to every channel, and a banner on the Account details page stays up until you review and run `allpath-trade breaker reset`. Demotion is asymmetric by design: **option exits still execute** after a trip — the breaker stops new risk, never risk reduction.
- **Experiment flag for self-revision** (`EXPERIMENT_AUTO_APPLY_REVISIONS`, default off) — lets the nightly reflection's own strategy revisions apply without human approval, turning the system into a genuinely self-evolving agent for bounded validation runs like the current competition week. Every safety check still applies (see [Safety Model](#safety-model)).

## Nightly Reflection & Self-Revision

After each trading day closes, a bounded agent session (12 tool calls, wall-clock deadline) receives a fenced briefing — the day's trades with fills, observations, current positions with price changes, every active strategy's thesis and rule states — and produces:

- **A written report** with a push-sized summary — one row per day on the Nightly reports page, with a full transcript replay of every tool call the session made.
- **Durable memory updates** — confirmed patterns and broken assumptions written to the same curated memory every other loop reads.
- **Trigger re-arms and strategy revisions** — when a one-shot rule burned that day, reflection decides whether to re-arm it at a re-justified level or rewrite it; when reality diverges from a thesis, it proposes a revision as a full diff with rationale.

Revisions flow through a single hardened applier — the only code path that writes a strategy file:

- **Byte-exact staleness check**: the file's current content must match what the proposal was diffed against, or approval is refused.
- **Version monotonicity** and id immutability.
- **The reflection freeze**: reflection revisions may touch thesis and rules only — never `authorization` (no self-promotion to `auto`), never `status`.
- In experiment mode the same checks run — auto-apply is auto-*approval*, not a bypass. A failed check leaves the proposal pending for human eyes.

## The Memory System

Memory is **curated markdown, not embeddings** — small enough to read, audited on every write:

| Layer | Contents | Cadence |
|---|---|---|
| `user_profile.md` | Risk tolerance, goals, decision habits | Slowly evolving. Paper reads and writes the shared file; shadow reads it too but writes its own `shadow/user_profile.md`, which paper never sees |
| `strategies/` | Per-strategy working notes and revision rationale | Per revision |
| `stocks/` | Per-ticker dossiers: behavior patterns, trade history, ticker-specific lessons | Compounds over time |
| `lessons.md` | Distilled cross-cutting insights from retrospectives | Nightly |

Around the layers:

- **Owner edits** — on the Memory page the owner can edit or forget one entry at a time. The new text goes through the same safety screening as the agent's, an entry that changed in the meantime is refused, and the change is logged.
- **Observations journal** — every sentinel trigger, execution, skip, breaker event, and reflection outcome is an append-only observation row; it's the raw feed reflection and consolidation read.
- **Nightly consolidation** — a dedicated pass (run on the strongest model tier, because a bad call here pollutes every later conversation) reads the day's conversations across web, Telegram, and terminal plus the observations journal, and decides what deserves to enter long-term memory. Per-layer size budgets force prioritization; every change lands in an audited `memory_log` diff.
- **Injection defense** — external content (search results, fetched pages) is fenced before it reaches memory-writing paths, and `MemoryStore.apply` guards against instruction smuggling inside memory updates.
- **Full-text session search** (SQLite FTS5) — the agent can search every past conversation and observation, per account.
- **Three model tiers** — `CHAT_MODEL` for conversation and drafting, `REVIEW_MODEL` (cheap) for the hourly sentinel analysis, `MEMORY_MODEL` (strong) for consolidation and reflection. Bring your own provider: Anthropic, OpenAI, or OpenRouter.

## Safety Model

One invariant everything else hangs off: **the LLM can never bypass your limits.**

```
LLM / YAML rules → OrderIntent / OptionIntent → RiskGate (plain code) → Broker SDK / MCP
                                                     │
                                               SQLite journal (full audit trail)
```

| Guarantee | Mechanism |
|---|---|
| Single path to any broker | `Executor.execute()` / `execute_option()` are the only submitting code paths; the LLM can only produce intents |
| Deterministic pre-trade checks | Order value cap, position weight cap, options exposure cap (10% of equity), cash reserve, daily trade cap — plain code, no model in the loop |
| Account-level kill switch | Drawdown circuit breaker: 15% from peak → all `auto` strategies demoted, alert on every channel, manual reset required |
| Risk reduction always allowed | Sells and option closes are exempt from value caps and (for closes) the daily cap — a stop-loss or safety sweep can never be blocked by a limit |
| Options never ride to expiry | DTE ≤ 1 sweep closes remaining option positions during market hours |
| Market-hours discipline | Option rules are skipped (left armed) while the venue is closed; a closed-market submission can't silently burn a one-shot trigger |
| Honest failure | A broker response without an order id journals an **error** and notifies — never a phantom "submitted" |
| No self-promotion | Reflection revisions are frozen out of `authorization`/`status`; only a human promotes a strategy to `auto` |
| Stale writes refused | Byte-exact base check on every revision approval; version numbers strictly increase |
| Fail-safe stop-losses | Hard rules execute without the LLM — immune to model/API outages |
| Simulated accounts only | Orders go to the built-in practice account or an Alpaca paper account. The risk gate refuses any order to a non-paper broker (`allow_live` is off and nothing in the app turns it on) |
| Local credentials | All keys live in a local gitignored `.env`; the web session cookie is `HttpOnly`/`SameSite=Lax`; state-changing routes are same-origin checked |

## Notifications

Every event reaches you on the channels you configure — with per-channel save-and-test so "configured" means *verified*:

| Channel | What it carries |
|---|---|
| **Email (SMTP)** | Full-body notifications: rule triggers, order receipts with fills, daily digest, complete nightly reflection report |
| **ntfy push** | Phone-banner-sized summaries of the same events — including a tokenized **approve-by-link** for pending confirmations |
| **Telegram** | Everything mirrored into your paired chat, with **inline Approve/Reject buttons** (row-bound, single-use nonce) on pending items and receipts for every execution |

Notification honesty is a design rule: autonomous executions send receipts too; shadow-account messages say "recorded — place it yourself" rather than pretending an order exists; every subject is prefixed `[Paper]` / `[Shadow]`; and a strategy-level `notify_email` toggle quiets a noisy strategy without ever silently changing what executes.

## Surfaces: Web, Telegram, CLI

**Web UI** (`allpath-trade serve`, FastAPI + htmx, no npm) — token-gated, light or dark with your system. The menu has five pages: Desk (account value, total return since a stated date and against the S&P 500, holdings, where prices sit against the rules, one stock's chart and rules, and a side column with Action needed and the agent), Timeline (everything that happened, newest first, one entry per order, with search, a ticker filter and a jump to a date), Strategies (+ a page per strategy with its rules, who decides, and version history), Agent (the chat, with image attachments — paste a brokerage screenshot and the agent reads the table back), Settings (keys write-only, model dropdowns from a cached OpenRouter catalog, notification save-and-test, Usage panel with real token costs). Linked from these: Action needed, Nightly reports (with transcript replay), Memory, and Account details (equity curve, recent trades, breaker banner). A first-run setup wizard collects keys so you never hand-edit `.env`.

**Telegram** — the same agent, same conversation, same memory as web chat, mirrored both ways; `/account` switches Paper/Shadow; approvals are inline buttons. Pair once with `/start <web token>` in a private chat.

**CLI** — `status`, `chat` (full REPL), `strategies`, `rearm`, `reviews list/approve/reject`, `breaker status/reset`, `memory show`, `check` (one sentinel pass), `serve`, `demo` (the web UI on sample data, no keys).

## Two Accounts: Paper & Shadow

Two always-on accounts run in parallel (a new install only needs the first; the second is optional) — separate strategies, memory, queues, reflection, and equity curves, one user profile that paper owns and shadow can read but not write (shadow keeps its own profile entries, which never reach paper):

| Account | What it is |
|---|---|
| **Paper** (shown as **Practice** when you use the built-in practice account) | Either the practice account built into the app (virtual cash, orders filled by the app at the latest Yahoo Finance quote, no sign-up), or an Alpaca paper account, where orders route to Alpaca's simulated execution. The Alpaca one was the competition account. |
| **Shadow** | A local ledger that mirrors your **real** brokerage. It holds no real credentials and never routes an order — decisions are *recorded*, and the notification tells you to place the trade yourself if you agree. Import positions by chat, screenshot, or CSV. |

The point is comparison: same market, same agent, two postures — the sandbox where failure is free versus the ledger that shadows what you actually hold. Every page and notification is unambiguous about which account you're looking at.

## The Live Autonomous Run

For the hackathon, the system runs a documented, reproducible experiment ([runbook](experiment-autonomous-run.md)):

- **Fresh $100k paper account**, zero human intervention after a single kickoff conversation.
- The agent **validated the operator's market theses against live data** — accepted one (semis/software rotation, redesigned as long-NVDA + CRM-put after finding the two were co-moving), *rejected* another with evidence (no META catalyst in the window + pending litigation) — then drafted a five-strategy portfolio: every strategy `auto`, every strategy carrying a stock and/or option leg with paired profit/stop exits.
- **Sentinel every 30 minutes; reflection every night** with revision auto-apply on — the agent re-arms its own spent triggers and amends its own strategies, inside the freeze and staleness guards.
- Safety rails live: risk gate on every order, 15% drawdown breaker armed, expiry sweep on, market-hours discipline enforced.
- Everything is journaled: every trade, every skip, every LLM decision, every nightly report with its full tool-call transcript — the audit trail *is* the demo.

Judging criteria mapping — P&L (live equity curve on the dashboard), technology (this document), creativity (a self-revising memory-bearing agent, not a signal bot), execution (the paper trail above).

## Project Structure

```
allpath_trade/
├── agent/          # LLM tool loop, chat/review/reflection tools, context assembly
├── broker/         # Broker abstraction, Alpaca adapter, MCP options backend, shadow ledger
├── data/           # Market data (yfinance, cached)
├── risk/           # Risk gate + drawdown circuit breaker
├── store/          # SQLite: journal, review queue, conversations, observations, app state
├── strategy/       # YAML model, action grammar, whitelist-AST evaluator, versioned store
├── web/            # FastAPI app: 7 pages, auth, account switcher, setup wizard
├── notify/         # Email, ntfy, Telegram dispatch + event builders
├── sentinel.py     # The monitoring pass: rules → dispatch → execute/queue/notify
├── reflect.py      # Nightly reflection session
├── execution.py    # Executor — the single trading entry point (stocks + options)
├── scheduler.py    # APScheduler wiring: sentinel ticks + after-close chain
├── demo.py         # `allpath-trade demo`: sample data, static broker, offline quotes
├── demo_chat.py    # scripted stand-in LLM for the demo's keyless chat
└── cli.py          # CLI: status, chat, serve, breaker, reviews, rearm, ...
```

## Roadmap

| Phase | Scope | Status |
|:---:|---|:---:|
| 1–4 | Execution foundation → strategy engine + sentinel → agent core → memory system | ✅ |
| 5–5.5 | Web UI, notifications (email/ntfy), setup wizard, UI polish | ✅ |
| 6–6.6 | Nightly reflection, Telegram channel, chat strategy proposals | ✅ |
| 7 | Shadow dual-active accounts | ✅ |
| 8 | **Autonomous operation** — auto tier hardening, drawdown circuit breaker, reflection revision auto-apply (experiment flag), broker socket timeouts | ✅ |
| 9 | **Options via Alpaca MCP server** — single-leg calls/puts, deterministic contract selection, option risk checks, expiry sweep, market-hours discipline | ✅ |
| Next | Multi-leg spreads, Greeks-aware selection, weekly/monthly report aggregation, holiday calendar, more brokers (IBKR via `ib_async`) | 🔜 |

## Development

```bash
uv run pytest                  # network-free unit suite
uv run pytest -m integration   # live integration tests (Alpaca paper keys required)
uv run ruff check allpath_trade   # lint the package (tests/ still has style findings)
./scripts/demo-smoke.sh        # start the keyless demo, load the chat, stop it
```

**Engineering conventions** — Python ≥ 3.11, synchronous core; monetary values are `Decimal`, never `float`; money-path modules ship with exhaustive unit tests; unit tests never touch the network (broker/data/MCP clients are injectable fakes); every feature is built spec-first with the design docs committed alongside the code.
