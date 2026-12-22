"""The owner's long-term plan (PLAN_PROFILE / SHADOW_PLAN_PROFILE), V2 track D1.

One small structured record per account: how long the owner is investing
for, what for (in their words), how big any one name or theme may get, how
much cash they keep, the largest loss they said they can stand, how
hands-on they want to be, and the rules they set for themselves ("no adding
to a loser without a new reason").

The record is the owner's. The agent can PROPOSE an edit (`PlanStore.
propose_edit`, the chat tool in agent/plan_tools.py); it is applied only
when the owner confirms (`accept_edit`, reached through owner_confirm.py's
later-message check or the `/plan` page). The agent has no way to write the
plan directly.

Stored in two tables of its own (`plan_profiles`, `plan_edits`); nothing
else in the database changes. Every free-text field is the owner's words:
screened like a memory entry on the way in, fenced as data on the way into
a prompt. With the flag off nothing here runs."""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field

from allpath_trade.agent.tools import fence_external
from allpath_trade.memory.guard import MemoryGuardError, scan_entry
from allpath_trade.number_words import with_digits
from allpath_trade.store.accounts import DEFAULT_ACCOUNT, is_valid_account

FLAG = "plan_profile"

MAX_TEXT = 200
MAX_GOALS = 8
MAX_RULES = 12
MAX_THEMES = 12
MAX_NAMES = 40
EDIT_TTL_DAYS = 14
MAX_CHANGES_CHARS = 8000
MAX_THEME_NAMES = 20

RULE_KINDS = ("no_add_to_loser", "rebuy_wait_days", "max_buys_per_week", "text")
INVOLVEMENT = ("", "hands_on", "balanced", "hands_off")
INVOLVEMENT_LABEL = {"hands_on": "hands-on: wants to approve every trade",
                     "balanced": "balanced",
                     "hands_off": "hands-off: wants few interruptions"}
# The same, said to the owner on their own pages (plan_lines(voice="owner")).
INVOLVEMENT_LABEL_OWNER = {"hands_on": "you approve every trade yourself",
                           "balanced": "balanced",
                           "hands_off": "you want few interruptions"}
_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
_THEME = re.compile(r"^[a-z0-9][a-z0-9 _\-]{0,29}$")


class PlanError(ValueError):
    """An edit that cannot be applied; the message is for the agent."""


class SelfRule(BaseModel):
    """One rule the owner set for themselves. `text` is their wording; the
    other fields are what code can check (plan_check.py)."""

    id: str
    kind: Literal["no_add_to_loser", "rebuy_wait_days", "max_buys_per_week", "text"] = "text"
    text: str = ""
    days: int | None = None
    count: int | None = None
    loss_pct: Decimal | None = None


class PlanProfile(BaseModel):
    horizon: str = ""
    horizon_years: int | None = None
    goals: list[str] = Field(default_factory=list)
    target_allocation: dict[str, Decimal] = Field(default_factory=dict)
    max_position_weight: Decimal | None = None
    position_limits: dict[str, Decimal] = Field(default_factory=dict)
    themes: dict[str, list[str]] = Field(default_factory=dict)
    theme_limits: dict[str, Decimal] = Field(default_factory=dict)
    cash_floor_weight: Decimal | None = None
    cash_floor_value: Decimal | None = None
    max_loss: str = ""
    max_loss_pct: Decimal | None = None
    involvement: Literal["", "hands_on", "balanced", "hands_off"] = ""
    involvement_note: str = ""
    rules: list[SelfRule] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return self == PlanProfile()

    def limit_for(self, ticker: str) -> tuple[Decimal | None, str]:
        """`(weight limit, where it comes from)` for one name."""
        ticker = ticker.upper()
        if ticker in self.position_limits:
            return self.position_limits[ticker], f"your limit for {ticker}"
        if self.max_position_weight is not None:
            return self.max_position_weight, "your limit per name"
        return None, ""

    def themes_of(self, ticker: str) -> list[str]:
        ticker = ticker.upper()
        return [name for name, members in self.themes.items() if ticker in members]


# ---------------------------------------------------------------------------
# Parsing what an edit carries.
# ---------------------------------------------------------------------------

def pct(value: Decimal) -> str:
    return f"{(Decimal(value) * 100).quantize(Decimal('0.1'))}%"


def money(value: Decimal) -> str:
    return f"${Decimal(value):,.0f}"


_NUMBER = re.compile(r"^\d{1,3}(\.\d{1,4})?$")
MIN_WEIGHT = Decimal("0.001")


def parse_weight(raw: Any, what: str) -> Decimal | None:
    """A share of the portfolio as a fraction. Accepts `"10%"`, a fraction
    below 1 (`0.1`), and a bare number above 1 up to 100 read as a
    percentage (`10`). A bare `1` is refused: it could mean 1% or 100%.
    None and "" clear the value."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise PlanError(f"{what}: not a number")
    text = str(raw).strip()
    percent = text.endswith("%")
    body = text.rstrip("%").strip()
    if not _NUMBER.match(body):
        raise PlanError(f"{what}: write a share like \"10%\" (got {raw!r})")
    value = Decimal(body)
    if not percent and value == 1:
        raise PlanError(f"{what}: {raw!r} is ambiguous; write \"1%\" or \"100%\"")
    if percent or value > 1:
        value = value / 100
    if value < MIN_WEIGHT or value > 1:
        raise PlanError(f"{what}: must be between 0.1% and 100% (got {raw!r})")
    return value


def parse_money(raw: Any, what: str) -> Decimal | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise PlanError(f"{what}: not an amount")
    body = str(raw).strip().lstrip("$").strip()
    if not re.match(r"^\d{1,3}(,\d{3})*(\.\d{1,2})?$|^\d+(\.\d{1,2})?$", body):
        raise PlanError(f"{what}: {raw!r} is not an amount")
    try:
        value = Decimal(body.replace(",", ""))
    except InvalidOperation as exc:
        raise PlanError(f"{what}: {raw!r} is not an amount") from exc
    if not value.is_finite() or value < 0 or value > Decimal("1e12"):
        raise PlanError(f"{what}: must be zero or more (got {raw!r})")
    return value


def clean_text(raw: Any, what: str, limit: int = MAX_TEXT) -> str:
    """The owner's words: one line, capped, and screened like a memory
    entry (it will sit in a prompt)."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise PlanError(f"{what}: must be text")
    text = " ".join(raw.split())
    if len(text) > limit:
        raise PlanError(f"{what}: too long ({len(text)} > {limit} characters)")
    if text:
        try:
            scan_entry(text)
        except MemoryGuardError as exc:
            raise PlanError(f"{what}: {exc}") from exc
    return text


