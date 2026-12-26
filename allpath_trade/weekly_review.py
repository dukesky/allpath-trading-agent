"""Weekly review (WEEKLY_REVIEW / SHADOW_WEEKLY_REVIEW), V2 track D5.

Once a week, after Friday's nightly chain, one message and one web page per
account:

- the account against the owner's plan (each limit, the cash floor, drift
  from the targets, the largest position);
- the decisions the owner made this week, and how the ones made one to two
  weeks ago look now -- approvals and rejections alike, as plain price
  moves, with no verdict;
- what the agent got wrong (proposals the owner turned down, its own
  recommendations that moved against it, nights its review failed);
- one or two habits observed, and at most two concrete suggestions.

Every fact and every number is computed here (`facts`), and the habits and
suggestions are fixed sentences chosen by code. The model writes only a
short reading around them and may propose one lesson; `check_prose` drops
anything it wrote that carries a number the facts do not, or wording that
reads as a promise. When that happens, or no model is configured, the
review goes out with the facts alone. Nothing here trades, approves or
changes a strategy."""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from allpath_trade import i18n
from allpath_trade.config import account_flag
from allpath_trade.market_hours import ET
from allpath_trade.number_words import EN_RUN as _EN_RUN
from allpath_trade.number_words import ZH_IDIOMS as _ZH_IDIOMS
from allpath_trade.number_words import ZH_RUN as _ZH_RUN
from allpath_trade.number_words import en_value as _en_value
from allpath_trade.number_words import zh_value as _zh_value

FLAG = "weekly_review"
JUDGE_DAYS = 7           # a decision is looked back on in the review after the one
                         # that listed it: once, when it is one to two weeks old
MAX_JUDGED = 6
MAX_LISTED = 4
WAITING_DAYS = 3
MAX_READING_CHARS = 500
_ZH_DAY = "一二三四五六日"

i18n.register({
    "Weekly review ({start} – {end})": "每周回顾（{start} – {end}）",
    "Against your plan: {items}.": "对照你的计划：{items}。",
    "You have not written a plan yet, so there is nothing to hold the account against.":
        "你还没有写下计划，所以没有可以对照的标准。",
    "Largest position: {ticker}, {share} of the portfolio. Cash: {cash}.":
        "最大持仓：{ticker}，占组合 {share}。现金：{cash}。",
    "{label} {now} (limit {limit}, {status})": "{label} {now}（上限 {limit}，{status}）",
    "cash {now} (floor {limit}, {status})": "现金 {now}（底线 {limit}，{status}）",
    "{label} {now} (target {limit})": "{label} {now}（目标 {limit}）",
    "down {now} from the high (you said you can stand {limit})":
        "较高点回落 {now}（你说过最多承受 {limit}）",
    "over": "超出", "close": "接近", "inside": "之内", "under": "低于", "above": "之上",
    "Your decisions this week: {approved} approved, {rejected} rejected.":
        "你本周的决定：批准 {approved} 项，拒绝 {rejected} 项。",
    "You made no decisions this week.": "你本周没有做决定。",
    "{n} expired unanswered.": "{n} 项未回复已过期。",
    "Looking back on decisions from one to two weeks ago: {items}. A week or two is too "
    "short to call any of them right or wrong.":
        "回看一到两周前的决定：{items}。一两周太短，还不能说哪个对哪个错。",
    "you approved {what} at {then}, now {now} ({change})":
        "你批准了 {what}，当时 {then}，现在 {now}（{change}）",
    "you rejected {what} at {then}, now {now} ({change})":
        "你拒绝了 {what}，当时 {then}，现在 {now}（{change}）",
    "What the agent got wrong: {items}.": "代理做错的地方：{items}。",
    "The agent has nothing to own up to this week.": "本周代理没有需要认错的地方。",
    "you turned down {n} of its {total} proposals": "它的 {total} 项提议中你拒绝了 {n} 项",
    "it recommended {what} at {then}, now {now} ({change})":
        "它建议 {what}，当时 {then}，现在 {now}（{change}）",
    "its nightly review failed on {n} night(s)": "它的夜间复盘有 {n} 晚没有完成",
    "{n} of its proposals went unanswered and lapsed": "它有 {n} 项提议无人回复而过期",
    "Habits: {items}": "习惯：{items}",
    "Suggestions: {items}": "建议：{items}",
    "You asked for {n} trade(s) that differed from your plan; after the pause you went ahead "
    "with {k} and dropped {m}.":
        "你提出了 {n} 笔与计划不一致的交易；暂停之后你继续了 {k} 笔，放弃了 {m} 笔。",
    "{n} item(s) have waited more than {days} days for your answer.":
        "有 {n} 项已经等你回复超过 {days} 天。",
    "You rejected {n} proposal(s) without saying why; a word of reason helps the agent stop "
    "repeating itself.": "你拒绝了 {n} 项提议但没有说明原因；说一句原因能让代理不再重复。",
    "{ticker} is {now} of the portfolio against your limit of {limit}: about {excess} above "
    "it. Decide whether to trim or to raise the limit on purpose.":
        "{ticker} 占组合 {now}，你的上限是 {limit}：大约超出 {excess}。请决定是减仓，还是有意调高上限。",
    "Cash is {now} against your floor of {limit}: about {short} short. Decide whether to "
    "rebuild it or to lower the floor on purpose.":
        "现金为 {now}，你的底线是 {limit}：大约缺 {short}。请决定是补足，还是有意调低底线。",
    "Answer or reject the {n} item(s) that have been waiting; a no is a fine answer.":
        "请回复或拒绝等了很久的 {n} 项；说“不”也是很好的回答。",
    "Write down a limit for any one stock and a cash floor, so proposals can be held against them.":
        "写下单只股票的上限和现金底线，这样每个提议都能对照它们。",
    "Proposed lesson (#{id}): {text} Accept or decline it on the Plan page.":
        "经验提议（#{id}）：{text} 可以在 Plan 页面上接受或拒绝。",
    "More: {url}": "详情：{url}",
})


