"""The words on a decision card, shared by the Desk, Action needed and the
approve link: a headline, the change lines of a strategy proposal, a rule as
a sentence, and what happened after Approve.

Display only. Everything is read from the stored row; nothing here is
stored, evaluated, or sent to the model or Telegram.
"""

from __future__ import annotations

import ast
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from allpath_trade.compact_cards import money, plain_condition, revision_changes, shares
from allpath_trade.rule_words import rule_words

_ID_LINE = re.compile(r"^(?P<id>[A-Za-z0-9][\w-]*): (?P<rest>.+)$", re.DOTALL)
_ONE_NUMBER = re.compile(r"^trigger (?:price|weight|P&L) \S+ (?P<old>\S+) → (?P<new>\S+)$")
_DOLLARS = re.compile(r"\$([\d,]+(?:\.\d+)?)")
_ACTIONS = {"buy to target_weight": "buy up to the target weight",
            "close_options": "close the options"}


def label(rule_id: object) -> str:
    """`stop-loss` -> `Stop loss`."""
    text = str(rule_id or "").replace("_", " ").replace("-", " ").strip()
    return text[:1].upper() + text[1:]


def action_words(action: object) -> str:
    """A rule's action as it reads in a sentence: `buy $2000` -> `buy $2,000`."""
    text = " ".join(str(action or "").split())
    text = _ACTIONS.get(text.lower(), text)

    def amount(m: re.Match[str]) -> str:
        try:
            return money(Decimal(m[1].replace(",", "")))
        except InvalidOperation:
            return m[0]

    return _DOLLARS.sub(amount, text)


_AGAINST_COST = re.compile(r"\s*price\s*(<=|>=|<|>)\s*avg_entry_price\s*")
_COST_WORDS = {"<": "below", "<=": "at or below", ">": "above", ">=": "at or above"}


def _term_words(node: ast.AST) -> str | None:
    text = ast.unparse(node)
    if (m := _AGAINST_COST.fullmatch(text)) is not None:
        return f"the price is {_COST_WORDS[m[1]]} your average cost"
    return rule_words(text) if isinstance(node, ast.Compare) else None


# Where the "not" goes in a term's own words, so it can cover nothing else.
_NEGATED = (("the price is ", "the price is not "), ("your position is ", "your position is not "),
            ("you are ", "you are not "), ("you hold shares", "you do not hold shares"))


def _part_words(node: ast.AST) -> str | None:
    """One comparison in words, or one with a single `not` on it. None for
    anything else: a double `not`, a negated group, a group in a group."""
    if not (isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)):
        return _term_words(node)
    said = _term_words(node.operand) or ""
    return next((no + said[len(yes):] for yes, no in _NEGATED if said.startswith(yes)), None)


def condition_words(condition: object) -> str | None:
    """A rule's condition in words, in short form (`price < $215 and weight
    < 12%`) when there is no sentence for it. None when it cannot be said
    without doubt about what a `not` or a bracket covers, or cannot be read:
    the page then shows the exact rule."""
    text = str(condition or "").strip()
    if (words := rule_words(text)) is not None:
        return words
    try:
        body = ast.parse(text, mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        return None
    group = body.values if isinstance(body, ast.BoolOp) else [body]
    negated = any(isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not) for n in group)
    parts = [_part_words(n) for n in group]
    if all(parts):
        word = "and" if isinstance(getattr(body, "op", None), ast.And) else "or"
        # The comma ends what the "not" is about.
        return f"{',' if negated else ''} {word} ".join(p for p in parts if p)
    inside = [n for top in group for n in ast.walk(top)]
    if any(isinstance(n, ast.BoolOp) or (isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not))
           for n in inside):
        return None
    short = plain_condition(text)
    return short if short != text else None


def when_words(condition: object) -> str:
    """`When the price is below $215.`, or the exact rule."""
    words = condition_words(condition)
    return f"When {words}." if words else f"Exact rule: {condition}."


def rule_sentence(action: object, condition: object) -> str | None:
    """`Sell all when the price is below $225`, or None when the condition
    cannot be put into words with certainty (the page shows the exact rule)."""
    words = condition_words(condition)
    if words is None:
        return None
    what = action_words(action)
    return f"{what[:1].upper()}{what[1:]} when {words}"


