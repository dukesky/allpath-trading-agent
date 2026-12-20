"""Plan check (PLAN_PROFILE), V2 track D2.

Holds one proposed trade, or one proposed strategy change, against the
owner's long-term plan (allpath_trade/plan_profile.py) and says in one line
whether it

  fits       -- inside every limit the plan sets;
  stretches  -- inside the limits but close to one, past a target, or made
                while the account is already past the loss they named;
  breaks     -- past a limit, under the cash floor, or against one of the
                rules they set for themselves;

always with the specific limit and the number. Pure arithmetic over the
account as it is now (broker or ledger), the quote, the trade journal and
the plan. No model call. A fact that cannot be read drops its finding, it
never invents one. The check informs; it blocks nothing.

`check_order` / `check_revision` return a plain dict (`{"verdict",
"findings": [{"code", "severity", ...numbers}], "fit": {...}}`) that is
stored on the review's snapshot and rendered by `line(check, lang)`. The
same findings feed the impulse guard's cooling-off and the weekly review."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from allpath_trade import i18n
from allpath_trade.market_hours import ET
from allpath_trade.plan_profile import PlanProfile, money, pct

NEAR = Decimal("0.9")          # at or past 90% of a limit reads as "close to"
CASH_NEAR = Decimal("1.1")     # cash within 10% above the floor reads as "close to"
ORDER = {"fits": 0, "stretches": 1, "breaks": 2}

i18n.register({
    "Plan check: {verdict} — {text}": "计划检查：{verdict}——{text}",
    " (+{n} more)": "（另有 {n} 项）",
    "fits": "符合", "stretches": "需留意", "breaks": "超出计划",
    "takes {ticker} to {after} of the portfolio; {source} is {limit}.":
        "会让 {ticker} 占组合 {after}；{source}为 {limit}。",
    "takes {ticker} to {after} of the portfolio, close to {source} of {limit}.":
        "会让 {ticker} 占组合 {after}，接近{source} {limit}。",
    "takes the {theme} theme to {after} of the portfolio; your limit for it is {limit}.":
        "会让 {theme} 主题占组合 {after}；你为它设的上限是 {limit}。",
    "takes the {theme} theme to {after} of the portfolio, close to your limit of {limit}.":
        "会让 {theme} 主题占组合 {after}，接近你设的上限 {limit}。",
    "leaves {after} in cash ({after_pct}); your cash floor is {floor}.":
        "之后现金剩 {after}（{after_pct}）；你的现金底线是 {floor}。",
    "leaves {after} in cash ({after_pct}), close to your cash floor of {floor}.":
        "之后现金剩 {after}（{after_pct}），接近你的现金底线 {floor}。",
    "the portfolio is {drop} below its high; you said you can stand {limit}.":
        "组合已从高点回落 {drop}；你说过最多能承受 {limit}。",
    "{ticker} is {loss} below your average cost; your rule: \"{rule}\".":
        "{ticker} 比你的平均成本低 {loss}；你的规则：“{rule}”。",
    "you sold {ticker} {days} days ago; your rule: \"{rule}\".":
        "你 {days} 天前卖出过 {ticker}；你的规则：“{rule}”。",
    "you sold {ticker} today; your rule: \"{rule}\".":
        "你今天卖出过 {ticker}；你的规则：“{rule}”。",
    "this would be buy number {n} this week; your rule: \"{rule}\".":
        "这将是本周第 {n} 笔买入；你的规则：“{rule}”。",
    "takes {label} to {after} of the portfolio; your target for it is {target}.":
        "会让 {label} 占组合 {after}；你为它定的目标是 {target}。",
    "sets {ticker}'s {what} to {after}; {source} is {limit}.":
        "把 {ticker} 的{what}设为 {after}；{source}为 {limit}。",
    "leaves {ticker}'s {what} at {after}, above {source} of {limit} (this change does not "
    "touch it).": "{ticker} 的{what}仍为 {after}，高于{source} {limit}（这次修改没有动它）。",
    "lets the agent trade {ticker} without asking; you said you want to approve every trade.":
        "允许代理不经询问就交易 {ticker}；你说过每笔交易都要自己批准。",
    "{ticker} would be {after} of the portfolio ({source}: {limit}).":
        "{ticker} 将占组合 {after}（{source}：{limit}）。",
    "{ticker} would be {after} of the portfolio; your plan sets no limit for it.":
        "{ticker} 将占组合 {after}；你的计划没有为它设上限。",
    "lowers {ticker} to {after} of the portfolio.": "把 {ticker} 降到组合的 {after}。",
    "{ticker}'s {what} is {after} ({source}: {limit}).":
        "{ticker} 的{what}为 {after}（{source}：{limit}）。",
    "nothing in your plan limits this.": "你的计划里没有限制这一项的条款。",
    "you sold {ticker} yesterday; your rule: \"{rule}\".":
        "你昨天卖出过 {ticker}；你的规则：“{rule}”。",
    "the {theme} theme would be {after} of the portfolio (your limit for it: {limit}).":
        "{theme} 主题将占组合 {after}（你为它设的上限：{limit}）。",
    "the size could not be priced, so the plan's limits were not checked.":
        "这笔交易的金额无法估算，因此没有对照计划的上限。",
    " {n} of your own rules are in words and were not checked here.":
        " 你有 {n} 条规则是文字描述，这里没有检查。",
    "your limit per name": "你的单只上限", "your limit for {ticker}": "你为 {ticker} 设的上限",
    "your limit for any one stock": "你的单只上限",
    "target": "目标仓位", "cap": "仓位上限",
})


def enabled(queue: object) -> bool:
    """app.py sets `ReviewQueue.plan_profile` for an account with
    PLAN_PROFILE on. Anything else counts as off."""
    return getattr(queue, "plan_profile", False) is True


def _dec(value: Any) -> Decimal | None:
    try:
        return None if value is None or value == "" else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


# ---------------------------------------------------------------------------
# The account as it is now.
# ---------------------------------------------------------------------------

def _exact(value: Any) -> str:
    """A dollar amount in a sizing sentence: whole dollars when it is one
    ("$10,000"), else to the cent ("$9,999.96"), so "10.0% of $99,999.60 =
    $9,999.96" and the whole-dollar size after it ("up to $9,999") agree."""
    amount = Decimal(value).quantize(_CENT, rounding=ROUND_HALF_UP)
    return f"${amount:,.0f}" if amount == amount.to_integral_value() else f"${amount:,.2f}"


