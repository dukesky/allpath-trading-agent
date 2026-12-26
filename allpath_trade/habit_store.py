"""Stored habit moments, the focus, and what may be suggested (HABITS).

`HabitStore` is one account's side of the three tables. The nightly step
(`run_nightly`) scans the owner's decisions again; a repeated scan updates
the rows it wrote and never touches the owner's "does not count" mark.

Only the owner sets or ends a focus: the page's buttons, or a chat proposal
they confirmed (agent/habit_tools.py, owner_confirm.py)."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

from allpath_trade import habits
from allpath_trade.config import account_flag
from allpath_trade.store.accounts import DEFAULT_ACCOUNT, is_valid_account

MAX_WORDS = 160                   # characters of the owner's own sentence
PROPOSAL_TTL_DAYS = 14
SUGGEST_DAYS = 60                 # look this far back for a suggestion ...
SUGGEST_SLIPS = 2                 # ... with at least this many slips
QUIET_DAYS = 60                   # a declined or ended habit is not suggested again
PERIOD_DAYS = 28                  # "the last four weeks"
SCAN_KEY = "habits_scanned:{account}"
TRIED_KEY = "habits_first_scan:{account}"


class HabitError(ValueError):
    """Something that cannot be recorded; the message is for the reader."""


def _now() -> datetime:
    return datetime.now(UTC)


def clean_words(text: Any) -> str:
    """The owner's own sentence, screened like a lesson."""
    from allpath_trade.lessons import _PROMISE
    from allpath_trade.memory.guard import MemoryGuardError, scan_entry

    line = " ".join(str(text or "").split())
    if not line:
        return ""
    if len(line) > MAX_WORDS:
        raise HabitError(f"keep it to one sentence ({len(line)} > {MAX_WORDS} characters)")
    try:
        scan_entry(line)
    except MemoryGuardError as exc:
        raise HabitError(str(exc)) from exc
    if _PROMISE.search(line):
        raise HabitError("write what you want to do, not what prices will do")
    return line


def _check(habit: Any, direction: Any) -> tuple[str, str]:
    habit, direction = str(habit or "").strip().lower(), str(direction or "break").strip().lower()
    if habit not in habits.CODES:
        raise HabitError(f"unknown habit; one of: {', '.join(habits.CODES)}")
    if direction not in habits.DIRECTIONS:
        raise HabitError("direction must be break or build")
    return habit, direction