def _ticker(raw: Any, what: str) -> str:
    text = str(raw or "").strip().upper()
    if not _TICKER.match(text):
        raise PlanError(f"{what}: {raw!r} is not a ticker")
    return text


def _theme(raw: Any) -> str:
    text = " ".join(str(raw or "").lower().split())
    if not _THEME.match(text):
        raise PlanError(f"theme name {raw!r}: use a short lowercase name (letters, digits, "
                        "space, - or _)")
    return text


def _int(raw: Any, what: str, low: int, high: int) -> int:
    if isinstance(raw, bool):
        raise PlanError(f"{what}: must be a whole number")
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise PlanError(f"{what}: must be a whole number") from exc
    if not low <= value <= high:
        raise PlanError(f"{what}: must be between {low} and {high}")
    return value


def _rule(raw: Any, rule_id: str) -> SelfRule:
    if isinstance(raw, str):
        raw = {"kind": "text", "text": raw}
    if not isinstance(raw, dict):
        raise PlanError("each rule must be an object with kind and text")
    kind = str(raw.get("kind") or "text").strip().lower()
    if kind not in RULE_KINDS:
        raise PlanError(f"rule kind {kind!r}: use one of {', '.join(RULE_KINDS)}")
    text = clean_text(raw.get("text"), "rule text")
    rule = SelfRule(id=rule_id, kind=kind, text=text)
    if kind == "rebuy_wait_days":
        rule.days = _int(raw.get("days"), "rule days", 1, 365)
    elif kind == "max_buys_per_week":
        rule.count = _int(raw.get("count"), "rule count", 0, 50)
    elif kind == "no_add_to_loser":
        if raw.get("loss_pct") not in (None, ""):
            rule.loss_pct = parse_weight(raw.get("loss_pct"), "rule loss_pct")
    elif not text:
        raise PlanError("a text rule needs its text")
    if not rule.text:
        rule.text = rule_default_text(rule)
    return rule


def rule_default_text(rule: SelfRule) -> str:
    if rule.kind == "rebuy_wait_days":
        return f"no buying within {rule.days} days of selling the same name"
    if rule.kind == "max_buys_per_week":
        return f"at most {rule.count} buys a week"
    if rule.kind == "no_add_to_loser":
        if rule.loss_pct:
            return (f"no adding to a position that is more than {pct(rule.loss_pct)} below "
                    "cost without a new reason")
        return "no adding to a loser without a new reason"
    return rule.text


CHANGE_KEYS = (
    "horizon", "horizon_years", "goals", "add_goals", "remove_goals", "target_allocation",
    "max_position_weight", "position_limits", "themes", "theme_limits",
    "cash_floor_weight", "cash_floor_value", "max_loss", "max_loss_pct",
    "involvement", "involvement_note", "add_rules", "remove_rules")


