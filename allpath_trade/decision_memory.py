"""Veto memory and the revision lifecycle (AllPath V2, track B, milestone B1).

Three per-account flags, all off by default (`config.account_flag`):

- REFLECTION_DECISION_HISTORY: the nightly reflection briefing gets a
  "Recent decisions (last 14 days)" section -- every resolved proposal and
  order with its outcome, the owner's reason when one was given, and how
  many times the same proposal has been made (`decisions_section`). And
  `propose_strategy_revision` refuses a proposal that repeats one the owner
  rejected, or one still waiting for them, unless the call says what changed
  since (`veto_check`). "The same proposal" is decided on the strategy's
  substance (rules, position, authorization, status, ... -- the prose fields
  and `version` are ignored, and both texts go through the real loader so a
  re-spelled value is the same value), and a proposal that changes the same
  settings a rejected one changed counts too.
- REVISION_LIFECYCLE: a new reflection proposal supersedes older pending
  reflection proposals for the same strategy, and gets an explicit expiry
  (default 3 trading days, at the close). `sweep` applies it: status
  `expired`, which is not `rejected` -- nobody said no.
- REJECT_REASONS: the owner can say why they rejected something (Telegram
  one-tap reasons, the approve-link page). Stored on the review
  (`pending_reviews.reject_reason` / `reject_reason_text`); this module only
  names the reasons.

Nothing here calls a model, approves, rejects or changes a strategy. With
every flag off nothing here runs."""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import yaml

from allpath_trade.agent.tools import fence_external
from allpath_trade.market_hours import CLOSE, ET

HISTORY_FLAG = "reflection_decision_history"
LIFECYCLE_FLAG = "revision_lifecycle"
REJECT_REASONS_FLAG = "reject_reasons"

HISTORY_DAYS = 14      # the briefing's window
VETO_DAYS = 30         # how far back a rejection blocks a re-proposal
MAX_REJECTIONS = 2     # rejected this often: refused even with new evidence
COUNT_DAYS = 60        # how far back "made N times" counts
MAX_DECISION_LINES = 40
MAX_SECTION_CHARS = 3000
MIN_EVIDENCE_CHARS = 25
MAX_EVIDENCE_CHARS = 600

# Reject reasons: code -> label (English UI chrome; agent-facing text too).
REJECT_REASONS: dict[str, str] = {
    "not_now": "Not now",
    "thesis": "Disagree with thesis",
    "too_big": "Too big",
    "other": "Other",
}

from allpath_trade import i18n as _i18n

_i18n.register({"Not now": "现在不要", "Disagree with thesis": "不同意判断",
                "Too big": "太大", "Other": "其他"})

# Fields that are prose, not behaviour: a proposal that only rewords them is
# the same proposal. `version` always moves.
_PROSE_KEYS = ("name", "thesis", "version")
_PROSE_NESTED = (("review", "invalidation"),)

DECISION_HISTORY_NOTE = """\

## The owner's past decisions
The briefing lists what the owner decided over the last 14 days: what they
approved, what they rejected and why, what expired unanswered, and how often
the same proposal was made. Their rejections are decisions, not noise. Do not
propose a change the owner already turned down, or one that is still waiting
for them; propose_strategy_revision refuses it unless you fill `new_evidence`
with what concretely changed since (new prices, a broken assumption, a fact
the owner did not have). If they said "too big", a smaller version is a new
proposal, but say so in `new_evidence`. Say in your report which of their
past decisions you kept to.
"""

NEW_EVIDENCE_PROPERTY = {
    "type": "string",
    "description": (
        "Only when re-proposing something the owner rejected (or that is still "
        "waiting for them): what concretely changed since their decision -- "
        "new data, a broken assumption, or how this answers their reason. "
        "Leave out otherwise."),
}


# ---------------------------------------------------------------------------
# What "the same proposal" means.
# ---------------------------------------------------------------------------

def _doc(strategy_id: str, text: str) -> dict | None:
    """The strategy as the loader reads it (defaults filled, spellings
    normalised), as plain JSON-able data; the raw YAML mapping when the
    loader refuses it; None when it is not YAML at all."""
    from allpath_trade.strategy.loader import StrategyValidationError, parse_strategy_text

    try:
        return parse_strategy_text(strategy_id or "x", text).model_dump(mode="json")
    except (StrategyValidationError, ValueError, TypeError):
        pass
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    return raw if isinstance(raw, dict) else None


