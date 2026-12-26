"""Impulse guard (IMPULSE_GUARD / SHADOW_IMPULSE_GUARD), V2 tracks B4 and D3.

When the owner asks in chat for a trade, `propose_order` first runs a cheap
deterministic check of that trade against the owner's own plan:

the active strategies and their rules (track B)
- no active strategy covers the ticker;
- the strategy's bias points the other way (buying a bearish one, selling a
  bullish one);
- a buy takes the position past the strategy's `max_weight` / `max_value`
  (or, without one, well past its target);
- the strategy's own buy rule only buys below a price, and the price is
  above it now;
- a sell takes the position below the strategy's target weight;

and, where PLAN_PROFILE is on too, the long-term plan (track D,
allpath_trade/plan_check.py): a limit per name or theme, the cash floor, or
one of the rules the owner set for themselves would be broken.

Track B left the confirmation to the model (`plan_confirmed=true`, which it
could send on its first call). Track D moves it into code. A conflicting
order is not queued: it is RECORDED as a cooling-off (`trade_cooloffs`) with
the conflict stated plainly, and the order card is created only when

- the owner says yes in a LATER chat message (owner_confirm.py checks the
  stored turns; the model cannot write one), and the agent then repeats the
  same `propose_order` call, or
- the owner presses "I still want it" on the Plan page.

It warns and slows; it never blocks a decision the owner confirmed, never
changes a size, and never touches the risk gate. The card of a confirmed
order says it was confirmed after a second look. An open cooling-off lapses
after COOLOFF_HOURS; asking again starts a fresh one.

With the flag off nothing here runs."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

FLAG = "impulse_guard"

COOLOFF_HOURS = 72

GUIDANCE = (
    " Before proposing a trade the owner asked for, compare it with their "
    "long-term plan (profile, each strategy's thesis and rules). The tool "
    "checks the plan itself: a trade that conflicts with it is not queued but "
    "recorded as a cooling-off, and you are told what to say. It is queued "
    "when the owner confirms in a later message and you call this tool again "
    "with the same ticker, side and size. You cannot confirm for them.")


# Chat system-prompt section, only for an account with IMPULSE_GUARD or
# PLAN_PROFILE on (web/chat_service.py). Real-model walk 3: asked for a big
# order, the model declined on its own, never called propose_order, stated a
# plan fact that was wrong and lectured; its order reasons were written about
# the owner ("Owner wants..."); and it said "Pending" for "Action needed".
TRADE_REQUEST_NOTE = """\

## When the owner asks for a trade
- When the owner asks you to buy or sell, send it through propose_order
  (after plan_size, where you have it) and let the app's checks decide. Do
  not decline it yourself and do not hold it back; if they still want it
  after you have said your piece once, propose it.
- Call the tools FIRST and write nothing before them: no text before
  plan_size or propose_order in that turn. Never predict what the checks
  will do (whether it fits, pauses, gets an order card or is stopped);
  only the result says that.
- Never say what their plan or the safety limits allow or forbid unless a
  tool result in this conversation said so; then give the numbers the tool
  gave. If you do not know, call the tool.
- Do not lecture. After the result, reply in one or two sentences in the
  app's words: "order card N" (waiting under "Action needed"), "paused
  order N" (not queued until they confirm it). Never say "cooling-off",
  "trade card", "risk gate" or "Pending".
- Write the order's `reason` to the owner, in the second person: "You asked
  to buy NVDA after today's rise." Never "Owner wants ...".
- The app shows the owner what is paused or waiting under your reply; do not
  copy that text into your own reply.
- On the Desk, the list of things waiting for their approval is called
  "Action needed". Tool results may say "Pending"; always say "Action
  needed".
