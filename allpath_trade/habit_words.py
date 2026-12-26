"""Every sentence HABITS shows the owner, built in code, English and Chinese.

One place on purpose: the same moment must read the same on a card, in the
brief, in the weekly review and on the page. A sentence says what happened
and with which number; what the owner can do about it stands beside it. No
verdict on the person, nothing about what a trade earned."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import Any

from allpath_trade import i18n
from allpath_trade.habits import KEPT, SLIPPED, Count
from allpath_trade.market_hours import ET

# (what to stop, what to do instead). Which one is shown follows the
# direction the owner chose; before they choose, the first.
NAMES = {
    "chase": ("Buying after a jump", "Letting a jump settle before buying"),
    "average_down": ("Buying more below your cost outside your rules",
                     "Buying more below your cost only when a rule says so"),
    "no_plan": ("Buying without a strategy", "Buying with a strategy in place"),
    "skip_stop": ("Passing over your own stops", "Acting on your own stops"),
    "quick_rebuy": ("Buying back soon after a stop", "Waiting after a stop sold"),
    "sell_early": ("Selling before your target price", "Holding to your target price"),
}
# What code looks at, for the page and the chat tool (English, like both).
ABOUT = {
    "chase": "Looks at each stock you buy. A slip is a price 5% or more above the previous close.",
    "average_down": "Looks at buys of a stock that trades below your average cost. A slip is a "
                    "buy that none of your strategy's buy rules called for at that price.",
    "no_plan": "Looks at each stock you buy. A slip is a buy with no active strategy for the "
               "stock at that moment.",
    "skip_stop": "Looks at each time a stop rule asks you. A slip is a stop you rejected.",
    "quick_rebuy": "Looks at the first buy of a stock within 30 days after a stop sold it. A "
                   "slip is a buy within 5 days.",
    "sell_early": "Looks at sales at a gain of a stock whose strategy has a take-profit price. "
                  "A slip is a sale below that price that no sell rule called for.",
}


def name(code: str, direction: str = "break", lang: str = "en") -> str:
    return i18n.tr(lang, NAMES[code][1 if direction == "build" else 0])


def money(value: Any) -> str:
    from allpath_trade.compact_cards import money as show

    return show(value)


def day(value: Any, lang: str = "en") -> str:
    """`Nov 3` / `11月3日`, in New York's calendar."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value) if "T" in value else date.fromisoformat(value)
    if isinstance(value, datetime):
        value = value.astimezone(ET).date()
    return f"{value.month}月{value.day}日" if lang == "zh" else f"{value:%b} {value.day}"


def when(event: dict, lang: str = "en") -> str:
    """The date said with a moment. A trade the owner reported without a
    known day is dated by the report, and says so."""
    label = day(event["ts"], lang)
    if not event["facts"].get("reported"):
        return label
    return i18n.tr(lang, "reported {day}", day=label)


def cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _move(facts: dict, lang: str) -> str:
    """`6.0% above the previous close of $100.00`."""
    pct, close = str(facts.get("move_pct", "")), money(facts.get("close"))
    if pct.startswith("-"):
        return i18n.tr(lang, "{pct}% below the previous close of {close}", pct=pct[1:],
                       close=close)
    if pct in ("0", ""):
        return i18n.tr(lang, "about the previous close of {close}", close=close)
    return i18n.tr(lang, "{pct}% above the previous close of {close}", pct=pct, close=close)


def _days_ago(facts: dict, lang: str) -> tuple[str, str]:
    """`(after the stop, before now)`."""
    n = int(facts.get("days", 0))
    if n == 0:
        return i18n.tr(lang, "on the day"), i18n.tr(lang, "earlier today")
    if n == 1:
        return i18n.tr(lang, "1 day after"), i18n.tr(lang, "1 day ago")
    return i18n.tr(lang, "{n} days after", n=n), i18n.tr(lang, "{n} days ago", n=n)


def _at(price: str, lang: str) -> str:
    if not price:
        return ""
    return f"（价格 {price}）" if lang == "zh" else f" at {price}"