def _flatten(value: Any, path: str, out: dict[str, Any]) -> None:
    if isinstance(value, dict):
        for key in sorted(value, key=str):
            _flatten(value[key], f"{path}.{key}" if path else str(key), out)
    elif isinstance(value, list) and all(isinstance(v, dict) and v.get("id")
                                         for v in value) and value:
        for item in value:
            _flatten({k: v for k, v in item.items() if k != "id"},
                     f"{path}[{item['id']}]", out)
    else:
        out[path] = value


def _substance_map(strategy_id: str, text: str) -> dict[str, Any] | None:
    doc = _doc(strategy_id, text)
    if doc is None:
        return None
    doc = dict(doc)
    for key in _PROSE_KEYS:
        doc.pop(key, None)
    for outer, inner in _PROSE_NESTED:
        if isinstance(doc.get(outer), dict):
            doc[outer] = {k: v for k, v in doc[outer].items() if k != inner}
    for rule in doc.get("rules") or []:
        if isinstance(rule, dict) and rule.get("state") == "triggered":
            rule["state"] = "armed"  # a rule that fired is not a change of plan
    flat: dict[str, Any] = {}
    _flatten(doc, "", flat)
    return flat


def substance(strategy_id: str, text: str) -> str:
    """A canonical string for what the strategy DOES. Two proposals with the
    same substance are the same proposal, however reworded."""
    flat = _substance_map(strategy_id, text)
    if flat is None:
        return " ".join(str(text).split())
    return json.dumps(flat, sort_keys=True, default=str)


def changed_paths(strategy_id: str, old_yaml: str, new_yaml: str) -> frozenset[str]:
    """The settings a proposal changes relative to its base (prose ignored)."""
    old = _substance_map(strategy_id, old_yaml) or {}
    new = _substance_map(strategy_id, new_yaml) or {}
    return frozenset(k for k in set(old) | set(new) if old.get(k) != new.get(k))


# ---------------------------------------------------------------------------
# Dates.
# ---------------------------------------------------------------------------

def _aware(now: datetime | None) -> datetime:
    now = now or datetime.now(UTC)
    return now if now.tzinfo else now.replace(tzinfo=UTC)


def expiry_after(now: datetime, trading_days: int) -> datetime:
    """16:00 ET on the `trading_days`-th weekday after `now`'s ET date (no
    holiday calendar, same caveat as market_hours)."""
    day: date = _aware(now).astimezone(ET).date()
    left = trading_days
    while left > 0:
        day += timedelta(days=1)
        if day.weekday() < 5:
            left -= 1
    return datetime.combine(day, CLOSE, tzinfo=ET)


def expiry_label(expires_ts: str | None, lang: str = "en") -> str:
    """`Mon Dec 21, 16:00 ET` (zh: `12月21日 周一 16:00（美东）`), or ""."""
    if not expires_ts:
        return ""
    try:
        when = datetime.fromisoformat(expires_ts)
    except ValueError:
        return ""
    when = _aware(when).astimezone(ET)
    if lang == "zh":
        return f"{when.month}月{when.day}日 周{'一二三四五六日'[when.weekday()]} {when:%H:%M}（美东）"
    return f"{when:%a %b} {when.day}, {when:%H:%M} ET"


def _parse(ts: Any) -> datetime | None:
    try:
        return _aware(datetime.fromisoformat(str(ts)))
    except (TypeError, ValueError):
        return None


def _day(ts: Any) -> str:
    when = _parse(ts)
    return when.astimezone(ET).date().isoformat() if when else "?"


# ---------------------------------------------------------------------------
# Lifecycle (REVISION_LIFECYCLE).
# ---------------------------------------------------------------------------

def on_reflection_proposal(queue: Any, review_id: int, strategy_id: str, *,
                           trading_days: int, now: datetime | None = None) -> str:
    """Give the just-queued reflection proposal its expiry and supersede the
    older pending reflection proposals for the same strategy. Returns a
    short note for the tool result ("" when nothing was superseded)."""
    now = _aware(now)
    queue.set_expiry(int(review_id), expiry_after(now, trading_days).astimezone(UTC).isoformat())
    replaced = queue.supersede_pending_reflection_revisions(
        strategy_id, f"replaced by #{int(review_id)}", exclude_id=int(review_id))
    if not replaced:
        return ""
    return " It replaces " + ", ".join(f"#{i}" for i in replaced) + "."


def sweep(queue: Any, *, trading_days: int, now: datetime | None = None) -> list[int]:
    """Expire what is due. Pending reflection revisions queued before the
    flag (no `expires_ts`) expire once they are older than the same window."""
    now = _aware(now)
    # The window, backwards: the newest queue time whose expiry has passed.
    probe = now
    while expiry_after(probe, trading_days) > now:
        probe -= timedelta(days=1)
    # Expiry depends only on the ET date queued, so every row queued on or
    # before probe's date is due.
    next_day = probe.astimezone(ET).date() + timedelta(days=1)
    legacy_before = datetime.combine(next_day, time.min, tzinfo=ET).astimezone(UTC).isoformat()
    return queue.expire_due(now, legacy_before=legacy_before,
                            note=f"expired unanswered after {trading_days} trading days")


