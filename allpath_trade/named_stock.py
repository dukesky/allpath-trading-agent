"""Which stock did the owner mean?

On 2026-12-22 the owner wrote "the first add can go up to 150, then 140 and
lower" about MRVL. The message reached the other account's chat, whose agent
could not see that talk, assumed NVDA and drafted a buy plan for it; approved
a day later, it asked to buy. Nothing on the way said it was a guess.

So this is checked by code. In chat, `draft_strategy` and `propose_order` are
refused unless the owner named the stock, or is plainly answering a message
about it. The agent then has to ask. A needless question costs one reply; its
own question names the stock, so the owner's "yes" passes the check.

Only text already stored in this account's conversation is read. Nothing from
the other account's chat is ever looked at here."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

# Names people write instead of the symbol. Not a gate on what can be traded:
# a company missing here only means the agent asks once.
ALIASES: dict[str, tuple[str, ...]] = {
    "AAPL": ("apple", "苹果"), "ABNB": ("airbnb", "爱彼迎"), "ADBE": ("adobe",),
    "AMD": ("超威",), "AMZN": ("amazon", "亚马逊"), "ARM": (),
    "ASML": ("阿斯麦",), "AVGO": ("broadcom", "博通"), "BA": ("boeing", "波音"),
    "BABA": ("alibaba", "阿里"), "BAC": ("bank of america", "美国银行"),
    "BRK.B": ("berkshire", "伯克希尔"), "COIN": ("coinbase",),
    "COST": ("costco", "好市多", "开市客"), "CRDO": ("credo",),
    "CRM": ("salesforce",), "CRWD": ("crowdstrike",), "DELL": ("戴尔",),
    "F": ("ford", "福特"), "GM": ("general motors", "通用汽车"), "T": ("at&t",),
    "DIS": ("disney", "迪士尼"), "FIG": ("figma",),
    "GOOG": ("google", "alphabet", "谷歌"), "GOOGL": ("google", "alphabet", "谷歌"),
    "HOOD": ("robinhood",), "IBM": (), "INTC": ("intel", "英特尔"),
    "JPM": ("jpmorgan", "jp morgan", "摩根大通"), "KO": ("coca-cola", "coca cola", "可口可乐"),
    "LLY": ("eli lilly", "礼来"), "MCD": ("mcdonald's", "mcdonalds", "麦当劳"),
    "META": ("facebook", "脸书"), "MRVL": ("marvell", "marvel", "迈威尔", "美满电子"),
    "MSFT": ("microsoft", "微软"), "MU": ("micron", "美光"), "NFLX": ("netflix", "奈飞", "网飞"),
    "NKE": ("nike", "耐克"), "NVDA": ("nvidia", "英伟达", "辉达"), "ORCL": ("oracle", "甲骨文"),
    "PLTR": ("palantir",), "PYPL": ("paypal", "贝宝"), "QCOM": ("qualcomm", "高通"),
    "RDDT": ("reddit",), "SBUX": ("starbucks", "星巴克"), "SHOP": ("shopify",),
    "SMCI": ("supermicro", "super micro", "超微电脑"), "SNOW": ("snowflake",),
    "TSLA": ("tesla", "特斯拉"), "TSM": ("tsmc", "台积电"), "UBER": ("优步",),
    "V": ("visa",), "WMT": ("walmart", "沃尔玛"), "XOM": ("exxon", "埃克森"),
}

# Symbols that are also everyday words: they count only in capitals or as $ON.
_WORDS = frozenset(re.findall(r"[A-Z]+", """
    ALL AN ANY ARE ARM AS AT BE BIG BY CAN CAR COIN COST DAY DO EAT FAST FIG FOR FUN GO GOLD
    GOOD HAS HE HOOD IT KEY LOW MA MAIN NEXT NICE NOW OLD ON ONE OPEN OR OUT PLAY REAL RUN
    SAFE SEE SHOP SNOW SO SPOT TEAM TELL TRUE TWO UP VERY WELL"""))

# The owner leaves the choice of stock to the agent.
_AGENT_PICKS = re.compile(
    r"\b(?:pick|choose|suggest|recommend|find)\b.{0,24}\b"
    r"(?:stocks?|compan(?:y|ies)|names?|tickers?|ones?|something|ideas?)\b"
    r"|\b(?:which|what|any|all|each|every)\s+(?:of\s+)?(?:my\s+)?"
    r"(?:stocks?|holdings?|positions?|strateg(?:y|ies)|tickers?|compan(?:y|ies))\b"
    r"|\b(?:trade|stock)\s+ideas?\b"
    r"|(?:帮我|给我|替我|你来|你)[^，。,.]{0,6}(?:选|挑)|推荐|哪[些只支几]"
    r"|(?:所有|全部|每个|每只|每支)的?(?:股票|持仓|策略)", re.IGNORECASE)

_ANSWER_WINDOW = timedelta(hours=24)
_RECENT_MESSAGES = 3
_DESK = re.compile(r"\[Desk context: [^\]]*\]")
_OWNER_MARKS = ("Owner's message:\n", "My answer:\n")
# Text other people wrote (agent/tools.py fence_external). Never the owner's.
_FENCED = re.compile(r"<external-content>.*?(?:</external-content>|\Z)", re.DOTALL)
# An amount, including one spoken in Chinese ("一百五").
_NUMBER = re.compile(r"\d|[百千万]|[一二两三四五六七八九十]{2,}")


_CJK = re.compile(r"[\u4e00-\u9fff]")


def _pattern(ticker: str, loose: bool = False) -> re.Pattern[str]:
    symbol = re.escape(ticker).replace(r"\.", "[. -]?")
    # In a Chinese sentence a lower-case "hood" is the symbol, not the word.
    exact = len(ticker) <= 2 or (ticker in _WORDS and not loose)
    if ticker in ("A", "I"):  # only ever words unless written $A
        return re.compile(rf"\${ticker}(?![A-Za-z0-9])")
    parts = [rf"(?:\$(?i:{symbol})|{symbol if exact else f'(?i:{symbol})'})(?![A-Za-z0-9])"]
    for name in ALIASES.get(ticker, ()):
        body = re.escape(name)
        parts.append(rf"(?i:{body})(?![A-Za-z0-9])" if name.isascii() else body)
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(parts) + ")")


def count(text: str, ticker: str) -> int:
    """How often `text` names `ticker`, by symbol or by company name."""
    text = text or ""
    return len(_pattern(ticker.upper(), bool(_CJK.search(text))).findall(text))


def named(text: str, tickers: Iterable[str]) -> set[str]:
    return {t for t in tickers if count(text, t)}


def _mark_at(content: str, mark: str) -> int:
    """Where the app's own `mark` stands, ignoring copies inside fenced text."""
    fenced = [m.span() for m in _FENCED.finditer(content)]
    return next((m.start() for m in re.finditer(re.escape(mark), content)
                 if not any(a <= m.start() < b for a, b in fenced)), -1)


