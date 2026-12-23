"""What only the signed-in owner may change by hand: who decides on a
strategy's orders, and single memory entries.

Called by the signed-in web routes and `/api/v1` alone. No agent tool, the
nightly reflection, the approve links and Telegram never import this module
(tests/test_owner_controls.py checks it). Both controls write through the
stores that already own the data (`StrategyStore.set_authorization`,
`MemoryStore`), so every change lands in `strategy_versions` or
`memory_log`.

An account with a recorded paper regime is a running experiment: every
control here refuses it (`locked_reason`), and says so in words a page can
show beside a read-only control.
"""

from __future__ import annotations

from decimal import Decimal

from allpath_trade.memory.guard import MemoryGuardError
from allpath_trade.memory.store import (
    LAYER_BUDGETS,
    MemoryStoreError,
    StaleEntryError,
    entry_ids,
    loose_text,
)
from allpath_trade.regime import regime_recorded
from allpath_trade.risk.breaker import DrawdownBreaker
from allpath_trade.store.app_state import AppState
from allpath_trade.strategy.loader import StrategyValidationError, parse_strategy_text
from allpath_trade.strategy.model import Authorization

CHOICES = [a.value for a in (Authorization.NOTIFY, Authorization.CONFIRM, Authorization.AUTO)]
LOCKED = ("This account is part of a running experiment (it has a recorded paper regime), so "
          "who decides and what the agent remembers cannot be changed by hand here.")
BREAKER = ("The drawdown breaker has stopped this account's strategies from acting on their own. "
           "Review the account and reset the breaker first (allpath-trade breaker reset).")
AUTO_WARNING = ("With \"auto\", this strategy's rules place orders without asking you. "
                "The safety limits still apply.")
AUTO_WARNING_SHADOW = ("With \"auto\", this strategy's rules record trades in your shadow ledger "
                       "without asking you, even if you never place them at your brokerage.")

STATUS_LOCKED, STATUS_STALE, STATUS_BAD, STATUS_MISSING = 403, 409, 400, 404


class OwnerControlError(Exception):
    """A refused change: a plain sentence, the HTTP status that fits it, and
    a fixed word for the reason (`MEMORY_PROBLEMS`)."""

    def __init__(self, message: str, status: int = STATUS_BAD, code: str = "not_saved") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def locked_reason(b) -> str:
    """Why this account's controls are read-only, or ""."""
    return LOCKED if regime_recorded(b.conn, b.account) else ""


def _refuse_if_locked(b) -> None:
    if reason := locked_reason(b):
        raise OwnerControlError(reason, STATUS_LOCKED, "locked")


# -- who decides ------------------------------------------------------------


def _breaker_tripped(b) -> bool:
    return DrawdownBreaker(AppState(b.conn), b.strategies, halt_pct=Decimal(0),
                           account=b.account).tripped_at() is not None


def authorization_control(b) -> dict:
    """What a page needs to draw the control for any strategy of account `b`."""
    reason = locked_reason(b)
    return {"editable": not reason, "locked_reason": reason, "choices": CHOICES,
            "auto_blocked_reason": BREAKER if _breaker_tripped(b) else "",
            "auto_warning": AUTO_WARNING_SHADOW if b.account == "shadow" else AUTO_WARNING}


def _authoring_errors(strategy_id: str, text: str, authorization: Authorization) -> list[str]:
    """What the authoring checks say about this file at `authorization`."""
    import yaml

    raw = {**yaml.safe_load(text), "authorization": authorization.value}
    try:
        parse_strategy_text(strategy_id, yaml.safe_dump(raw), authoring=True)
    except StrategyValidationError as exc:
        return exc.errors
    return []


def set_authorization(b, strategy_id: str, wanted: str, *, confirm: str = "",
                      expected: str = "") -> dict:
    """Set who decides for one existing strategy; nothing else in it can
    change. `auto` needs `confirm="auto"`. `expected`, when given, is the
    value the page was showing: a different one now refuses the change."""
    _refuse_if_locked(b)
    try:
        target = Authorization(wanted)
    except ValueError:
        raise OwnerControlError(f"Choose one of: {', '.join(CHOICES)}.") from None
    path = b.strategies.directory / f"{strategy_id}.yaml"
    try:
        text = path.read_text()
        current = parse_strategy_text(strategy_id, text).authorization
    except (OSError, StrategyValidationError):
        raise OwnerControlError("Strategy not found.", STATUS_MISSING) from None
    if expected and expected != current.value:
        raise OwnerControlError(
            f"This changed since you opened the page: it is now \"{current.value}\". "
            "Look again, then choose.", STATUS_STALE)
    if target == current:
        return {"authorization": current.value, "previous": current.value, "changed": False}
    if target == Authorization.AUTO:
        if confirm != "auto":
            raise OwnerControlError(
                "This needs your explicit confirmation: with \"auto\" the strategy acts "
                "without asking you (send confirm: \"auto\").")
        if _breaker_tripped(b):
            raise OwnerControlError(BREAKER, STATUS_STALE)
    # Only problems this change would cause: a file that already had one must
    # still be allowed to move to a more careful setting.
    before = _authoring_errors(strategy_id, text, current)
    new = [e for e in _authoring_errors(strategy_id, text, target) if e not in before]
    if new:
        raise OwnerControlError(f"\"{target.value}\" does not fit this strategy: {'; '.join(new)}")
    b.strategies.set_authorization(
        strategy_id, target,
        reason=f"who decides: changed from {current.value} to {target.value} "
               "by the owner in the web app")
    return {"authorization": target.value, "previous": current.value, "changed": True}