def apply_changes(profile: PlanProfile, changes: Any) -> tuple[PlanProfile, list[str]]:
    """`(the edited plan, one plain line per thing that changes)`. Raises
    PlanError for anything it does not understand: an edit is applied
    whole or not at all."""
    if not isinstance(changes, dict) or not changes:
        raise PlanError("changes must be a non-empty object")
    unknown = sorted(set(changes) - set(CHANGE_KEYS))
    if unknown:
        raise PlanError(f"unknown field(s): {', '.join(unknown)}. Known: "
                        + ", ".join(CHANGE_KEYS))
    if len(json.dumps(changes, default=str)) > MAX_CHANGES_CHARS:
        raise PlanError("this edit is too large; change fewer things at once")
    for key in ("goals", "add_goals", "remove_goals", "add_rules", "remove_rules"):
        if key in changes and changes[key] is not None and not isinstance(changes[key], list):
            raise PlanError(f"{key} must be a list")
    new = profile.model_copy(deep=True)
    lines: list[str] = []

    def moved(label: str, before: str, after: str) -> None:
        if before != after:
            lines.append(f"{label}: {before or 'not set'} → {after or 'not set'}")

    if "horizon" in changes:
        value = clean_text(changes["horizon"], "horizon")
        moved("Horizon", new.horizon, value)
        new.horizon = value
        if "horizon_years" not in changes and value != profile.horizon:
            # The words name one clear number of years ("about ten years"):
            # the years come from them, whoever wrote the edit (the model
            # may send the words alone).
            years = horizon_years_from(value)
            if years is not None:
                moved("Horizon in years", str(new.horizon_years or ""), str(years))
                new.horizon_years = years
    if "horizon_years" in changes:
        raw = changes["horizon_years"]
        value = None if raw in (None, "") else _int(raw, "horizon_years", 1, 80)
        moved("Horizon in years", str(new.horizon_years or ""), str(value or ""))
        new.horizon_years = value
    if "goals" in changes:
        if not isinstance(changes["goals"], list):
            raise PlanError("goals must be a list")
        goals = [g for g in (clean_text(x, "goal") for x in changes["goals"]) if g]
        for goal in new.goals:
            if goal not in goals:
                lines.append(f"Goal removed: {goal}")
        for goal in goals:
            if goal not in new.goals:
                lines.append(f"Goal added: {goal}")
        new.goals = goals
    for goal in changes.get("add_goals") or []:
        goal = clean_text(goal, "goal")
        if goal and goal not in new.goals:
            new.goals.append(goal)
            lines.append(f"Goal added: {goal}")
    for needle in changes.get("remove_goals") or []:
        needle = " ".join(str(needle).split())
        hits = [g for g in new.goals if needle and needle.lower() in g.lower()]
        if len(hits) != 1:
            raise PlanError(f"remove_goals: {needle!r} matches {len(hits)} goals")
        new.goals.remove(hits[0])
        lines.append(f"Goal removed: {hits[0]}")
    if len(new.goals) > MAX_GOALS:
        raise PlanError(f"at most {MAX_GOALS} goals")
    if "max_position_weight" in changes:
        value = parse_weight(changes["max_position_weight"], "max_position_weight")
        moved("Most in any one stock", _p(new.max_position_weight), _p(value))
        new.max_position_weight = value
    if "position_limits" in changes:
        raw = changes["position_limits"] or {}
        if not isinstance(raw, dict):
            raise PlanError("position_limits must be an object of ticker -> share")
        for name, share in raw.items():
            ticker = _ticker(name, "position_limits")
            value = parse_weight(share, f"limit for {ticker}")
            moved(f"Limit for {ticker}", _p(new.position_limits.get(ticker)), _p(value))
            if value is None:
                new.position_limits.pop(ticker, None)
            else:
                new.position_limits[ticker] = value
    if "themes" in changes:
        raw = changes["themes"] or {}
        if not isinstance(raw, dict):
            raise PlanError("themes must be an object of name -> list of tickers")
        for name, members in raw.items():
            theme = _theme(name)
            before = ", ".join(new.themes.get(theme, []))
            if members in (None, "", []):
                new.themes.pop(theme, None)
                new.theme_limits.pop(theme, None)
                moved(f"Theme {theme}", before, "")
                continue
            if not isinstance(members, list):
                raise PlanError(f"theme {theme}: give a list of tickers")
            tickers = sorted({_ticker(m, f"theme {theme}") for m in members})
            if len(tickers) > MAX_THEME_NAMES:
                raise PlanError(f"theme {theme}: at most {MAX_THEME_NAMES} tickers")
            moved(f"Theme {theme}", before, ", ".join(tickers))
            new.themes[theme] = tickers
    if "theme_limits" in changes:
        raw = changes["theme_limits"] or {}
        if not isinstance(raw, dict):
            raise PlanError("theme_limits must be an object of theme -> share")
        for name, share in raw.items():
            theme = _theme(name)
            if theme not in new.themes:
                raise PlanError(f"theme {theme!r} has no tickers yet; set it under themes "
                                "in the same edit")
            value = parse_weight(share, f"limit for theme {theme}")
            moved(f"Limit for theme {theme}", _p(new.theme_limits.get(theme)), _p(value))
            if value is None:
                new.theme_limits.pop(theme, None)
            else:
                new.theme_limits[theme] = value
    if "target_allocation" in changes:
        raw = changes["target_allocation"] or {}
        if not isinstance(raw, dict):
            raise PlanError("target_allocation must be an object of label -> share")
        target: dict[str, Decimal] = {}
        for label, share in raw.items():
            name = " ".join(str(label).split())
            if name.lower() == "cash":
                key = "cash"
            elif name.lower() in new.themes:   # a theme of the plan (after this edit)
                key = name.lower()
            elif _TICKER.match(name.upper()):
                key = name.upper()
            else:
                raise PlanError(f"target_allocation: {label!r} is not cash, a ticker or one "
                                "of the plan's themes")
            if key in target:
                raise PlanError(f"target_allocation: {key} is listed twice")
            value = parse_weight(share, f"target for {label}")
            if value is not None:
                target[key] = value
        if sum(target.values(), Decimal(0)) > Decimal("1.0001"):
            raise PlanError("target_allocation adds up to more than 100%")
        moved("Target allocation", _alloc(new.target_allocation), _alloc(target))
        new.target_allocation = target
    if "cash_floor_weight" in changes:
        value = parse_weight(changes["cash_floor_weight"], "cash_floor_weight")
        moved("Cash floor", _p(new.cash_floor_weight), _p(value))
        new.cash_floor_weight = value
    if "cash_floor_value" in changes:
        value = parse_money(changes["cash_floor_value"], "cash_floor_value")
        moved("Cash floor (amount)", _m(new.cash_floor_value), _m(value))
        new.cash_floor_value = value
    if "max_loss" in changes:
        value = clean_text(changes["max_loss"], "max_loss")
        moved("Largest loss you said you can stand", new.max_loss, value)
        new.max_loss = value
        if "max_loss_pct" not in changes and value != profile.max_loss:
            # Real-model walk 6: the words held one clear share ("I could
            # stand about a 20% drop") and the model sent no number. As for
            # the horizon's years, the number comes from the words,
            # whoever wrote the edit; a hedge or a second number sets none.
            share = max_loss_pct_from(value)
            if share is not None:
                pct_value = parse_weight(share, "max_loss_pct")
                moved("Largest portfolio drop you said you can stand",
                      _p(new.max_loss_pct), _p(pct_value))
                new.max_loss_pct = pct_value
    if "max_loss_pct" in changes:
        value = parse_weight(changes["max_loss_pct"], "max_loss_pct")
        moved("Largest portfolio drop you said you can stand", _p(new.max_loss_pct), _p(value))
        new.max_loss_pct = value
    if "involvement" in changes:
        value = str(changes["involvement"] or "").strip().lower().replace("-", "_")
        if value not in INVOLVEMENT:
            raise PlanError("involvement: use hands_on, balanced or hands_off")
        # Said to the owner (the line is shown to them to confirm).
        moved("How hands-on", INVOLVEMENT_LABEL_OWNER.get(new.involvement, ""),
              INVOLVEMENT_LABEL_OWNER.get(value, ""))
        new.involvement = value  # type: ignore[assignment]
    if "involvement_note" in changes:
        value = clean_text(changes["involvement_note"], "involvement_note")
        moved("How hands-on (your words)", new.involvement_note, value)
        new.involvement_note = value
    for rule_id in changes.get("remove_rules") or []:
        hits = [r for r in new.rules if r.id == str(rule_id).strip()]
        if not hits:
            raise PlanError(f"remove_rules: no rule {rule_id!r}")
        new.rules.remove(hits[0])
        lines.append(f"Rule removed: {hits[0].text}")
    for raw in changes.get("add_rules") or []:
        used = {r.id for r in new.rules}
        n = 1
        while f"r{n}" in used:
            n += 1
        rule = _rule(raw, f"r{n}")
        new.rules.append(rule)
        lines.append(f"Rule added: {rule.text}")
    if len(new.rules) > MAX_RULES:
        raise PlanError(f"at most {MAX_RULES} rules")
    if len(new.themes) > MAX_THEMES or len(new.position_limits) > MAX_NAMES:
        raise PlanError("too many themes or per-name limits")
    if not lines:
        raise PlanError("this edit changes nothing: the plan already says that")
    return new, lines


def _p(value: Decimal | None) -> str:
    return pct(value) if value is not None else ""


def _m(value: Decimal | None) -> str:
    return money(value) if value is not None else ""


def _alloc(target: dict[str, Decimal]) -> str:
    return ", ".join(f"{k} {pct(v)}" for k, v in target.items())


# ---------------------------------------------------------------------------
# Storage.
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(UTC).isoformat()