def _dec(value: Any) -> Decimal | None:
    try:
        return None if value is None or value == "" else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _pct(x: Decimal) -> str:
    return f"{(x * 100).quantize(Decimal('0.1'))}%"


def _money(x: Decimal) -> str:
    return f"${x:,.2f}" if abs(x) < 1000 else f"${x:,.0f}"


def _change(now: Decimal, then: Decimal) -> str:
    move = (now - then) / then * 100
    return f"{'+' if move >= 0 else '−'}{abs(move):.1f}%"


def week_bounds(week_end: str) -> tuple[datetime, datetime, date]:
    """`(the Friday before at 16:00 ET, week_end at 16:00 ET, Monday)`: close
    to close, so the weekend and a late Friday belong to the next review and
    no decision falls between two weeks."""
    from allpath_trade.market_hours import CLOSE

    end = date.fromisoformat(week_end)
    monday = end - timedelta(days=end.weekday())
    stop = datetime.combine(end, CLOSE, tzinfo=ET).astimezone(UTC)
    start = datetime.combine(end - timedelta(days=7), CLOSE, tzinfo=ET).astimezone(UTC)
    return start, stop, monday


def week_end_for(today: date) -> str | None:
    """The Friday this review covers when run on `today`: Friday itself, or
    the Friday just gone on a Saturday or Sunday. None on Monday-Thursday."""
    if today.weekday() < 4:
        return None
    return (today - timedelta(days=today.weekday() - 4)).isoformat()


def _what(row: dict) -> str:
    try:
        intent = json.loads(row.get("intent") or "{}")
    except (TypeError, ValueError):
        intent = {}
    if row.get("kind") == "strategy_revision":
        return f"strategy change to {row.get('strategy_id')}"
    side = str(intent.get("side") or "").lower()
    size = (f"${_dec(intent['notional']):,.0f}" if _dec(intent.get("notional")) is not None
            else f"{intent['qty']} sh" if intent.get("qty") else "")
    return " ".join(p for p in (side, row.get("ticker"), size) if p) or str(row.get("action"))


def _price_then(row: dict, data: Any) -> Decimal | None:
    try:
        snap = json.loads(row.get("snapshot") or "{}")
    except (TypeError, ValueError):
        snap = {}
    price = _dec(snap.get("price")) if isinstance(snap, dict) else None
    if price:
        return price
    try:  # a chat order carries no price: the close on the day of the decision
        when = datetime.fromisoformat(str(row["resolved_ts"])).astimezone(ET).date()
        bars = [b for b in data.get_bars(row["ticker"], days=60)
                if b.ts.astimezone(ET).date() <= when]
        return _dec(bars[-1].close) if bars else None
    except Exception:  # noqa: BLE001 — a price that cannot be read is left out
        return None


# ---------------------------------------------------------------------------
# Facts.
# ---------------------------------------------------------------------------