DECIDES = {"notify": "Alerts only", "confirm": "Ask me each time", "auto": "Runs by itself"}
_AFTER = {"active": "Once approved it is watched right away",
          "draft": "",  # DRAFT_NOTE says it
          "paused": "Once approved it is paused: nothing is watched until you resume it",
          "archived": "Once approved it is archived"}
_TYPE = {"hard": "acts directly when it fires", "soft": "is checked by the agent when it fires"}
_AUTH_LINE = re.compile(r"^authorization: (?P<old>\w+)(?: → (?P<new>\w+))?")
_PAIR = re.compile(r"^(?P<what>action|type|re-arm|max fires per day) (?P<old>.+) → (?P<new>.+)$")


def _rules_of(text: str) -> dict[str, dict]:
    import yaml

    try:
        doc = yaml.safe_load(text or "")
    except yaml.YAMLError:
        return {}
    rules = doc.get("rules") if isinstance(doc, dict) else None
    return {str(r["id"]): r for r in rules or [] if isinstance(r, dict) and "id" in r} \
        if isinstance(rules, list) else {}


def _exact(rule: dict) -> str:
    """A rule no sentence is certain about, as it is written."""
    if not rule.get("condition"):
        return ""
    what = action_words(rule.get("action"))
    return f"{what[:1].upper()}{what[1:]}, exact rule: {rule['condition']}"


def _rule_line(rule_id: str, rest: str, old: dict[str, dict], new: dict[str, dict]) -> str:
    """One changed rule: `Stop loss: $225 to $245`."""
    name, now = label(rule_id), new.get(rule_id) or {}
    whole = rule_sentence(now.get("action"), now.get("condition"))
    whole = whole or _exact(now)
    if rule_id not in old and whole:
        return f"New rule, {name.lower()}: {whole[:1].lower()}{whole[1:]}"
    if (one := _ONE_NUMBER.match(rest)) is not None:
        return f"{name}: {one['old']} to {one['new']}"
    if rest.startswith("trigger "):
        after = condition_words(now.get("condition"))
        before = condition_words((old.get(rule_id) or {}).get("condition"))
        if after and before:
            return f"{name}: fires when {after} (was: when {before})"
        if now.get("condition"):
            was = (old.get(rule_id) or {}).get("condition")
            return f"{name}: the exact rule is now {now['condition']} (was: {was})"
    if (pair := _PAIR.match(rest)) is not None:
        what, was, to = pair["what"], pair["old"], pair["new"]
        if what == "type":
            return f"{name}: now {_TYPE.get(to, to)}"
        if what == "action":
            return f"{name}: {action_words(was)} becomes {action_words(to)}"
        said = "can fire again after" if what == "re-arm" else "most times a day it can fire"
        return f"{name}: {said} {was} becomes {to}"
    return f"{name}: {rest}"


def change_lines(old_yaml: str, new_yaml: str, *, is_new: bool = False) -> list[str]:
    """What a strategy proposal changes, one line each, the biggest first:
    `Stop loss: $225 to $245`. Empty when it cannot be summarised."""
    try:
        raw = revision_changes(old_yaml or "", new_yaml or "", is_new=is_new) or []
    except Exception:  # noqa: BLE001 -- the exact diff is still on the card
        return []
    old, new = ({} if is_new else _rules_of(old_yaml)), _rules_of(new_yaml)
    out = []
    for line in raw:
        text = str(line)
        if (auth := _AUTH_LINE.match(text)) is not None:
            was = DECIDES.get(auth["old"], auth["old"])
            text = f"When a rule fires: {was.lower()}"
            if auth["new"]:
                to = DECIDES.get(auth["new"], auth["new"])
                text = f"When a rule fires: \"{was}\" becomes \"{to}\""
            out.append(text)
            continue
        if text.startswith("status after approval: "):
            if after := _AFTER.get(text.rsplit(": ", 1)[1], text):
                out.append(after)
            continue
        if text.startswith("rule ") and ": " in text:  # a new strategy's rules
            text = text[5:]
            m = _ID_LINE.match(text)
            rule = new.get(m["id"], {}) if m else {}
            whole = rule_sentence(rule.get("action"), rule.get("condition")) or _exact(rule)
            if m and whole:
                out.append(f"{label(m['id'])}: {whole[:1].lower()}{whole[1:]}")
                continue
        m = _ID_LINE.match(text)
        if m is not None and (m["id"] in old or m["id"] in new):
            text = _rule_line(m["id"], m["rest"], old, new)
        out.append(text[:1].upper() + text[1:].replace(" → ", " to "))
    return out