- A size from plan_size is the most the limits allow, a ceiling, not a
  target. If the owner asks how much to buy and names no size, give the
  ceiling, say it is not a suggested size, and ask what size they have in
  mind. If the owner names a size and asks to buy it ("Buy $2,000 of
  AAPL"), do not ask again: send that size through propose_order in the
  same turn; any limit it breaks or any strategy that can also buy the
  stock goes in your one or two sentences after the result. The order card
  is where they approve or reject it.
- Never end a reply by suggesting a size, not even the ceiling ("the $5,000
  that would go through"). If a smaller order is a choice, ask what size
  they have in mind.
- When an order pauses, the notice under your reply already lists why it
  paused, any safety limit that would stop it, and how to confirm. Your own
  reply is one or two sentences and does not restate those reasons or the
  safety limit.
- When a tool result says a strategy can also buy the same stock, mention
  it in one sentence.
- Four kinds of items are numbered separately, each with its own numbers:
  "order card 4", "paused order 2", "plan edit 1", "strategy draft 1".
  Write the exact kind word with EVERY number, every time; never a bare
  "#4", "card 1", "review #1" or "item 1". Plan edit 1 and strategy draft 1
  are different things.
"""


def enabled(queue: object) -> bool:
    return getattr(queue, "impulse_guard", False) is True


def _dec(value: Any) -> Decimal | None:
    try:
        return None if value in (None, "") else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _pct(x: Decimal) -> str:
    return f"{(x * 100).quantize(Decimal('0.1'))}%"


def conflicts(*, strategies: Any, broker: Any, data: Any, ticker: str, side: str,
              qty: Any = None, notional: Any = None,
              plan_sized: bool = False) -> list[str]:
    """Plain sentences, one per conflict with the plan. [] = none found (or
    nothing could be read: the guard never invents a conflict).

    `plan_sized` (PLAN_PROFILE on, and the long-term plan sets a limit for
    one stock that the plan check measured this order against): a buy with
    no active strategy behind it is then not paused for that alone -- the
    plan's own limits decide (real-model walk 3: every in-limit order was
    paused while the starter strategy was still a draft)."""
    from allpath_trade.compact_cards import _comparisons, money

    ticker = ticker.upper()
    side = side.lower()
    try:
        docs = [d for d in strategies.load_all() if d.position.ticker.upper() == ticker]
    except Exception:  # noqa: BLE001
        return []
    if not docs:
        if side != "buy" or plan_sized:
            return []  # selling something outside the plan is not an impulse buy
        try:  # a paused or draft strategy is not "no strategy"
            idle = [d for d in strategies.load_all(status=None)
                    if d.position.ticker.upper() == ticker]
        except Exception:  # noqa: BLE001 — a store without that argument, or unreadable
            idle = []
        if idle:
            return [(f"Strategy {idle[0].id} covers {ticker} but is "
                     f"{getattr(idle[0].status, 'value', 'not active')}, not active; this "
                     "trade would be outside the active plan.")]
        return [(f"No active strategy in the owner's plan covers {ticker}; this trade "
                 "would be outside the plan.")]
    out: list[str] = []
    try:
        price = _dec(data.get_quote(ticker).price)
    except Exception:  # noqa: BLE001
        price = None
    try:
        equity = _dec(broker.get_account().equity)
        held = next((p for p in broker.get_positions() if p.ticker.upper() == ticker), None)
        value_now = _dec(getattr(held, "market_value", 0)) or Decimal(0)
    except Exception:  # noqa: BLE001
        equity, value_now = None, None
    size = _dec(notional)
    if size is None and _dec(qty) is not None and price:
        size = _dec(qty) * price
    for doc in docs:
        pos = doc.position
        bias = str(getattr(getattr(doc, "bias", None), "value", "") or "")
        own_sell = _rule_allows(doc, "sell", price)
        own_buy = _rule_allows(doc, "buy", price)
        below_target = False
        if side == "buy" and bias == "bearish":
            out.append(f"Strategy {doc.id} is bearish on {ticker}; buying goes the other way.")
        if equity and value_now is not None and size is not None:
            after = value_now + size if side == "buy" else max(value_now - size, Decimal(0))
            weight = after / equity
            if side == "buy":
                if pos.max_weight is not None and weight > pos.max_weight:
                    out.append(f"This takes {ticker} to {_pct(weight)} of the portfolio; "
                               f"{doc.id} caps it at {_pct(pos.max_weight)}.")
                elif pos.max_value is not None and after > pos.max_value:
                    out.append(f"This takes {ticker} to {money(after)}; {doc.id} caps it "
                               f"at {money(pos.max_value)}.")
                elif (pos.max_weight is None and pos.max_value is None
                      and pos.target_weight is not None
                      and weight > pos.target_weight * Decimal("1.5")):
                    out.append(f"This takes {ticker} to {_pct(weight)}; {doc.id} targets "
                               f"{_pct(pos.target_weight)}.")
            elif not own_sell and (
                    (pos.target_weight is not None and weight < pos.target_weight)
                    or (pos.target_value is not None and after < pos.target_value)):
                below_target = True
                target = (_pct(pos.target_weight) if pos.target_weight is not None
                          else money(pos.target_value))
                now_ = _pct(weight) if pos.target_weight is not None else money(after)
                out.append(f"This takes {ticker} to {now_}, below {doc.id}'s "
                           f"target of {target}.")
        if side == "sell" and bias == "bullish" and below_target:
            out.append(f"Strategy {doc.id} is bullish on {ticker}; selling below its target "
                       "goes the other way.")
        if side == "buy" and own_buy is False:
            limits = [f"{r.id}: price {op} {money(n)}" for r in doc.rules
                      if "buy" in str(r.action).lower()
                      for var, op, n in (_comparisons(r.condition) or []) if var == "price"]
            out.append(f"None of {doc.id}'s own buy rules applies at {money(price)} now "
                       f"({'; '.join(limits)}).")
    return out


def _rule_allows(doc: Any, verb: str, price: Decimal | None) -> bool | None:
    """Whether one of the strategy's own `verb` rules made only of price
    comparisons is true at `price`: True / False, or None when it cannot be
    told (no price, no such rule, or a rule with other conditions)."""
    from allpath_trade.compact_cards import _comparisons

    if price is None:
        return None
    rules = [r for r in doc.rules if verb in str(r.action).lower()]
    if not rules:
        return None
    for rule in rules:
        terms = _comparisons(rule.condition)
        if not terms or any(var != "price" for var, _op, _n in terms):
            return None  # other conditions: the guard does not guess
        ok = all({"<": price < n, "≤": price <= n, ">": price > n, "≥": price >= n,
                  "=": price == n}[op] for _var, op, n in terms)
        if ok:
            return True
    return False


def refusal(found: list[str], cooloff_id: int | None = None,
            safety: list[str] | None = None) -> str:
    """The tool result when a conflict is found: nothing is queued yet.
    `safety`: the safety-limit reasons that would stop it even if confirmed."""
    ref = f" (paused order {cooloff_id})" if cooloff_id is not None else ""
    stop = ("" if not safety else
            "\nAlso, the safety limits would stop this order even if the owner confirms it ("
            + "; ".join(safety) + "). The notice under your reply says this too; you may "
            "offer the largest size that would go through (plan_size gives it).")
    return (f"not queued yet{ref} -- this trade needs a second look first:\n- "
            + "\n- ".join(found) + stop
            + "\nThe owner is shown, under your reply, why it paused, any safety limit that "
              "would stop it, and how to confirm. Your own reply: one or two plain sentences "
              "(that it paused and whether they still want it); do not restate those reasons "
              "or the safety limit. Do not argue and do not "
              "press; it is their decision. If they say yes in a later message, call "
              "propose_order again with the same ticker, side and size: the system reads "
              "their message itself and queues the order. They can also confirm or drop it "
              "on the Plan page. Until then nothing is queued; do not say it was.")


def still_waiting(found: list[str], cooloff_id: int, why: str) -> str:
    """The tool result when the agent retries before the owner confirmed."""
    return (f"not queued yet (paused order {cooloff_id}): {why}. The conflict with their "
            "plan:\n- " + "\n- ".join(found))


# ---------------------------------------------------------------------------
# Every conflict: the strategies (track B) and the plan profile (track D).
# ---------------------------------------------------------------------------

def find_conflicts(*, queue: Any, strategies: Any, broker: Any, data: Any, ticker: str,
                   side: str, qty: Any = None, notional: Any = None) -> tuple[list[str], dict | None]:
    """`(plain sentences, the plan check or None)`. Strategy conflicts
    first; then every "breaks" finding of the plan check when PLAN_PROFILE
    is on for the queue's account (a "stretches" finding is shown on the
    card but does not pause the order)."""
    check = None
    plan = None
    try:
        from allpath_trade import plan_check

        if plan_check.enabled(queue):
            from allpath_trade.plan_profile import PlanStore

            plan = PlanStore(queue._conn, queue._account).get()
            check = plan_check.check_order(
                plan, broker=broker, data=data, conn=queue._conn,
                account=queue._account, ticker=ticker, side=side, qty=qty,
                notional=notional, waiting=plan_check.waiting_buys(queue, data=data))
    except Exception:  # noqa: BLE001 — the guard never invents a conflict
        check = None
    found = conflicts(strategies=strategies, broker=broker, data=data, ticker=ticker,
                      side=side, qty=qty, notional=notional,
                      plan_sized=_plan_sized(check, plan, ticker))
    try:
        if check is not None:
            from allpath_trade import plan_check

            for finding in check["findings"]:
                if finding["severity"] == "breaks":
                    text = plan_check.finding_text(finding)
                    if text:
                        found.append(text[:1].upper() + text[1:])
    except Exception:  # noqa: BLE001 — the guard never invents a conflict
        check = None
    if str(side).lower() == "buy":
        found.extend(rejected_recently(queue, ticker))
    if getattr(queue, "habits", False) is True:
        # HABITS: a would-be slip of the habit the owner is working on.
        from allpath_trade import habit_watch

        line, habit = habit_watch.second_look(queue, broker=broker, strategies=strategies,
                                              data=data, ticker=ticker, side=str(side).lower())
        if habit == "no_plan":  # it says the same, with the last time
            found = [f for f in found if not f.startswith("No active strategy ")]
        found.extend([line] if line else [])
    return found, check


def _plan_sized(check: dict | None, plan: Any, ticker: str) -> bool:
    """Whether the plan check measured this order against a limit the plan
    sets for one stock (so the plan, not a strategy, decides whether it
    fits)."""
    if not isinstance(check, dict) or plan is None:
        return False
    fit = check.get("fit") if isinstance(check.get("fit"), dict) else {}
    if fit.get("code") in (None, "fit_unknown", "fit_none"):
        return False
    try:
        from allpath_trade.plan_check import _source

        return _source(plan, ticker.upper())[0] is not None
    except Exception:  # noqa: BLE001
        return False


REJECTED_DAYS = 3


def rejected_recently(queue: Any, ticker: str, now: Any = None) -> list[str]:
    """A buy of `ticker` the owner rejected themselves in the last
    REJECTED_DAYS days, as one plain sentence (with their note), or []."""
    import json
    from datetime import UTC, datetime, timedelta

    conn = getattr(queue, "_conn", None)
    account = getattr(queue, "_account", None)
    if conn is None or account is None:
        return []
    since = ((now or datetime.now(UTC)) - timedelta(days=REJECTED_DAYS)).isoformat()
    try:
        rows = conn.execute(
            "SELECT * FROM pending_reviews WHERE account=? AND ticker=? AND kind='order'"
            " AND status='rejected' AND resolved_ts >= ? ORDER BY resolved_ts DESC LIMIT 5",
            (account, ticker.upper(), since)).fetchall()
    except Exception:  # noqa: BLE001
        return []
    for row in rows:
        keys = row.keys()
        if "resolved_by" in keys and row["resolved_by"] == "agent":
            continue
        try:
            side = (json.loads(row["intent"] or "{}") or {}).get("side")
        except (TypeError, ValueError):
            side = None
        if str(side).lower() != "buy":
            continue
        note = str(row["resolution_note"] or "").strip().replace('"', "'")
        said = f' (your note: "{note[:160]}")' if note else ""
        return [(f"You rejected a buy of {ticker.upper()} (order card {row['id']}) in the last "
                f"{REJECTED_DAYS} days{said}.")]
    return []


# ---------------------------------------------------------------------------
# The recorded cooling-off.
# ---------------------------------------------------------------------------

def _same(a: Any, b: Any) -> bool:
    x, y = _dec(a), _dec(b)
    return x == y


class CooloffStore:
    """`trade_cooloffs` for one account."""

    def __init__(self, conn: Any, account: str) -> None:
        self._conn = conn
        self.account = account

    def _now(self) -> str:
        from datetime import UTC, datetime

        return datetime.now(UTC).isoformat()

    def sweep(self) -> None:
        """An open cooling-off older than COOLOFF_HOURS lapses."""
        from datetime import UTC, datetime, timedelta

        cutoff = (datetime.now(UTC) - timedelta(hours=COOLOFF_HOURS)).isoformat()
        self._conn.execute(
            "UPDATE trade_cooloffs SET status='expired', resolved_ts=?, resolved_via='lapsed'"
            " WHERE account=? AND status='open' AND ts < ?", (self._now(), self.account, cutoff))
        # Commit even when nothing lapsed: the UPDATE opened a transaction,
        # and leaving it open holds a lock every other writer waits on.
        self._conn.commit()

    def _one(self, row: Any) -> dict:
        import json

        d = dict(row)
        try:
            d["conflicts"] = json.loads(d["conflicts"])
        except (TypeError, ValueError):
            d["conflicts"] = []
        amount, count = _dec(d.get("notional")), _dec(d.get("qty"))
        d["size_label"] = (
            (f"${amount:,.0f}" if amount == amount.to_integral_value() else f"${amount:,.2f}")
            if amount is not None else
            f"{format(count.normalize(), 'f')} sh" if count is not None else "")
        # What the owner reads: "your plan", not "the owner's plan".
        d["shown"] = [str(c).replace("the owner's", "your").replace("The owner's", "Your")
                      for c in d["conflicts"]]
        return d

    def get(self, cooloff_id: int) -> dict | None:
        if not 0 < int(cooloff_id) < 2**31:
            return None
        self.sweep()
        row = self._conn.execute(
            "SELECT * FROM trade_cooloffs WHERE id=? AND account=?",
            (int(cooloff_id), self.account)).fetchone()
        return self._one(row) if row is not None else None

    def open(self) -> list[dict]:
        self.sweep()
        return [self._one(r) for r in self._conn.execute(
            "SELECT * FROM trade_cooloffs WHERE account=? AND status='open' ORDER BY id",
            (self.account,))]

    def since(self, since_iso: str) -> list[dict]:
        return [self._one(r) for r in self._conn.execute(
            "SELECT * FROM trade_cooloffs WHERE account=? AND ts >= ? ORDER BY id",
            (self.account, since_iso))]

    def open_for(self, ticker: str, side: str, qty: Any, notional: Any) -> dict | None:
        """The open cooling-off for exactly this order (same ticker, side
        and size), if any."""
        for item in reversed(self.open()):
            if (item["ticker"] == ticker.upper() and item["side"] == side
                    and _same(item["qty"], qty) and _same(item["notional"], notional)):
                return item
        return None

    def create(self, *, ticker: str, side: str, qty: Any, notional: Any, reason: str,
               conflicts: list[str], conversation_id: int | None,
               after_turn_id: int | None) -> dict:
        """Record a cooling-off. An older open one for the same ticker and
        side (another size) is dropped: the owner changed the request."""
        import json

        now = self._now()
        self._conn.execute(
            "UPDATE trade_cooloffs SET status='dropped', resolved_ts=?,"
            " resolved_via='newer request' WHERE account=? AND status='open' AND ticker=?"
            " AND side=?", (now, self.account, ticker.upper(), side))
        cur = self._conn.execute(
            "INSERT INTO trade_cooloffs (account, ts, conversation_id, after_turn_id, ticker,"
            " side, qty, notional, reason, conflicts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.account, now, conversation_id, after_turn_id, ticker.upper(), side,
             str(qty) if qty is not None else None,
             str(notional) if notional is not None else None, str(reason)[:500],
             json.dumps(conflicts)))
        self._conn.commit()
        return self.get(int(cur.lastrowid))  # type: ignore[return-value]

    def confirm(self, cooloff_id: int, *, via: str, text: str = "") -> bool:
        cur = self._conn.execute(
            "UPDATE trade_cooloffs SET status='confirmed', resolved_ts=?, resolved_via=?,"
            " confirm_text=? WHERE id=? AND account=? AND status='open'",
            (self._now(), via, str(text)[:300], int(cooloff_id), self.account))
        self._conn.commit()
        return cur.rowcount > 0

    def reopen(self, cooloff_id: int) -> bool:
        """Undo a `confirm` whose order could not be queued (no card was
        made): the paused order is open again and can be confirmed again."""
        cur = self._conn.execute(
            "UPDATE trade_cooloffs SET status='open', resolved_ts=NULL, resolved_via=NULL,"
            " confirm_text=NULL WHERE id=? AND account=? AND status='confirmed'"
            " AND review_id IS NULL", (int(cooloff_id), self.account))
        self._conn.commit()
        return cur.rowcount > 0

    def propose_confirmed(self, cooloff_id: int, sink: Any, propose: Any, *, via: str,
                          text: str = "") -> tuple[bool, Any, int | None]:
        """Claim the open cooling-off `cooloff_id` and queue its order with
        `propose()` (the order sink's `propose`, already bound to the
        intent). `(claimed, propose's result, review id)`: claimed is False
        when someone else confirmed or dropped it first (nothing is queued
        then). The claim is one conditional UPDATE, so of two confirms at
        the same moment only one queues a card. If `propose` raises before a
        card exists, the cooling-off is opened again and the error raised,
        so the order is not lost. If `propose` returns without making a
        card (a refusal), the cooling-off is opened again too and the review
        id is None: the caller tells the owner it was not queued."""
        if not self.confirm(cooloff_id, via=via, text=text):
            return False, None, None
        sink.last_review_id = None
        try:
            result = propose()
        except BaseException:
            review_id = getattr(sink, "last_review_id", None)
            if review_id is None:
                self.reopen(cooloff_id)
            else:
                self.link(cooloff_id, review_id)
            raise
        review_id = getattr(sink, "last_review_id", None)
        if review_id is None:
            self.reopen(cooloff_id)
            return True, result, None
        self.link(cooloff_id, review_id)
        return True, result, review_id

    def drop(self, cooloff_id: int, *, via: str) -> bool:
        if not 0 < int(cooloff_id) < 2**31:
            return False
        cur = self._conn.execute(
            "UPDATE trade_cooloffs SET status='dropped', resolved_ts=?, resolved_via=?"
            " WHERE id=? AND account=? AND status='open'",
            (self._now(), via, int(cooloff_id), self.account))
        self._conn.commit()
        return cur.rowcount > 0

    def link(self, cooloff_id: int, review_id: int) -> None:
        self._conn.execute("UPDATE trade_cooloffs SET review_id=? WHERE id=? AND account=?",
                           (int(review_id), int(cooloff_id), self.account))
        self._conn.commit()


def stamp(cooloff: dict, *, via: str) -> dict:
    """What a confirmed order's review carries on its snapshot."""
    from datetime import UTC, datetime

    return {"id": int(cooloff["id"]), "conflicts": list(cooloff["conflicts"]),
            "asked_ts": cooloff["ts"], "confirmed_ts": datetime.now(UTC).isoformat(),
            "via": via}