class HabitStore:
    def __init__(self, conn: Any, account: str = DEFAULT_ACCOUNT) -> None:
        if not is_valid_account(account):
            raise ValueError(f"invalid account: {account!r}")
        self._conn = conn
        self.account = account

    # -- moments -------------------------------------------------------------

    @staticmethod
    def _event(row: Any) -> dict:
        d = dict(row)
        d["at"] = datetime.fromisoformat(d["ts"])
        try:
            d["facts"] = json.loads(d["facts"])
        except (TypeError, ValueError):
            d["facts"] = {}
        return d

    def events(self, habit: str | None = None) -> list[dict]:
        """Oldest first, the ones set aside included (`counts` = 0)."""
        extra, args = (" AND habit=?", (habit,)) if habit else ("", ())
        return [self._event(r) for r in self._conn.execute(
            "SELECT * FROM habit_events WHERE account=?" + extra + " ORDER BY ts, id",
            (self.account, *args))]

    def last_slip(self, habit: str) -> dict | None:
        slips = [e for e in self.events(habit) if e["counts"] and e["outcome"] == habits.SLIPPED]
        return slips[-1] if slips else None

    def record(self, found: list[Any]) -> int:
        """Write a scan's moments. One whose facts are not known now leaves
        the stored row as it is; one that is no moment takes it back, unless
        the owner marked it. When another record now stands for the same
        moment (`instead`), a "does not count" mark moves to it."""
        written = 0
        next_ref = {(m.habit, m.ref): m.instead for m in found if m.instead}
        with self._conn.transaction():
            for m in found:
                if m.verdict is None:
                    continue
                if not m.verdict.outcome:
                    self._conn.execute(
                        "DELETE FROM habit_events WHERE account=? AND habit=? AND ref=?"
                        " AND counts=1", (self.account, m.habit, m.ref))
                    continue
                self._conn.execute(
                    "INSERT INTO habit_events (account, habit, ref, ts, ticker, outcome, facts,"
                    " catalogue, found_ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(account, habit, ref) DO UPDATE SET ts=excluded.ts,"
                    " outcome=excluded.outcome, facts=excluded.facts,"
                    " catalogue=excluded.catalogue",
                    (self.account, m.habit, m.ref, m.at.astimezone(UTC).isoformat(), m.ticker,
                     m.verdict.outcome, json.dumps(m.verdict.facts), habits.VERSION,
                     _now().isoformat()))
                written += 1
            for habit, ref in next_ref:
                self._move_mark(habit, ref, next_ref)
        return written

    def _move_mark(self, habit: str, ref: str, next_ref: dict[tuple[str, str], str]) -> None:
        """A row the owner set aside whose moment is now told by another
        record: mark that one, drop the old. Without a stored replacement the
        old row stays, set aside."""
        target, seen = ref, {ref}
        while (step := next_ref.get((habit, target))) and step not in seen:
            target = step
            seen.add(step)
        old = "SELECT 1 FROM habit_events WHERE account=? AND habit=? AND ref=? AND counts=0"
        if self._conn.execute(old, (self.account, habit, ref)).fetchone() is None:
            return
        cur = self._conn.execute(
            "UPDATE habit_events SET counts=0 WHERE account=? AND habit=? AND ref=?",
            (self.account, habit, target))
        if cur.rowcount:
            self._conn.execute("DELETE FROM habit_events WHERE account=? AND habit=? AND ref=?",
                               (self.account, habit, ref))

    def set_counts(self, event_id: int, counts: bool) -> bool:
        if not 0 < int(event_id) < 2**31:
            return False
        cur = self._conn.execute(
            "UPDATE habit_events SET counts=? WHERE id=? AND account=?",
            (1 if counts else 0, int(event_id), self.account))
        self._conn.commit()
        return cur.rowcount > 0

    # -- the focus -----------------------------------------------------------

    def focus(self) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM habit_focus WHERE account=? AND ended_ts IS NULL",
            (self.account,)).fetchone()
        return dict(row) if row is not None else None

    def past(self) -> list[dict]:
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM habit_focus WHERE account=? AND ended_ts IS NOT NULL"
            " ORDER BY id DESC", (self.account,))]

    def start(self, habit: Any, direction: Any = "break", own_words: Any = "", *,
              via: str, now: datetime | None = None) -> dict:
        """The owner chose a habit. An earlier focus ends (`switched`)."""
        habit, direction = _check(habit, direction)
        words = clean_words(own_words)
        now = now or _now()
        with self._conn.transaction():
            self._conn.execute(
                "UPDATE habit_focus SET ended_ts=?, ended_how='switched', ended_via=?"
                " WHERE account=? AND ended_ts IS NULL", (now.isoformat(), via, self.account))
            self._conn.execute(
                "INSERT INTO habit_focus (account, habit, direction, own_words, started_ts,"
                " started_via) VALUES (?, ?, ?, ?, ?, ?)",
                (self.account, habit, direction, words, now.isoformat(), via))
            self._close_proposals(via, now)
        return self.focus()  # type: ignore[return-value]

    def end(self, how: str = "stopped", *, via: str, now: datetime | None = None) -> bool:
        if how not in ("done", "stopped"):
            raise HabitError("how it ended must be done or stopped")
        now = now or _now()
        with self._conn.transaction():
            cur = self._conn.execute(
                "UPDATE habit_focus SET ended_ts=?, ended_how=?, ended_via=?"
                " WHERE account=? AND ended_ts IS NULL",
                (now.isoformat(), how, via, self.account))
            self._close_proposals(via, now)
        return cur.rowcount > 0

    def _close_proposals(self, via: str, now: datetime) -> None:
        # Any older proposal was about the situation that just changed.
        self._conn.execute(
            "UPDATE habit_proposals SET status='expired', resolved_ts=?, resolved_via=?"
            " WHERE account=? AND status='proposed'",
            (now.isoformat(), f"focus changed ({via})", self.account))

    # -- proposals from chat, and declined suggestions -----------------------

    def proposals(self, status: str = "proposed") -> list[dict]:
        """Reads only; an open one past its time is left out (`lapse`)."""
        cutoff = self._cutoff()
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM habit_proposals WHERE account=? AND status=? ORDER BY id",
            (self.account, status)) if status != "proposed" or r["ts"] >= cutoff]

    @staticmethod
    def _cutoff() -> str:
        return (_now() - timedelta(days=PROPOSAL_TTL_DAYS)).isoformat()

    def lapse(self) -> None:
        """Close the proposals nobody answered in time."""
        self._conn.execute(
            "UPDATE habit_proposals SET status='expired', resolved_ts=?,"
            " resolved_via='unanswered' WHERE account=? AND status='proposed' AND ts < ?",
            (_now().isoformat(), self.account, self._cutoff()))
        self._conn.commit()

    def proposal(self, proposal_id: int) -> dict | None:
        if not 0 < int(proposal_id) < 2**31:
            return None
        row = self._conn.execute(
            "SELECT * FROM habit_proposals WHERE id=? AND account=?",
            (int(proposal_id), self.account)).fetchone()
        return dict(row) if row is not None else None

    def propose(self, kind: str, habit: Any = "", direction: Any = "break",
                own_words: Any = "", *, conversation_id: int | None = None,
                after_turn_id: int | None = None) -> dict:
        """Record a change of focus for the owner to confirm; it replaces an
        earlier open one."""
        focus = self.focus()
        if kind == "end":
            if focus is None:
                raise HabitError("the owner is not working on a habit")
            habit, direction, own_words = focus["habit"], focus["direction"], ""
        habit, direction = _check(habit, direction)
        words = clean_words(own_words)
        if kind == "start" and focus is not None and focus["habit"] == habit \
                and focus["direction"] == direction and words in ("", focus["own_words"]):
            raise HabitError("the owner is already working on this habit")
        now = _now()
        with self._conn.transaction():
            self._conn.execute(
                "UPDATE habit_proposals SET status='expired', resolved_ts=?,"
                " resolved_via='newer proposal' WHERE account=? AND status='proposed'",
                (now.isoformat(), self.account))
            cur = self._conn.execute(
                "INSERT INTO habit_proposals (account, ts, kind, habit, direction, own_words,"
                " conversation_id, after_turn_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (self.account, now.isoformat(), kind, habit, direction, words, conversation_id,
                 after_turn_id))
        return self.proposal(int(cur.lastrowid))  # type: ignore[return-value]

    def accept(self, proposal_id: int, *, via: str) -> dict:
        """The owner confirmed it: `{"kind", "focus"}`."""
        self.lapse()
        item = self.proposal(proposal_id)
        if item is None or item["status"] != "proposed":
            raise HabitError(f"habit proposal #{proposal_id} is no longer open")
        with self._conn.transaction():
            cur = self._conn.execute(
                "UPDATE habit_proposals SET status='accepted', resolved_ts=?, resolved_via=?"
                " WHERE id=? AND account=? AND status='proposed'",
                (_now().isoformat(), via, int(proposal_id), self.account))
            if cur.rowcount == 0:
                raise HabitError(f"habit proposal #{proposal_id} is no longer open")
            if item["kind"] == "end":
                self.end("stopped", via=via)
            else:
                self.start(item["habit"], item["direction"], item["own_words"], via=via)
        return {"kind": item["kind"], "focus": self.focus()}

    def withdraw(self, proposal_id: int, *, via: str) -> bool:
        """A proposal that was never shown: gone without counting as a no."""
        cur = self._conn.execute(
            "UPDATE habit_proposals SET status='expired', resolved_ts=?, resolved_via=?"
            " WHERE id=? AND account=? AND status='proposed'",
            (_now().isoformat(), via, int(proposal_id), self.account))
        self._conn.commit()
        return cur.rowcount > 0

    def decline(self, proposal_id: int, *, via: str) -> bool:
        if not 0 < int(proposal_id) < 2**31:
            return False
        cur = self._conn.execute(
            "UPDATE habit_proposals SET status='declined', resolved_ts=?, resolved_via=?"
            " WHERE id=? AND account=? AND status='proposed'",
            (_now().isoformat(), via, int(proposal_id), self.account))
        self._conn.commit()
        return cur.rowcount > 0

    def decline_suggestion(self, habit: Any, *, via: str, now: datetime | None = None) -> None:
        """The owner said no to working on `habit`."""
        habit, _direction = _check(habit, "break")
        at = (now or _now()).isoformat()
        self._conn.execute(
            "INSERT INTO habit_proposals (account, ts, kind, habit, status, resolved_ts,"
            " resolved_via) VALUES (?, ?, 'start', ?, 'declined', ?, ?)",
            (self.account, at, habit, at, via))
        self._conn.commit()

    # -- what code may say ---------------------------------------------------

    def _quiet(self, now: datetime) -> set[str]:
        since = (now - timedelta(days=QUIET_DAYS)).isoformat()
        return {r["habit"] for r in self._conn.execute(
            "SELECT habit FROM habit_proposals WHERE account=? AND kind='start'"
            " AND status='declined' AND resolved_ts >= ?"
            " UNION SELECT habit FROM habit_focus WHERE account=? AND ended_ts >= ?",
            (self.account, since, self.account, since))}

    def suggestion(self, now: datetime | None = None) -> dict | None:
        """At most one habit to suggest, only while the owner works on none:
        the one with the most slips in SUGGEST_DAYS, at least SUGGEST_SLIPS.
        `{"habit", "count", "slips": [events, newest first]}`."""
        if self.focus() is not None:
            return None
        now = now or _now()
        start, quiet = now - timedelta(days=SUGGEST_DAYS), self._quiet(now)
        best = None
        for code in habits.CODES:
            if code in quiet:
                continue
            events = self.events(code)
            n = habits.count(events, start, now)
            slips = [e for e in reversed(events) if e["counts"] and start <= e["at"] < now
                     and e["outcome"] == habits.SLIPPED]
            if n.slipped >= SUGGEST_SLIPS and (
                    best is None or (n.slipped, slips[0]["at"]) > best[0]):
                best = ((n.slipped, slips[0]["at"]),
                        {"habit": code, "count": n, "slips": slips})
        return best[1] if best else None

    def progress(self, now: datetime | None = None) -> dict | None:
        """The focus: the last four weeks against the four before."""
        focus = self.focus()
        if focus is None:
            return None
        now = now or _now()
        events = self.events(focus["habit"])
        mid, start = now - timedelta(days=PERIOD_DAYS), now - timedelta(days=2 * PERIOD_DAYS)
        last, before = habits.count(events, mid, now), habits.count(events, start, mid)
        settled = (datetime.fromisoformat(focus["started_ts"]) <= mid
                   and last.total >= habits.FEW and last.slipped == 0)
        return {"focus": focus, "last": last, "before": before,
                "compare": habits.compare(last, before), "settled": settled}

    def between(self, habit: str, start: datetime, end: datetime) -> list[dict]:
        return [e for e in self.events(habit) if e["counts"] and start <= e["at"] < end]