def owner_words(message: dict[str, Any]) -> tuple[str, str]:
    """`(what the owner typed, what the app put around it)`. The second part
    is the Desk selection, or the card or brief they replied to."""
    content = message.get("content")
    content = content if isinstance(content, str) else ""
    if message.get("not_plain"):
        return "", ""  # forwarded or quoted on Telegram: not their own words
    if content.lstrip().startswith("["):
        for mark in _OWNER_MARKS:
            at = _mark_at(content, mark)
            if at >= 0:
                own = _FENCED.sub("", content[at + len(mark):])
                return own.strip(), content[:at]
    desk = " ".join(_DESK.findall(content))
    own = message.get("display")
    if not isinstance(own, str):
        own = _FENCED.sub("", _DESK.sub("", content))
    return own.strip(), desk


def _is_owner(message: dict[str, Any]) -> bool:
    return message.get("role") == "user" and message.get("kind") != "system_note"


def _main_subject(text: str, ticker: str, known: set[str]) -> bool:
    """Is `text` mostly about `ticker`? More mentions than any other stock."""
    mine = count(text, ticker)
    same = set(ALIASES.get(ticker, ()))  # GOOG and GOOGL are one company
    return mine > 0 and all(
        mine > count(text, t) for t in known
        if t != ticker and not (same and same == set(ALIASES.get(t, ()))))