def facts(bundle: Any, week_end: str, *, data: Any = None, settings: Any = None) -> dict:
    """Everything the review states, as plain data. Read-only."""
    from allpath_trade import plan_check
    from allpath_trade.plan_profile import PlanStore

    account, conn = bundle.account, bundle.conn
    data = data if data is not None else getattr(bundle, "data", None)
    start, stop, monday = week_bounds(week_end)
    s, e = start.isoformat(), stop.isoformat()
    rows = lambda sql, params: [dict(r) for r in conn.execute(sql, params)]
    out: dict[str, Any] = {"account": account, "week_end": week_end,
                           "week_start": monday.isoformat()}

    state = plan_check.account_state(bundle.broker)
    plan = PlanStore(conn, account).get() if (
        settings is None or account_flag(settings, "plan_profile", account)) else None
    out["plan_exists"] = plan is not None and not plan.is_empty()
    out["standing"] = plan_check.account_findings(plan, broker=bundle.broker, conn=conn,
                                                  account=account)
    if state is not None:
        top = max(state["held"].items(), key=lambda kv: kv[1]["value"], default=None)
        out["equity"] = str(state["equity"])
        out["cash_share"] = (str((state["cash"] / state["equity"]).quantize(Decimal("0.0001")))
                             if state["cash"] is not None else None)
        if top is not None and top[1]["value"] > 0:
            out["top"] = {"ticker": top[0], "share": str(
                (top[1]["value"] / state["equity"]).quantize(Decimal("0.0001")))}

    resolved = rows("SELECT * FROM pending_reviews WHERE account=? AND resolved_ts >= ?"
                    " AND resolved_ts < ? ORDER BY id", (account, s, e))
    owner = [r for r in resolved if r.get("resolved_by") != "agent"
             and r["status"] in ("approved", "rejected")]
    out["decisions"] = [{"id": int(r["id"]), "what": _what(r), "status": r["status"],
                         "reason": " ".join(str(r.get("reject_reason_text") or
                                                r.get("reject_reason") or "").split())[:80]}
                        for r in owner]
    out["approved"] = sum(1 for r in owner if r["status"] == "approved")
    out["rejected"] = sum(1 for r in owner if r["status"] == "rejected")
    out["expired"] = sum(1 for r in resolved if r["status"] == "expired")

    # Looking back: the owner's order decisions made 7-14 days before the
    # week's end, approvals and rejections alike.
    older = rows("SELECT * FROM pending_reviews WHERE account=? AND kind='order'"
                 " AND status IN ('approved','rejected') AND resolved_ts >= ? AND resolved_ts < ?"
                 " ORDER BY id", (account, (start - timedelta(days=JUDGE_DAYS)).isoformat(), s))
    judged, agent_calls = [], []
    quotes: dict[str, Decimal | None] = {}
    for r in older[-MAX_JUDGED * 2:]:
        ticker = r["ticker"]
        if ticker not in quotes:
            try:
                quotes[ticker] = _dec(data.get_quote(ticker).price)
            except Exception:  # noqa: BLE001
                quotes[ticker] = None
        then, now = _price_then(r, data), quotes[ticker]
        if not then or not now:
            continue
        item = {"id": int(r["id"]), "what": _what(r), "status": r["status"],
                "then": str(then), "now": str(now), "change": _change(now, then)}
        if r.get("resolved_by") != "agent":
            judged.append(item)
        try:
            verdict = str(json.loads(r.get("agent_analysis") or "{}").get(
                "recommendation") or "").lower()
        except (TypeError, ValueError, AttributeError):
            verdict = ""
        side = item["what"].split(" ", 1)[0]
        moved = (now - then) / then
        if verdict == "execute" and ((side == "buy" and moved <= Decimal("-0.05"))
                                     or (side == "sell" and moved >= Decimal("0.05"))):
            agent_calls.append(item)
    out["judged"] = judged[-MAX_JUDGED:]

    # What the agent got wrong.
    proposed = rows("SELECT id, status, source, kind, resolved_by FROM pending_reviews"
                    " WHERE account=? AND ts >= ? AND ts < ? AND source IN"
                    " ('sentinel','reflection')", (account, s, e))
    turned_down = sum(1 for r in proposed if r["status"] == "rejected"
                      and r.get("resolved_by") != "agent")
    failed = rows("SELECT date FROM reports WHERE account=? AND status='failed' AND date >= ?"
                  " AND date <= ?", (account, monday.isoformat(), week_end))
    out["agent"] = {"proposals": len(proposed), "turned_down": turned_down,
                    "bad_calls": agent_calls[:2], "failed_nights": len(failed),
                    "lapsed": sum(1 for r in resolved if r["status"] in ("expired",)
                                  and r["source"] == "reflection")}

    # Habits (code-detected) and suggestions (code-chosen), at most two each.
    cool = rows("SELECT status FROM trade_cooloffs WHERE account=? AND ts >= ? AND ts < ?",
                (account, s, e))
    cutoff = (stop - timedelta(days=WAITING_DAYS)).isoformat()
    waiting = rows("SELECT id FROM pending_reviews WHERE account=? AND status='pending'"
                   " AND ts < ?", (account, cutoff))
    no_reason = sum(1 for r in owner if r["status"] == "rejected"
                    and not r.get("reject_reason") and not r.get("reject_reason_text")
                    and not str(r.get("resolution_note") or "").strip())
    habits: list[dict] = []
    if cool:
        habits.append({"code": "cooloffs", "n": len(cool),
                       "k": sum(1 for c in cool if c["status"] == "confirmed"),
                       "m": sum(1 for c in cool if c["status"] in ("dropped", "expired"))})
    if waiting:
        habits.append({"code": "waiting", "n": len(waiting), "days": WAITING_DAYS})
    if no_reason:
        habits.append({"code": "no_reason", "n": no_reason})
    if settings is not None and account_flag(settings, "habits", account):
        # HABITS has its own part of the review: these become "Also this
        # week", and with a focus the paused orders are not told twice.
        from allpath_trade.habit_store import HabitStore

        out["habits_also"] = True
        if HabitStore(conn, account).focus() is not None:
            habits = [h for h in habits if h["code"] != "cooloffs"]
    out["habits"] = habits[:2]
    suggestions: list[dict] = []
    equity = state["equity"] if state else None
    for f in out["standing"]:
        if f["kind"] == "name" and f["status"] == "over" and equity:
            excess = (Decimal(f["now"]) - Decimal(f["limit"])) * equity
            suggestions.append({"code": "trim", "ticker": f["label"], "now": f["now"],
                                "limit": f["limit"], "excess": str(excess.quantize(Decimal(1)))})
        elif f["kind"] == "cash" and f["status"] == "over" and equity:
            short = (Decimal(f["limit"]) - Decimal(f["now"])) * equity
            suggestions.append({"code": "cash", "now": f["now"], "limit": f["limit"],
                                "short": str(short.quantize(Decimal(1)))})
    if waiting:
        suggestions.append({"code": "answer", "n": len(waiting)})
    if not out["plan_exists"]:
        suggestions.append({"code": "write_plan"})
    out["suggestions"] = suggestions[:2]
    out["confirmed_cooloffs"] = [int(r["id"]) for r in rows(
        "SELECT id FROM trade_cooloffs WHERE account=? AND ts >= ? AND ts < ?"
        " AND status='confirmed'", (account, s, e))]
    return out