_CENT = Decimal("0.01")


def account_state(broker: Any) -> dict | None:
    """Equity, cash and each position's value / cost, or None when the
    broker cannot be read. Equity and cash are taken to the cent, as a
    broker states them: every limit below is computed from that one basis,
    so a book worth $99,999.9999 reads as $100,000.00 and its 10% as
    $10,000 everywhere (at most half a cent from the unrounded figure)."""
    try:
        account = broker.get_account()
        positions = broker.get_positions()
    except Exception:  # noqa: BLE001 — no account, no check
        return None
    equity, cash = _dec(getattr(account, "equity", None)), _dec(getattr(account, "cash", None))
    equity = equity.quantize(_CENT, rounding=ROUND_HALF_UP) if equity else equity
    cash = cash.quantize(_CENT, rounding=ROUND_HALF_UP) if cash is not None else None
    if not equity or equity <= 0:
        return None
    held: dict[str, dict] = {}
    for p in positions:
        qty = _dec(getattr(p, "qty", None)) or Decimal(0)
        value = _dec(getattr(p, "market_value", None)) or Decimal(0)
        held[str(p.ticker).upper()] = {
            "qty": qty, "value": value,
            "avg": _dec(getattr(p, "avg_entry_price", None))}
    return {"equity": equity, "cash": cash, "held": held}


def _source(plan: PlanProfile, ticker: str) -> tuple[Decimal | None, dict]:
    """`(limit, how to name it)`; the name is a template plus its params so
    the card can say it in the account's language."""
    limit, _where = plan.limit_for(ticker)
    if limit is None:
        return None, {}
    if ticker.upper() in plan.position_limits:
        return limit, {"source": "your limit for {ticker}", "source_ticker": ticker.upper()}
    return limit, {"source": "your limit per name"}


def _trades(conn: Any, account: str, since_iso: str) -> list[dict]:
    try:
        return [dict(r) for r in conn.execute(
            "SELECT ts, ticker, side, status FROM trades WHERE account = ? AND ts >= ?"
            " AND status NOT IN ('rejected', 'error', 'canceled', 'cancelled', 'expired')"
            " ORDER BY ts", (account, since_iso))]
    except Exception:  # noqa: BLE001
        return []


