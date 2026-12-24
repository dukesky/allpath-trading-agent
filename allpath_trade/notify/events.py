from __future__ import annotations

import sys
from decimal import Decimal
from typing import Self

from allpath_trade.i18n import Localized, tr, word
from allpath_trade.store.accounts import ACCOUNTS

# Approve-by-link (Part A) is opt-in via Settings -> Access (web_base_url):
# unset (the default), a notification never carries a link at all, same as
# before that feature existed. When it IS set, `review_queued` below may
# add one -- but even then it is never your dashboard access token: it's a
# single-use, 24-hour token scoped to approving/rejecting this one item,
# dead the moment it's used or expires. This footer has to stay true in
# both cases, since it's appended to every notification regardless of
# whether that particular one carries a link.
FOOTER = ("\n\nOpen the AllPath Trade dashboard to act on this. "
          "This message never carries your dashboard access token. If "
          "you've opted into approval links under Settings, an item "
          "waiting for you may also include a one-time link scoped to "
          "just that item, valid for 24 hours and dead as soon as it's used.")


# The same statements in two lines, for a card that carries a decision brief
# (CARD_REASON_BRIEF, allpath_trade/card_brief.py): that card is meant to be
# read in a few seconds. Still true whether or not the card has a link.
BRIEF_FOOTER = ("\n\nAct on this in the AllPath Trade dashboard. This message never "
                "carries your dashboard access token; an approval link, if present, "
                "works once, for this item only, for 24 hours.")


class Subject(str):
    """A notification subject line that also carries a structured,
    secret-free description of the event (`.event`) for the machine-readable
    agent channel (notify/agent.py, AGENT_WEBHOOK_URL).

    A `str` subclass so it rides through every existing
    `notifier.send(subject, body)` call site untouched -- the human channels
    see an ordinary string, and only `AgentWebhookNotifier` looks for
    `.event`. Anything that rebuilds the string (an f-string, `+`) drops the
    attribute, which degrades to a generic "notification" event, never a
    crash.

    `.event` must never carry the body, an approve URL, or a token: it is
    posted verbatim to whatever endpoint the operator configured."""

    event: dict

    def __new__(cls, text: str, event: dict) -> Self:
        obj = super().__new__(cls, text)
        obj.event = event
        return obj