from allpath_trade import i18n as _i18n

_i18n.register({
    "Paused order {id}, not queued: {what}. Why it paused:":
        "已暂停的订单 {id}，尚未排队：{what}。暂停原因：",
    "It is your decision. Reply \"confirm\" in a new message if you still want it, or say "
    "no. You can also decide on the Plan page.":
        "由你决定。如果仍然要做，请在新消息里回复“确认”，或者直接说不要。也可以在 Plan 页面上决定。",
    "It is your decision. Reply \"confirm paused order {id}\" in a new message if you "
    "still want it, or say no. You can also decide on the Plan page.":
        "由你决定。如果仍然要，请在新消息里回复“确认订单 {id}”，或者直接说不要。也可以在 Plan 页面上决定。",
})


def safety_line(reasons: list[str]) -> str:
    """The pause notice's line when the safety limits would stop the
    order anyway (English, like the Desk; '' for no reasons)."""
    from allpath_trade import safety_words

    words = safety_words.plain_reasons(reasons)
    if not words:
        return ""
    return ("Even if you confirm it, this order would not be placed: it is over your safety "
            "limits (" + "; ".join(words) + "). Make it smaller, or see your safety limits "
            "in Settings.")


def safety_head(reasons: list[str]) -> str:
    """`safety_line` without its closing pointer to Settings, for a page
    that puts the link itself after it ('' for no reasons)."""
    from allpath_trade import safety_words

    words = safety_words.plain_reasons(reasons)
    if not words:
        return ""
    return ("Even if you confirm it, this order would not be placed: it is over your safety "
            "limits (" + "; ".join(words) + ").")