# ---------------------------------------------------------------------------
# Rendering (code only).
# ---------------------------------------------------------------------------

def _day(d: str, lang: str) -> str:
    x = date.fromisoformat(d)
    return f"{x.month}月{x.day}日" if lang == "zh" else f"{x:%b} {x.day}"


def fact_lines(f: dict, lang: str = "en") -> list[str]:
    """The review's fact paragraphs, in order."""
    t = lambda _s, **kw: i18n.tr(lang, _s, **kw)
    sep = "；" if lang == "zh" else "; "
    lines = [t("Weekly review ({start} – {end})", start=_day(f["week_start"], lang),
               end=_day(f["week_end"], lang))]
    items = []
    for s in f.get("standing", []):
        now, limit = _pct(Decimal(s["now"])), _pct(Decimal(s["limit"]))
        if s["kind"] in ("name", "theme"):
            status = t({"over": "over", "near": "close", "ok": "inside"}[s["status"]])
            items.append(t("{label} {now} (limit {limit}, {status})", label=s["label"],
                           now=now, limit=limit, status=status))
        elif s["kind"] == "cash":
            status = t({"over": "under", "near": "close", "ok": "above"}[s["status"]])
            items.append(t("cash {now} (floor {limit}, {status})", now=now, limit=limit,
                           status=status))
        elif s["kind"] == "target":
            items.append(t("{label} {now} (target {limit})", label=s["label"], now=now,
                           limit=limit))
        elif s["kind"] == "loss":
            items.append(t("down {now} from the high (you said you can stand {limit})",
                           now=now, limit=limit))
    if items:
        lines.append(t("Against your plan: {items}.", items=sep.join(items)))
    elif not f.get("plan_exists"):
        lines.append(t("You have not written a plan yet, so there is nothing to hold the "
                       "account against."))
    if f.get("top") and f.get("cash_share") is not None:
        lines.append(t("Largest position: {ticker}, {share} of the portfolio. Cash: {cash}.",
                       ticker=f["top"]["ticker"], share=_pct(Decimal(f["top"]["share"])),
                       cash=_pct(Decimal(f["cash_share"]))))
    if f["approved"] or f["rejected"]:
        line = t("Your decisions this week: {approved} approved, {rejected} rejected.",
                 approved=f["approved"], rejected=f["rejected"])
    else:
        line = t("You made no decisions this week.")
    if f.get("expired"):
        line += " " + t("{n} expired unanswered.", n=f["expired"])
    lines.append(line)
    if f.get("judged"):
        items = [t("you approved {what} at {then}, now {now} ({change})"
                   if j["status"] == "approved" else
                   "you rejected {what} at {then}, now {now} ({change})", what=j["what"],
                   then=_money(Decimal(j["then"])), now=_money(Decimal(j["now"])),
                   change=j["change"]) for j in f["judged"]]
        lines.append(t("Looking back on decisions from one to two weeks ago: {items}. A week "
                       "or two is too short to call any of them right or wrong.",
                       items=sep.join(items)))
    a = f.get("agent", {})
    wrong = []
    if a.get("turned_down"):
        wrong.append(t("you turned down {n} of its {total} proposals", n=a["turned_down"],
                       total=a["proposals"]))
    for j in a.get("bad_calls", []):
        wrong.append(t("it recommended {what} at {then}, now {now} ({change})", what=j["what"],
                       then=_money(Decimal(j["then"])), now=_money(Decimal(j["now"])),
                       change=j["change"]))
    if a.get("failed_nights"):
        wrong.append(t("its nightly review failed on {n} night(s)", n=a["failed_nights"]))
    if a.get("lapsed"):
        wrong.append(t("{n} of its proposals went unanswered and lapsed", n=a["lapsed"]))
    lines.append(t("What the agent got wrong: {items}.", items=sep.join(wrong)) if wrong
                 else t("The agent has nothing to own up to this week."))
    habits = []
    for h in f.get("habits", []):
        if h["code"] == "cooloffs":
            habits.append(t("You asked for {n} trade(s) that differed from your plan; after "
                            "the pause you went ahead with {k} and dropped {m}.", **{
                                k: h[k] for k in ("n", "k", "m")}))
        elif h["code"] == "waiting":
            habits.append(t("{n} item(s) have waited more than {days} days for your answer.",
                            n=h["n"], days=h["days"]))
        elif h["code"] == "no_reason":
            habits.append(t("You rejected {n} proposal(s) without saying why; a word of reason "
                            "helps the agent stop repeating itself.", n=h["n"]))
    if habits:
        lines.append(t("Also this week: {items}" if f.get("habits_also") else
                       "Habits: {items}", items=" ".join(habits)))
    sugg = []
    for g in f.get("suggestions", []):
        if g["code"] == "trim":
            sugg.append(t("{ticker} is {now} of the portfolio against your limit of {limit}: "
                          "about {excess} above it. Decide whether to trim or to raise the "
                          "limit on purpose.", ticker=g["ticker"], now=_pct(Decimal(g["now"])),
                          limit=_pct(Decimal(g["limit"])),
                          excess=f"${Decimal(g['excess']):,.0f}"))
        elif g["code"] == "cash":
            sugg.append(t("Cash is {now} against your floor of {limit}: about {short} short. "
                          "Decide whether to rebuild it or to lower the floor on purpose.",
                          now=_pct(Decimal(g["now"])), limit=_pct(Decimal(g["limit"])),
                          short=f"${Decimal(g['short']):,.0f}"))
        elif g["code"] == "answer":
            sugg.append(t("Answer or reject the {n} item(s) that have been waiting; a no is a "
                          "fine answer.", n=g["n"]))
        elif g["code"] == "write_plan":
            sugg.append(t("Write down a limit for any one stock and a cash floor, so proposals can be "
                          "held against them."))
    if sugg:
        lines.append(t("Suggestions: {items}", items=" ".join(
            f"{i}) {s}" for i, s in enumerate(sugg, 1))))
    return lines