def _size(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace("$", "").replace(",", "").rstrip("%"))
    except InvalidOperation:
        return None


def _number_line(rule_id: str, rule: dict, was: str, to: str) -> str:
    """`Raise the stop from $225 to $245`."""
    sells = str(rule.get("action") or "").lower().startswith("sell")
    below = re.fullmatch(r"\s*price\s*<=?\s*[\d.]+\s*", str(rule.get("condition") or ""))
    name = "the stop" if sells and below else f"the \"{label(rule_id)}\" level"
    a, b = _size(was), _size(to)
    verb = "Change" if a is None or b is None or min(a, b) < 0 else "Raise" if b > a else "Lower"
    return f"{verb} {name} from {was} to {to}"


def summary_lines(old_yaml: str, new_yaml: str, *, is_new: bool = False,
                  ticker: str = "") -> list[str]:
    """What approving a strategy change does, said first under Details."""
    if is_new:
        return [f"Create a new strategy for {ticker}" if ticker else "Create a new strategy"]
    try:
        raw = [str(x) for x in revision_changes(old_yaml or "", new_yaml or "") or []]
    except Exception:  # noqa: BLE001 -- the file itself is still under Details
        return []
    rules = _rules_of(new_yaml)
    stops = sum(1 for r in rules.values() if str(r.get("action") or "").lower().startswith("sell")
                and re.match(r"\s*price\s*<", str(r.get("condition") or "")))
    out = []
    for text, said in zip(raw, change_lines(old_yaml, new_yaml), strict=False):
        m = _ID_LINE.match(text)
        one = _ONE_NUMBER.match(m["rest"]) if m and m["id"] in rules else None
        if m and one:
            said = _number_line(m["id"], rules[m["id"]], one["old"], one["new"])
            if stops > 1:
                said = said.replace("the stop from", f"the \"{label(m['id'])}\" level from")
        out.append(said)
    return out


def rule_ids(text: str) -> list[str]:
    return list(_rules_of(text))


def in_words(text: str, rule_ids: list[str]) -> str:
    """A generated sentence with its rule ids as names (`Stop loss fires`)."""
    for rid in sorted(rule_ids, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(rid)}(?![\w-])", f"\"{label(rid)}\"", text)
    return text


# What a card says before the buttons, the same on every surface.
AUTO = ("Once approved, this strategy runs by itself: rules that act directly place orders "
        "without asking you.")
UNWATCHED = "Once approved, this strategy is no longer watched: its stop and other rules will not act."
STALE = ("Your strategy has changed since this proposal, so it can no longer be applied. It has to "
         "be proposed again: reject this one, and ask the agent if you still want the change.")
STALE_LEDGER = ("Your ledger has changed since this proposal, so approving it will not work. "
                "Reject it, or ask the agent to propose it again.")
DRAFT_NOTE = ("Once approved, this strategy is saved as a draft. Activate it on its page to have "
              "its rules watched.")


def fills(broker: object, market_open: bool) -> dict[str, str]:
    """When an approved order fills, in two words and in a sentence."""
    name = getattr(broker, "name", "")
    if name in ("practice", "demo"):
        return {"short": "At once", "long": "Practice account — fills at once at the latest price"}
    if name == "shadow":
        return {"short": "Ledger only",
                "long": "Recorded in your ledger at once; you place it at your brokerage"}
    return ({"short": "Market open", "long": "Market open — fills near current price"}
            if market_open else
            {"short": "Next open", "long": "Market closed — fills at next open"})