# ---------------------------------------------------------------------------
# Scanning.
# ---------------------------------------------------------------------------

def scan(bundle: Any, *, data: Any = None, now: datetime | None = None,
         days: int | None = None) -> int:
    """Look at the owner's decisions of the last LOOKBACK_DAYS and store what
    was found. Safe to repeat."""
    from allpath_trade import habit_facts
    from allpath_trade.store.app_state import AppState

    now = now or _now()
    store = HabitStore(bundle.conn, bundle.account)
    history = habit_facts.history(conn=bundle.conn, account=bundle.account,
                                  broker=bundle.broker, strategies=bundle.strategies,
                                  data=data if data is not None else getattr(bundle, "data", None),
                                  now=now)
    store.lapse()
    known = {e["ref"]: str(e["facts"].get("price", "")) for e in store.events("chase")
             if e["catalogue"] == habits.VERSION}
    written = store.record(habit_facts.moments(
        history, now=now,
        since=now - timedelta(days=days or habit_facts.LOOKBACK_DAYS), known_close=known))
    AppState(bundle.conn).set(SCAN_KEY.format(account=bundle.account), now.isoformat())
    return written


def last_scan(conn: Any, account: str) -> str | None:
    from allpath_trade.store.app_state import AppState

    return AppState(conn).get(SCAN_KEY.format(account=account))