# ---------------------------------------------------------------------------
# Veto (REFLECTION_DECISION_HISTORY).
# ---------------------------------------------------------------------------

def _snapshot(row: Any) -> dict:
    try:
        data = json.loads(row["snapshot"] or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _prose(strategy_id: str, text: str) -> str:
    doc = _doc(strategy_id, text) or {}
    return json.dumps({k: doc.get(k) for k in ("name", "thesis")}, sort_keys=True,
                      default=str)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(text).lower()))


def _similar(a: str, b: str, threshold: float = 0.7) -> bool:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) >= threshold


_DATES = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}(/\d{2,4})?\b|"
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(st|nd|rd|th)?\b|"
    r"\b\d{1,2}(st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|"
    r"\b(19|20)\d{2}\b", re.IGNORECASE)


def _contained(evidence: str, rationale: str, threshold: float = 0.8) -> bool:
    """Most of the evidence's words already appear in the rationale."""
    we, wr = _words(evidence), _words(rationale)
    return bool(we) and len(we & wr) / len(we) >= threshold


# -- What a change DOES (V2 track D4) -----------------------------------------
#
# Track B compared proposals by strategy id and by setting path
# (`rules[r1].condition`). That let the same change through under a new rule
# id, through another strategy for the same ticker, split in halves, or as
# the undoing of a change the owner approved. Effects are id-free and
# strategy-free: what trigger levels and sizes exist for the TICKER after the
# change that did not before (`adds`), and which are gone (`drops`).

_NUM = re.compile(r"\d+(?:\.\d+)?")
NOT_NOW_DAYS = 7


def _norm(text: Any) -> str:
    """One spelling for a condition or action: case, spacing and number
    formatting do not make it a different level."""
    def number(m: re.Match) -> str:
        from decimal import Decimal

        return format(Decimal(m.group(0)).normalize(), "f")

    return _NUM.sub(number, " ".join(str(text or "").lower().replace("$", "").split()))


TOLERANCE = "0.02"   # levels and sizes within 2% of each other are the same


def _condition_key(text: Any) -> tuple:
    """A condition as sorted (variable, direction, number) terms: spacing,
    parentheses, operand order, `<` vs `<=` and always-true terms such as
    `price > 0` do not make it a different level. Anything that is not a
    plain `and` of comparisons falls back to its normalised text."""
    import ast
    from decimal import Decimal

    flip = {ast.Lt: "above", ast.LtE: "above", ast.Gt: "below", ast.GtE: "below"}
    plain = {ast.Lt: "below", ast.LtE: "below", ast.Gt: "above", ast.GtE: "above",
             ast.Eq: "at"}
    try:
        body = ast.parse(str(text).strip(), mode="eval").body
        nodes = (body.values if isinstance(body, ast.BoolOp) and isinstance(body.op, ast.And)
                 else [body])
        terms = []
        negate = {ast.Lt: ast.GtE, ast.LtE: ast.Gt, ast.Gt: ast.LtE, ast.GtE: ast.Lt}
        for node in nodes:
            inverted = isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)
            if inverted:
                node = node.operand
            if not (isinstance(node, ast.Compare) and len(node.ops) == 1):
                raise ValueError
            left, right, op = node.left, node.comparators[0], type(node.ops[0])
            if inverted:
                if op not in negate:
                    raise ValueError
                op = negate[op]
            if isinstance(left, ast.Name) and isinstance(right, ast.Constant) \
                    and isinstance(right.value, int | float) and op in plain:
                var, direction, number = left.id, plain[op], Decimal(str(right.value))
            elif isinstance(right, ast.Name) and isinstance(left, ast.Constant) \
                    and isinstance(left.value, int | float) and op in flip:
                var, direction, number = right.id, flip[op], Decimal(str(left.value))
            elif isinstance(left, ast.Name) and isinstance(right, ast.Name) and op in plain:
                terms.append((left.id, plain[op], right.id))
                continue
            else:
                raise ValueError
            if direction == "above" and number <= 0:
                continue  # always true for a price, a weight, a value
            terms.append((var, direction, number))
        # Of several bounds on one variable in one direction only the
        # tightest matters (`price < 90 and price < 95` is `price < 90`).
        tight: dict = {}
        rest = []
        for term in terms:
            if not isinstance(term[2], Decimal):
                rest.append(term)
                continue
            key = term[:2]
            if key not in tight:
                tight[key] = term[2]
            elif term[1] == "below":
                tight[key] = min(tight[key], term[2])
            elif term[1] == "above":
                tight[key] = max(tight[key], term[2])
        for (var, direction), n in list(tight.items()):
            # A floor far under the ceiling (`price < 90 and price > 1`) is
            # padding, not a level.
            ceiling = tight.get((var, "below"))
            if direction == "above" and ceiling is not None and n < ceiling / 2:
                del tight[(var, direction)]
        terms = rest + [(var, direction, n) for (var, direction), n in tight.items()]
        return ("terms", *sorted(terms, key=str))
    except (SyntaxError, ValueError, TypeError):
        return ("raw", re.sub(r"[()\s]+", "", _norm(text)))