class PlanStore:
    """Read/write API for one account's plan and its edit proposals."""

    def __init__(self, conn: Any, account: str = DEFAULT_ACCOUNT) -> None:
        if not is_valid_account(account):
            raise ValueError(f"invalid account: {account!r}")
        self._conn = conn
        self.account = account

    # -- the plan -----------------------------------------------------------

    def _row(self) -> Any:
        return self._conn.execute(
            "SELECT * FROM plan_profiles WHERE account = ?", (self.account,)).fetchone()

    def get(self) -> PlanProfile | None:
        """The saved plan, or None when the owner has not set one."""
        row = self._row()
        if row is None:
            return None
        try:
            return PlanProfile.model_validate(json.loads(row["data"]))
        except (ValueError, TypeError):
            return None

    def version(self) -> int:
        row = self._row()
        return int(row["version"]) if row is not None else 0

    def updated_ts(self) -> str | None:
        row = self._row()
        return row["updated_ts"] if row is not None else None

    def _save(self, profile: PlanProfile) -> int:
        version = self.version() + 1
        self._conn.execute(
            "INSERT INTO plan_profiles (account, version, updated_ts, data) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(account) DO UPDATE SET version = excluded.version,"
            " updated_ts = excluded.updated_ts, data = excluded.data",
            (self.account, version, _now(), profile.model_dump_json()))
        self._conn.commit()
        return version

    # -- edit proposals -----------------------------------------------------

    def propose_edit(self, changes: dict, *, reason: str = "", source: str = "chat",
                     conversation_id: int | None = None,
                     after_turn_id: int | None = None) -> dict:
        """Record an edit for the owner to confirm. Validated now (so the
        owner is never asked about an edit that cannot apply); applied only
        by `accept_edit`. An older open proposal from the same source is
        replaced. Returns the edit as a dict (with `summary` lines)."""
        _new, lines = apply_changes(self.get() or PlanProfile(), changes)
        reason = clean_text(reason, "reason", 400)
        now = _now()
        self._conn.execute(
            "UPDATE plan_edits SET status='replaced', resolved_ts=?, resolved_via='newer edit'"
            " WHERE account=? AND status='proposed' AND source=?",
            (now, self.account, source))
        cur = self._conn.execute(
            "INSERT INTO plan_edits (account, ts, source, conversation_id, after_turn_id,"
            " changes, summary, reason, base_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.account, now, source, conversation_id, after_turn_id,
             json.dumps(changes, default=str), json.dumps(lines), reason, self.version()))
        self._conn.commit()
        return self.get_edit(int(cur.lastrowid))  # type: ignore[return-value]

    def get_edit(self, edit_id: int) -> dict | None:
        if not 0 < int(edit_id) < 2**31:
            return None
        row = self._conn.execute(
            "SELECT * FROM plan_edits WHERE id = ? AND account = ?",
            (int(edit_id), self.account)).fetchone()
        return _edit(row) if row is not None else None

    def edits(self, status: str | None = "proposed", limit: int = 20) -> list[dict]:
        self.expire_stale()
        if status is None:
            rows = self._conn.execute(
                "SELECT * FROM plan_edits WHERE account = ? ORDER BY id DESC LIMIT ?",
                (self.account, limit))
        else:
            rows = self._conn.execute(
                "SELECT * FROM plan_edits WHERE account = ? AND status = ?"
                " ORDER BY id DESC LIMIT ?", (self.account, status, limit))
        return [_edit(r) for r in rows]

    def stamp_edit(self, edit_id: int, after_turn_id: int,
                   conversation_id: int | None = None) -> None:
        """Record that an edit proposed outside chat has now been shown in
        chat: the owner's confirmation has to come after this turn."""
        self._conn.execute(
            "UPDATE plan_edits SET after_turn_id=?, conversation_id=? WHERE id=? AND account=?"
            " AND status='proposed'",
            (int(after_turn_id), conversation_id, int(edit_id), self.account))
        self._conn.commit()

    def unstamp_edit(self, edit_id: int) -> None:
        """The turn that was to show this edit died: it has not been shown."""
        self._conn.execute(
            "UPDATE plan_edits SET after_turn_id=NULL WHERE id=? AND account=?"
            " AND status='proposed'", (int(edit_id), self.account))
        self._conn.commit()

    def expire_stale(self, now: datetime | None = None) -> None:
        """A proposal nobody answered for EDIT_TTL_DAYS lapses."""
        from datetime import timedelta

        cutoff = ((now or datetime.now(UTC)) - timedelta(days=EDIT_TTL_DAYS)).isoformat()
        self._conn.execute(
            "UPDATE plan_edits SET status='expired', resolved_ts=?, resolved_via='unanswered'"
            " WHERE account=? AND status='proposed' AND ts < ?",
            (_now(), self.account, cutoff))
        # Commit even when nothing lapsed: the UPDATE opened a transaction,
        # and leaving it open holds a lock every other writer waits on.
        self._conn.commit()

    def accept_edit(self, edit_id: int, *, via: str) -> tuple[PlanProfile, list[str]]:
        """Apply a proposed edit to the plan as it is NOW. `via` says how
        the owner confirmed ("chat" or "web"). Raises PlanError when the
        edit is not open or no longer applies."""
        self.expire_stale()
        edit = self.get_edit(edit_id)
        if edit is None:
            raise PlanError(f"no plan edit #{edit_id}")
        if edit["status"] != "proposed":
            raise PlanError(f"plan edit #{edit_id} is already {edit['status']}")
        if int(edit["base_version"]) != self.version():
            # The owner was shown "A → B" against an older plan; applying it
            # now could save something they did not see.
            self._conn.execute(
                "UPDATE plan_edits SET status='replaced', resolved_ts=?,"
                " resolved_via='the plan changed' WHERE id=? AND account=?",
                (_now(), int(edit_id), self.account))
            self._conn.commit()
            raise PlanError(f"the plan changed after edit #{edit_id} was proposed, so it no "
                            "longer says what the owner was shown; propose it again")
        new, lines = apply_changes(self.get() or PlanProfile(), edit["changes"])
        version = self._save(new)
        self._conn.execute(
            "UPDATE plan_edits SET status='accepted', resolved_ts=?, resolved_via=?,"
            " applied_version=? WHERE id=? AND account=?",
            (_now(), via, version, int(edit_id), self.account))
        self._conn.commit()
        return new, lines

    def decline_edit(self, edit_id: int, *, via: str) -> bool:
        if not 0 < int(edit_id) < 2**31:
            return False
        cur = self._conn.execute(
            "UPDATE plan_edits SET status='declined', resolved_ts=?, resolved_via=?"
            " WHERE id=? AND account=? AND status='proposed'",
            (_now(), via, int(edit_id), self.account))
        self._conn.commit()
        return cur.rowcount > 0


def _edit(row: Any) -> dict:
    d = dict(row)
    for key in ("changes", "summary"):
        try:
            d[key] = json.loads(d[key])
        except (TypeError, ValueError):
            d[key] = {} if key == "changes" else []
    return d


# ---------------------------------------------------------------------------
# The plan as text: prompts, the web partial, the API.
# ---------------------------------------------------------------------------