def _week_start(now: datetime) -> datetime:
    local = now.astimezone(ET)
    monday = (local - timedelta(days=local.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return monday.astimezone(UTC)


def drawdown(conn: Any, account: str, equity: Decimal) -> Decimal | None:
    """How far equity is below the recorded peak (the drawdown breaker's
    own `drawdown_peak:{account}`), as a fraction; None without a peak."""
    try:
        row = conn.execute("SELECT value FROM app_state WHERE key = ?",
                           (f"drawdown_peak:{account}",)).fetchone()
        peak = _dec(row["value"]) if row else None
    except Exception:  # noqa: BLE001
        peak = None
    if not peak or peak <= 0 or equity >= peak:
        return None
    return (peak - equity) / peak


# ---------------------------------------------------------------------------
# Orders.
# ---------------------------------------------------------------------------

def check_order(plan: PlanProfile | None, *, broker: Any, data: Any = None, conn: Any = None,
                account: str = "paper", ticker: str, side: str, qty: Any = None,
                notional: Any = None, price: Any = None,
                now: datetime | None = None, waiting: Any = None) -> dict | None:
    """The plan check for one order, or None when there is no plan or the
    account / size cannot be read. `waiting` is the dollar value of buys of
    the same ticker already queued and not yet decided (`waiting_buys`):
    they count toward the limits, so one order cannot be slipped past a
    limit as several small ones."""
    if plan is None or plan.is_empty():
        return None
    state = account_state(broker)
    if state is None:
        return None
    ticker = ticker.upper()
    side = str(side).lower()
    px = _dec(price)
    size = _dec(notional)
    if size is None and _dec(qty) is not None:
        if px is None and data is not None:
            try:
                px = _dec(data.get_quote(ticker).price)
            except Exception:  # noqa: BLE001
                px = None
        if px is None and state["held"].get(ticker, {}).get("qty"):
            px = state["held"][ticker]["value"] / state["held"][ticker]["qty"]
        if px is not None:
            size = _dec(qty) * px
    equity = state["equity"]
    held = state["held"].get(ticker, {"qty": Decimal(0), "value": Decimal(0), "avg": None})
    now = now or datetime.now(UTC)
    findings: list[dict] = []
    fit: dict = {}
    words = sum(1 for r in plan.rules if r.kind == "text")
    if size is None or size <= 0:
        # No price for a share-count order: the limits cannot be checked, but
        # the owner's own rules that need no price still can.
        if side == "buy":
            findings = _rule_findings(plan, conn=conn, account=account, ticker=ticker,
                                      held=held, now=now)
        return _result(findings, {"code": "fit_unknown"}, words)

    if side != "buy":
        after = max(held["value"] - size, Decimal(0)) / equity
        fit = {"code": "fit_sell", "ticker": ticker, "after": _f(after)}
        return _result(findings, fit, words)

    waiting = waiting if isinstance(waiting, dict) else {}
    queued = _dec(waiting.get(ticker)) or Decimal(0)
    queued_all = sum((v for k, v in waiting.items() if k not in _NOT_TICKER_KEYS),
                     Decimal(0))
    after_value = held["value"] + size + queued
    after = after_value / equity
    limit, source = _source(plan, ticker)
    if limit is not None:
        if after > limit:
            findings.append({"code": "name_over", "severity": "breaks", "ticker": ticker,
                             "after": _f(after), "limit": _f(limit), **source})
        elif after >= limit * NEAR:
            findings.append({"code": "name_near", "severity": "stretches", "ticker": ticker,
                             "after": _f(after), "limit": _f(limit), **source})
        fit = {"code": "fit_name", "ticker": ticker, "after": _f(after), "limit": _f(limit),
               **source}
    else:
        fit = {"code": "fit_no_limit", "ticker": ticker, "after": _f(after)}
    for theme in plan.themes_of(ticker):
        cap = plan.theme_limits.get(theme)
        if cap is None:
            continue
        total = sum((state["held"].get(m, {}).get("value", Decimal(0))
                     for m in plan.themes[theme]), Decimal(0)) + size + sum(
                         (waiting.get(m, Decimal(0)) for m in plan.themes[theme]), Decimal(0))
        share = total / equity
        if share > cap:
            findings.append({"code": "theme_over", "severity": "breaks", "theme": theme,
                             "after": _f(share), "limit": _f(cap)})
        elif share >= cap * NEAR:
            findings.append({"code": "theme_near", "severity": "stretches", "theme": theme,
                             "after": _f(share), "limit": _f(cap)})
        if fit.get("code") == "fit_no_limit":
            fit = {"code": "fit_theme", "theme": theme, "after": _f(share), "limit": _f(cap)}
    cash = state["cash"]
    floor = _cash_floor(plan, equity)
    if cash is not None and floor is not None:
        left = cash - size - queued_all
        if left < floor[0]:
            findings.append({"code": "cash_under", "severity": "breaks", "after": _f(left),
                             "after_pct": _f(left / equity), "floor": floor[1]})
        elif left < floor[0] * CASH_NEAR:
            findings.append({"code": "cash_near", "severity": "stretches", "after": _f(left),
                             "after_pct": _f(left / equity), "floor": floor[1]})
    for label, target in plan.target_allocation.items():
        if label == ticker and after > target and not any(
                f["code"] in ("name_over", "name_near") for f in findings):
            findings.append({"code": "target_over", "severity": "stretches", "label": ticker,
                             "after": _f(after), "target": _f(target)})
    if plan.max_loss_pct is not None and conn is not None:
        drop = drawdown(conn, account, equity)
        if drop is not None and drop >= plan.max_loss_pct:
            findings.append({"code": "loss_past", "severity": "stretches", "drop": _f(drop),
                             "limit": _f(plan.max_loss_pct)})
    findings += _rule_findings(plan, conn=conn, account=account, ticker=ticker, held=held,
                               now=now, waiting_count=int(waiting.get("#", 0)))
    return _result(findings, fit, words)


def _cash_floor(plan: PlanProfile, equity: Decimal) -> tuple[Decimal, str] | None:
    """`(floor in dollars, how the plan states it)`: the higher of the two
    floors when both are set."""
    floors = []
    if plan.cash_floor_weight is not None:
        floors.append((plan.cash_floor_weight * equity,
                       f"{pct(plan.cash_floor_weight)} ({_exact(plan.cash_floor_weight * equity)})"))
    if plan.cash_floor_value is not None:
        floors.append((plan.cash_floor_value, _exact(plan.cash_floor_value)))
    return max(floors, key=lambda f: f[0]) if floors else None


def _rule_findings(plan: PlanProfile, *, conn: Any, account: str, ticker: str, held: dict,
                   now: datetime, waiting_count: int = 0) -> list[dict]:
    out: list[dict] = []
    for rule in plan.rules:
        if rule.kind == "no_add_to_loser":
            qty, avg, value = held.get("qty"), held.get("avg"), held.get("value")
            if not qty or not avg or avg <= 0 or value is None:
                continue
            loss = (avg - value / qty) / avg
            if loss > (rule.loss_pct or Decimal(0)) and loss >= Decimal("0.0005"):
                out.append({"code": "rule_loser", "severity": "breaks", "ticker": ticker,
                            "loss": _f(loss), "rule": rule.text, "rule_id": rule.id})
        elif rule.kind == "rebuy_wait_days" and conn is not None and rule.days:
            since = (now - timedelta(days=rule.days)).astimezone(UTC).isoformat()
            sells = [t for t in _trades(conn, account, since)
                     if t["side"] == "sell" and str(t["ticker"]).upper() == ticker]
            if sells:
                try:
                    last = datetime.fromisoformat(str(sells[-1]["ts"]))
                    last = last if last.tzinfo else last.replace(tzinfo=UTC)
                    days = max((now.astimezone(ET).date() - last.astimezone(ET).date()).days, 0)
                except ValueError:
                    continue
                out.append({"code": "rule_rebuy", "severity": "breaks", "ticker": ticker,
                            "days": days, "rule": rule.text, "rule_id": rule.id})
        elif rule.kind == "max_buys_per_week" and conn is not None and rule.count is not None:
            buys = waiting_count + sum(
                1 for t in _trades(conn, account, _week_start(now).isoformat())
                if t["side"] == "buy")
            if buys + 1 > rule.count:
                out.append({"code": "rule_buys_week", "severity": "breaks", "n": buys + 1,
                            "rule": rule.text, "rule_id": rule.id})
    return out


def _f(value: Decimal) -> str:
    """Numbers are stored as strings (exact), never floats."""
    return str(Decimal(value).quantize(Decimal("0.0001")))


def _result(findings: list[dict], fit: dict, unchecked_rules: int = 0) -> dict:
    findings = sorted(findings, key=lambda f: -ORDER[f["severity"]])
    verdict = findings[0]["severity"] if findings else "fits"
    out = {"verdict": verdict, "findings": findings, "fit": fit}
    if unchecked_rules:
        out["unchecked_rules"] = unchecked_rules  # rules in words: the agent weighs them
    return out


# ---------------------------------------------------------------------------
# Strategy changes.
# ---------------------------------------------------------------------------

def check_revision(plan: PlanProfile | None, *, broker: Any, old_doc: Any, new_doc: Any,
                   is_new: bool = False) -> dict | None:
    """The plan check for a proposed strategy (new or revised): its target
    and cap for the name against the plan's limits, the theme, and whether
    it lets the agent trade without asking an owner who wants to approve
    everything."""
    if plan is None or plan.is_empty() or new_doc is None:
        return None
    ticker = str(new_doc.position.ticker).upper()
    state = account_state(broker)
    equity = state["equity"] if state else None
    limit, source = _source(plan, ticker)
    findings: list[dict] = []
    fit: dict = {"code": "fit_none"}
    unknown = False
    words = sum(1 for r in plan.rules if r.kind == "text")

    def weight(doc: Any, attr: str) -> Decimal | None:
        if doc is None:
            return None
        pos = doc.position
        w = getattr(pos, f"{attr}_weight", None)
        if w is not None:
            return Decimal(str(w))
        v = getattr(pos, f"{attr}_value", None)
        if v is not None and equity:
            return Decimal(str(v)) / equity
        if v is not None:
            nonlocal unknown
            unknown = True  # a dollar target and no readable account
        return None

    worst: Decimal | None = None
    for attr, what in (("max", "cap"), ("target", "target")):
        new_w = weight(new_doc, attr)
        if new_w is None:
            continue
        worst = new_w if worst is None else max(worst, new_w)
        if limit is None:
            continue
        old_w = None if is_new else weight(old_doc, attr)
        if new_w > limit:
            touched = is_new or old_w is None or new_w != old_w
            findings.append({"code": "rev_over" if touched else "rev_still_over",
                             "severity": "breaks" if touched else "stretches",
                             "ticker": ticker, "what": what, "after": _f(new_w),
                             "limit": _f(limit), **source})
        fit = {"code": "fit_rev", "ticker": ticker, "what": what, "after": _f(new_w),
               "limit": _f(limit), **source}
        if attr == "max":
            break  # the cap is the binding number; the target sits under it
    if state is not None and worst is not None:
        for theme in plan.themes_of(ticker):
            cap = plan.theme_limits.get(theme)
            if cap is None:
                continue
            others = sum((state["held"].get(m, {}).get("value", Decimal(0))
                          for m in plan.themes[theme] if m != ticker), Decimal(0))
            share = others / state["equity"] + worst
            if share > cap:
                findings.append({"code": "theme_over", "severity": "breaks", "theme": theme,
                                 "after": _f(share), "limit": _f(cap)})
            elif share >= cap * NEAR:
                findings.append({"code": "theme_near", "severity": "stretches",
                                 "theme": theme, "after": _f(share), "limit": _f(cap)})
    new_auth = str(getattr(getattr(new_doc, "authorization", None), "value", "") or "")
    old_auth = str(getattr(getattr(old_doc, "authorization", None), "value", "") or "")
    if plan.involvement == "hands_on" and new_auth == "auto" and (is_new or old_auth != "auto"):
        findings.append({"code": "rev_auto", "severity": "stretches", "ticker": ticker})
    if unknown and fit.get("code") == "fit_none" and limit is not None:
        fit = {"code": "fit_unknown"}
    return _result(findings, fit, words)


# ---------------------------------------------------------------------------
# Rendering.
# ---------------------------------------------------------------------------

_TEXT = {
    "name_over": "takes {ticker} to {after} of the portfolio; {source} is {limit}.",
    "name_near": "takes {ticker} to {after} of the portfolio, close to {source} of {limit}.",
    "theme_over": "takes the {theme} theme to {after} of the portfolio; your limit for it "
                  "is {limit}.",
    "theme_near": "takes the {theme} theme to {after} of the portfolio, close to your limit "
                  "of {limit}.",
    "cash_under": "leaves {after} in cash ({after_pct}); your cash floor is {floor}.",
    "cash_near": "leaves {after} in cash ({after_pct}), close to your cash floor of {floor}.",
    "loss_past": "the portfolio is {drop} below its high; you said you can stand {limit}.",
    "rule_loser": "{ticker} is {loss} below your average cost; your rule: \"{rule}\".",
    "rule_rebuy": "you sold {ticker} {days} days ago; your rule: \"{rule}\".",
    "rule_rebuy_today": "you sold {ticker} today; your rule: \"{rule}\".",
    "rule_rebuy_1": "you sold {ticker} yesterday; your rule: \"{rule}\".",
    "fit_theme": "the {theme} theme would be {after} of the portfolio (your limit for it: "
                 "{limit}).",
    "fit_unknown": "the size could not be priced, so the plan's limits were not checked.",
    "rule_buys_week": "this would be buy number {n} this week; your rule: \"{rule}\".",
    "target_over": "takes {label} to {after} of the portfolio; your target for it is {target}.",
    "rev_over": "sets {ticker}'s {what} to {after}; {source} is {limit}.",
    "rev_still_over": "leaves {ticker}'s {what} at {after}, above {source} of {limit} (this "
                      "change does not touch it).",
    "rev_auto": "lets the agent trade {ticker} without asking; you said you want to approve "
                "every trade.",
    "fit_name": "{ticker} would be {after} of the portfolio ({source}: {limit}).",
    "fit_no_limit": "{ticker} would be {after} of the portfolio; your plan sets no limit "
                    "for it.",
    "fit_sell": "lowers {ticker} to {after} of the portfolio.",
    "fit_rev": "{ticker}'s {what} is {after} ({source}: {limit}).",
    "fit_none": "nothing in your plan limits this.",
}
_PCT_KEYS = ("after", "limit", "after_pct", "drop", "loss", "target")
_SOURCE_WORDS = {"your limit per name": "your limit for any one stock"}
_MONEY_CODES = ("cash_under", "cash_near")


def finding_text(finding: dict, lang: str = "en") -> str:
    """One finding as a sentence in `lang`, numbers formatted."""
    code = finding.get("code", "")
    if code == "rule_rebuy" and not finding.get("days"):
        code = "rule_rebuy_today"
    elif code == "rule_rebuy" and finding.get("days") == 1:
        code = "rule_rebuy_1"
    template = _TEXT.get(code)
    if template is None:
        return ""
    params = dict(finding)
    if "rule" in params:  # the owner's words sit inside quotes: keep them there
        params["rule"] = str(params["rule"]).replace('"', "'").replace("“", "'").replace("”", "'")
    # A number just past its limit must not read the same as the limit
    # ("10.0% ... limit 10.0%"): show two decimals when one would hide it.
    fine = (_dec(params.get("after")) is not None and _dec(params.get("limit")) is not None
            and code not in _MONEY_CODES and _dec(params["after"]) != _dec(params["limit"])
            and pct(_dec(params["after"])) == pct(_dec(params["limit"])))
    for key in _PCT_KEYS:
        value = _dec(params.get(key))
        if value is None:
            continue
        if key == "after" and code in _MONEY_CODES:
            params[key] = money(value) if value >= 0 else f"−{money(-value)}"
        elif fine and key in ("after", "limit"):
            params[key] = f"{(value * 100).quantize(Decimal('0.01'))}%"
        else:
            params[key] = pct(value)
    if "source" in params:
        # Stored findings say "your limit per name"; the owner reads plain
        # words. The stored value is left as it is.
        source = _SOURCE_WORDS.get(params["source"], params["source"])
        params["source"] = i18n.tr(lang, source, ticker=params.get("source_ticker", ""))
    if "what" in params:
        params["what"] = i18n.tr(lang, params["what"])
    try:
        return i18n.tr(lang, template, **params)
    except (KeyError, IndexError):
        return ""


def sentences(check: dict | None, lang: str = "en") -> list[str]:
    """Every finding as a sentence, worst first ([] when it fits)."""
    if not check or not isinstance(check.get("findings"), list):
        return []
    return [s for s in (finding_text(f, lang) for f in check["findings"]
                        if isinstance(f, dict)) if s]


def line(check: dict | None, lang: str = "en") -> str:
    """`Plan check: breaks — takes ACME to 15.0% of the portfolio; your
    limit per name is 10.0%. (+1 more)`, or "" without a check."""
    if not check:
        return ""
    try:
        found = sentences(check, lang)
        if found:
            text = found[0] + (i18n.tr(lang, " (+{n} more)", n=len(found) - 1)
                               if len(found) > 1 else "")
        else:
            fit = check.get("fit") if isinstance(check.get("fit"), dict) else None
            text = finding_text(fit or {"code": "fit_none"}, lang) or \
                i18n.tr(lang, _TEXT["fit_none"])
            if check.get("unchecked_rules"):
                text += i18n.tr(lang, " {n} of your own rules are in words and were not "
                                      "checked here.", n=int(check["unchecked_rules"]))
        return i18n.tr(lang, "Plan check: {verdict} — {text}",
                       verdict=i18n.tr(lang, check.get("verdict", "fits")), text=text)
    except Exception:  # noqa: BLE001 — a line that cannot be drawn is left out
        return ""


# Option orders get no plan check (yet). Where the plan check is on, their
# cards say so in one line instead of staying silent.
OPTIONS_NOTE = "Plan check: not done. It does not cover options yet."

i18n.register({OPTIONS_NOTE: "计划检查：未进行。目前还不覆盖期权。"})


def options_note(lang: str = "en") -> str:
    return i18n.tr(lang, OPTIONS_NOTE)


def stored(row: Any) -> dict | None:
    """The plan check recorded on a review row's snapshot, if any."""
    try:
        snap = json.loads(row["snapshot"] or "{}")
    except (TypeError, ValueError, KeyError, IndexError):
        return None
    check = snap.get("plan_check") if isinstance(snap, dict) else None
    return check if isinstance(check, dict) and check.get("verdict") in ORDER else None


# ---------------------------------------------------------------------------
# Sizing help and the account against the plan.
# ---------------------------------------------------------------------------

def allowed_size(plan: PlanProfile | None, *, broker: Any, data: Any = None,
                 ticker: str, waiting: Any = None) -> dict | None:
    """How much more of `ticker` the plan allows right now, and which
    limit decides it: `{"room", "binding", "rooms": [{"what", "room",
    ...}], "price", "shares"}`. `room` is None when the plan sets no limit
    that applies (the plan is then silent, not permissive). `waiting` is
    `waiting_buys`: buys already queued count against every limit, as they
    do in `check_order`, so a size given here is not then flagged there."""
    if plan is None or plan.is_empty():
        return None
    state = account_state(broker)
    if state is None:
        return None
    ticker = ticker.upper()
    equity = state["equity"]
    waiting = waiting if isinstance(waiting, dict) else {}
    queued = _dec(waiting.get(ticker)) or Decimal(0)
    queued_all = sum((v for k, v in waiting.items() if k not in _NOT_TICKER_KEYS),
                     Decimal(0))

    def _waiting_words(amount: Decimal) -> str:
        return f", and {money(amount)} more is waiting for approval" if amount > 0 else ""

    held = state["held"].get(ticker, {}).get("value", Decimal(0))
    rooms: list[dict] = []
    limit, source = _source(plan, ticker)
    if limit is not None:
        where = (f"your limit for {ticker}" if "source_ticker" in source
                 else "your limit for any one stock")
        rooms.append({"what": f"{where} is {pct(limit)} of {_exact(equity)} = "
                              f"{_exact(limit * equity)}; you hold {_exact(held)} of {ticker}"
                              + _waiting_words(queued),
                      "room": limit * equity - held - queued})
    for theme in plan.themes_of(ticker):
        cap = plan.theme_limits.get(theme)
        if cap is None:
            continue
        total = sum((state["held"].get(m, {}).get("value", Decimal(0))
                     for m in plan.themes[theme]), Decimal(0))
        theme_queued = sum((_dec(waiting.get(m)) or Decimal(0) for m in plan.themes[theme]),
                           Decimal(0))
        rooms.append({"what": f"your limit for the {theme} theme is {pct(cap)} = "
                              f"{_exact(cap * equity)}; the theme holds {_exact(total)}"
                              + _waiting_words(theme_queued),
                      "room": cap * equity - total - theme_queued})
    floor = _cash_floor(plan, equity)
    if floor is not None and state["cash"] is not None:
        rooms.append({"what": f"you have {_exact(state['cash'])} in cash and your floor is "
                              f"{floor[1]}" + _waiting_words(queued_all),
                      "room": state["cash"] - floor[0] - queued_all})
    price = None
    if data is not None:
        try:
            price = _dec(data.get_quote(ticker).price)
        except Exception:  # noqa: BLE001
            price = None
    unvalued = int(waiting.get(UNVALUED, 0) or 0)
    if not rooms:
        return {"ticker": ticker, "room": None, "binding": "", "rooms": [], "price": price,
                "shares": None, "equity": equity, "unvalued": unvalued}
    binding = min(rooms, key=lambda r: r["room"])
    # Whole dollars, rounded DOWN: a buy of exactly this size must still fit.
    room = max(binding["room"], Decimal(0)).to_integral_value(rounding="ROUND_FLOOR")
    shares = (room / price).to_integral_value(rounding="ROUND_FLOOR") if price else None
    return {"ticker": ticker, "room": room, "binding": binding["what"], "rooms": rooms,
            "price": price, "shares": shares, "equity": equity, "unvalued": unvalued}


def safety_rooms(limits: Any, *, broker: Any, ticker: str) -> list[dict]:
    """How big one buy of `ticker` may be under the safety limits (the risk
    gate's ceilings, `RiskLimits`), each with what decides it. [] when the
    limits or the account cannot be read. Advice only: the gate itself
    checks again at approval and is the one that decides."""
    if limits is None:
        return []
    state = account_state(broker)
    if state is None:
        return []
    ticker = ticker.upper()
    try:
        cap = Decimal(limits.max_order_value)
        weight = Decimal(limits.max_position_weight)
        reserve = Decimal(limits.min_cash_reserve)
    except (AttributeError, TypeError, ValueError, InvalidOperation):
        return []
    equity = state["equity"]
    held = state["held"].get(ticker, {}).get("value", Decimal(0))
    rooms = [{"what": f"the safety limit for one order is {_exact(cap)}", "room": cap}]
    rooms.append({"what": f"the safety limit for one stock is {pct(weight)} of {_exact(equity)} = "
                          f"{_exact(weight * equity)}; you hold {_exact(held)} of {ticker}",
                  "room": weight * equity - held})
    if reserve > 0 and state["cash"] is not None:
        rooms.append({"what": f"the safety limits keep at least {_exact(reserve)} in cash; "
                              f"you have {_exact(state['cash'])}",
                      "room": state["cash"] - reserve})
    return rooms


def _safety_lines(size: dict | None, safety: list[dict]) -> tuple[list[str], dict | None]:
    """`(lines, binding safety room)`: the safety limit that is smaller than
    the plan's room (or the plan sets none), else just one "also" line."""
    if not safety:
        return [], None
    tightest = min(safety, key=lambda r: r["room"])
    plan_room = size.get("room") if size else None
    if plan_room is None or tightest["room"] < plan_room:
        return [], tightest
    return [f"Also, the safety limits (Settings): {tightest['what']}; that does not bind "
            "here."], None


def size_text(size: dict | None, plan: PlanProfile | None, *, conn: Any = None,
              account: str = "paper", broker: Any = None,
              now: datetime | None = None, safety: list[dict] | None = None) -> str:
    """The `plan_size` tool result: the size the plan allows and why.

    `safety` (`safety_rooms`, optional): with it, the size reported is the
    smaller of the plan's room and the safety limits, naming which binds."""
    if size is None:
        return ("The owner has no plan yet (or the account could not be read), so there is "
                "no plan-based size. Say so; do not invent a limit.")
    text = _size_text(size, plan, conn=conn, account=account, broker=broker, now=now)
    also, binding = _safety_lines(size, safety or [])
    if binding is None:
        out = "\n".join([text, *also]) if also else text
        return out + (CEILING_NOTE if size.get("room") is not None and size["room"] > 0
                      else "")
    room = max(binding["room"], Decimal(0)).to_integral_value(rounding="ROUND_FLOOR")
    price = size.get("price")
    shares = (room / price).to_integral_value(rounding="ROUND_FLOOR") if price else None
    head = [f"Largest buy of {size['ticker']} that would go through now: up to {money(room)}"
            + (f" (about {int(shares)} sh at ${price:,.2f})" if shares is not None else "")
            + ".",
            f"Why: {binding['what']}. This is a safety limit (shown in Settings, not part of their "
            "plan). The app checks it again when they approve; an order above it is not "
            "placed even if they approve it. Tell them this in one plain sentence along "
            "with the size.",
            "Their plan alone would allow more:"]
    return "\n".join(head + [text, f"The size to give them is the smaller one, "
                                    f"{money(room)}, and say the safety limit decides it."]) \
        + (CEILING_NOTE if room > 0 else "")


# The end of every plan_size result that names a size (PLAN_PROFILE only:
# the tool exists only then). A ceiling, not a target: the model offered
# the $5,000 maximum as the default order in a real-model walk.
CEILING_NOTE = (
    "\nThis is the most the limits allow, not a suggested size. If the owner asked how much "
    "to buy and named no size: tell them this ceiling plainly, say it is not a suggested "
    "size (a smaller first step is a common way to start), and ask what size they have in "
    "mind; do not offer this maximum as the default order. If the owner already named a "
    "size and asked to buy it: do not ask them again; send that size through propose_order "
    "in this same turn and mention in one line any limit it breaks. The order card is where "
    "they approve or reject it.")


def strategy_buys(ticker: str, *, strategies: Any = None, queue: Any = None) -> str:
    """One sentence for the agent when a strategy for `ticker` could buy it
    too: an active strategy with a buy rule, or a strategy draft waiting for
    the owner with one ('' when there is none or nothing can be read). Read
    from code, so the agent need not remember it. PLAN_PROFILE only."""
    from allpath_trade.strategy.actions import ActionError, parse_action

    def buys(rules: Any) -> bool:
        for rule in rules or []:
            action = rule.get("action") if isinstance(rule, dict) else getattr(rule, "action", "")
            try:
                if parse_action(str(action or "")).kind.value in ("buy_value",
                                                                  "buy_to_target"):
                    return True
            except ActionError:
                continue
        return False

    symbol = str(ticker or "").upper()
    found: list[str] = []
    try:
        for doc in (strategies.load_all() if strategies is not None else []):
            if str(doc.position.ticker).upper() == symbol and buys(doc.rules):
                found.append(f"the active strategy {doc.id}")
    except Exception:  # noqa: BLE001 -- unreadable strategies say nothing
        pass
    try:
        import yaml

        for row in (queue.list("pending") if queue is not None else []):
            if row["kind"] != "strategy_revision" or str(row["ticker"]).upper() != symbol:
                continue
            snapshot = json.loads(row["snapshot"] or "{}")
            doc = yaml.safe_load(snapshot.get("new_yaml") or "") or {}
            if isinstance(doc, dict) and buys(doc.get("rules")):
                found.append(f"strategy draft {row['id']} ({doc.get('id', row['strategy_id'])}, "
                             "waiting for the owner's approval)")
    except Exception:  # noqa: BLE001
        pass
    if not found:
        return ""
    return (f"Note: a strategy can also buy {symbol}: {'; '.join(found)} has a rule that "
            f"buys {symbol}. Mention it to the owner in one sentence, so they know a buy now "
            "could come on top of what that strategy may buy.")


def _size_text(size: dict, plan: PlanProfile | None, *, conn: Any = None,
               account: str = "paper", broker: Any = None,
               now: datetime | None = None) -> str:
    ticker = size["ticker"]
    rule_lines: list[str] = []
    if plan is not None and broker is not None:
        state = account_state(broker)
        held = (state or {}).get("held", {}).get(ticker, {})
        for finding in _rule_findings(plan, conn=conn, account=account, ticker=ticker,
                                      held=held or {}, now=now or datetime.now(UTC)):
            rule_lines.append("Their own rule applies: " + finding_text(finding))
        for rule in plan.rules:
            if rule.kind == "text":
                rule_lines.append(f"Their own rule, in words (weigh it yourself): {rule.text}")
    if size["room"] is None:
        return "\n".join([
            f"The owner's plan sets no limit that applies to {ticker} (no per-name limit, "
            "theme limit or cash floor). Say the plan is silent on size here and ask what "
            "limit they want before proposing; do not treat silence as permission for "
            "any size.", *rule_lines])
    unvalued = int(size.get("unvalued") or 0)
    if unvalued:
        # A partial total is not the room: say plainly that it is an upper bound.
        lines = [f"Orders waiting for approval could not all be counted ({unvalued} could not "
                 "be valued), so the size the plan allows is not known exactly. Without them, "
                 f"it would be at most {money(size['room'])} for a buy of {ticker}"
                 + (f" (about {int(size['shares'])} sh at ${size['price']:,.2f})"
                    if size.get("shares") is not None else "")
                 + "; the real room is smaller by whatever those orders cost. Tell the owner "
                 "this plainly; do not present this number as the room."]
    else:
        lines = [f"Size the plan allows for a buy of {ticker} now: up to {money(size['room'])}"
                 + (f" (about {int(size['shares'])} sh at ${size['price']:,.2f})"
                    if size.get("shares") is not None else "") + "."]
    lines.append(f"Why: {size['binding']}.")
    for room in size["rooms"]:
        if room["what"] != size["binding"]:
            lines.append(f"Also: {room['what']} (room {money(max(room['room'], Decimal(0)))}).")
    if size["room"] <= 0:
        lines.append("The plan leaves no room for a buy right now. Say so plainly; if they "
                     "still want it, it is their decision.")
    lines += rule_lines
    lines.append("Tell the owner this size and the reason (in the same reply as the order "
                 "when they already named a size). This is a limit from their plan, not a "
                 "recommendation to use all of it.")
    return "\n".join(lines)


def account_findings(plan: PlanProfile | None, *, broker: Any, conn: Any = None,
                     account: str = "paper") -> list[dict]:
    """Where the account stands against the plan right now: each name and
    theme with a limit, cash against the floor, the drop from the high
    against the loss they named. Plain dicts with numbers as strings:
    `{"kind", "label", "now", "limit", "status": ok|near|over}`."""
    if plan is None or plan.is_empty():
        return []
    state = account_state(broker)
    if state is None:
        return []
    equity = state["equity"]
    out: list[dict] = []

    def status(now: Decimal, limit: Decimal) -> str:
        return "over" if now > limit else "near" if now >= limit * NEAR else "ok"

    for ticker, pos in sorted(state["held"].items()):
        limit, _source_ = _source(plan, ticker)
        share = pos["value"] / equity
        if limit is not None:
            out.append({"kind": "name", "label": ticker, "now": _f(share), "limit": _f(limit),
                        "status": status(share, limit)})
    for theme, members in sorted(plan.themes.items()):
        cap = plan.theme_limits.get(theme)
        share = sum((state["held"].get(m, {}).get("value", Decimal(0)) for m in members),
                    Decimal(0)) / equity
        if cap is not None:
            out.append({"kind": "theme", "label": theme, "now": _f(share), "limit": _f(cap),
                        "status": status(share, cap)})
    floor = _cash_floor(plan, equity)
    if floor is not None and state["cash"] is not None:
        cash_share = state["cash"] / equity
        floor_share = floor[0] / equity
        out.append({"kind": "cash", "label": "cash", "now": _f(cash_share),
                    "limit": _f(floor_share), "now_value": _f(state["cash"]),
                    "status": ("over" if state["cash"] < floor[0] else
                               "near" if state["cash"] < floor[0] * CASH_NEAR else "ok")})
    for label, target in plan.target_allocation.items():
        if label == "cash":
            now_share = (state["cash"] or Decimal(0)) / equity
        elif label in plan.themes:
            now_share = sum((state["held"].get(m, {}).get("value", Decimal(0))
                             for m in plan.themes[label]), Decimal(0)) / equity
        else:
            now_share = state["held"].get(label, {}).get("value", Decimal(0)) / equity
        out.append({"kind": "target", "label": label, "now": _f(now_share),
                    "limit": _f(target), "drift": _f(now_share - target), "status": "ok"})
    if plan.max_loss_pct is not None and conn is not None:
        drop = drawdown(conn, account, equity)
        if drop is not None:
            out.append({"kind": "loss", "label": "drop from the high", "now": _f(drop),
                        "limit": _f(plan.max_loss_pct),
                        "status": status(drop, plan.max_loss_pct)})
    return out


def standing_lines(findings: list[dict]) -> list[str]:
    """`account_findings` as plain English lines (prompts, the weekly
    review's fact sheet)."""
    lines = []
    for f in findings:
        now, limit = pct(Decimal(f["now"])), pct(Decimal(f["limit"]))
        word = {"over": "OVER", "near": "close to", "ok": "inside"}[f["status"]]
        if f["kind"] == "name":
            lines.append(f"{f['label']}: {now} of the portfolio, {word} the limit of {limit}")
        elif f["kind"] == "theme":
            lines.append(f"theme {f['label']}: {now} of the portfolio, {word} the limit "
                         f"of {limit}")
        elif f["kind"] == "cash":
            word = {"over": "UNDER", "near": "close to", "ok": "above"}[f["status"]]
            lines.append(f"cash: {now} of the portfolio, {word} the floor of {limit}")
        elif f["kind"] == "target":
            drift = Decimal(f["drift"]) * 100
            lines.append(f"target {f['label']}: {now} now against a target of {limit} "
                         f"({'+' if drift >= 0 else '−'}{abs(drift):.1f} points)")
        elif f["kind"] == "loss":
            lines.append(f"drop from the high: {now}; the owner said they can stand {limit}")
    return lines


# ---------------------------------------------------------------------------
# Recording a check on a queued review.
# ---------------------------------------------------------------------------

def _plan_for(queue: Any) -> PlanProfile | None:
    from allpath_trade.plan_profile import PlanStore

    return PlanStore(queue._conn, queue._account).get()  # noqa: SLF001 — same package


UNVALUED = "?"
_NOT_TICKER_KEYS = ("#", UNVALUED)


def waiting_buys(queue: Any, *, data: Any = None, exclude_id: int | None = None) -> dict:
    """This account's PENDING buys: dollar value by ticker, their number
    under "#", and under `UNVALUED` ("?") how many could not be valued (a
    quote failed for a share-sized order, or the queue could not be read),
    so a caller never mistakes a partial total for the whole.

    Stock orders count at their dollar size (shares at the latest quote);
    option buys at the most they can spend, as their card shows it (the
    budget of a rule's option buy, or a chosen contract's estimated
    premium), under the underlying's ticker."""
    total: dict = {}

    def _unvalued() -> None:
        total[UNVALUED] = total.get(UNVALUED, 0) + 1

    try:
        rows = list(queue.list())
    except Exception:  # noqa: BLE001 — unreadable queue: say so
        _unvalued()
        return total
    for row in rows:
        try:
            if row["kind"] not in ("order", "option_order"):
                continue
            if exclude_id is not None and int(row["id"]) == int(exclude_id):
                continue
            ticker = str(row["ticker"]).upper()
            intent = json.loads(row["intent"] or "{}")
            if row["kind"] == "option_order":
                if str(intent.get("op") or intent.get("side") or "").lower() != "buy":
                    continue
                amount = _dec(intent.get("est_premium")) or _dec(intent.get("budget"))
            else:
                if str(intent.get("side") or "").lower() != "buy":
                    continue
                amount = _dec(intent.get("notional"))
                if amount is None and _dec(intent.get("qty")) is not None:
                    price = None
                    if data is not None:
                        try:
                            price = _dec(data.get_quote(ticker).price)
                        except Exception:  # noqa: BLE001 — counted as unvalued below
                            price = None
                    amount = _dec(intent["qty"]) * price if price else None
        except Exception:  # noqa: BLE001 — an unreadable row: counted, not valued
            amount = None
        total["#"] = total.get("#", 0) + 1
        if amount is None:
            _unvalued()
            continue
        total[ticker] = total.get(ticker, Decimal(0)) + amount
    return total


def record_order(queue: Any, review_id: int, *, broker: Any, data: Any = None,
                 ticker: str, side: str, qty: Any = None, notional: Any = None,
                 price: Any = None) -> dict | None:
    """Compute the plan check for a just-queued order and store it on the
    review (`snapshot.plan_check`). No-op unless PLAN_PROFILE is on for the
    queue's account and a plan exists. Never raises: the review is queued
    either way."""
    if not enabled(queue):
        return None
    try:
        check = check_order(_plan_for(queue), broker=broker, data=data, conn=queue._conn,  # noqa: SLF001
                            account=queue._account, ticker=ticker, side=side, qty=qty,  # noqa: SLF001
                            notional=notional, price=price,
                            waiting=waiting_buys(queue, data=data,
                                                 exclude_id=int(review_id)))
        if check is not None:
            queue.merge_snapshot(int(review_id), {"plan_check": check})
        return check
    except Exception as exc:  # noqa: BLE001 — the card goes out without the line
        import sys

        print(f"[plan] check failed for #{int(review_id)}: {exc}", file=sys.stderr)
        return None


def record_revision(queue: Any, review_id: int, *, broker: Any, strategy_id: str,
                    old_yaml: str, new_yaml: str, is_new: bool = False) -> dict | None:
    """The same for a just-queued strategy revision."""
    if not enabled(queue):
        return None
    try:
        from allpath_trade.strategy.loader import StrategyValidationError, parse_strategy_text

        try:
            new_doc = parse_strategy_text(strategy_id, new_yaml)
        except StrategyValidationError:
            return None
        try:
            old_doc = parse_strategy_text(strategy_id, old_yaml) if old_yaml else None
        except StrategyValidationError:
            old_doc = None
        check = check_revision(_plan_for(queue), broker=broker, old_doc=old_doc,
                               new_doc=new_doc, is_new=is_new or old_doc is None)
        if check is not None:
            queue.merge_snapshot(int(review_id), {"plan_check": check})
        return check
    except Exception as exc:  # noqa: BLE001
        import sys

        print(f"[plan] check failed for #{int(review_id)}: {exc}", file=sys.stderr)
        return None