def _dec(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _prefix(account: str) -> str:
    """The `[Paper] `/`[Shadow] ` subject-line prefix for `account`
    (shadow-dual-active T7, spec §⑤: "所有事件...主题加前缀
    `[Paper]`/`[Shadow]`") -- the ONE place every builder in this module
    gets it from, so the bracket/capitalization shape can never drift
    between events.

    `account` not being one of `store.accounts.ACCOUNTS` (a caller bug --
    every real call site threads a validated account through) must NOT
    crash notification delivery, which is the whole point of this
    function existing rather than every builder inlining an f-string: it
    degrades to `""` (no prefix -- the subject reads exactly as it did
    before account-prefixing existed) and logs to stderr so the bug is
    still visible somewhere, same "never break the send" contract every
    other notify-layer failure in this codebase already follows."""
    if account not in ACCOUNTS:
        print(f"[notify] unknown account {account!r}; sending unprefixed",
             file=sys.stderr)
        return ""
    return f"[{account.capitalize()}] "


def approve_link(base_url: str, review_id: object) -> str:
    """Builds the Phase 6 one-time approve-by-link URL for a review that was
    just queued -- shared by every queueing path (sentinel.py's rule
    triggers, agent/action_tools.py's chat strategy drafts) so the URL shape
    lives in exactly one place rather than being re-derived per caller.

    Returns `""` (no link) unless BOTH the operator opted in (`base_url`
    set, Settings -> Access) AND the row actually carries a live token --
    `getattr(review_id, "token", None)` reads `ReviewHandle.token`
    (store/reviews.py) without requiring the caller's `review_id` to be
    that exact type; a plain `int` (no `.token` attribute) degrades to no
    link, same as a `ReviewHandle` built without one."""
    token = getattr(review_id, "token", None)
    if base_url and token:
        return f"{base_url}/a/{int(review_id)}?k={token}"
    return ""


def rule_triggered(*, account: str, strategy_id: str, rule_id: str, ticker: str,
                   condition: str, disposition: str, compact: bool = False,
                   price: Decimal | None = None, reason: str = "",
                   lang: str = "en") -> tuple[Subject, str]:
    """`compact` (allpath_trade/compact_cards.py, COMPACT_CARDS on for the
    account): one plain sentence instead of the three lines and footer
    below. `price` is the trigger price and `reason` a plain clause the
    caller knows to be true (why nothing was ordered); both are only used
    by the compact message. The event dict is the same either way."""
    event = {"type": "rule_triggered", "account": account, "strategy_id": strategy_id,
             "rule_id": rule_id, "ticker": ticker, "condition": condition,
             "disposition": disposition}
    if compact:
        from allpath_trade import compact_cards

        text, body = compact_cards.rule_message(
            ticker=ticker, rule_id=rule_id, condition=condition,
            disposition=disposition, price=price, reason=reason,
            prefix=_prefix(account), lang=lang)
        return Subject(text, event), _localized(body, lang)
    if lang != "en":
        subject = Subject(tr(lang, "{prefix}[AllPath] {ticker}: rule {rule_id} triggered",
                             prefix=_prefix(account), ticker=ticker, rule_id=rule_id), event)
        body = tr(lang, "Strategy {strategy_id}, rule {rule_id} triggered on {ticker}.\n"
                        "Condition: {condition}\nDisposition: {disposition}.",
                  strategy_id=strategy_id, rule_id=rule_id, ticker=ticker,
                  condition=condition, disposition=tr(lang, disposition)) + tr(lang, FOOTER)
        return subject, Localized(body, lang)
    subject = Subject(
        f"{_prefix(account)}[AllPath] {ticker}: rule {rule_id} triggered", event)
    body = (f"Strategy {strategy_id}, rule {rule_id} triggered on {ticker}.\n"
            f"Condition: {condition}\n"
            f"Disposition: {disposition}." + FOOTER)
    return subject, body


def no_buy_rule_left(*, account: str, strategy_id: str, ticker: str,
                     lang: str = "en") -> tuple[Subject, str]:
    """A position the strategy watched is gone and none of its rules can buy."""
    subject = Subject(
        tr(lang, "{prefix}[AllPath] {ticker}: position closed, no buy rule left",
           prefix=_prefix(account), ticker=ticker),
        {"type": "no_buy_rule_left", "account": account, "strategy_id": strategy_id,
         "ticker": ticker})
    body = tr(lang, "You no longer hold {ticker}, and strategy {strategy_id} has no buy rule "
                    "switched on. It will not buy {ticker} again unless you change the plan.",
              ticker=ticker, strategy_id=strategy_id)
    return subject, _localized(body, lang)


def order_result(*, account: str, ticker: str, side: str, submitted: bool,
                 detail: str, filled_qty: Decimal | None = None,
                 filled_avg_price: Decimal | None = None,
                 stop_warning: str = "", lang: str = "en") -> tuple[Subject, str]:
    """`filled_qty`/`filled_avg_price` (from the `Order` the executor
    returned, when there is one) are ONLY used for the shadow wording
    below -- paper's own body is unchanged by this task and never reads
    them.

    shadow-dual-active T7 (spec §⑤: "shadow 的订单文案 = 建议语气 +
    'place this order in your brokerage now'"): a shadow-account order
    that actually got recorded (`submitted=True` -- the ledger's own risk
    gate approved it, same field paper's executor sets) is NOT an order
    routed anywhere -- `ShadowLedger` has no real brokerage behind it, see
    broker/shadow.py -- so calling it "submitted" without qualification
    would be a lie by omission. This applies to BOTH ways a shadow order
    reaches here: a hard-rule auto-execution (`Sentinel._dispatch`'s
    AUTO+HARD branch) and a soft rule the user (or the review agent, on
    their behalf) approved (`Sentinel._agent_review`'s AUTO+SOFT
    autonomous branch or a human `ReviewQueue.approve()`) -- both paths
    funnel through the same `_notify_order`, so one wording change here
    covers both. A rejected/errored shadow order (`submitted=False`)
    never reached the ledger at all, so it keeps the same generic
    "not submitted" wording paper gets -- there is nothing to go place
    anywhere.

    C3: the SUBJECT carries the same honesty as the body. It is also the
    ntfy push title -- the one string a phone lockscreen shows -- so a
    subject reading "order submitted" over a body reading "place it
    yourself" would still tell the lie on the surface most readers see
    first, and only ever see."""
    outcome = "submitted" if submitted else "not submitted"
    shadow_order = account == "shadow" and submitted
    headline = "order recorded — place it yourself" if shadow_order else f"order {outcome}"
    subject = Subject(
        f"{_prefix(account)}[AllPath] {ticker}: {headline}",
        {"type": "order_result", "account": account, "ticker": ticker,
         "side": side, "submitted": submitted, "recorded_only": shadow_order,
         "filled_qty": _dec(filled_qty), "filled_avg_price": _dec(filled_avg_price)})
    if lang != "en":
        headline_l = (tr(lang, "order recorded — place it yourself") if shadow_order
                      else tr(lang, "order {outcome}", outcome=word(lang, outcome)))
        subject = Subject(tr(lang, "{prefix}[AllPath] {ticker}: {headline}",
                             prefix=_prefix(account), ticker=ticker, headline=headline_l),
                          subject.event)
        side_l = word(lang, side)
        if shadow_order:
            fill = ""
            if filled_qty is not None and filled_avg_price is not None:
                fill = tr(lang, ": {side} {qty} {ticker} @ ~${price}", side=side_l,
                          qty=filled_qty, ticker=ticker, price=f"{filled_avg_price:,.2f}")
            body = tr(lang, "A {side} order for {ticker} was recorded in your shadow "
                            "ledger — place this order in your brokerage now{fill}.\n{detail}",
                      side=side_l, ticker=ticker, fill=fill, detail=detail)
        else:
            body = tr(lang, "A {side} order for {ticker} was {outcome}.\n{detail}",
                      side=side_l, ticker=ticker, outcome=word(lang, outcome), detail=detail)
        body += tr(lang, FOOTER)
        if stop_warning:
            body = f"⚠ {stop_warning}\n{body}"
        return subject, Localized(body, lang)
    if shadow_order:
        fill = ""
        if filled_qty is not None and filled_avg_price is not None:
            fill = f": {side.upper()} {filled_qty} {ticker} @ ~${filled_avg_price:,.2f}"
        body = (f"A {side} order for {ticker} was recorded in your shadow "
                f"ledger — place this order in your brokerage now{fill}.\n"
                f"{detail}") + FOOTER
    else:
        body = f"A {side} order for {ticker} was {outcome}.\n{detail}" + FOOTER
    if stop_warning:
        # Ops 2026-11-06 item 6 (strategy/stops.py): a buy on a strategy
        # whose one-shot stop is already spent.
        body = f"⚠ {stop_warning}\n{body}"
    return subject, body


def drawdown_halt(*, account: str, peak: Decimal, equity: Decimal,
                  drawdown: Decimal, demoted: list[str],
                  lang: str = "en") -> tuple[Subject, str]:
    """The drawdown circuit breaker's own alert (Task 7) -- always sent
    through `self.notifier.send` directly plus `push_telegram_receipt`, NOT
    the per-strategy `_send`/`notify_email` gate every other sentinel event
    goes through: an account-level halt is not a per-strategy notification
    preference, so it must reach the operator even when every strategy on
    file happens to have `notify_email: false`."""
    subject = Subject(
        f"{_prefix(account)}[AllPath] TRADING HALTED: {drawdown:.1%} drawdown",
        {"type": "drawdown_halt", "account": account, "peak": str(peak),
         "equity": str(equity), "drawdown": str(drawdown), "demoted": list(demoted)})
    if lang != "en":
        names_l = ", ".join(demoted) if demoted else tr(lang, "none were set to auto")
        body_l = tr(
            lang, "Equity {equity} is {drawdown} below its peak {peak}.\n"
                  "The drawdown circuit breaker tripped. Auto strategies demoted to "
                  "confirm: {names}.\nNo further orders will execute without your "
                  "approval.\nTo resume: review the account, restore strategies to auto "
                  "deliberately, then reset the breaker from the repo directory:\n"
                  "{command}\nYou will get another alert at each further 5% below the "
                  "peak while it stays tripped.",
            equity=f"${equity:,.2f}", drawdown=f"{drawdown:.1%}", peak=f"${peak:,.2f}",
            names=names_l, command=_reset_command(account)) + tr(lang, FOOTER)
        return (Subject(tr(lang, "{prefix}[AllPath] TRADING HALTED: {drawdown} drawdown",
                           prefix=_prefix(account), drawdown=f"{drawdown:.1%}"),
                        subject.event), Localized(body_l, lang))
    names = ", ".join(demoted) if demoted else "none were set to auto"
    body = (f"Equity ${equity:,.2f} is {drawdown:.1%} below its peak "
            f"${peak:,.2f}.\n"
            f"The drawdown circuit breaker tripped. Auto strategies demoted "
            f"to confirm: {names}.\n"
            "No further orders will execute without your approval.\n"
            "To resume: review the account, restore strategies to auto "
            "deliberately, then reset the breaker from the repo directory:\n"
            f"{_reset_command(account)}\n"
            "You will get another alert at each further 5% below the peak "
            "while it stays tripped." + FOOTER)
    return subject, body


def _reset_command(account: str) -> str:
    return f"uv run allpath-trade breaker reset --account {account}"


def drawdown_deepening(*, account: str, peak: Decimal, equity: Decimal,
                       drawdown: Decimal, level: Decimal,
                       tripped_at: str, lang: str = "en") -> tuple[Subject, str]:
    """Ops 2026-11-06: the breaker freezes its peak once tripped and used to
    say nothing more however far equity fell. Sent (like `drawdown_halt`,
    straight to the notifier + Telegram) at each further 5% step below the
    frozen peak. Nothing new is demoted or blocked."""
    subject = Subject(
        f"{_prefix(account)}[AllPath] DRAWDOWN STILL FALLING: {drawdown:.1%} below peak",
        {"type": "drawdown_deepening", "account": account, "peak": str(peak),
         "equity": str(equity), "drawdown": str(drawdown), "level": str(level)})
    if lang != "en":
        body_l = tr(
            lang, "Equity {equity} is now {drawdown} below the frozen peak {peak}, past "
                  "the {level} mark.\nThe drawdown breaker has been tripped since {since} "
                  "UTC and is still tripped; nothing new was demoted.\nReview the account. "
                  "To reset the breaker, from the repo directory:\n{command}",
            equity=f"${equity:,.2f}", drawdown=f"{drawdown:.1%}", peak=f"${peak:,.2f}",
            level=f"{level:.0%}", since=tripped_at[:16],
            command=_reset_command(account)) + tr(lang, FOOTER)
        return (Subject(tr(lang, "{prefix}[AllPath] DRAWDOWN STILL FALLING: {drawdown} "
                                 "below peak", prefix=_prefix(account),
                           drawdown=f"{drawdown:.1%}"), subject.event),
                Localized(body_l, lang))
    body = (f"Equity ${equity:,.2f} is now {drawdown:.1%} below the frozen "
            f"peak ${peak:,.2f}, past the {level:.0%} mark.\n"
            f"The drawdown breaker has been tripped since {tripped_at[:16]} UTC "
            "and is still tripped; nothing new was demoted.\n"
            "Review the account. To reset the breaker, from the repo directory:\n"
            f"{_reset_command(account)}" + FOOTER)
    return subject, body


def review_queued(*, account: str, review_id: int, ticker: str, action: str,
                  strategy_id: str, recommendation: str = "",
                  trigger_price: str = "", est_shares: str = "",
                  approve_url: str = "", kind: str = "order",
                  option_preview: str = "",
                  no_analysis_reason: str = "",
                  stop_warning: str = "",
                  brief: dict | None = None,
                  compact: dict | None = None,
                  lang: str = "en", shadow_line: str = "",
                  notes: list[str] | None = None) -> tuple[Subject, str]:
    """`_review_queued` plus `notes` (allpath_trade/card_notes.py): plain
    lines placed under the card's first block, whatever its layout."""
    subject, body = _review_queued(
        account=account, review_id=review_id, ticker=ticker, action=action,
        strategy_id=strategy_id, recommendation=recommendation, trigger_price=trigger_price,
        est_shares=est_shares, approve_url=approve_url, kind=kind,
        option_preview=option_preview, no_analysis_reason=no_analysis_reason,
        stop_warning=stop_warning, brief=brief, compact=compact, lang=lang,
        shadow_line=shadow_line)
    return subject, _with_notes(body, notes) if notes else body


def _with_notes(body: str, notes: list[str]) -> str:
    """`body` with `notes` at the end of its first block. The body's own type
    and attributes (footer, language, card format) are kept."""
    def add(text: str) -> str:
        head, gap, rest = text.partition("\n\n")
        return "\n".join([head, *notes]) + gap + rest

    text = add(str(body))
    if type(body) is str:
        return text
    new = str.__new__(type(body), text)
    new.__dict__.update(body.__dict__)
    if "email" in body.__dict__:  # CardBody: the same text with its footer
        new.email = add(body.email)
    return new


def _review_queued(*, account: str, review_id: int, ticker: str, action: str,
                   strategy_id: str, recommendation: str = "",
                   trigger_price: str = "", est_shares: str = "",
                   approve_url: str = "", kind: str = "order",
                   option_preview: str = "",
                   no_analysis_reason: str = "",
                   stop_warning: str = "",
                   brief: dict | None = None,
                   compact: dict | None = None,
                   lang: str = "en", shadow_line: str = "") -> tuple[Subject, str]:
    """`trigger_price`/`est_shares` are the price context available at the
    instant this item was queued (Part B) -- the same sample the rule
    triggered on, not a second, separately-fetched "live" quote (the
    sentinel has no cheap way to requote here, and a second number this
    close in time to the first would only look like independent
    confirmation it isn't). `approve_url`, when non-empty, is the one place
    a notification body ever carries a link -- see FOOTER's docstring for
    why that's still opt-in and safe to describe truthfully there.

    M2: `ticker` is `""` for a ticker-less shadow ledger edit (set_cash,
    import, reset -- agent/shadow_tools.py, web/routes/settings.py's CSV/
    reset routes), which used to leave a bare "[AllPath] : waiting for
    your approval" subject and a "Proposed: ... on " body line with
    nothing after "on". "Ledger" stands in as the subject noun for these
    -- honest (it IS the shadow ledger being changed) without inventing a
    ticker that was never there.

    shadow-dual-active T7: `kind` (default `"order"`, matching every
    pre-existing caller -- sentinel.py's soft-rule/confirm triggers and
    web/order_sink.py's chat order proposals both queue an actual order)
    is the ONE thing that decides whether the shadow "you'll place it
    yourself" clause below applies. It does NOT apply to a
    `kind="strategy_revision"` draft (agent/action_tools.py) -- approving
    that writes a strategy file, not an order -- nor to
    `kind="shadow_edit"` (agent/shadow_tools.py, web/routes/settings.py's
    CSV/reset routes) -- that message is already about the ledger edit
    itself, and a second "you'll place it yourself" line there would be
    actively confusing (there is nothing to place; the edit IS the whole
    action). Spec §⑤: "shadow 的订单文案 = 建议语气 + ...", applied to the
    queued-review case as "if approved, you'll place it yourself".

    `option_preview`, when non-empty, adds a line describing the option order
    context (e.g., "2x NVDA261016C00220000 ≈ $930.00").

    `no_analysis_reason`, when non-empty, puts a "⚠ No agent analysis: ..."
    warning on the FIRST line (ops 2026-11-06: reviews with an empty
    analysis read like normal cards and were approved blind for a week).

    `brief` (allpath_trade/card_brief.py, CARD_REASON_BRIEF) is the review's
    stored decision brief. When given, its "Why / Risk / Plan" lines go
    right under the action lines (proposal, strategy, price, size), and the
    card gets shorter around them: the recommendation line keeps only the
    verdict (the " — <reasoning excerpt>" tail is dropped; the full
    reasoning stays on the review and on the Pending/approve pages) and
    the footer is `BRIEF_FOOTER`. Warnings, the shadow "you'll place it
    yourself" line and the approve link are unchanged. None (the flag off,
    or no usable brief) gives exactly the old body.

    `compact` (allpath_trade/compact_cards.py, COMPACT_CARDS on for the
    account) is None for the classic card. A dict asks for the compact
    card of an order (keys `side`, `notional`, `qty`, `price`, `source`),
    an option order, or a strategy revision (keys `old_yaml`, `new_yaml`,
    `is_new`, `rationale`, `effect`, `web_base_url`); every other kind
    (a shadow ledger edit) keeps the classic card. The compact body is a
    `compact_cards.CardBody`; the event dict is the same either way."""
    subject_noun = ticker or "Ledger"
    # int(): `review_id` is usually a ReviewHandle, whose `.token` must never
    # reach the event (see Subject's docstring).
    event = {"type": "review_queued", "account": account, "review_id": int(review_id),
             "kind": kind, "ticker": ticker, "strategy_id": strategy_id,
             "action": action,
             "next": f"allpath-trade reviews --account {account} list --json"}
    if compact is not None and kind in ("order", "option_order", "strategy_revision"):
        from allpath_trade import compact_cards

        try:
            if kind == "strategy_revision":
                text, card = compact_cards.revision_card(
                    account=account, review_id=int(review_id), ticker=ticker,
                    strategy_id=strategy_id, old_yaml=compact.get("old_yaml", ""),
                    new_yaml=compact.get("new_yaml", ""),
                    is_new=bool(compact.get("is_new")),
                    rationale=compact.get("rationale", ""), brief=brief,
                    effect=compact.get("effect", ""), approve_url=approve_url,
                    web_base_url=compact.get("web_base_url", ""),
                    prefix=_prefix(account),
                    hold_reason=compact.get("hold_reason", ""), lang=lang,
                    **({"decision": compact["decision"]} if compact.get("decision")
                       is not None else {}))
            else:
                # An option order's `price` is the underlying's: not shown
                # next to an option action, where it reads as the premium.
                text, card = compact_cards.order_card(
                    account=account, review_id=int(review_id), ticker=ticker,
                    action=action, recommendation=recommendation, brief=brief,
                    kind=kind, side=compact.get("side", ""),
                    notional=compact.get("notional"), qty=compact.get("qty"),
                    price=compact.get("price") if kind == "order" else None,
                    source=compact.get("source", ""), option_preview=option_preview,
                    no_analysis_reason=no_analysis_reason, stop_warning=stop_warning,
                    approve_url=approve_url, prefix=_prefix(account), lang=lang,
                    shadow_line=shadow_line,
                    **({"decision": compact["decision"]} if compact.get("decision")
                       is not None else {}))
            return Subject(text, event), card
        except Exception as exc:  # noqa: BLE001 — fall back to the classic card
            print(f"[notify] compact card failed for #{int(review_id)}, sending the "
                  f"classic card: {exc}", file=sys.stderr)
    if lang != "en":
        return _review_queued_localized(
            lang, event, account=account, review_id=review_id, ticker=ticker,
            action=action, strategy_id=strategy_id, recommendation=recommendation,
            trigger_price=trigger_price, est_shares=est_shares, approve_url=approve_url,
            kind=kind, option_preview=option_preview,
            no_analysis_reason=no_analysis_reason, stop_warning=stop_warning, brief=brief,
            shadow_line=shadow_line)
    subject = Subject(
        f"{_prefix(account)}[AllPath] {subject_noun}: waiting for your approval", event)
    proposed = f"Proposed: {action} on {ticker}" if ticker else f"Proposed: {action}"
    lines = [f"Item #{review_id} is waiting for you.", proposed]
    if no_analysis_reason:
        lines.insert(0, f"⚠ No agent analysis: {no_analysis_reason}")
    if stop_warning:
        # Ops 2026-11-06 item 6 (strategy/stops.py): spent one-shot stop.
        lines.insert(1 if no_analysis_reason else 0, f"⚠ {stop_warning}")
    if strategy_id:
        lines.append(f"Strategy: {strategy_id}")
    if trigger_price:
        lines.append(f"Price at trigger: {trigger_price}")
    if est_shares:
        lines.append(f"Est. size: ~{est_shares} shares at that price")
    if option_preview:
        lines.append(f"Option order at trigger: {option_preview} — re-priced and "
                     "re-checked when you approve")
    if brief:
        from allpath_trade.card_brief import brief_lines

        lines.extend(brief_lines(brief))
    if recommendation and brief:
        # Callers pass "<verdict> — <reasoning excerpt>"; the brief replaces
        # the excerpt.
        lines.append(f"The agent recommends: {recommendation.split(' — ', 1)[0]}")
    elif recommendation:
        lines.append(f"The agent recommends: {recommendation}")
    if account == "shadow" and kind == "order" and shadow_line:
        # Act-prompt cards (allpath_trade/advisor.py): the caller's own line.
        lines.append(shadow_line)
    elif account == "shadow" and kind == "order":
        lines.append("If approved, you'll place it yourself — approving here "
                     "only records it in your shadow ledger.")
    body = "\n".join(lines)
    if approve_url:
        body += f"\nReview & approve: {approve_url}"
    return subject, body + (BRIEF_FOOTER if brief else FOOTER)


def daily_digest(*, account: str, triggers: int, trades: int, pending: int,
                 llm_cost: str = "", llm_health: str = "",
                 no_stop: str = "", lang: str = "en") -> tuple[Subject, str]:
    """`llm_cost`, when non-empty, is one extra line naming today's
    estimated LLM spend (store/llm_usage.py + llm/prices.py) -- the caller
    (scheduler.py's `_send_daily_digest`) only ever passes a non-empty
    string when there was actually usage to report, so this stays the same
    silent no-op it always was on a day with no LLM calls at all.

    shadow-dual-active T7: one digest per account now (scheduler.py's
    `_send_daily_digest` calls this once per entry in `ACCOUNTS`) -- the
    body names which account it's about, and for shadow says "recorded"
    rather than "trade(s)", matching order_result's own "recorded, not
    executed" honesty. `account not in ACCOUNTS` (same degrade as
    `_prefix`) falls back to the original unlabeled "Today: ..." wording
    rather than guessing."""
    subject = Subject(
        f"{_prefix(account)}[AllPath] Daily summary",
        {"type": "daily_digest", "account": account, "triggers": triggers,
         "trades": trades, "pending": pending})
    if lang != "en" and account == "shadow":
        body = tr(lang, "Shadow account today: {triggers} rule trigger(s), "
                        "{trades} order(s) recorded, "
                        "{pending} item(s) still waiting for your approval.",
                  triggers=triggers, trades=trades, pending=pending)
        if llm_cost:
            body += tr(lang, "\nEstimated LLM cost today (all accounts): {cost} "
                             "(see Settings -> Usage).", cost=llm_cost)
        for extra in (llm_health, no_stop):
            if extra:
                body += f"\n{extra}"
        return (Subject(tr(lang, "{prefix}[AllPath] Daily summary", prefix=_prefix(account)),
                        subject.event), Localized(body + tr(lang, FOOTER), lang))
    if account == "shadow":
        body = (f"Shadow account today: {triggers} rule trigger(s), "
                f"{trades} order(s) recorded, "
                f"{pending} item(s) still waiting for your approval.")
    elif account == "paper":
        body = (f"Paper account today: {triggers} rule trigger(s), "
                f"{trades} trade(s), "
                f"{pending} item(s) still waiting for your approval.")
    else:
        body = (f"Today: {triggers} rule trigger(s), {trades} trade(s), "
                f"{pending} item(s) still waiting for your approval.")
    if llm_cost:
        # shadow-dual-active T7: `LLMUsage` (store/llm_usage.py) is process-
        # wide, not per-account -- both accounts' reflection/review calls
        # land in the same table -- so with one digest per account now
        # (scheduler.py's `_send_daily_digest`), this line is the SAME
        # combined total in both accounts' digests. "(all accounts)" says
        # so explicitly rather than reading as if this one account alone
        # spent that much.
        body += f"\nEstimated LLM cost today (all accounts): {llm_cost} (see Settings -> Usage)."
    if llm_health:
        # Ops 2026-11-06: llm/health.py's per-tier "last OK / failed today"
        # line -- process-wide, like the cost line above.
        body += f"\n{llm_health}"
    if no_stop:
        # Ops 2026-11-06 item 6: held positions whose one-shot stop is spent
        # (strategy/stops.py's no_armed_stop_line), per account.
        body += f"\n{no_stop}"
    return subject, body + FOOTER


def daily_report(*, account: str, date: str, summary: str, body: str,
                 lang: str = "en") -> tuple[Subject, str]:
    """The end-of-day reflection notification (Phase 6). `summary` (the
    short push-friendly text the reflection itself produced) leads the full
    body so an email/console reader gets the punchy version before the full
    report; `send_report` (notify/base.py) is what routes `summary` alone
    to a push channel and this whole `full_body` to email/console."""
    subject = Subject(
        f"{_prefix(account)}[AllPath] Daily reflection {date}",
        {"type": "daily_report", "account": account, "date": date})
    if lang != "en":
        return (Subject(tr(lang, "{prefix}[AllPath] Daily reflection {date}",
                           prefix=_prefix(account), date=date), subject.event),
                Localized(f"{summary}\n\n{body}" + tr(lang, FOOTER), lang))
    full_body = f"{summary}\n\n{body}" + FOOTER
    return subject, full_body


def _localized(body: str, lang: str) -> str:
    """`body` tagged with its language when it is not English (a compact
    card already carries `.lang`)."""
    if lang == "en" or getattr(body, "lang", None):
        return body
    return Localized(body, lang)


def _review_queued_localized(lang: str, event: dict, *, account: str, review_id: int,
                             ticker: str, action: str, strategy_id: str,
                             recommendation: str, trigger_price: str, est_shares: str,
                             approve_url: str, kind: str, option_preview: str,
                             no_analysis_reason: str, stop_warning: str,
                             brief: dict | None, shadow_line: str = "") -> tuple[Subject, str]:
    """The classic review card in another language: the same lines in the
    same order as `review_queued` builds them in English."""
    subject = Subject(tr(lang, "{prefix}[AllPath] {noun}: waiting for your approval",
                         prefix=_prefix(account), noun=ticker or word(lang, "ledger")), event)
    from allpath_trade.i18n import ledger_title

    action = ledger_title(lang, action) if kind == "shadow_edit" else action
    proposed = (tr(lang, "Proposed: {action} on {ticker}", action=action, ticker=ticker)
                if ticker else tr(lang, "Proposed: {action}", action=action))
    lines = [tr(lang, "Item #{review_id} is waiting for you.", review_id=review_id), proposed]
    if no_analysis_reason:
        lines.insert(0, tr(lang, "⚠ No agent analysis: {reason}",
                           reason=tr(lang, no_analysis_reason)))
    if stop_warning:
        lines.insert(1 if no_analysis_reason else 0, f"⚠ {stop_warning}")
    if strategy_id:
        lines.append(tr(lang, "Strategy: {strategy_id}", strategy_id=strategy_id))
    if trigger_price:
        lines.append(tr(lang, "Price at trigger: {price}", price=trigger_price))
    if est_shares:
        lines.append(tr(lang, "Est. size: ~{shares} shares at that price", shares=est_shares))
    if option_preview:
        lines.append(tr(lang, "Option order at trigger: {preview} — re-priced and "
                              "re-checked when you approve", preview=option_preview))
    if brief:
        from allpath_trade.card_brief import brief_lines

        lines.extend(brief_lines(brief, lang))
    if recommendation:
        verdict, _sep, tail = recommendation.partition(" — ")
        shown = word(lang, verdict) if brief or not tail else f"{word(lang, verdict)} — {tail}"
        lines.append(tr(lang, "The agent recommends: {recommendation}", recommendation=shown))
    if account == "shadow" and kind == "order":
        lines.append(shadow_line or tr(
            lang, "If approved, you'll place it yourself — approving here "
                  "only records it in your shadow ledger."))
    body = "\n".join(lines)
    if approve_url:
        body += tr(lang, "\nReview & approve: {url}", url=approve_url)
    return subject, Localized(body + tr(lang, BRIEF_FOOTER if brief else FOOTER), lang)