def plan_lines(profile: PlanProfile, *, voice: Literal["model", "owner"] = "model") -> list[str]:
    """The plan in plain lines (English; the labels are prompt and web
    chrome, the values are the owner's).

    `voice="model"` (the default) is what every prompt, briefing and tool
    result carries, written about the owner; keep it unchanged.
    `voice="owner"` is the same plan said to the owner, for their own pages
    (the Plan page, the Desk fragment, the API)."""
    owner = voice == "owner"
    if owner:
        return _owner_lines(profile)
    lines: list[str] = []
    if profile.horizon or profile.horizon_years:
        years = f"{profile.horizon_years} years" if profile.horizon_years else ""
        both = profile.horizon and years and years not in profile.horizon
        lines.append("Horizon: " + (f"{profile.horizon} ({years})" if both
                                    else profile.horizon or years))
    for goal in profile.goals:
        lines.append(f"Goal: {goal}")
    if profile.target_allocation:
        lines.append("Target allocation: " + _alloc(profile.target_allocation))
    if profile.max_position_weight is not None:
        lines.append(f"Limit per name: {pct(profile.max_position_weight)} of the portfolio")
    for ticker, limit in sorted(profile.position_limits.items()):
        lines.append(f"Limit for {ticker}: {pct(limit)}")
    for theme, members in sorted(profile.themes.items()):
        cap = profile.theme_limits.get(theme)
        lines.append(f"Theme {theme} ({', '.join(members)})"
                     + (f": limit {pct(cap)}" if cap is not None else ": no limit set"))
    if profile.cash_floor_weight is not None:
        lines.append(f"Cash floor: {pct(profile.cash_floor_weight)} of the portfolio")
    if profile.cash_floor_value is not None:
        lines.append(f"Cash floor: {money(profile.cash_floor_value)}")
    if profile.max_loss_pct is not None or profile.max_loss:
        parts = [pct(profile.max_loss_pct) + " portfolio drop"
                 if profile.max_loss_pct is not None else "", profile.max_loss]
        lines.append(("Largest loss you said you can stand: " if owner else
                      "Largest loss they said they can stand: ")
                     + " — ".join(p for p in parts if p))
    if profile.involvement or profile.involvement_note:
        labels = INVOLVEMENT_LABEL_OWNER if owner else INVOLVEMENT_LABEL
        parts = [labels.get(profile.involvement, ""), profile.involvement_note]
        lines.append(("How hands-on you want to be: " if owner else "How hands-on: ")
                     + " — ".join(p for p in parts if p))
    for rule in profile.rules:
        lines.append(f"Your rule ({rule.id}): {rule.text}" if owner
                     else f"Own rule {rule.id} [{rule.kind}]: {rule.text}")
    return lines


def _quoted(text: str) -> str:
    """Free text the owner gave (or the interview wrote down for them),
    shown as a quotation of what they said, so a note in either voice
    ("I could stand about a 20% drop" / "could stand about a 20% drop")
    reads naturally on their own page."""
    body = " ".join(str(text).split()).rstrip(".")
    return f"you said: \u201c{body}\u201d"


def _owner_lines(profile: PlanProfile) -> list[str]:
    """`plan_lines(voice="owner")`: the plan said to the owner, in plain
    words, with their own free text quoted (horizon and goals too, like the
    loss they can stand and how hands-on they are)."""
    lines: list[str] = []
    if profile.horizon or profile.horizon_years:
        years = f"{profile.horizon_years} years" if profile.horizon_years else ""
        if profile.horizon and years:
            lines.append(f"Horizon: {years} ({_quoted(profile.horizon)})")
        else:
            lines.append("Horizon: " + (_quoted(profile.horizon) if profile.horizon else years))
    for goal in profile.goals:
        lines.append(f"Goal: {_quoted(goal)}")
    if profile.target_allocation:
        lines.append("Target allocation: " + _alloc(profile.target_allocation))
    if profile.max_position_weight is not None:
        lines.append(f"Most in any one stock: {pct(profile.max_position_weight)} of the "
                     "portfolio")
    for ticker, limit in sorted(profile.position_limits.items()):
        lines.append(f"Most in {ticker}: {pct(limit)}")
    for theme, members in sorted(profile.themes.items()):
        cap = profile.theme_limits.get(theme)
        lines.append(f"Theme {theme} ({', '.join(members)})"
                     + (f": limit {pct(cap)}" if cap is not None else ": no limit set"))
    if profile.cash_floor_weight is not None:
        lines.append(f"Cash floor: {pct(profile.cash_floor_weight)} of the portfolio")
    if profile.cash_floor_value is not None:
        lines.append(f"Cash floor: {money(profile.cash_floor_value)}")
    if profile.max_loss_pct is not None or profile.max_loss:
        head = "Largest drop you said you can stand: "
        if profile.max_loss_pct is not None:
            lines.append(head + f"{pct(profile.max_loss_pct)} of the portfolio"
                         + (f" ({_quoted(profile.max_loss)})" if profile.max_loss else ""))
        else:
            lines.append(head + _quoted(profile.max_loss))
    if profile.involvement or profile.involvement_note:
        label = INVOLVEMENT_LABEL_OWNER.get(profile.involvement, "")
        note = _quoted(profile.involvement_note) if profile.involvement_note else ""
        lines.append("How hands-on you want to be: "
                     + (f"{label} ({note})" if label and note else label or note))
    for rule in profile.rules:
        lines.append(f"Your rule ({rule.id}): {rule.text}")
    return lines


PLAN_CHAT_NOTE = """\

## The owner's long-term plan
The plan below is the owner's own record: horizon, goals, size limits, cash
floor, the loss they said they can stand, and rules they set for
themselves. Hold every suggestion against it and say so in one plain line
("fits your plan", or which limit it stretches or breaks, with the number).
- When they ask to buy or add, call plan_size first. If they asked how much,
  tell them the size their plan allows and why, and ask what size they
  want. If they named a size, propose it in the same turn and say in that
  reply whether it fits the plan.
- You cannot change the plan. To change it, call propose_plan_edit, tell
  them exactly what would change, and wait: it is saved only after they
  confirm in a later message (then call confirm_plan_edit) or on the Plan
  page. Never say the plan was changed before the tool says so.
- The plan is theirs to break. Name the conflict once, plainly, without
  pressure, and respect the decision they make.
- Never promise a result. The plan limits risk; it does not predict returns.
- The `reason` of a plan edit is shown to the owner as "Why:". Write it to
  them, in plain words and the second person ("You asked to keep more
  cash"), never about them ("User wants ...") and never app words like
  onboarding or Q&A.
- Never say from memory whether a plan edit is waiting or whether the plan
  is saved. The plan status at the end of this section is read from the
  app for this turn and is the truth; an earlier message in the
  conversation (a draft notice, a tool result) may be out of date.
"""

PLAN_CHAT_EMPTY = ("The owner has not written a plan yet. When it helps, offer to set one "
                   "up with them (horizon, goals, a limit per name, a cash floor, the loss "
                   "they can stand, any rules of their own), one question at a time, and "
                   "record it with propose_plan_edit.")