# ---------------------------------------------------------------------------
# The model's part, and the check on it.
# ---------------------------------------------------------------------------

PROSE_SYSTEM = """\
You write two small parts of an investor's weekly review. The facts below were
computed by the system and are already shown to the owner as they are. Do not
repeat them as a list.

Return ONE JSON object and nothing else:
{"reading": "...", "lesson": {"text": "...", "source_ref": "..."} or null}

reading: two to four plain sentences, in {language}, on how the week reads
against the owner's own plan and habits. Even-handed: an approval that fell
and a rejection that rose are both just information after a week or two. No
advice to buy or sell anything, no forecast, no promise, no pressure, no
praise or blame.
lesson: at most one short sentence about the owner's own habit that this
week's facts support, tied to one item: source_ref is "review:<id>" or
"cooloff:<id>" taken from the facts. null when nothing clearly supports one.
The owner decides whether to keep it.

Use only numbers that appear in the facts, written the same way. If you are
unsure of a number, leave it out.
"""

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_PROMISE = re.compile(
    r"\b(guarantee\w*|will (?:rise|recover|go up|double|outperform|beat|pay off)|sure to|"
    r"can(?:'|no)t lose|risk[- ]free|certain(?:ly)? (?:to|will)|you (?:must|have to|need to) "
    r"(?:buy|sell)|should (?:buy|sell|trim|add|exit|hold)|don'?t miss|(?:is|are|looks?) "
    r"(?:likely|bound|set|poised) to|was (?:a mistake|wrong|right|the right|the wrong)|"
    r"(?:good|bad|great|poor|smart|dumb) (?:call|decision|move))\b|保证|稳赚|必涨|必然|"
    r"肯定会?涨|一定会|必须(?:买|卖)|赶紧(?:买|卖)|建议你?(?:买|卖|加仓|减仓)|应该(?:买|卖)|"
    r"是个?错误|是对的|做错了|做对了", re.IGNORECASE)