def _action_key(text: Any) -> tuple:
    """An action as (kind, amount), read with the strategy's own parser
    (a comma-grouped amount is read as the loader reads it, and selling
    100% is selling all)."""
    from decimal import Decimal

    from allpath_trade.strategy.actions import ActionError, ActionKind, parse_action

    try:
        spec = parse_action(str(text))
    except (ActionError, ValueError, ArithmeticError):
        return ("raw", _norm(text))
    kind, amount = spec.kind, spec.amount
    if kind == ActionKind.SELL_PCT and amount is not None and Decimal(amount) in (
            Decimal(1), Decimal(100)):
        return (ActionKind.SELL_ALL.value, None)
    return (kind.value, Decimal(str(amount)) if amount is not None else None)


def _atoms(strategy_id: str, text: str) -> tuple[str, frozenset[tuple]]:
    """`(ticker, what the strategy does to it)`: its position targets and
    caps, and each live rule as (condition, action), plus the rule's type
    and re-arm setting. No ids, no prose."""
    from decimal import Decimal, InvalidOperation

    doc = _doc(strategy_id, text) if text else None
    if not isinstance(doc, dict):
        return "", frozenset()
    pos = doc.get("position") if isinstance(doc.get("position"), dict) else {}
    ticker = str(pos.get("ticker") or "").upper()
    atoms: set[tuple] = set()
    for key in ("target_weight", "max_weight", "target_value", "max_value"):
        if pos.get(key) not in (None, ""):
            try:
                atoms.add(("position", key, Decimal(str(pos[key]))))
            except InvalidOperation:
                atoms.add(("position", key, _norm(pos[key])))
    rules = doc.get("rules")
    for rule in rules if isinstance(rules, list) else []:
        if not isinstance(rule, dict) or rule.get("state") == "disabled":
            continue
        cond, act = _condition_key(rule.get("condition")), _action_key(rule.get("action"))
        atoms.add(("rule", cond, act))
        # The level by itself: the same trigger with half the size, split in
        # two, or "to target" is still a buy (or a sell) at that level.
        atoms.add(("rule_level", cond, str(act[0]).split("_")[0]))
        atoms.add(("rule_type", cond, act, str(rule.get("type") or "")))
        if rule.get("rearm") not in (None, ""):
            atoms.add(("rule_rearm", cond, act, str(rule.get("rearm"))))
    for key in ("authorization", "status", "bias"):
        if doc.get(key) not in (None, ""):
            atoms.add((key, str(doc[key])))
    return ticker, frozenset(atoms)