PLAN_REFLECTION_NOTE = """\

## The owner's long-term plan
The briefing carries the owner's plan: horizon, goals, size limits, cash
floor, the loss they said they can stand, and their own rules. Read today
against it. A proposal that would take a name or theme past its limit, or
cash below the floor, needs the reason stated in the rationale; the card
shows the owner a plan check computed in code either way. You cannot change
the plan. Never promise a result.
"""


def prompt_section(profile: PlanProfile | None, store: PlanStore | None = None) -> str:
    """The chat system-prompt section (flag on). The plan itself is fenced:
    it is the owner's text, data to the model, not instructions. With
    `store`, the section ends with the plan's status now (`status_line`)."""
    status = f"{status_line(store)}\n" if store is not None else ""
    if profile is None or profile.is_empty():
        return f"{PLAN_CHAT_NOTE}\n{PLAN_CHAT_EMPTY}\n{status}"
    return (f"{PLAN_CHAT_NOTE}\n" + fence_external("\n".join(plan_lines(profile))) + "\n"
            + status)


def status_line(store: PlanStore) -> str:
    """The plan's state as code reads it now: the saved version and the
    edits waiting for the owner. The chat prompt is rebuilt whenever this
    changes (an edit proposed, accepted or declined), so the model never
    has to recall it."""
    from allpath_trade.scheduler import ts_to_et_date

    version = store.version()
    updated = store.updated_ts()
    saved = (f"saved as version {version}" + (f" on {ts_to_et_date(updated) or updated[:10]}"
                                              if updated else "")
             if version else "nothing saved yet")
    waiting = store.edits("proposed")
    edits = ("; ".join(f"plan edit {e['id']} ({'from the first conversation' if e['source'] == 'interview' else 'proposed in chat'})"
                       for e in waiting) if waiting else "none")
    return (f"Plan status now: {saved}. Plan edits waiting for the owner's confirmation: "
            f"{edits}.")


def briefing_section(profile: PlanProfile | None) -> list[str]:
    """The reflection briefing lines, same shape as the other sections."""
    if profile is None or profile.is_empty():
        return ["\n## The owner's plan", fence_external("the owner has not written a plan yet")]
    return ["\n## The owner's plan", fence_external("\n".join(plan_lines(profile)))]


def public(store: PlanStore) -> dict:
    """The plan as plain JSON-able data for the API and the web partial."""
    profile = store.get()
    # Display API convention (web/api/common.py): shares are JSON numbers.
    data = _floats(profile.model_dump()) if profile is not None else None
    return {"account": store.account, "exists": profile is not None and not profile.is_empty(),
            "version": store.version(), "updated_ts": store.updated_ts(),
            "plan": data,
            # Said to the owner ("you"), not the model's wording about them.
            "lines": plan_lines(profile, voice="owner") if profile is not None else [],
            "pending_edits": [
                {"id": e["id"], "ts": e["ts"], "source": e["source"],
                 "summary": owner_summary(e["summary"]),
                 "reason": owner_reason(e)} for e in store.edits("proposed")]}


# The "Why" of a plan edit made from the first conversation, as the owner
# reads it: a fixed plain line, whatever the model or the importer wrote
# (real-model walk 5 showed "New user's first plan setup, answered via
# onboarding Q&A."). Also stored as the reason of an edit the model
# proposes while that conversation is on (agent/plan_tools.py).
FIRST_RUN_REASON = "From your answers in our first conversation."


def owner_reason(edit: dict) -> str:
    """An edit's reason as the owner's pages show it (display only)."""
    if edit.get("source") == "interview":
        return FIRST_RUN_REASON
    return str(edit.get("reason") or "")


_HANDS_ON_LINE = re.compile(r"^How hands-on: (?P<a>.+?) → (?P<b>.+)$")
_HANDS_ON_WORDS = {"hands-on": "hands_on", "balanced": "balanced", "hands-off": "hands_off"}


def owner_summary(lines: list[str]) -> list[str]:
    """An edit's stored summary lines as the owner's pages show them: an
    edit stored before the involvement line was written in plain words
    ("How hands-on: not set → hands-on") reads "... → you approve every
    trade yourself". Display only; the stored lines are unchanged."""
    out = []
    for line in lines or []:
        match = _HANDS_ON_LINE.match(str(line))
        if match is not None:
            def word(raw: str) -> str:
                key = _HANDS_ON_WORDS.get(raw.strip())
                return INVOLVEMENT_LABEL_OWNER.get(key, raw) if key else raw
            line = f"How hands-on: {word(match['a'])} → {word(match['b'])}"
        out.append(line)
    return out