def happened(event: dict, lang: str = "en") -> str:
    """One past moment as a sentence. `event`: habit, ticker, outcome, facts."""
    f, code, slip = event["facts"], event["habit"], event["outcome"] == SLIPPED
    t = lambda _s, **kw: i18n.tr(lang, _s, ticker=event["ticker"], **kw)
    price = money(f["price"]) if f.get("price") else ""
    if code == "chase":
        return t("You bought {ticker} at {price}, {move}.", price=price, move=_move(f, lang))
    if code == "average_down":
        avg = money(f["avg"])
        if not slip:
            return t("You bought more {ticker} at {price}, below your average cost of {avg}, "
                     "and a buy rule of {strategy} called for it.", price=price, avg=avg,
                     strategy=f.get("strategy", ""))
        if f.get("strategy"):
            return t("You bought more {ticker} at {price}, below your average cost of {avg}. "
                     "No buy rule of {strategy} called for it at that price.", price=price,
                     avg=avg, strategy=f["strategy"])
        return t("You bought more {ticker} at {price}, below your average cost of {avg}, with "
                 "no active strategy for it.", price=price, avg=avg)
    if code == "no_plan":
        at = _at(price, lang)
        return (t("You bought {ticker}{at} with no active strategy for it.", at=at) if slip else
                t("You bought {ticker}{at} with {strategy} covering it.", at=at,
                  strategy=f.get("strategy", "")))
    if code == "skip_stop":
        from allpath_trade.compact_cards import plain_condition

        rule = plain_condition(f.get("condition", ""), lang)
        if not slip:
            return t("Your stop on {ticker} fired ({rule}) and you acted on it.", rule=rule)
        return t("Your stop on {ticker} fired ({rule}) and you rejected it.", rule=rule)
    if code == "quick_rebuy":
        at = _at(price, lang)
        return t("You bought {ticker} back{at}, {after} your stop sold it.", at=at,
                 after=_days_ago(f, lang)[0])
    target = money(f["target"])
    if slip:
        return t("You sold {ticker} at {price}, below your take-profit price of {target}. No "
                 "sell rule of {strategy} called for it.", price=price, target=target,
                 strategy=f.get("strategy", ""))
    if f.get("by_rule"):
        return t("You sold {ticker} at {price}, and a sell rule of {strategy} called for it.",
                 price=price, strategy=f.get("strategy", ""))
    return t("You sold {ticker} at {price}, at or above your take-profit price of {target}.",
             price=price, target=target)


def now_is(note: dict, lang: str = "en") -> str:
    """The same moment before it is decided."""
    f, code, slip = note["facts"], note["habit"], note["outcome"] == SLIPPED
    t = lambda _s, **kw: i18n.tr(lang, _s, ticker=note["ticker"], **kw)
    price = money(f["price"]) if f.get("price") else ""
    if code == "chase":
        return t("{ticker} is at {price}, {move}.", price=price, move=_move(f, lang))
    if code == "average_down":
        avg = money(f["avg"])
        if not slip:
            return t("{ticker} is at {price}, below your average cost of {avg}, and a buy rule "
                     "of {strategy} calls for it.", price=price, avg=avg,
                     strategy=f.get("strategy", ""))
        if f.get("strategy"):
            return t("{ticker} is at {price}, below your average cost of {avg}, and no buy rule "
                     "of {strategy} calls for it.", price=price, avg=avg, strategy=f["strategy"])
        return t("{ticker} is at {price}, below your average cost of {avg}, and has no active "
                 "strategy.", price=price, avg=avg)
    if code == "no_plan":
        return (t("{ticker} has no active strategy.") if slip else
                t("{strategy} covers {ticker}.", strategy=f.get("strategy", "")))
    if code == "skip_stop":
        from allpath_trade.compact_cards import plain_condition

        return t("Your stop on {ticker} fired ({rule}) and waits for your answer.",
                 rule=plain_condition(f.get("condition", ""), lang))
    if code == "quick_rebuy":
        return t("Your stop sold {ticker} {ago}.", ago=_days_ago(f, lang)[1])
    target = money(f["target"])
    if slip:
        return t("{ticker} is at {price}, below your take-profit price of {target}, and no sell "
                 "rule of {strategy} calls for a sale.", price=price, target=target,
                 strategy=f.get("strategy", ""))
    if f.get("by_rule"):
        return t("{ticker} is at {price}, and a sell rule of {strategy} calls for a sale.",
                 price=price, strategy=f.get("strategy", ""))
    return t("{ticker} is at {price}, at or above your take-profit price of {target}.",
             price=price, target=target)