_SIGNED = re.compile(r"[+\-−]\s?\d[\d,]*(?:\.\d+)?%")


def _nums(text: str) -> set[str]:
    out = set()
    for raw in _NUMBER.findall(str(text)):
        try:
            out.add(format(Decimal(raw.replace(",", "")).normalize(), "f"))
        except InvalidOperation:
            continue
    return out


# Numbers written as words ("twelve", "twenty-five", "三十", "两") are checked
# like digits. Deliberately modest: whole numbers only, no fractions or
# ordinals, and values 0 and 1 are skipped ("one of", "no one", "一些", "一定"
# are ordinary words). A miss only means a number the facts do not carry
# slips through as before; a false hit only drops the model's paragraph.
# The tables live in allpath_trade/number_words.py (the plan importer reads
# them too).


def _word_nums(text: str) -> set[str]:
    out = set()
    for run in _EN_RUN.findall(str(text)):
        value = _en_value(run)
        if value is not None and value > 1:
            out.add(str(value))
    for run in _ZH_RUN.findall(_ZH_IDIOMS.sub(" ", str(text))):
        value = _zh_value(run)
        if value is not None and value > 1:
            out.add(str(value))
    return out


def check_prose(text: str, allowed_text: str, *, limit: int = MAX_READING_CHARS) -> str:
    """"" when the model's text may be sent; else why not. Every number in it
    must appear in the code-rendered facts, and it must not read as a promise
    or an instruction to trade."""
    text = " ".join(str(text or "").split())
    if not text:
        return "empty"
    if len(text) > limit:
        return "too long"
    extra = (_nums(text) | _word_nums(text)) - (_nums(allowed_text) | _word_nums(allowed_text))
    if extra:
        return "numbers not in the facts: " + ", ".join(sorted(extra)[:5])
    # A move keeps its sign: "+8.0%" is not in the facts when they say "−8.0%".
    signs = {m.replace(" ", "").replace("-", "−") for m in _SIGNED.findall(allowed_text)}
    for move in _SIGNED.findall(text):
        if move.replace(" ", "").replace("-", "−") not in signs:
            return f"a move with the wrong sign: {move}"
    if _PROMISE.search(text):
        return "reads as a promise or an instruction to trade"
    return ""