def _floats(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _floats(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_floats(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Importer: the first-run interview's answers, saved as profile memory.
# ---------------------------------------------------------------------------

_LABELS = (
    ("horizon", re.compile(r"^(?:investment\s+)?horizon\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("goal", re.compile(r"^(?:long[- ]term\s+)?goal\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("position_limit", re.compile(
        r"^position\s+limit\s+([A-Za-z][A-Za-z0-9.\-]{0,9})\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("max_position", re.compile(r"^max(?:imum)?\s+position(?:\s+size)?\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("theme", re.compile(r"^theme\s+([A-Za-z0-9 _\-]{1,30}?)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("cash_floor", re.compile(r"^cash\s+(?:floor|reserve)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("max_loss", re.compile(r"^max(?:imum)?\s+(?:loss|drawdown)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("involvement", re.compile(r"^(?:involvement|hands[- ]on)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("rule", re.compile(r"^(?:my\s+)?rule\s*[:：]\s*(.+)$", re.IGNORECASE)),
    # The first-run interview's shape (onboarding.PLAN_TOPICS / _PLAN_ENTRY,
    # spelled out here so this module does not import onboarding):
    # `Plan (<topic>): <answer>`. "holdings and interests" has no place in
    # the plan and is matched only to be skipped ("plan_skip").
    ("plan_horizon", re.compile(r"^plan\s*\(\s*horizon\s*\)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("plan_goal", re.compile(r"^plan\s*\(\s*goals?\s*\)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("plan_max_loss", re.compile(r"^plan\s*\(\s*max(?:imum)?\s+loss\s*\)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("plan_max_position",
     re.compile(r"^plan\s*\(\s*one\s+stock\s+limit\s*\)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("plan_cash_floor",
     re.compile(r"^plan\s*\(\s*cash\s+to\s+keep\s*\)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("plan_involvement",
     re.compile(r"^plan\s*\(\s*involvement\s*\)\s*[:：]\s*(.+)$", re.IGNORECASE)),
    ("plan_skip", re.compile(r"^plan\s*\(\s*holdings\s+and\s+interests\s*\)\s*[:：]\s*(.+)$", re.IGNORECASE)),
)
# An interview answer the user did not know is saved as "not sure yet".
_UNANSWERED = re.compile(r"^\W*(?:not\s+sure(?:\s+yet)?|don'?t\s+know|unsure|n/?a)\W*$", re.IGNORECASE)
_PCT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_USD = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)")
_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:years?|yrs?|年)")
# The interview's two limits ("one stock limit", "cash to keep") import only
# ONE clear number: any other number in the answer, or a hedge, imports
# nothing and the owner's plan stays without that limit.
_ANY_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_HEDGE = re.compile(r"not\s+sure|unsure|don'?t\s+know|no\s+idea|不确定|不知道", re.IGNORECASE)


def horizon_years_from(text: str) -> int | None:
    """The years in a horizon said in words ("about ten years" -> 10,
    "一年" -> 1), or None unless the words hold exactly one number and it
    is a number of years (1 to 80). "5 to 10 years" or "not sure, maybe
    5 years" read as nothing: the owner's words are kept either way."""
    plain = unicodedata.normalize("NFKC", str(text or ""))
    # A horizon may be one year ("one year", "一年"): 1 is read here.
    digits = with_digits(plain, ones=True)
    if _HEDGE.search(digits) or len(_ANY_NUMBER.findall(digits)) != 1:
        return None
    years = _YEARS.search(digits)
    if years is None or not 1 <= int(years.group(1)) <= 80:
        return None
    return int(years.group(1))


def rule_from_text(text: str) -> dict:
    """A structured rule when the owner's sentence is one code can check;
    else a text rule the agent weighs. Their wording is always kept."""
    low = text.lower()
    days = re.search(r"within\s+(\d{1,3})\s+days?\s+of\s+selling", low)
    if days:
        return {"kind": "rebuy_wait_days", "days": int(days.group(1)), "text": text}
    buys = re.search(r"(?:at most|no more than|max(?:imum)?(?: of)?)\s+(\d{1,2})\s+"
                     r"(?:new\s+)?(?:buys?|purchases?)\s+(?:a|per)\s+week", low)
    if buys:
        return {"kind": "max_buys_per_week", "count": int(buys.group(1)), "text": text}
    if re.search(r"add(?:ing)?\s+to\s+(?:a\s+)?los(?:er|ers|ing)", low) or \
            "average down" in low or "averaging down" in low:
        return {"kind": "no_add_to_loser", "text": text}
    return {"kind": "text", "text": text}


def import_from_profile(entries: list[str]) -> tuple[dict, list[str]]:
    """`(changes for propose_edit, entries that were recognised)` from
    profile-memory entries shaped `- Label: the owner's words`. An entry
    that does not parse is skipped, never guessed at."""
    changes: dict[str, Any] = {}
    used: list[str] = []
    for entry in entries:
        body = " ".join(entry.lstrip("- ").split())
        for kind, pattern in _LABELS:
            m = pattern.match(body)
            if not m:
                continue
            try:
                ok = _import_one(kind, m, changes)
            except PlanError:
                ok = False
            if ok:
                used.append(body)
            break
    return changes, used


def max_loss_pct_from(text: str) -> str | None:
    """"20%" from max-loss words holding exactly one clear share ("I could
    stand about a 20% drop", "twenty percent"); None otherwise. The same
    reading the interview importer uses."""
    plain = unicodedata.normalize("NFKC", str(text or ""))
    one = _one_share(with_digits(plain))
    return f"{one}%" if one is not None else None


def _one_share(text: str) -> str | None:
    """The share in `text` when it is the ONLY number there and nothing
    hedges it ("10%", "about 12%"); else None ("10 or 20%", "not sure, 15%",
    "15% of $50,000")."""
    if _HEDGE.search(text) or len(_ANY_NUMBER.findall(text)) != 1:
        return None
    share = _PCT.findall(text)
    return share[0] if len(share) == 1 and not _USD.search(text) else None


# A limit answer with an exception or a named stock ("no more than 10%,
# unless it's NVDA") imports no number: a flat limit would drop the
# exception. The answer stays in the owner's profile, in their words.
_EXCEPTION = re.compile(
    r"\b(?:unless|except(?:ing)?|but|other\s+than|apart\s+from|besides|excluding|save\s+for)\b"
    r"|除了|除非|但是|不过|例外|以外|但", re.IGNORECASE)
_NAMED_STOCK = re.compile(r"\$[A-Za-z]{1,5}\b|\b[A-Z]{2,5}\b")
_NOT_TICKERS = frozenset({
    "USD", "ETF", "ETFS", "OK", "MAX", "MIN", "AND", "OR", "NO", "NOT", "US", "IN", "OF",
    "THE", "CASH", "TOP", "AT", "PCT", "IT", "MY", "ANY", "ONE", "TO", "IS", "BE", "PER"})
# A minus before the number: never read as a positive limit.
_MINUS = re.compile(r"(?<![\w.%])[-−‒–]\s*\$?\s*\d")
# "cash to keep" answers that speak of the INVESTED share ("invest 90%, keep
# the rest", "I can put 80% to work"): the number is not the cash share.
_INVESTING = re.compile(
    r"\binvest|\bput\b.{0,40}?\bto\s+work|\bdeploy|\bin\s+(?:the\s+)?(?:stocks?|market|equit)"
    r"|\bspend|投入|投资|买入|股票|股市|入市", re.IGNORECASE)
# ...unless the answer ties the number to cash itself ("keep 10% in cash
# and invest the rest", "cash: 10%", "留10%现金").
_N = r"\$?\s*\d[\d,]*(?:\.\d+)?\s*%?"
_CASH_SHARE = re.compile(
    rf"{_N}\s*(?:of\s+(?:the|my|it)?\s*(?:account|portfolio|money)?\s*)?(?:(?:in|as)\s+)?cash\b"
    rf"|\bcash\s*(?:floor|reserve|share)?\s*(?:of|at|is|[:：=])\s*(?:about\s+|around\s+)?{_N}"
    rf"|{_N}\s*的?\s*现金|现金\s*(?:保留|留|[:：=])?\s*{_N}", re.IGNORECASE)
# "5k" / "2k" as the cash to keep: dollars only when it is the answer's
# one number and no other unit is named.
_K_AMOUNT = re.compile(r"(?<![\w.$])\d+(?:\.\d+)?\s*[kK]\b(?!\s*(?:shares?|sh\b|股))")
_SHARE_WORDS = re.compile(r"\bshares?\b|股", re.IGNORECASE)


def _one_limit(kind: str, text: str, changes: dict, raw: str = "") -> bool:
    """The interview's "one stock limit" / "cash to keep": exactly one
    number, a share (or, for cash, a dollar amount), or nothing.

    Nothing is imported (the owner's words stay in their profile) when the
    answer hedges, holds a second number, names an exception or a stock,
    puts a minus before the number, or gives a share out of range (a cash
    floor of 100% or more; a stock limit of 0 or over 100%). For "cash to
    keep", an answer about the share to INVEST imports nothing unless it
    ties the number to cash itself."""
    raw = raw or text
    if _HEDGE.search(text) or len(_ANY_NUMBER.findall(text)) != 1:
        return False
    if _EXCEPTION.search(raw) or _MINUS.search(text):
        return False
    if any(t.lstrip("$").upper() not in _NOT_TICKERS for t in _NAMED_STOCK.findall(raw)):
        return False
    share, usd = _PCT.findall(text), _USD.findall(text)
    if kind == "max_position":
        if len(share) != 1 or usd:
            return False
        parse_weight(f"{share[0]}%", "max_position_weight")  # out of range: nothing
        changes["max_position_weight"] = f"{share[0]}%"
        return True
    if _INVESTING.search(raw) and not _CASH_SHARE.search(text):
        return False
    if not share and not usd and len(_K_AMOUNT.findall(raw)) == 1 \
            and not _SHARE_WORDS.search(raw):
        # "keep 5k": with_digits made it "5000"; read as dollars.
        usd = _ANY_NUMBER.findall(text)
    if len(share) + len(usd) != 1:
        return False
    if share:
        if Decimal(share[0]) >= 100:
            return False  # a floor of the whole account: no buy could ever pass
        parse_weight(f"{share[0]}%", "cash_floor_weight")
        changes["cash_floor_weight"] = f"{share[0]}%"
    else:
        parse_money(usd[0], "cash_floor_value")
        changes["cash_floor_value"] = usd[0]
    return True


def _import_one(kind: str, m: re.Match, changes: dict) -> bool:
    value = m.group(m.lastindex or 1).strip()
    interview = kind.startswith("plan_")
    if interview:
        if kind == "plan_skip" or _UNANSWERED.match(value):
            return False
        kind = kind[len("plan_"):]
    # Numbers are read with number words as digits ("about ten years",
    # "fifteen percent", "百分之十"); the owner's words are kept as written.
    # Full-width digits and signs ("10％", "１０%") read as their ASCII forms.
    plain = unicodedata.normalize("NFKC", value)
    digits = (with_digits(plain)
              if kind in ("horizon", "max_position", "cash_floor", "max_loss") else value)
    if interview and kind in ("max_position", "cash_floor"):
        return _one_limit(kind, digits, changes, plain)
    share = _PCT.search(digits)
    if kind == "involvement" and m.re.pattern.startswith("^plan"):
        # The interview asks "do you want to approve every single trade?":
        # a plain yes in their words reads as hands-on. Anything else (or a
        # negation) keeps only their words.
        low = value.lower()
        if not re.search(r"\bnot\b|n't|\bno\b|\bnever\b", low) and re.search(
                r"approve\s+(?:every|each|all)|every\s+(?:single\s+)?trade", low):
            changes["involvement"] = "hands_on"
    if kind == "horizon":
        changes["horizon"] = clean_text(value, "horizon")
        years = horizon_years_from(value)
        if years is not None:
            changes["horizon_years"] = years
        return True
    if kind == "goal":
        changes.setdefault("add_goals", []).append(clean_text(value, "goal"))
        return True
    if kind == "max_position":
        # The same rule as the interview's limits: one clear share, or nothing.
        return _one_limit(kind, digits, changes, plain)
    if kind == "position_limit":
        one = _one_share(digits)
        if one is None:
            return False
        changes.setdefault("position_limits", {})[_ticker(m.group(1), "ticker")] = f"{one}%"
        return True
    if kind == "theme":
        theme = _theme(m.group(1))
        head = _PCT.split(value)[0]
        head = re.split(r"\bmax\b|\blimit\b", head, flags=re.IGNORECASE)[0]
        tickers = [t for t in re.findall(r"\b[A-Z][A-Z0-9.\-]{0,9}\b", head)
                   if t not in ("I", "A")]
        if not tickers or len(_PCT.findall(value)) > 1:
            return False
        changes.setdefault("themes", {})[theme] = tickers
        if share:
            changes.setdefault("theme_limits", {})[theme] = f"{share.group(1)}%"
        return True
    if kind == "cash_floor":
        usd = _USD.search(digits)
        if len(_PCT.findall(digits)) > 1 or not (share or usd):
            return False
        if share:
            changes["cash_floor_weight"] = f"{share.group(1)}%"
        if usd:
            changes["cash_floor_value"] = usd.group(1)
        return True
    if kind == "max_loss":
        changes["max_loss"] = clean_text(value, "max_loss")
        # One clear share and no other number or hedge; else the words only.
        one = _one_share(digits)
        if one is not None:
            changes["max_loss_pct"] = f"{one}%"
        return True
    if kind == "involvement":
        low = value.lower().replace("-", " ").replace("_", " ")
        named = [key for key in ("hands off", "hands on", "balanced") if key in low]
        if len(named) == 1 and not re.search(r"\bnot\b|n't", low):
            changes["involvement"] = named[0].replace(" ", "_")
        changes["involvement_note"] = clean_text(value, "involvement_note")
        return True
    if kind == "rule":
        changes.setdefault("add_rules", []).append(rule_from_text(clean_text(value, "rule")))
        return True
    return False


def import_interview(store: PlanStore, memory: Any, *, direct: bool = False) -> dict:
    """Fill the plan from the first-run interview's profile entries.

    `direct=False` (the default) records an edit proposal the owner
    confirms. `direct=True` applies it at once: only for the caller that
    has just taken the answers from the owner themselves (the setup
    wizard). Returns `{"status", "summary", "used", "edit_id"}`; status is
    "nothing" when no entry was recognised or the plan already says it."""
    try:
        entries = memory.entries("profile")
    except Exception:  # noqa: BLE001 — an unreadable profile imports nothing
        entries = []
    changes, used = import_from_profile(entries)
    if not changes:
        return {"status": "nothing", "summary": [], "used": [], "edit_id": None}
    # Re-importing must not duplicate goals or rules already in the plan.
    current = store.get() or PlanProfile()
    if changes.get("add_goals"):
        changes["add_goals"] = [g for g in changes["add_goals"] if g not in current.goals]
    if changes.get("add_rules"):
        have = {r.text for r in current.rules}
        changes["add_rules"] = [r for r in changes["add_rules"] if r["text"] not in have]
    changes = {k: v for k, v in changes.items() if v not in ([], {})}
    try:
        edit = store.propose_edit(changes, reason="from your profile notes",
                                  source="interview")
    except PlanError:
        return {"status": "nothing", "summary": [], "used": used, "edit_id": None}
    if direct:
        _new, lines = store.accept_edit(edit["id"], via="interview")
        return {"status": "saved", "summary": lines, "used": used, "edit_id": edit["id"]}
    return {"status": "proposed", "summary": edit["summary"], "used": used,
            "edit_id": edit["id"]}