def is_clear(turns: list[tuple[str, dict]], ticker: str, known: Iterable[str],
             now: datetime | None = None) -> bool:
    """Did the owner say, or plainly mean, `ticker`? `turns` is this
    conversation's `(iso time, message)`, oldest first."""
    ticker = ticker.upper()
    known_set = {t.upper() for t in known} | set(ALIASES) | {ticker}
    now = now or datetime.now(UTC)
    owner_at = [i for i, (_ts, m) in enumerate(turns) if _is_owner(m)]
    if not owner_at:
        return False
    current = owner_at[-1]
    text, around = owner_words(turns[current][1])
    if count(text, ticker) or _AGENT_PICKS.search(text):
        return True
    if named(text, known_set):
        return False  # they named another stock
    if _main_subject(around, ticker, known_set):
        return True

    def recent(i: int) -> bool:
        try:
            then = datetime.fromisoformat(turns[i][0])
        except ValueError:
            return False
        return now - (then if then.tzinfo else then.replace(tzinfo=UTC)) <= _ANSWER_WINDOW

    # What the agent had just said when they wrote this.
    before = owner_at[-2] if len(owner_at) > 1 else -1
    said = "\n".join(
        str(m.get("content") or "") for i, (_ts, m) in enumerate(turns)
        if before < i < current and m.get("role") == "assistant" and recent(i))
    if _main_subject(said, ticker, known_set):
        return True
    if not _NUMBER.search(text) and count(said, ticker):
        return True  # "ok, do that", with no number that could belong elsewhere
    # Still on the stock of their last few messages.
    for i in reversed(owner_at[-1 - _RECENT_MESSAGES:-1]):
        if not recent(i):
            break
        own, frame = owner_words(turns[i][1])
        names = named(own, known_set) or (
            named(frame, known_set) if frame.startswith("[Desk") else set())
        if names:
            return ticker in names
    return False


class StockCheck:
    """One account's chat: may the agent act on `ticker`, and what did the
    owner write? Built by web/chat_service.py."""

    def __init__(self, turns: Callable[[], list[tuple[str, dict]]],
                 known: Callable[[], Iterable[str]], account: str,
                 skip: Callable[[], bool] | None = None) -> None:
        self._turns = turns
        self._known = known
        self.account = account
        self._skip = skip

    def refusal(self, ticker: str) -> str:
        """"" when the stock is clear, else what the tool answers."""
        if self._skip is not None and self._skip():
            return ""
        if is_clear(self._turns(), ticker, self._known()):
            return ""
        ticker = ticker.upper()
        return (f"not done: the owner did not say which stock, so {ticker} would be a guess. "
                "Nothing was drafted or proposed. Stop here and ask them in one short "
                f"question, naming the stock and the account, for example: \"Do you mean "
                f"{ticker}, in your {self.account.capitalize()} account?\" Do not try another "
                "stock instead, and do not write a guessed stock to memory. Call this tool "
                "again only after they answer.")

    def asked(self) -> str:
        """The owner's own words behind this turn, shortened, or ""."""
        said = [" ".join(owner_words(m)[0].split()) for _ts, m in self._turns() if _is_owner(m)]
        text = said[-1] if said else ""
        if len(said) > 1 and said[-2] and len(text) <= 12:
            text = f"{said[-2][:180]} … {text}"  # a bare "yes" says little by itself
        return text if len(text) <= 200 else text[:199].rstrip() + "…"


WHICH_STOCK_NOTE = """\

## Which stock, which account
The owner talks to you about many stocks, and has a second account whose chat
you cannot see. When a message gives a price, a size or a decision without
naming a stock, and it does not plainly answer your last message, ask which
stock they mean and whether it is for this account. Never fill it in yourself,
in a draft, an order, a recorded view or memory. When you do draft or propose
something, start your reply by saying which stock and account you understood.
"""