def stop_words(doc, strategies) -> str:
    """What `strategy.stops.stop_warning` says about a buy with no armed
    stop, with the rule named the way the page names it."""
    from allpath_trade.strategy.model import RuleState
    from allpath_trade.strategy.stops import spent_stop_rules

    spent = []
    for rule in spent_stop_rules(doc):
        last = strategies.last_fire(doc.id, rule.id) if rule.state == RuleState.TRIGGERED else None
        state = ("has already fired" + (f" ({last:%b} {last.day})" if last else "")
                 if rule.state == RuleState.TRIGGERED else "is switched off")
        spent.append(f"{label(rule.id)} {state}")
    if not spent:
        return ""
    return (f"No armed stop: {'; '.join(spent)}. This buy adds to a position the stop no longer "
            "protects. Re-arm it on the strategy's page, or ask the agent for a new one.")


_HOLD = (("removes sell rule", "removes the sell rule"), ("position.", "the "),
         ("notify_email", "notifications"), ("max_weight", "maximum weight"),
         ("max_value", "maximum value"), ("target_weight", "target weight"),
         ("target_value", "target value"), ("->", "to"), (" (rearm)", ""), ("_", " "))


def hold_words(reason: str, ids: list[str]) -> str:
    """Why auto mode left a change to the owner (strategy/auto_gate.py)."""
    text = in_words(reason, ids)
    for raw, said in _HOLD:
        text = text.replace(raw, said)
    return f"The agent may not make this change by itself, because it {text}."


def applied(row: dict, message: str, draft: bool) -> str:
    """What the owner reads once a strategy change was approved."""
    if row["kind"] != "strategy_revision":
        return message.replace("the shadow ledger", "your ledger")
    if draft:
        return (f"Saved your {row['ticker']} strategy as a draft. Its rules do nothing until you "
                "press Activate on its page.")
    note = message.split(" Note: ", 1)[1] if " Note: " in message else ""
    snap = json.loads(row["snapshot"]) if row["snapshot"] else {}
    note = in_words(note, rule_ids(snap.get("new_yaml", ""))).replace(" -- ", ": ")
    return f"Your {row['ticker']} strategy is updated." + (f" {note[:1].upper()}{note[1:]}" if note else "")


def cautions(item: dict) -> list[str]:
    """The warnings a pending strategy change needs before Approve."""
    diff = item.get("revision_diff") or {}
    held = item.get("hold_reason")
    snap = item.get("snapshot") if isinstance(item.get("snapshot"), dict) else {}
    ids = sorted({*rule_ids(snap.get("old_yaml", "")), *rule_ids(snap.get("new_yaml", ""))})
    return [text for on, text in (
        (item.get("auth_becomes_auto"), AUTO), (item.get("status_regresses"), UNWATCHED),
        (held, hold_words(str(held or ""), ids)), (diff.get("stale"), STALE)) if on]


_LEDGER = (("ticker", "Stock"), ("side", "Side"), ("qty", "Shares"), ("avg_cost", "Average cost"),
           ("cash", "Cash"), ("fill_price", "Fill price"))
_LEDGER_MONEY = {"avg_cost", "cash", "fill_price"}


def ledger_rows(before: object, after: object, op: object = "") -> list[tuple[str, str, str]]:
    """What a ledger change does, as `(name, before, after)`. An import or a
    reset replaces the whole book: a count, the cash, and for an import the
    tickers it sets."""
    was = before if isinstance(before, dict) else {}
    to = after if isinstance(after, dict) else {}

    def cell(row: dict, key: str) -> str:
        if row.get(key) is None:
            return "none"
        if key not in _LEDGER_MONEY:
            return str(row[key])
        try:
            return f"${Decimal(str(row[key])):,.2f}"
        except InvalidOperation:
            return str(row[key])

    if "positions" in was or "positions" in to:
        old, new = was.get("positions") or {}, to.get("positions") or {}
        rows = [("Holdings", str(len(old)), str(len(new))),
                ("Cash", cell({"cash": was.get("cash", "0")}, "cash"),
                 cell({"cash": to.get("cash", "0")}, "cash"))]
        changed = sorted(t for t, pos in new.items() if old.get(t) != pos)
        if op == "import" and changed:
            more = f" and {len(changed) - 10} more" if len(changed) > 10 else ""
            rows.append(("Sets", "", ", ".join(changed[:10]) + more))
        return rows
    return [(name, cell(was, key), cell(to, key)) for key, name in _LEDGER
            if key in was or key in to]