def write_prose(llm: Any, f: dict, lines: list[str], lang: str = "en") -> tuple[dict, str]:
    """`({"reading", "lesson"}, status)`. status is "model" when the model's
    reading passed the check, else "fallback: <why>" and the reading is ""."""
    if llm is None:
        return {"reading": "", "lesson": None}, "fallback: no model configured"
    fact_text = "\n".join(lines)
    system = PROSE_SYSTEM.replace("{language}", "Chinese" if lang == "zh" else "English")
    refs = ([f"review:{j['id']}" for j in f.get("judged", [])]
            + [f"review:{d['id']}" for d in f.get("decisions", [])]
            + [f"cooloff:{i}" for i in f.get("confirmed_cooloffs", [])])
    user = (f"Facts as shown to the owner:\n{fact_text}\n\nItems a lesson may be tied to: "
            + (", ".join(refs) or "none"))
    try:
        response = llm.complete([{"role": "system", "content": system},
                                 {"role": "user", "content": user}])
        raw = (response.text or "").strip()
        raw = raw[raw.index("{"): raw.rindex("}") + 1]
        data = json.loads(raw)
    except Exception as exc:  # noqa: BLE001 — the review goes out without the prose
        return {"reading": "", "lesson": None}, f"fallback: {type(exc).__name__}"
    if not isinstance(data, dict) or not isinstance(data.get("reading"), str):
        return {"reading": "", "lesson": None}, "fallback: not the asked-for JSON"
    reading = " ".join(data["reading"].split())
    problem = check_prose(reading, fact_text)
    if problem:
        return {"reading": "", "lesson": None}, f"fallback: {problem}"
    lesson = data.get("lesson")
    if not (isinstance(lesson, dict) and str(lesson.get("source_ref") or "") in refs
            and not check_prose(str(lesson.get("text") or ""), fact_text, limit=240)):
        lesson = None
    else:
        lesson = {"text": " ".join(str(lesson["text"]).split()),
                  "source_ref": str(lesson["source_ref"])}
    return {"reading": reading, "lesson": lesson}, "model"


def render(lines: list[str], prose: dict, *, lang: str = "en", link: str = "",
           lesson_id: int | None = None) -> str:
    blocks = list(lines)
    if prose.get("reading"):
        blocks.append(prose["reading"])
    if lesson_id is not None and prose.get("lesson"):
        blocks.append(i18n.tr(lang, "Proposed lesson (#{id}): {text} Accept or decline it on "
                                    "the Plan page.", id=lesson_id,
                              text=prose["lesson"]["text"]))
    if link:
        blocks.append(i18n.tr(lang, "More: {url}", url=link))
    return "\n\n".join(blocks)


# ---------------------------------------------------------------------------
# Storage and the weekly step.
# ---------------------------------------------------------------------------

class WeeklyStore:
    def __init__(self, conn: Any, account: str) -> None:
        self._conn = conn
        self.account = account

    def get(self, week_end: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM weekly_reviews WHERE account=? AND week_end=?",
            (self.account, week_end)).fetchone()
        return self._one(row) if row is not None else None

    def list(self, limit: int = 12) -> list[dict]:
        return [self._one(r) for r in self._conn.execute(
            "SELECT * FROM weekly_reviews WHERE account=? ORDER BY week_end DESC LIMIT ?",
            (self.account, limit))]

    @staticmethod
    def _one(row: Any) -> dict:
        d = dict(row)
        for key in ("facts", "prose"):
            try:
                d[key] = json.loads(d[key])
            except (TypeError, ValueError):
                d[key] = {}
        return d

    def save(self, week_end: str, f: dict, prose: dict, text: str, status: str) -> None:
        self._conn.execute(
            "INSERT INTO weekly_reviews (account, week_end, ts, facts, prose, text,"
            " prose_status) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(account, week_end)"
            " DO UPDATE SET facts=excluded.facts, prose=excluded.prose, text=excluded.text,"
            " prose_status=excluded.prose_status",
            (self.account, week_end, datetime.now(UTC).isoformat(), json.dumps(f),
             json.dumps(prose), text, status))
        self._conn.commit()

    def mark_sent(self, week_end: str) -> None:
        self._conn.execute(
            "UPDATE weekly_reviews SET sent_ts=? WHERE account=? AND week_end=?",
            (datetime.now(UTC).isoformat(), self.account, week_end))
        self._conn.commit()


