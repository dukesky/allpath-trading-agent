<div align="center">

# AllPath

**It watches your stocks all day and only bothers you when there's something to decide.**

A personal stock assistant that runs on your own computer. You talk to it, it writes the plan,<br>and when a rule fires it tells you why and asks what you want to do.

*Open source, self-hosted, simulated accounts only. Your keys and your data stay on your machine.*

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![arXiv](https://img.shields.io/badge/arXiv-2610.26662-b31b1b.svg)](https://arxiv.org/abs/2610.26662)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-261230.svg)](https://github.com/astral-sh/ruff)
[![CI](https://github.com/dukesky/allpath-trading-agent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/dukesky/allpath-trading-agent/actions/workflows/ci.yml)

[Try it](#try-it-in-one-command) ·
[What's new in V2](#whats-new-in-v2) ·
[Set it up](#set-it-up-for-real) ·
[Advanced setup](docs/advanced-setup.md) ·
[How it works](docs/how-it-works.md) ·
[Safety](#what-stops-it-from-doing-something-stupid) ·
[Paper](#paper) ·
[Blog](https://trading.all-path.com/blog) ·
[中文文档](README.zh-CN.md) ·
[**Website →**](https://trading.all-path.com)

</div>

---

<p align="center">
  <a href="https://trading.all-path.com/trading/film/allpath-intro-en.mp4"><img src="docs/images/demo/intro-film-en.jpg" alt="Watch the introduction film: a chat with the agent turns an idea about NVDA into a plan with a target, a buy price and a stop." width="880"></a>
</p>
<p align="center"><sub>Click to watch the introduction (54 seconds, sample data, simulated account).</sub></p>

## News

- **2026-12-25** AllPath is on [PyPI](https://pypi.org/project/allpath-trade/): one short command runs the demo, `uvx allpath-trade demo`.
- **2026-12-24** The agent asks instead of guessing which stock or account you mean, and each card says what approving would do at the current price. [Changelog](CHANGELOG.md)
- **2026-12-23** [Version 2.0.0](https://github.com/dukesky/allpath-trading-agent/releases/tag/v2.0.0): a new interface, a demo in one command, and an advisor that remembers why you bought. [What changed](#whats-new-in-v2)
- **2026-10** The AllPath paper was accepted to the AI4F workshop at ACM ICAIF 2026. [arXiv](https://arxiv.org/abs/2610.26662)

## Try it in one command

No account, no API key, nothing to clone. You need [uv](https://docs.astral.sh/uv/getting-started/installation/), a small tool that installs and runs the app.

```bash
uvx allpath-trade demo
```

It opens in your browser, already signed in, on a sample portfolio: a rule has just fired, an order is waiting for your decision, and last night's review wants to move a stop. Approve something, reject something, ask why. The demo runs in its own temporary folder on sample prices, and nothing reaches a broker. With no AI key in your shell, the chat answers a few suggested questions from a script.

<p align="center">
  <img src="docs/images/demo/desk-tour-en.gif" alt="NVDA falls through the buy level at 215 on the chart; an order card appears with the rule and the agent's reasons; the user presses Approve; the card says Filled and the fill shows up on the chart." width="880">
</p>
<p align="center"><sub>Recorded from this demo: sample data, simulated account.</sub></p>

<p align="center">
  <img src="docs/images/demo/desk.png" alt="The Desk: the menu and holdings on the left; in the middle the account's value, total return, performance against the S&P 500 and Nasdaq 100, holdings, and where prices sit against the rules; on the right an order waiting for Approve or Reject. Sample data." width="900">
</p>

## What it does

- **You talk, it writes the plan.** Tell it what you think about a stock, on the web or on Telegram. It looks up prices and news and drafts a strategy you can read: why you would own it, where to add, where to get out.
- **Plain code watches the price.** Rules are checked every hour while the market is open, or as often as you set. No AI model is involved, so watching costs nothing.
- **It comes to you when there is something to decide.** You get a card with the order, what triggered it, and what the agent thinks. Approve or Reject, on the web, in Telegram, or by a link you can switch on.
- **You choose how much it does alone.** Each strategy is set to `notify` (tell me), `confirm` (ask me, the default) or `auto` (place the simulated order and send me a receipt).
- **It reviews itself every night.** It checks the day against each plan, writes lessons to a memory you can open, read and correct, and proposes changes to its own strategies. By default those wait for your approval too.

It does not predict prices, and it does not promise returns.

## What's new in V2

Nearly everything you see is new. Underneath, plain code still checks the rules, every order still has to pass the risk check, and accounts are still simulated only.

| | V1 | V2 |
|---|---|---|
| Home page | Account figures and a list of strategies | The Desk: account, holdings, decisions and chat on one screen |
| Stock charts | None | Every stock, with the price levels from your rules |
| Getting started | Broker paper-account keys needed for simulated orders | Built-in practice account, no broker |
| Your own limits | Built-in safety limits only | Stock purchases are also checked against your written plan* |
| After you say no | The nightly review could propose the same change again | It waits at least 30 days, unless it has new facts* |
| How you did | Account value over time | Also total return, next to the S&P 500 and Nasdaq 100 |
| Who decides | Ask for a change in chat, then approve it | A setting on each strategy |
| Its memory | Read only | Correct or delete its notes |
| History | Nightly reports | Also a timeline you can search |

\* On for a new install that starts with the practice account. Otherwise, turn on *Your plan* and *Remember my answers*: see [Advisor features](docs/advanced-setup.md#advisor-features).

With pictures: [AllPath V2: What's New, and What Changed from V1](https://trading.all-path.com/blog/allpath-v2).

## Set it up for real

"For real" means your own strategies and your own AI model, still in a simulated account.

**What you need.**

- A Mac, Windows or Linux computer, and about ten minutes.
- [uv](https://docs.astral.sh/uv/getting-started/installation/), a small tool that installs and runs the app (one command on its website).
- One AI model key from [OpenRouter](https://openrouter.ai/keys), [Anthropic](https://console.anthropic.com/settings/keys) or [OpenAI](https://platform.openai.com/api-keys). You pay the provider for what you use, usually a few cents per conversation. Or run a free local model with Ollama or LM Studio.
- That is all. You do not need a broker account.

**Start it.** Open a terminal and run:

```bash
git clone https://github.com/dukesky/allpath-trading-agent.git
```

```bash
cd allpath-trading-agent
```

```bash
uv run allpath-trade start
```

The first run downloads what it needs, then opens the app in your browser, already signed in. Keep the terminal window open while you use it; press Ctrl-C there to stop.

**What you will see.**

1. **Connect an AI model.** Pick a provider, paste the key, press "Test it". You get a clear "Passed" or a sentence saying what is wrong.
2. **Choose an account.** The built-in practice account is ready at once: pick how much virtual cash to start with. (An Alpaca paper account is an optional upgrade you can add later in Settings.)
3. **Meet your advisor.** It asks seven short questions, one at a time: how long you are investing for, what you hope for, how big a loss you could sit through, the most one stock may take of your account, how much cash to keep, what you already own or follow, and how involved you want to be. Then it suggests a first short list and drafts a simple strategy for you to approve. You can skip the questions.

After that you land on the Desk: the menu and your stocks on the left, your practice account in the middle, and on the right two tabs, the things waiting for your decision (Action needed) and the conversation with your advisor (Agent). Choose a stock to see its chart and rules. A short "Finish setting up" list on the Desk covers the optional extras (messages on your phone, email alerts, tracking what you hold at your real broker) for whenever you want them.

To start it again later, run `uv run allpath-trade start` in the same folder. Your settings, strategies and practice account are kept in that folder.

To run it on a home server, with Docker, on your phone, or with an Alpaca paper account, see [Advanced setup](docs/advanced-setup.md).

## What stops it from doing something stupid

- **The agent you talk to cannot place an order on its own.** It proposes one and waits for your yes. On an `auto` strategy, the rule you approved is what places it; a model may be asked for a second look first, and all it can answer is go or skip.
- **Every order passes a risk check written in plain code**: order size, position size, cash reserve, trades per day. No model can bypass it.
- **Simulated accounts only.** Orders go to the built-in practice account or an Alpaca paper account. The risk check refuses any other broker.
- **A drawdown breaker.** If the account falls 15% from its peak, every `auto` strategy drops back to asking you first.
- **Only you can turn on `auto`.** You choose who decides next to a strategy's rules, and the app asks you to confirm before a strategy may run by itself. The agent cannot promote its own strategies.
- **Everything is written down.** Every trade, refusal and nightly review is kept in a local database and in files you can read.

The full list, with the mechanism behind each point, is in [How it works](docs/how-it-works.md#safety-model). It also covers the architecture, the strategy format, options, the Shadow account for tracking what you hold elsewhere, and [how AllPath compares with TradingAgents, Freqtrade, Ghostfolio and others](docs/how-it-works.md#why-not-x).

## From the blog

**[The Chips Fell. Here's What Our Trading Agent Did.](https://trading.all-path.com/blog/semis-slide-what-the-stops-did)**. From October 28 to November 20, 2026 the chip index fell 28% and NVDA fell 42%. The public paper account went in 99% invested, half of it in semiconductor swing trades, and finished down 11.2%, about what the S&P 500 lost. The post shows which stop rules fired and when, how much of the account was in cash afterwards, and two mistakes the exit rules did not cover. Paper trading, not financial advice.

## Paper

AllPath is described in **AllPath: Layered Verification for a Deployed, Self-Revising LLM Trading Agent under Human-Gated and Autonomous Regimes** (Tian Zhang, Meng Li), accepted to the 3rd Workshop on LLMs and Generative AI in Finance (AI4F) at ACM ICAIF 2026 (non-archival). arXiv: [2610.26662](https://arxiv.org/abs/2610.26662).

```bibtex
@misc{zhang2026allpath,
  title         = {AllPath: Layered Verification for a Deployed, Self-Revising LLM Trading Agent under Human-Gated and Autonomous Regimes},
  author        = {Zhang, Tian and Li, Meng},
  year          = {2026},
  eprint        = {2610.26662},
  archivePrefix = {arXiv},
  primaryClass  = {cs.AI},
  note          = {Accepted to the AI4F Workshop at ACM ICAIF 2026 (non-archival)}
}
```

## Contributing

Issues and pull requests are welcome. Setup, tests and ground rules are in [CONTRIBUTING.md](CONTRIBUTING.md); [good first issues](https://github.com/dukesky/allpath-trading-agent/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22) are labelled. Useful areas: more brokers' paper accounts, more data sources, and tests around the order path. To report a vulnerability, open an issue with minimal details and a way to contact you, and we will follow up privately.

## Disclaimer

This is self-hosted software provided under the MIT license, **not investment advice**. Trading — especially options trading — involves substantial risk of loss. You are solely responsible for your trading decisions, your credentials, and compliance with your broker's terms of service. AllPath runs on simulated accounts (the built-in practice account or an Alpaca paper account); what you do at your real broker is your own decision.

## License

This project is licensed under the [MIT License](LICENSE).