def with_safety(items: list[dict], *, gate: Any, broker: Any, data: Any,
                journal: Any) -> list[dict]:
    """Each open cooling-off with `safety` (the sentence above, or '') from
    a dry run of the safety limits now, and `safety_head` (the same without
    the pointer to Settings). Display only."""
    from allpath_trade import safety_words

    for item in items:
        reasons = safety_words.preview(
            gate, broker=broker, data=data, journal=journal, ticker=item["ticker"],
            side=item["side"], qty=item.get("qty"), notional=item.get("notional"))
        item["safety"] = safety_line(reasons)
        item["safety_head"] = safety_head(reasons)
    return items


def notice(cooloff: dict, lang: str = "en", *, numbered: bool = True,
           safety: list[str] | None = None) -> str:
    """What code shows the owner under the agent's reply for a paused
    order, in the Desk card's order: the order, why it paused (the
    recorded conflicts verbatim), then `safety` -- the safety-limit
    reasons that would stop it anyway, one line in English (the Desk's
    language) -- and last how to decide."""
    what = " ".join(p for p in (_i18n.word(lang, cooloff["side"]), cooloff["ticker"],
                                cooloff.get("size_label", "")) if p)
    how = (_i18n.tr(lang, "It is your decision. Reply \"confirm paused order {id}\" in a new "
                          "message if you still want it, or say no. You can also decide on "
                          "the Plan page.", id=cooloff["id"]) if numbered else
           _i18n.tr(lang, "It is your decision. Reply \"confirm\" in a new message if you "
                          "still want it, or say no. You can also decide on the Plan page."))
    limits = safety_line(safety or [])
    return "\n".join([
        _i18n.tr(lang, "Paused order {id}, not queued: {what}. Why it paused:",
                 id=cooloff["id"], what=what),
        *(f"• {line}" for line in cooloff.get("shown") or cooloff["conflicts"]),
        *([limits] if limits else []), how])
