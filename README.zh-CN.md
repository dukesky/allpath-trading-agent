<div align="center">

# AllPath

**它整天替你盯盘，只在需要你拿主意时才找你。**

一个跑在你自己电脑上的个人股票助手。你跟它聊，它把想法写成计划；<br>规则触发时，它告诉你为什么，再问你怎么办。

*开源、自部署、只用模拟账户。密钥和数据都留在你自己的机器上。*

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![arXiv](https://img.shields.io/badge/arXiv-2610.26662-b31b1b.svg)](https://arxiv.org/abs/2610.26662)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-261230.svg)](https://github.com/astral-sh/ruff)
[![CI](https://github.com/dukesky/allpath-trading-agent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/dukesky/allpath-trading-agent/actions/workflows/ci.yml)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](#参与贡献)

[试一试](#一条命令试一试) ·
[V2 更新](#v2-更新了什么) ·
[正式使用](#正式使用) ·
[进阶设置（英文）](docs/advanced-setup.md) ·
[工作原理](docs/how-it-works.zh-CN.md) ·
[安全](#它不会乱来的原因) ·
[论文](#论文) ·
[博客](https://trading.all-path.com/blog) ·
[English](README.md) ·
[**官网 →**](https://trading.all-path.com)

</div>

---

<p align="center">
  <a href="https://trading.all-path.com/trading/film/allpath-intro-zh.mp4"><img src="docs/images/demo/intro-film-zh.jpg" alt="观看介绍视频：跟 agent 聊一个关于 NVDA 的想法，得到一份有目标价、买入价和止损价的计划。" width="880"></a>
</p>
<p align="center"><sub>点击观看介绍视频（54 秒，示例数据，模拟账户）。</sub></p>

## 最新动态

- **2026-12-25** AllPath 上了 [PyPI](https://pypi.org/project/allpath-trade/)：一条短命令就能试用，`uvx allpath-trade demo`。
- **2026-12-24** 听不清你说的是哪只股票、哪个账户时，agent 会先问，不再猜；每张卡片都写明按现价批准会发生什么。[更新记录](CHANGELOG.md)
- **2026-12-23** [2.0.0 版](https://github.com/dukesky/allpath-trading-agent/releases/tag/v2.0.0)：全新界面、一条命令试用、会记得你为什么买的顾问。[改了什么](#v2-更新了什么)
- **2026-10** AllPath 论文被 ACM ICAIF 2026 的 AI4F workshop 接收。[arXiv](https://arxiv.org/abs/2610.26662)

## 一条命令试一试

不用注册账户，不用 API 密钥，也不用克隆仓库。只需要先装好 [uv](https://docs.astral.sh/uv/getting-started/installation/)：一个用来安装和运行本应用的小工具。

```bash
uvx allpath-trade demo
```

它会在浏览器里打开，并且已经登录好。里面是一个示例组合：一条规则刚刚触发，一笔订单在等你决定，昨晚的复盘还想调整一个止损。你可以批准、拒绝，也可以问它为什么。demo 跑在独立的临时目录里，用的是示例行情，不会有任何请求到达券商。如果终端里没有设置 AI 密钥，聊天会按预设脚本回答几条建议问题。应用界面是英文的。

<p align="center">
  <img src="docs/images/demo/desk-tour-zh.gif" alt="图上 NVDA 跌破 215 的买入线；出现一张订单卡片，写着规则和 agent 的理由；用户点 Approve；卡片显示已成交，成交点出现在图上。" width="880">
</p>
<p align="center"><sub>录自这个 demo：示例数据，模拟账户。</sub></p>

<p align="center">
  <img src="docs/images/demo/desk.png" alt="Desk 页面：左边是菜单和持仓列表；中间是账户净值、总收益、与标普 500 和纳斯达克 100 的走势对比、持仓，以及价格离各条规则有多远；右边是一笔等你点 Approve 或 Reject 的订单。示例数据。" width="900">
</p>

## 它能做什么

- **你说想法，它写计划。** 在网页或 Telegram 里说说你对一只股票的看法。它会查价格和新闻，起草一份你读得懂的策略：为什么持有、在哪里加仓、在哪里离场。
- **盯价格的是普通代码。** 开市期间每小时检查一次规则，也可以改得更密；不经过 AI 模型，所以盯盘不花钱。
- **需要你拿主意时才来找你。** 你会收到一张卡片：什么订单、什么触发了它、agent 怎么看。在网页或 Telegram 里点 Approve 或 Reject，也可以打开“链接批准”功能。
- **它能自己做多少，由你定。** 每条策略可以设成 `notify`（只通知）、`confirm`（先问我，默认）或 `auto`（直接下模拟单，再发回执）。
- **每晚自己复盘。** 它对照每份计划检查当天发生的事，把经验写进你能打开看、也能改的记忆，并提议修改自己的策略。默认情况下，这些修改同样要等你批准。

它不预测股价，也不承诺收益。

## V2 更新了什么

你看得到的部分几乎都是新的。底层没变：盯规则的仍是普通代码，每笔订单仍要过风控检查，账户仍然只用模拟的。

| | V1 | V2 |
|---|---|---|
| 首页 | 账户数字和策略列表 | Desk：账户、持仓、待决定的事和聊天都在一屏 |
| 个股走势图 | 没有 | 每只股票都有，图上标着你规则里的价位 |
| 开始使用 | 要先有券商模拟账户的密钥，才能下模拟单 | 自带练习账户，不需要券商 |
| 你自己定的限制 | 只有内置的安全上限 | 买入股票时，还会对照你写下的计划检查* |
| 你拒绝之后 | 夜间复盘可能再提同样的修改 | 至少等 30 天，除非有新的事实* |
| 收益表现 | 账户净值走势 | 另有总收益，并与标普 500 和纳斯达克 100 对比 |
| 由谁决定 | 在聊天里提出修改，再批准 | 每条策略上直接设置 |
| 它的记忆 | 只能看 | 它记下的笔记可以改、可以删 |
| 历史记录 | 每晚的报告 | 另有可以搜索的时间线 |

\* 新安装并选择练习账户时默认开启；其他情况需要手动打开 *Your plan* 和 *Remember my answers*，见 [Advisor features](docs/advanced-setup.md#advisor-features)。

带图的介绍（英文）：[AllPath V2: What's New, and What Changed from V1](https://trading.all-path.com/blog/allpath-v2)。

## 正式使用

这里的“正式”是指用你自己的策略和自己的 AI 模型，账户仍然是模拟的。

**你需要准备什么。**

- 一台 Mac、Windows 或 Linux 电脑，大约十分钟。
- [uv](https://docs.astral.sh/uv/getting-started/installation/)：一个用来安装和运行本应用的小工具（官网上一条命令就能装好）。
- 一个 AI 模型的密钥，来自 [OpenRouter](https://openrouter.ai/keys)、[Anthropic](https://console.anthropic.com/settings/keys) 或 [OpenAI](https://platform.openai.com/api-keys)。按用量付费给模型服务商，一次对话通常只要几美分。也可以用 Ollama 或 LM Studio 在本机跑免费的本地模型。
- 就这些。不需要券商账户。

**启动。** 打开终端，依次运行：

```bash
git clone https://github.com/dukesky/allpath-trading-agent.git
```

```bash
cd allpath-trading-agent
```

```bash
uv run allpath-trade start
```

第一次运行会先下载需要的依赖，然后在浏览器里打开应用，并且已经帮你登录好。使用期间请保持这个终端窗口开着；要停止时在终端里按 Ctrl-C。

**你会看到什么。**

1. **连接 AI 模型（AI model）。** 选一个服务商，粘贴密钥，点 "Test it"。结果要么是清楚的 "Passed"，要么是一句话告诉你哪里不对。
2. **选择账户（Account）。** 内置的练习账户（practice account）马上就能用：选好起始的虚拟资金即可。（Alpaca 模拟盘账户是可选的升级，以后可以在 Settings 里再加。）
3. **认识你的顾问（Your advisor）。** 它会一次问一个、共七个简短的问题：你打算投资多久、希望这笔钱为你做什么、能承受多大的下跌、单只股票最多占多少、留多少现金、你已经持有或关注什么、你想参与到什么程度。然后它会给出一份简短的关注名单，并起草一条简单的策略等你批准。这些问题可以跳过。

之后你会来到 Desk：左边是菜单和你的股票，中间是你的练习账户，右边有两个标签页：等你决定的事项（Action needed）和与顾问的对话（Agent）。点一只股票，就能看到它的图表和规则。Desk 上还有一份简短的 "Finish setting up" 清单，列出可选的附加功能（手机消息、邮件提醒、记录你在真实券商那里的持仓），什么时候想弄都可以。

以后要再次启动，在同一个文件夹里运行 `uv run allpath-trade start` 即可。你的设置、策略和练习账户都保存在这个文件夹里。

想把它跑在家里的服务器上、用 Docker、从手机访问，或者接入 Alpaca 模拟盘账户：见[进阶设置](docs/advanced-setup.md)（英文）。

## 它不会乱来的原因

- **跟你聊天的 agent 不能自己下单。** 它只能提议，然后等你点头。在 `auto` 策略上，下单的是你批准过的那条规则；有的规则会先让模型再看一眼，它只能回答“执行”或“跳过”。
- **每笔订单都要过一道用普通代码写的风控检查**：单笔金额、单股仓位、现金储备、每日交易次数。任何模型都绕不过去。
- **只用模拟账户。** 订单只会发往内置的练习账户或 Alpaca 模拟盘账户，风控检查会拒绝其他任何券商。
- **回撤熔断。** 账户从最高点下跌 15% 时，所有 `auto` 策略都会退回到先问你。
- **只有你能打开 `auto`。** 由谁决定，在策略的规则旁边选；让策略自己执行之前，应用会先请你确认。agent 不能提升自己的权限。
- **全部有记录。** 每笔交易、每次拒绝、每晚的复盘，都存在本地数据库和你能直接读的文件里。

更多细节见[工作原理](docs/how-it-works.zh-CN.md)：架构、策略格式、安全机制、双账户，以及[和 TradingAgents、Freqtrade、Ghostfolio 等项目的区别](docs/how-it-works.zh-CN.md#为什么不用-x)。

## 博客

**[芯片股大跌，我们的交易 Agent 做了什么](https://trading.all-path.com/blog/semis-slide-what-the-stops-did)**（英文）。2026 年 10 月 28 日到 11 月 20 日，费城半导体指数下跌 28%，NVDA 下跌 42%。公开的模拟账户在起点时仓位 99%，其中一半是半导体波段交易，期间下跌 11.2%，和标普 500 的跌幅差不多。文章列出了哪些止损规则在什么时候触发、之后账户有多少现金，以及退出规则没有覆盖到的两个错误。模拟交易，不构成投资建议。

## 论文

AllPath 的论文 **AllPath: Layered Verification for a Deployed, Self-Revising LLM Trading Agent under Human-Gated and Autonomous Regimes**（Tian Zhang, Meng Li）已被 ACM ICAIF 2026 的第三届 LLMs and Generative AI in Finance（AI4F）workshop 录用（non-archival）。arXiv：[2610.26662](https://arxiv.org/abs/2610.26662)。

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

## 参与贡献

欢迎提 issue 和 pull request，新手可以从 [good first issues](https://github.com/dukesky/allpath-trading-agent/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22) 开始。环境搭建、测试命令和基本规则见 [CONTRIBUTING.md](CONTRIBUTING.md)。需要帮助的方向：接入更多券商的模拟账户、更多数据源、下单路径的测试。如需报告安全漏洞，请开一个只含最小细节和联系方式的 issue，我们会私下跟进。

## 免责声明

本项目是以 MIT 协议发布的自部署软件，**不构成投资建议**。交易存在重大亏损风险。你需对自己的交易决策、密钥保管及券商服务条款的合规性承担全部责任。AllPath 只在模拟账户上运行（内置的练习账户或 Alpaca 模拟盘账户）；你在真实券商那里怎么操作，由你自己决定。

## 协议

本项目以 [MIT License](LICENSE) 发布。