# -- memory entries ---------------------------------------------------------

_SUBDIRS = {"strategy": "strategies", "stock": "stocks", "lesson": "lessons"}
SHARED_NOTE = "This is in the shared profile, which this account can read but not change."
LOOSE_NOTE = ("Typed into the file by hand, not an entry. The agent reads it; change it in the "
              "file itself.")
# What the memory page says about a refused change, by `OwnerControlError.code`.
MEMORY_PROBLEMS = {
    "locked": LOCKED,
    "shared": SHARED_NOTE,
    "stale": "This entry changed or is gone since you opened the page. Look again below.",
    "screened": "Not saved: the safety screening refused this text.",
    "empty": "Not saved: an entry cannot be empty. Use Forget to remove it.",
    "blank_line": "Not saved: an entry cannot contain an empty line.",
    "not_saved": "Not saved.",
}


def _entry(entry_id: str, block: str, *, editable: bool, note: str = "") -> dict:
    return {"id": entry_id, "text": block.removeprefix("- "), "editable": editable, "note": note}


def memory_view(b) -> dict:
    """Every memory file of the account as single entries with the ids the
    edit and forget controls take."""
    reason = locked_reason(b)
    m = b.memory
    layers = []
    for layer in LAYER_BUDGETS:
        if layer == "profile":
            keys: list[str | None] = [None]
        else:
            folder = m.root / m.account / _SUBDIRS[layer]
            keys = sorted(p.stem for p in folder.glob("*.md")) if folder.exists() else []
        for key in keys:
            try:
                own = m.own_text(layer, key)
            except (MemoryStoreError, OSError):
                continue  # a stray file the store does not accept
            entries = []
            if layer == "profile":
                shared = m.shared_profile()
                entries = [_entry(f"shared-text-{n}", block, editable=False, note=SHARED_NOTE)
                           for n, block in enumerate(loose_text(shared))]
                entries += [_entry(f"shared-{i}", block, editable=False, note=SHARED_NOTE)
                            for i, block in entry_ids(shared)]
            entries += [_entry(f"text-{n}", block, editable=False, note=LOOSE_NOTE)
                        for n, block in enumerate(loose_text(own))]
            entries += [_entry(i, block, editable=not reason) for i, block in entry_ids(own)]
            if not entries and key is not None:
                continue  # everything in it was forgotten: nothing to show
            layers.append({"layer": layer, "key": key, "entries": entries})
    return {"editable": not reason, "locked_reason": reason, "layers": layers}


def _change_entry(b, layer: str, key: str | None, entry_id: str, text: str | None) -> dict:
    _refuse_if_locked(b)
    if entry_id.startswith("shared-"):
        raise OwnerControlError(SHARED_NOTE, code="shared")
    try:
        new_id = b.memory.owner_change(layer, key or None, entry_id, text)
    except StaleEntryError as exc:
        raise OwnerControlError(
            "This entry changed or is gone since you opened the page. Reload and look again.",
            STATUS_STALE, "stale") from exc
    except MemoryGuardError as exc:
        raise OwnerControlError(f"Not saved: the safety screening refused this text "
                                f"({exc.reason}).", code="screened") from exc
    except MemoryStoreError as exc:
        code = ("not_saved" if text is None else "empty" if not text.strip().strip("-").strip()
                else "blank_line" if "empty line" in str(exc) else "not_saved")
        raise OwnerControlError(f"Not saved: {exc}", code=code) from exc
    if new_id is None:
        return {"forgotten": True}
    block = dict(entry_ids(b.memory.own_text(layer, key or None))).get(new_id, "")
    return {"entry": _entry(new_id, block, editable=True)}


def edit_entry(b, layer: str, key: str | None, entry_id: str, text: str) -> dict:
    return _change_entry(b, layer, key, entry_id, text)


def forget_entry(b, layer: str, key: str | None, entry_id: str) -> dict:
    return _change_entry(b, layer, key, entry_id, None)