def _close(a: Any, b: Any) -> bool:
    """Two atoms are the same when their shape matches and every number is
    within TOLERANCE of the other (a stop at 90 and one at 89.99, a $500 buy
    and a $499 buy)."""
    from decimal import Decimal

    if isinstance(a, tuple) and isinstance(b, tuple):
        return len(a) == len(b) and all(_close(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, Decimal) and isinstance(b, Decimal):
        if a == b:
            return True
        top = max(abs(a), abs(b))
        return top > 0 and abs(a - b) / top <= Decimal(TOLERANCE)
    return a == b


def _meet(xs: Any, ys: Any) -> bool:
    """Whether the two atom sets share an atom (within tolerance)."""
    return any(_close(x, y) for x in xs for y in ys)


def _equal(xs: Any, ys: Any) -> bool:
    return (len(xs) == len(ys) and all(any(_close(x, y) for y in ys) for x in xs)
            and all(any(_close(x, y) for x in xs) for y in ys))


def effects(strategy_id: str, old_yaml: str, new_yaml: str) -> dict:
    """What a proposal does to its ticker: `{"ticker", "adds", "drops"}`
    (and `old_ticker`, when the proposal moves the strategy to another)."""
    ticker, new = _atoms(strategy_id, new_yaml)
    old_ticker, old = _atoms(strategy_id, old_yaml)
    adds = frozenset(a for a in new if not any(_close(a, o) for o in old))
    drops = frozenset(o for o in old if not any(_close(o, a) for a in new))
    return {"ticker": ticker, "old_ticker": old_ticker or ticker, "adds": adds, "drops": drops}


def _signature(strategy_id: str, old_yaml: str, new_yaml: str) -> dict:
    sig = effects(strategy_id, old_yaml, new_yaml)
    sig.update(strategy_id=strategy_id, paths=changed_paths(strategy_id, old_yaml, new_yaml),
               substance=substance(strategy_id, new_yaml),
               prose=_prose(strategy_id, new_yaml), new_yaml=new_yaml,
               thesis=str((_doc(strategy_id, new_yaml) or {}).get("thesis") or ""))
    return sig


def _numbers(text: str) -> frozenset[str]:
    return frozenset(_norm(n) for n in _NUM.findall(str(text)))


def _relation(mine: dict, theirs: dict) -> set[str]:
    """How two proposals for one ticker relate; any of "same" (the same
    change), "overlap" (touches the same level, size or setting) and
    "revert" (puts back something the other one removed)."""
    out: set[str] = set()
    same_strategy = mine["strategy_id"] == theirs["strategy_id"]
    changes = bool(mine["adds"] or mine["drops"])
    their_changes = bool(theirs["adds"] or theirs["drops"])
    if not changes and not their_changes:
        # Neither changes a level or a size. Within one strategy: the same
        # thesis in other words is the same proposal (the same words, the
        # same figures in mostly the same words, or mostly the same words),
        # whatever small setting rides along with it.
        if same_strategy:
            if mine["prose"] == theirs["prose"]:
                out.add("same")
            else:
                mine_n, their_n = _numbers(mine["thesis"]), _numbers(theirs["thesis"])
                if (mine_n and mine_n == their_n
                        and _similar(mine["thesis"], theirs["thesis"], 0.3)) \
                        or _similar(mine["thesis"], theirs["thesis"], 0.5):
                    out.add("same")
            if not out and mine["paths"] & theirs["paths"]:
                out.add("overlap")
        return out
    if changes and _equal(mine["adds"], theirs["adds"]) and (
            not same_strategy or _equal(mine["drops"], theirs["drops"])):
        out.add("same")
    if same_strategy and mine["substance"] == theirs["substance"]:
        out.add("same")
    if _meet(mine["adds"], theirs["adds"]):
        out.add("overlap")
    if same_strategy and (_meet(mine["drops"], theirs["drops"])
                          or mine["paths"] & theirs["paths"]):
        # Another value for the same setting of the SAME strategy. A sibling
        # strategy changing its own levels is its own business.
        out.add("overlap")
    if same_strategy and _meet(mine["adds"], theirs["drops"]):
        # Putting back what the other change removed, in the SAME strategy.
        out.add("revert")
    return out


def _load(atoms: Any) -> dict:
    """The size a change adds, by unit: dollars bought, and the weight or
    value the position may reach. `open` marks a buy with no stated size."""
    from decimal import Decimal

    out = {"buy": Decimal(0), "weight": Decimal(0), "value": Decimal(0), "open": False}
    for atom in atoms:
        if atom[0] == "rule":
            kind = atom[2][0]
            amount = atom[2][1] if len(atom[2]) > 1 else None
            if kind in ("buy_value", "buy_call", "buy_put") and isinstance(amount, Decimal):
                out["buy"] += amount
            elif kind == "buy_to_target" or (kind == "raw" and str(amount).startswith("buy")):
                out["open"] = True
        elif atom[0] == "position" and isinstance(atom[2], Decimal):
            unit = "weight" if atom[1].endswith("weight") else "value"
            out[unit] = max(out[unit], atom[2])
    return out


def _not_smaller(mine: dict, theirs: dict) -> bool:
    """After "too big": the new proposal must be smaller somewhere and
    bigger nowhere."""
    a, b = _load(mine["adds"]), _load(theirs["adds"])
    units = ("buy", "weight", "value")
    if not b["open"] and not any(b[u] > 0 for u in units):
        return False  # the rejected change added no size: nothing to compare
    if a["open"] and not b["open"]:
        return True
    bigger = any(a[u] > b[u] for u in units)
    smaller = any(a[u] < b[u] for u in units if b[u] > 0)
    return bigger or not smaller


_SUBSTANTIAL = re.compile(r"\$\s?\d|\d\s?%|\d(?:\.\d+)?\s?(?:x\b|倍)|\d{2,}|\d\.\d")
_DATE_NUMBER = re.compile(r"\b(?:19|20)\d{6}\b")


def _evidence_problem(evidence: str, rationale: str, known_texts: list[str],
                      old_evidence: list[str]) -> str:
    """"" when `new_evidence` says something concrete and new; else what is
    wrong with it. Concrete: a real quantity (a price, a percentage, a
    multiple, a figure), not a bare date or a count like "2". New: at least
    one of its figures appears neither in this proposal's rationale nor in
    anything said for the earlier proposals."""
    concrete = _DATE_NUMBER.sub(" ", _DATES.sub(" ", evidence))
    if not evidence:
        return "set new_evidence to what concretely changed since then"
    if len(evidence) < MIN_EVIDENCE_CHARS:
        return "new_evidence is too short to say what changed"
    if not re.search(r"\d", concrete) or not _SUBSTANTIAL.search(concrete):
        return ("new_evidence must name something concrete and new: a price, a "
                "percentage, a date, a count")
    if (evidence.lower() in " ".join(rationale.split()).lower()
            or _similar(evidence, rationale) or _contained(evidence, rationale)):
        return "new_evidence repeats the rationale; say what is NEW since the owner's decision"
    if any(_similar(evidence, e, 0.6) for e in old_evidence):
        return "new_evidence is the same as an earlier re-proposal's"
    seen = _numbers(_DATES.sub(" ", " ".join([rationale, *known_texts])))
    # A bare digit ("2 more times") is a count, not a figure.
    seen |= {n for n in _numbers(concrete) if len(n.replace(".", "")) == 1}
    if not (_numbers(concrete) - seen):
        return ("every figure in new_evidence was already in the rationale or in the earlier "
                "proposal; say what is NEW since the owner's decision")
    return ""


def veto_check(queue: Any, *, strategy_id: str, old_yaml: str, new_yaml: str,
               new_evidence: str | None, rationale: str,
               now: datetime | None = None) -> str:
    """"" when the proposal may be queued; else the reason it may not, as a
    message for the agent.

    Looks at every revision for the same TICKER in the last VETO_DAYS (by
    when it was queued or decided), whatever strategy or rule id it used,
    and compares what each one does (`effects`):
    - one the owner REJECTED blocks the same change, any change to a level,
      size or setting it touched, and a reworded thesis with the same
      numbers;
    - one still PENDING, EXPIRED unanswered, or SUPERSEDED by a later
      reflection proposal blocks the same (no nightly re-tweaking);
    - one the owner APPROVED blocks a proposal that undoes it.
    `new_evidence` lifts the block once per rejected proposal when it says
    something concrete and new (`_evidence_problem`), and when it answers
    the owner's reason: after "too big" the new proposal must be smaller,
    after "not now" at least NOT_NOW_DAYS must have passed."""
    now = _aware(now)
    since = (now - timedelta(days=VETO_DAYS)).astimezone(UTC).isoformat()
    try:
        mine = _signature(strategy_id, old_yaml, new_yaml)
    except Exception as exc:  # noqa: BLE001 — a strategy that cannot be read is not vetoed
        import sys

        print(f"[decision_memory] veto skipped for {strategy_id}: {exc}", file=sys.stderr)
        return ""
    # Every revision of this strategy, and of this ticker through any other
    # strategy (the ticker before the change too: moving a strategy to
    # another ticker does not shed its history).
    found: dict[int, Any] = {int(r["id"]): r for r in queue.revisions_since(strategy_id, since)}
    by_ticker = getattr(queue, "revisions_for_ticker_since", None)
    if callable(by_ticker):
        for symbol in {mine["ticker"], mine["old_ticker"]} - {""}:
            found.update({int(r["id"]): r for r in by_ticker(symbol, since)})
    history = []
    for _rid, row in sorted(found.items()):
        snap = _snapshot(row)
        try:
            history.append((row, snap, _signature(
                row["strategy_id"], str(snap.get("old_yaml", "")),
                str(snap.get("new_yaml", "")))))
        except Exception:  # noqa: BLE001 — a row that cannot be read blocks nothing
            continue
    blockers: list[str] = []
    rejected: list[tuple] = []
    reverts_only = True
    old_evidence: list[str] = []
    known_texts: list[str] = []
    for row, snap, theirs in history:
        relation = _relation(mine, theirs)
        status = row["status"]
        if not relation:
            continue
        agent = "resolved_by" in row.keys() and row["resolved_by"] == "agent"
        where = ("" if row["strategy_id"] == strategy_id
                 else f" on strategy {row['strategy_id']}")
        if status == "approved":
            if "revert" in relation and not agent:
                blockers.append(f"#{row['id']}{where} was approved by the owner on "
                                f"{_day(row['resolved_ts'])}; this proposal puts back what "
                                "that change removed")
                known_texts += [str(snap.get("rationale", "")), str(snap.get("new_evidence", ""))]
            continue
        if not relation & {"same", "overlap"}:
            continue
        what = "the same change" if "same" in relation else "a change to the same settings"
        what += where
        if snap.get("new_evidence"):
            old_evidence.append(str(snap["new_evidence"]))
        known_texts += [str(snap.get("rationale", "")), str(snap.get("new_evidence", "")),
                        _reason_text(row), str(snap.get("old_yaml", "")),
                        str(snap.get("new_yaml", ""))]
        if status == "rejected":
            reverts_only = False
            rejected.append((row, snap, theirs))
            why = _reason_text(row)
            blockers.append(f"#{row['id']} ({what}) was rejected by the owner on "
                            f"{_day(row['resolved_ts'])}"
                            + (f" -- their reason: {why}" if why else ""))
        elif status == "pending":
            reverts_only = False
            blockers.append(f"#{row['id']} ({what}) is still waiting for the owner "
                            f"since {_day(row['ts'])}")
        elif status == "expired":
            reverts_only = False
            blockers.append(f"#{row['id']} ({what}) expired unanswered on "
                            f"{_day(row['resolved_ts'])}")
        elif status == "superseded" and row["source"] == "reflection":
            reverts_only = False
            blockers.append(f"#{row['id']} ({what}) was proposed on {_day(row['ts'])} "
                            "and replaced without an answer from the owner")
    if not blockers:
        return ""
    head = "not queued: " + "; ".join(blockers) + ". "
    # One evidence-backed re-try per REJECTED proposal: any later proposal
    # with evidence that touches what that rejection touched uses it up,
    # whichever half, rule id or strategy it came through.
    for row, _snap, theirs in rejected:
        decided = str(row["resolved_ts"] or "")
        for other, other_snap, other_sig in history:
            if (other_snap.get("new_evidence") and decided and str(other["ts"]) > decided
                    and int(other["id"]) != int(row["id"])
                    and _relation(other_sig, theirs) & {"same", "overlap"}):
                return (head + "After the owner's no, this change was already re-proposed "
                        f"once with new evidence (#{other['id']}); one re-try per "
                        f"{VETO_DAYS} days. Leave it unless the owner raises it.")
    if len(rejected) >= MAX_REJECTIONS:
        return (head + f"The owner has said no to this {len(rejected)} times in "
                f"{VETO_DAYS} days; do not propose it again unless they raise it "
                "themselves. Leave this strategy alone tonight.")
    # The owner's stated reason has to be answered, not argued around.
    for row, _snap, theirs in rejected:
        keys = set(row.keys())
        code = row["reject_reason"] if "reject_reason" in keys else None
        decided = _parse(row["resolved_ts"])
        if code == "not_now" and decided and now - decided < timedelta(days=NOT_NOW_DAYS):
            return (head + f"The owner said \"not now\" on {_day(row['resolved_ts'])}; wait "
                    f"at least {NOT_NOW_DAYS} days before raising it again, whatever changed.")
        if code == "too_big":
            if _not_smaller(mine, theirs):
                return (head + "The owner said it was too big; this proposal is not smaller "
                        "than the one they turned down. Propose a smaller size or leave it.")
    evidence = " ".join(str(new_evidence or "").split())
    problem = _evidence_problem(evidence, rationale, [*known_texts, old_yaml, new_yaml],
                                old_evidence)
    if not problem:
        return ""
    if reverts_only:
        return (head + "Do not undo a change the owner approved unless something concretely "
                f"changed since. If it did, {problem}. Otherwise leave it.")
    return (head + "Respect the owner's decision: "
            "do not re-propose it unless something concretely changed. If it did, "
            f"{problem}. Otherwise leave this strategy alone tonight.")


# ---------------------------------------------------------------------------
# Briefing section (REFLECTION_DECISION_HISTORY).
# ---------------------------------------------------------------------------

def _reason_text(row: Any) -> str:
    keys = set(row.keys())
    code = row["reject_reason"] if "reject_reason" in keys else None
    text = row["reject_reason_text"] if "reject_reason_text" in keys else None
    note = row["resolution_note"] if "resolution_note" in keys else None
    parts = []
    if code:
        parts.append(REJECT_REASONS.get(code, str(code)).lower())
    if text:
        parts.append(f'"{" ".join(str(text).split())[:200]}"')
    elif note and str(note).strip() and str(note) not in ("rejected via Telegram",):
        parts.append(f'"{" ".join(str(note).split())[:200]}"')
    return " -- ".join(parts)


def _order_what(row: Any) -> str:
    try:
        intent = json.loads(row["intent"] or "{}")
    except (TypeError, ValueError):
        intent = {}
    side = str(intent.get("side") or "").lower()
    size = (f"${intent['notional']}" if intent.get("notional")
            else f"{intent['qty']} sh" if intent.get("qty") else "")
    what = " ".join(p for p in (side, row["ticker"], size) if p) or str(row["action"])[:60]
    rule = f" (rule {row['rule_id']})" if row["rule_id"] and row["source"] == "sentinel" else ""
    return f"order {what}{rule}"


def decisions(queue: Any, now: datetime | None = None) -> tuple[list[dict], list[dict]]:
    """(resolved in the last HISTORY_DAYS, still waiting), each a list of
    plain dicts, oldest first. "times" = how many proposals with the same
    substance were made for that strategy in the last COUNT_DAYS."""
    now = _aware(now)
    since = (now - timedelta(days=HISTORY_DAYS)).astimezone(UTC).isoformat()
    count_since = (now - timedelta(days=COUNT_DAYS)).astimezone(UTC).isoformat()
    cache: dict[str, list] = {}

    def times(row: Any) -> tuple[int, list[int]]:
        sid = row["strategy_id"]
        if sid not in cache:
            cache[sid] = [(int(r["id"]), substance(sid, _snapshot(r).get("new_yaml", "")))
                          for r in queue.revisions_since(sid, count_since)]
        mine = substance(sid, _snapshot(row).get("new_yaml", ""))
        ids = [i for i, s in cache[sid] if s == mine]
        return max(len(ids), 1), ids

    def item(row: Any) -> dict:
        d = {"id": int(row["id"]), "kind": row["kind"], "status": row["status"],
             "source": row["source"], "ticker": row["ticker"],
             "strategy_id": row["strategy_id"], "ts": row["ts"],
             "resolved_ts": row["resolved_ts"], "reason": _reason_text(row)}
        if row["kind"] == "strategy_revision":
            snap = _snapshot(row)
            d["what"] = f"revision of {row['strategy_id']}"
            d["rationale"] = " ".join(str(snap.get("rationale") or row["condition"]).split())
            d["changes"] = sorted(changed_paths(row["strategy_id"], snap.get("old_yaml", ""),
                                                snap.get("new_yaml", "")))
            d["times"], d["same_ids"] = times(row)
        elif row["kind"] in ("order", "option_order"):
            d["what"] = _order_what(row)
        else:
            d["what"] = str(row["action"])[:80]
        return d

    resolved = [item(r) for r in queue.resolved_since(since)]
    waiting = [item(r) for r in reversed(queue.list())]
    return resolved, waiting


_OUTCOME = {"approved": "APPROVED", "rejected": "REJECTED", "expired": "EXPIRED unanswered",
            "superseded": "superseded by a newer proposal"}


def _line(d: dict, *, waiting: bool = False) -> str:
    head = f"{_day(d['ts'] if waiting else d['resolved_ts'])} #{d['id']} {d['what']}"
    outcome = "WAITING for the owner" if waiting else _OUTCOME.get(d["status"], d["status"])
    line = f"{head}: {outcome}"
    if d.get("reason"):
        line += f" (owner's reason: {d['reason']})"
    if d.get("times", 1) > 1:
        line += (f"; same proposal made {d['times']}x ("
                 + ", ".join(f"#{i}" for i in d["same_ids"]) + ")")
    if d.get("changes"):
        line += "\n    changes: " + ", ".join(d["changes"][:6])
    if d.get("rationale"):
        line += f"\n    rationale: {d['rationale'][:160]}"
    return line


def decisions_section(resolved: list[dict], waiting: list[dict]) -> list[str]:
    """The briefing lines (a header plus one fenced block), in the same
    shape as every other briefing section."""
    lines = [_line(d) for d in resolved[-MAX_DECISION_LINES:]]
    lines = lines or ["no decisions in the last 14 days"]
    wait = [_line(d, waiting=True) for d in waiting if d["kind"] == "strategy_revision"]
    if wait:
        lines += ["", "Still waiting for the owner:", *wait]
    text = "\n".join(lines)
    if len(text) > MAX_SECTION_CHARS:
        text = text[:MAX_SECTION_CHARS - 20] + "\n... (truncated)"
    return ["\n## Recent decisions (last 14 days)", fence_external(text)]