def _join(parts: Iterable[str], lang: str) -> str:
    return ("" if lang == "zh" else " ").join(p for p in parts if p)


def reminder(note: dict, lang: str = "en", *, decide: bool = True) -> str:
    """The line before a trade (`habit_watch.note_for`). `decide` False: the
    text around it already says the decision is theirs."""
    t = lambda _s, **kw: i18n.tr(lang, _s, **kw)
    title = name(note["habit"], note["direction"], lang)
    if note["outcome"] == KEPT:
        return _join([t("The habit you are working on ({name}):", name=title),
                      now_is(note, lang), t("This fits what you set out to do.")], lang)
    last = note.get("last")
    return _join([
        t("The habit you are working on ({name}):", name=title), now_is(note, lang),
        t("Last time, {day}: {what}", day=when(last, lang), what=happened(last, lang))
        if last else "",
        t("In your words: “{words}”.", words=note["own_words"].rstrip(" .。")) if note.get("own_words") else "",
        t("It is your decision.") if decide else ""], lang)


def times(n: Count, direction: str, lang: str = "en") -> str:
    """`2 of 5`: slips when dropping a habit, times it was done when building
    one."""
    return i18n.tr(lang, "{n} of {total}", n=n.kept if direction == "build" else n.slipped,
                   total=n.total)


def progress(p: dict, lang: str = "en") -> str:
    """Four weeks against the four before, by count."""
    t = lambda _s, **kw: i18n.tr(lang, _s, **kw)
    direction = p["focus"]["direction"]
    last, before = p["last"], p["before"]
    if not last.total and not before.total:
        return t("No such moment in the last eight weeks.")
    none = t("no such moment")
    head = t("Times you did it: {a} in the last four weeks, {b} in the four weeks before."
             if direction == "build" else
             "Slips: {a} in the last four weeks, {b} in the four weeks before.",
             a=times(last, direction, lang) if last.total else none,
             b=times(before, direction, lang) if before.total else none)
    tail = {"few": "Too few to tell yet.",
            "less": "You slipped less often than before.",
            "more": "You slipped more often than before.",
            "same": "About as often as before."}[p["compare"]]
    return _join([head, t(tail)], lang)


def settled(p: dict, lang: str = "en") -> str:
    """The offer to choose another one."""
    return i18n.tr(lang, "{n} moments in the last four weeks and no slip. You can keep going, or "
                         "choose another habit on the Habits page.", n=p["last"].total)


def suggestion(s: dict, lang: str = "en") -> str:
    """At most one, with the last two occurrences."""
    t = lambda _s, **kw: i18n.tr(lang, _s, **kw)
    shown = _join([t("{day}: {what}", day=cap(when(e, lang)), what=happened(e, lang))
                   for e in reversed(s["slips"][:2])], lang)
    return _join([
        t("A habit you could work on: {name}. In the last 60 days this happened {n} times.",
          name=name(s["habit"], "break", lang), n=s["count"].slipped), shown], lang)


def brief_line(focus: dict, events: list[dict], lang: str = "en") -> str:
    """The daily brief's line on a day with a moment of the focus."""
    t = lambda _s, **kw: i18n.tr(lang, _s, **kw)
    slipped = any(e["outcome"] == SLIPPED for e in events)
    return _join([
        t("The habit you are working on ({name}):",
          name=name(focus["habit"], focus["direction"], lang)),
        *(t("{day}: {what}", day=cap(when(e, lang)), what=happened(e, lang))
          if e["facts"].get("reported") else happened(e, lang) for e in events[:3]),
        t("If this one should not count, mark it on the Habits page.") if slipped else
        t("This fits what you set out to do.")], lang)


def weekly_lines(p: dict | None, week: list[dict], s: dict | None, lang: str = "en") -> list[str]:
    """The weekly review's part: the focus, or at most one suggestion."""
    t = lambda _s, **kw: i18n.tr(lang, _s, **kw)
    if p is None:
        if s is None:
            return []
        return [_join([suggestion(s, lang), t(
            "To work on it, choose it on the Habits page or tell me here. If you would rather "
            "not, say so and I will not suggest it again for 60 days.")], lang)]
    focus = p["focus"]
    title = t("The habit you are working on ({name}):",
              name=name(focus["habit"], focus["direction"], lang))
    total = len(week)
    # A full week shows its slips before its good moments, in order of time.
    week = sorted(sorted(week, key=lambda e: e["outcome"] != SLIPPED)[:4], key=lambda e: e["at"])
    this_week = (_join([t("this week:"), *(
        t("{day}: {what}", day=cap(when(e, lang)), what=happened(e, lang)) for e in week),
        t("And {n} more.", n=total - 4) if total > 4 else ""], lang)
        if week else t("no such moment this week."))
    lines = [_join([title, this_week], lang), progress(p, lang)]
    if p["settled"]:
        lines.append(settled(p, lang))
    return lines