def _load(value: object) -> dict:
    if isinstance(value, str) and value:
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def headline(item: dict) -> str:
    """The card's first line, for any kind of row."""
    kind, ticker = item.get("kind"), str(item.get("ticker") or "")
    intent, action = _load(item.get("intent")), str(item.get("action") or "")
    if kind == "strategy_revision":
        if item.get("is_new"):
            return f"New strategy for {ticker}"
        changes = item.get("changes") or []
        if len(changes) == 1:
            return f"{ticker} {changes[0][:1].lower()}{changes[0][1:]}"
        return f"{len(changes)} changes to your {ticker} strategy" if changes \
            else f"Change your {ticker} strategy"
    if kind == "shadow_edit":
        return action
    if kind == "option_order" and intent:
        under = intent.get("underlying") or ticker
        if intent.get("op") == "buy":
            return f"Buy {intent.get('right', 'option')}s on {under}, up to {money(intent.get('budget'))}"
        return f"Close your options on {under}"
    side = str(intent.get("side") or "")
    if side and (intent.get("notional") or intent.get("qty")):
        if intent.get("notional"):
            return f"{side.capitalize()} {money(intent['notional'])} of {ticker}"
        n = shares(intent["qty"])
        return f"{side.capitalize()} {n} {'share' if n == '1' else 'shares'} of {ticker}"
    if item.get("source") == "chat" or not action:
        return f"Order for {ticker}"
    return f"{label(action)}, {ticker}"


def _age(ts: object) -> timedelta | None:
    try:
        then = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return datetime.now(UTC) - (then if then.tzinfo else then.replace(tzinfo=UTC))


def outcome(b, item: dict) -> dict | None:
    """What came of an approved order (web/approval_result.py), for a page
    that lists resolved cards. None when there is nothing certain to say: an
    order that was only sent is described for a few minutes, because its row
    may never hear about a later fill."""
    from allpath_trade.web.approval_result import order_result

    if item.get("status") != "approved" or item.get("kind") != "order":
        return None
    result = order_result(b, b.queue.get(item["id"]))
    if result is None or result["outcome"] == "failed" \
            or (result["outcome"] == "refused" and result["refused_by"] != "broker"):
        return None  # the card's own wording already explains these
    age = _age(item.get("resolved_ts"))
    fresh = age is not None and age < timedelta(minutes=10)
    if result["ledger_only"] and result["outcome"] != "filled":
        return None  # nothing is ever sent from the shadow ledger
    if not fresh and (result["outcome"] == "queued" or result["ledger_only"]):
        return None
    return {**result, "just_done": fresh and age < timedelta(minutes=2)}


def attach(b, items: list[dict]) -> None:
    """Add `headline`, `changes`, `cautions`, `ledger_rows` and `outcome` to
    decorated rows, in place."""
    for item in items:
        snap = item.get("snapshot")
        if item.get("kind") == "strategy_revision" and isinstance(snap, dict):
            old, new = snap.get("old_yaml", ""), snap.get("new_yaml", "")
            item["changes"] = change_lines(old, new, is_new=bool(item.get("is_new")))
            item["summary"] = summary_lines(old, new, is_new=bool(item.get("is_new")),
                                            ticker=str(item.get("ticker") or ""))
            # Display only: the server refuses it whatever the card shows.
            item["cannot_apply"] = bool(item.get("status") == "pending"
                                        and (item.get("revision_diff") or {}).get("stale"))
        if item.get("kind") == "shadow_edit" and isinstance(snap, dict):
            item["ledger_rows"] = ledger_rows(snap.get("before"), snap.get("after"),
                                              snap.get("op", ""))
        if item.get("status") == "pending":
            item["cautions"] = cautions(item)
            if item.get("lands_as_draft"):
                item["draft_note"] = DRAFT_NOTE
        item["headline"] = headline(item)
        item["outcome"] = outcome(b, item)