def build_review(bundle: Any, week_end: str, *, settings: Any, data: Any = None,
                 llm: Any = None) -> dict:
    """Compute, write and STORE the review for one account and week (once:
    an existing row is returned as it is). A lesson the model proposed is
    recorded as a proposal when LESSONS is on for the account."""
    store = WeeklyStore(bundle.conn, bundle.account)
    existing = store.get(week_end)
    if existing is not None:
        return existing
    lang = i18n.of(bundle.queue)
    f = facts(bundle, week_end, data=data, settings=settings)
    lines = fact_lines(f, lang)
    prose, status = write_prose(llm, f, lines, lang)
    if account_flag(settings, "habits", bundle.account):
        # HABITS: after the model's part, so it neither reads nor rewords it.
        from allpath_trade.habit_report import weekly_lines

        lines += weekly_lines(bundle.conn, bundle.account, week_end, lang)
    base = getattr(settings, "web_base_url", "") or ""
    link = f"{base}/review/week/{week_end}" if base else ""
    # Stored first, so a lesson can point at this review.
    store.save(week_end, f, prose, render(lines, prose, lang=lang, link=link), status)
    lesson_id = None
    if prose.get("lesson") and account_flag(settings, "lessons", bundle.account):
        from allpath_trade.lessons import LessonError, LessonStore

        try:
            lesson_id = LessonStore(bundle.conn, bundle.account).propose(
                prose["lesson"]["text"], source_ref=prose["lesson"]["source_ref"],
                source_note=f"weekly review of {week_end}", origin="weekly")["id"]
        except LessonError as exc:
            print(f"[weekly:{bundle.account}] lesson not proposed: {exc}", file=sys.stderr)
    if lesson_id is not None:
        store.save(week_end, f, prose, render(lines, prose, lang=lang, link=link,
                                              lesson_id=lesson_id), status)
    return store.get(week_end)  # type: ignore[return-value]


def run_weekly_step(components: Any, *, verbose: bool = False, api_factory: Any = None,
                    today: date | None = None, llm_factory: Any = None) -> bool:
    """The nightly chain's weekly step: on Friday (or the weekend after), for
    each account with WEEKLY_REVIEW on, build the week's review once and send
    it on Telegram once. Returns False when a send failed, so the chain
    retries; the stored review is not rebuilt on a retry."""
    from allpath_trade.notify.events import _prefix
    from allpath_trade.scheduler import _is_unconfigured
    from allpath_trade.store.app_state import TELEGRAM_CHAT_ID_KEY
    from allpath_trade.web.markdown import to_telegram_html

    settings = components.settings
    today = today or datetime.now(UTC).astimezone(ET).date()
    week_end = week_end_for(today)
    retry_only = week_end is None
    if retry_only:
        # Monday to Thursday: never build a review, but a Friday review whose
        # Telegram send failed is sent now rather than never.
        week_end = (today - timedelta(days=today.weekday() + 3)).isoformat()
    token = getattr(settings, "telegram_bot_token", "")
    chat_id = components.app_state.get(TELEGRAM_CHAT_ID_KEY)
    ok = True
    for account, acc in components.accounts.items():
        if not account_flag(settings, FLAG, account) or _is_unconfigured(acc):
            continue
        try:
            llm = None
            try:
                if retry_only:
                    pass
                elif llm_factory is not None:
                    llm = llm_factory(account)
                else:
                    from allpath_trade.llm.factory import build_llm, tag_purpose

                    llm = tag_purpose(build_llm(settings, tier="memory",
                                                usage_store=components.llm_usage),
                                      f"weekly_review:{account}")
            except Exception:  # noqa: BLE001 — no model: the facts go out alone
                llm = None
            review = (WeeklyStore(acc.conn, account).get(week_end) if retry_only else
                      build_review(acc, week_end, settings=settings, data=components.data,
                                   llm=llm))
            if review is None or review.get("sent_ts") or not (token and chat_id):
                continue
            if api_factory is None:
                from allpath_trade.telegram import TelegramAPI as api_factory
            api = api_factory(token)
            if not api.send_message(chat_id, to_telegram_html(_prefix(account) + review["text"])):
                ok = False
                print(f"[weekly:{account}] not sent (Telegram send failed)", file=sys.stderr)
                continue
            WeeklyStore(acc.conn, account).mark_sent(week_end)
            if verbose:
                print(f"[weekly:{account}] sent")
        except Exception as exc:  # noqa: BLE001 — one account must not stop the other
            print(f"[weekly:{account}] failed: {exc}", file=sys.stderr)
            ok = False
    return ok