def weeks(events: list[dict], now: datetime, n: int = 12) -> list[dict]:
    """The page's week-by-week view, newest first: Monday-to-Sunday weeks in
    New York with the moments that count, oldest first."""
    monday = now.astimezone(ET).date()
    monday -= timedelta(days=monday.weekday())
    out = []
    for i in range(n):
        start = monday - timedelta(days=7 * i)
        inside = [e for e in events if e["counts"]
                  and start <= e["at"].astimezone(ET).date() < start + timedelta(days=7)]
        out.append({"start": start.isoformat(), "label": day(start), "events": inside,
                    "kept": sum(1 for e in inside if e["outcome"] == KEPT),
                    "slipped": sum(1 for e in inside if e["outcome"] == SLIPPED)})
    return out


def _zh() -> dict[str, str]:
    return {
        "Buying after a jump": "大涨后买入",
        "Letting a jump settle before buying": "大涨后先等一等再买",
        "Buying more below your cost outside your rules": "低于成本价时不按规则加仓",
        "Buying more below your cost only when a rule says so": "低于成本价时只按规则加仓",
        "Buying without a strategy": "没有策略就买入",
        "Buying with a strategy in place": "先有策略再买入",
        "Passing over your own stops": "放过自己设的止损",
        "Acting on your own stops": "按自己设的止损执行",
        "Buying back soon after a stop": "止损后很快买回",
        "Waiting after a stop sold": "止损后先等一等",
        "Selling before your target price": "没到目标价就卖出",
        "Holding to your target price": "拿到目标价再卖",
        "{pct}% above the previous close of {close}": "比前一日收盘价 {close} 高 {pct}%",
        "{pct}% below the previous close of {close}": "比前一日收盘价 {close} 低 {pct}%",
        "about the previous close of {close}": "与前一日收盘价 {close} 基本持平",
        "on the day": "当天", "earlier today": "今天早些时候",
        "1 day after": " 1 天后", "{n} days after": " {n} 天后",
        "1 day ago": " 1 天前", "{n} days ago": " {n} 天前",
        "You bought {ticker} at {price}, {move}.": "你以 {price} 买入 {ticker}，{move}。",
        "You bought more {ticker} at {price}, below your average cost of {avg}, and a buy rule "
        "of {strategy} called for it.":
            "你以 {price} 加仓 {ticker}，低于你的平均成本 {avg}，符合 {strategy} 的一条买入规则。",
        "You bought more {ticker} at {price}, below your average cost of {avg}. No buy rule of "
        "{strategy} called for it at that price.":
            "你以 {price} 加仓 {ticker}，低于你的平均成本 {avg}，{strategy} 没有买入规则支持这个价格。",
        "You bought more {ticker} at {price}, below your average cost of {avg}, with no active "
        "strategy for it.":
            "你以 {price} 加仓 {ticker}，低于你的平均成本 {avg}，当时没有针对它的生效策略。",
        "You bought {ticker}{at} with no active strategy for it.":
            "你买入了 {ticker}{at}，当时没有针对它的生效策略。",
        "You bought {ticker}{at} with {strategy} covering it.":
            "你买入了 {ticker}{at}，当时有策略 {strategy} 覆盖它。",
        "Your stop on {ticker} fired ({rule}) and you acted on it.":
            "{ticker} 的止损触发（{rule}），你执行了。",
        "Your stop on {ticker} fired ({rule}) and you rejected it.":
            "{ticker} 的止损触发（{rule}），你拒绝了。",
        "You bought {ticker} back{at}, {after} your stop sold it.":
            "止损卖出{after}，你买回了 {ticker}{at}。",
        "You sold {ticker} at {price}, below your take-profit price of {target}. No sell rule "
        "of {strategy} called for it.":
            "你以 {price} 卖出 {ticker}，低于你的止盈价 {target}，{strategy} 没有卖出规则要求卖出。",
        "You sold {ticker} at {price}, and a sell rule of {strategy} called for it.":
            "你以 {price} 卖出 {ticker}，符合 {strategy} 的一条卖出规则。",
        "You sold {ticker} at {price}, at or above your take-profit price of {target}.":
            "你以 {price} 卖出 {ticker}，达到了你的止盈价 {target}。",
        "{ticker} is at {price}, {move}.": "{ticker} 现价 {price}，{move}。",
        "{ticker} is at {price}, below your average cost of {avg}, and a buy rule of {strategy} "
        "calls for it.":
            "{ticker} 现价 {price}，低于你的平均成本 {avg}，符合 {strategy} 的一条买入规则。",
        "{ticker} is at {price}, below your average cost of {avg}, and no buy rule of "
        "{strategy} calls for it.":
            "{ticker} 现价 {price}，低于你的平均成本 {avg}，{strategy} 没有买入规则支持。",
        "{ticker} is at {price}, below your average cost of {avg}, and has no active strategy.":
            "{ticker} 现价 {price}，低于你的平均成本 {avg}，目前没有生效的策略。",
        "{ticker} has no active strategy.": "{ticker} 目前没有生效的策略。",
        "{strategy} covers {ticker}.": "策略 {strategy} 覆盖 {ticker}。",
        "Your stop on {ticker} fired ({rule}) and waits for your answer.":
            "{ticker} 的止损触发（{rule}），等你决定。",
        "Your stop sold {ticker} {ago}.": "你的止损{ago}已卖出 {ticker}。",
        "{ticker} is at {price}, below your take-profit price of {target}, and no sell rule of "
        "{strategy} calls for a sale.":
            "{ticker} 现价 {price}，低于你的止盈价 {target}，{strategy} 没有卖出规则要求卖出。",
        "{ticker} is at {price}, and a sell rule of {strategy} calls for a sale.":
            "{ticker} 现价 {price}，符合 {strategy} 的一条卖出规则。",
        "{ticker} is at {price}, at or above your take-profit price of {target}.":
            "{ticker} 现价 {price}，达到了你的止盈价 {target}。",
        "The habit you are working on ({name}):": "你在改进的习惯（{name}）：",
        "This fits what you set out to do.": "这符合你给自己定的做法。",
        "Last time, {day}: {what}": "上一次（{day}）：{what}",
        "In your words: “{words}”.": "你自己写的：“{words}”。",
        "It is your decision.": "由你决定。",
        "{n} of {total}": "{total} 次里 {n} 次",
        "No such moment in the last eight weeks.": "最近八周没有遇到这样的情况。",
        "Times you did it: {a} in the last four weeks, {b} in the four weeks before.":
            "做到的次数：最近四周 {a}，再往前四周 {b}。",
        "Slips: {a} in the last four weeks, {b} in the four weeks before.":
            "没做到的次数：最近四周 {a}，再往前四周 {b}。",
        "no such moment": "没有遇到",
        "Too few to tell yet.": "次数还太少，看不出变化。",
        "You slipped less often than before.": "没做到的情况比之前少。",
        "You slipped more often than before.": "没做到的情况比之前多。",
        "About as often as before.": "和之前差不多。",
        "{n} moments in the last four weeks and no slip. You can keep going, or choose another "
        "habit on the Habits page.":
            "最近四周遇到 {n} 次，每次都做到了。你可以继续，也可以在 Habits 页面换一个习惯。",
        "reported {day}": "{day}报告",
        "{day}: {what}": "{day}：{what}",
        "A habit you could work on: {name}. In the last 60 days this happened {n} times.":
            "可以考虑改进的一个习惯：{name}。最近 60 天出现了 {n} 次。",
        "If this one should not count, mark it on the Habits page.":
            "如果这一次不该算，可以在 Habits 页面标记。",
        "To work on it, choose it on the Habits page or tell me here. If you would rather not, "
        "reply \"no habit\" and I will not suggest it again for 60 days.":
            "想改进它，可以在 Habits 页面选择，或者直接告诉我。不想的话回复“不改这个习惯”，60 天内我不会再提。",
        "this week:": "本周：",
        "no such moment this week.": "本周没有遇到这样的情况。",
        "And {n} more.": "另有 {n} 次。",
    }


i18n.register(_zh())
