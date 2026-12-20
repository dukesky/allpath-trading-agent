"""The safety limits (the risk gate, allpath_trade/risk/gate.py) in plain
words for the owner.

Display only. The gate's own reasons ("order value 40000 exceeds
max_order_value 5000") are what the gate stores and what the model reads;
nothing here changes them or how the gate decides. This module turns them
into sentences a person reads on a card, a flash message or the timeline
("one order may be at most $5,000; this one is $40,000"), and lists the
limits themselves for the plan-size advice and the Settings page.

A reason this module does not recognise is shown as the gate wrote it.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

SETTINGS_HREF = "/settings#brokerage"


def _dec(text: Any) -> Decimal | None:
    try:
        return Decimal(str(text).replace(",", "").rstrip("%"))
    except (InvalidOperation, ValueError):
        return None


def money(value: Decimal) -> str:
    return f"${value:,.0f}" if value == value.to_integral_value() else f"${value:,.2f}"


def _pct_text(raw: str) -> str:
    value = _dec(raw)
    if value is None:
        return raw
    text = f"{value.normalize():f}"
    return f"{text}%"


_PATTERNS: list[tuple[re.Pattern[str], Any]] = [
    (re.compile(r"^order value (?P<v>[\d.,]+) exceeds max_order_value (?P<m>[\d.,]+)$"),
     lambda g: (f"one order may be at most {money(_dec(g['m']))}; this one is "
                f"{money(_dec(g['v']).quantize(Decimal('0.01')))}")),
    (re.compile(r"^resulting position weight (?P<w>[\d.]+%) exceeds max_position_weight "
                r"(?P<m>[\d.]+%)$"),
     lambda g: (f"one stock may be at most {_pct_text(g['m'])} of the account; this "
                f"would make it {_pct_text(g['w'])}")),
    (re.compile(r"^daily trade limit reached \((?P<n>\d+)/(?P<m>\d+)\)$"),
     lambda g: f"at most {g['m']} trades a day, and {g['n']} were made today"),
    (re.compile(r"^buy would violate cash reserve minimum (?P<m>[\d.,]+)$"),
     lambda g: f"at least {money(_dec(g['m']))} must always stay in cash"),
    (re.compile(r"^live trading is disabled"),
     lambda g: "trading with real money is switched off"),
    (re.compile(r"^sell qty (?P<q>[\d.]+) exceeds position \((?P<h>[\d.]+) held\)$"),
     lambda g: f"you can sell at most the {_dec(g['h']).normalize():f} shares you hold"),
    (re.compile(r"^sell notional (?P<v>[\d.,]+) exceeds position value (?P<h>[\d.,]+)$"),
     lambda g: f"you can sell at most what you hold, about {money(_dec(g['h']).quantize(Decimal('0.01')))}"),
]


def plain_reason(reason: str) -> str:
    text = str(reason).strip()
    for pattern, render in _PATTERNS:
        match = pattern.match(text)
        if match:
            try:
                return render(match.groupdict())
            except (TypeError, ValueError, InvalidOperation, AttributeError):
                return text
    return text


def plain_reasons(reasons: Any) -> list[str]:
    if not isinstance(reasons, (list, tuple)):
        return []
    return [plain_reason(r) for r in reasons if str(r).strip()]


def preview_reasons(risk_preview: Any) -> list[str]:
    """The gate's reasons from a stored risk pre-check ("would be rejected:
    a; b"), or [] when it passed, was not checked, or cannot be read."""
    text = str(risk_preview or "")
    prefix = "would be rejected: "
    if not text.startswith(prefix):
        return []
    return [r.strip() for r in text[len(prefix):].split("; ") if r.strip()]


def would_stop_sentence(reasons: list[str]) -> str:
    """'This would be stopped by your safety limits: one order may be at
    most $5,000; this one is $40,000.' ('' for no reasons)."""
    words = plain_reasons(reasons)
    if not words:
        return ""
    return "This would be stopped by your safety limits: " + "; also ".join(words) + "."


def blocked_sentence(reasons: Any) -> str:
    """What the owner reads after approving an order the gate stopped."""
    words = plain_reasons(reasons) if isinstance(reasons, (list, tuple)) else []
    detail = f" ({'; '.join(words)})" if words else ""
    return f"You approved it, but it was not placed: stopped by the safety limits{detail}."


def safety_block(risk_preview: Any) -> dict | None:
    """The card's safety-limit warning from its stored pre-check, or None."""
    reasons = preview_reasons(risk_preview)
    if not reasons:
        return None
    return {"text": would_stop_sentence(reasons), "reasons": plain_reasons(reasons),
            "choices": "Make the order smaller (ask the agent), or change the limits.",
            "settings_href": SETTINGS_HREF}


def preview(gate: Any, *, broker: Any, data: Any, journal: Any, ticker: str,
            side: str, qty: Any = None, notional: Any = None) -> list[str]:
    """Dry-run the gate for an order the owner would approve, the way the
    chat order sink does: the gate's reasons, or [] when it would pass or
    could not be checked (this never invents a block)."""
    try:
        from allpath_trade.broker.base import OrderIntent, OrderSide

        intent = OrderIntent(ticker=ticker.upper(),
                             side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
                             qty=_dec(qty) if qty not in (None, "") else None,
                             notional=_dec(notional) if notional not in (None, "") else None,
                             reason="safety preview")
        price = data.get_quote(intent.ticker).price if intent.qty is not None else Decimal(0)
        decision = gate.check(intent, account=broker.get_account(),
                              positions=broker.get_positions(),
                              trades_today=journal.trades_today(),
                              is_paper=broker.is_paper, price=price, human_approved=True)
    except Exception:  # noqa: BLE001 -- a preview that cannot run says nothing
        return []
    return [] if decision.approved else list(decision.reasons)


def limit_lines(limits: Any) -> list[str]:
    """The stock-order limits as plain lines (Settings page, interview)."""
    out = []
    try:
        out.append(f"One order may be at most {money(Decimal(limits.max_order_value))}.")
        out.append(f"One stock may be at most {_pct_text(str(Decimal(limits.max_position_weight) * 100))} "
                   "of the account.")
        out.append(f"At most {int(limits.max_daily_trades)} trades a day.")
        if Decimal(limits.min_cash_reserve) > 0:
            out.append(f"At least {money(Decimal(limits.min_cash_reserve))} always stays in cash.")
    except (AttributeError, TypeError, ValueError, InvalidOperation):
        return out
    return out