def tried(conn: Any, account: str) -> bool:
    from allpath_trade.store.app_state import AppState

    return AppState(conn).get(TRIED_KEY.format(account=account)) is not None


def first_scan(bundle: Any, data: Any) -> None:
    """The first look, on a thread of its own. Tried once: when it fails or
    is cut off, the nightly step does it."""
    from allpath_trade.store.app_state import AppState

    try:
        AppState(bundle.conn).set(TRIED_KEY.format(account=bundle.account), _now().isoformat())
        scan(bundle, data=data)
    except Exception as exc:  # noqa: BLE001 — the page says when it is looked at next
        print(f"[habits:{bundle.account}] first scan failed: {exc}", file=sys.stderr)


def run_nightly(components: Any, *, verbose: bool = False) -> bool:
    """The nightly chain's step, before the daily brief and weekly review
    read what it stored. One account's failure never stops the other."""
    from allpath_trade.scheduler import _is_unconfigured

    ok = True
    for account, bundle in components.accounts.items():
        if not account_flag(components.settings, habits.FLAG, account) \
                or _is_unconfigured(bundle):
            continue
        try:
            n = scan(bundle, data=components.data)
            if verbose:
                print(f"[habits:{account}] {n} moment(s)")
        except Exception as exc:  # noqa: BLE001 — the rest of the night goes on
            print(f"[habits:{account}] failed: {exc}", file=sys.stderr)
            ok = False
    return ok
