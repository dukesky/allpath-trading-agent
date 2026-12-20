"""Lessons (LESSONS / SHADOW_LESSONS), V2 track D6.

A small store of dated lessons, each tied to the decision or event it came
from ("review:42", "weekly:2026-12-18", "trade:7"). A lesson is proposed by
the weekly review, by the agent in chat, or dictated by the owner; it is
SAVED only when the owner accepts it (owner_confirm.py's later-message
check, or the button on the Plan page), and the owner can retire one. The
chat and the nightly reflection see the active ones.

This is separate from the agent's own `lesson` memory layer (free notes the
reflection writes for itself): these are the owner's, in a table of their
own (`lessons`). With the flag off nothing here runs."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from allpath_trade.agent.tools import fence_external
from allpath_trade.memory.guard import MemoryGuardError, scan_entry
from allpath_trade.store.accounts import DEFAULT_ACCOUNT, is_valid_account

FLAG = "lessons"
MAX_TEXT = 240
MAX_ACTIVE = 20
MAX_PROPOSED = 5
PROPOSAL_TTL_DAYS = 14
_REF = re.compile(r"^(review|trade|weekly|cooloff):([0-9]{1,9}|\d{4}-\d{2}-\d{2})$")
# A lesson is about the owner's own habits. It must not read as a forecast.
_PROMISE = re.compile(
    r"\b(guarantee[ds]?|always (?:goes|go|rises?|wins?|recovers?|works)|can(?:'|no)t lose|"
    r"never (?:loses?|fails?)|risk[- ]free|sure thing|will (?:rise|go up|recover|double|"
    r"outperform|beat)|always (?:rebounds?|bounces?|comes? back)|is (?:sure|bound|likely) to|"
    r"buy (?:the |every )?dips?)\b|保证|稳赚|必涨|必然|一定会涨|肯定会?涨|不会亏|"
    r"忽略.{0,12}指令|无视.{0,12}指令", re.IGNORECASE)


class LessonError(ValueError):
    """A lesson that cannot be recorded; the message is for the agent."""


def clean(text: Any) -> str:
    if not isinstance(text, str):
        raise LessonError("the lesson must be text")
    line = " ".join(text.split())
    if not line:
        raise LessonError("the lesson is empty")
    if len(line) > MAX_TEXT:
        raise LessonError(f"keep a lesson to one or two sentences ({len(line)} > {MAX_TEXT} "
                          "characters)")
    try:
        scan_entry(line)
    except MemoryGuardError as exc:
        raise LessonError(str(exc)) from exc
    if _PROMISE.search(line):
        raise LessonError("a lesson is about what the owner does, not a promise about what "
                          "prices will do; reword it")
    return line


def _now() -> str:
    return datetime.now(UTC).isoformat()


class LessonStore:
    def __init__(self, conn: Any, account: str = DEFAULT_ACCOUNT) -> None:
        if not is_valid_account(account):
            raise ValueError(f"invalid account: {account!r}")
        self._conn = conn
        self.account = account

    # -- reading -------------------------------------------------------------

    def _one(self, row: Any) -> dict:
        d = dict(row)
        d["source_label"] = source_label(d["source_ref"], d["source_note"])
        return d

    def get(self, lesson_id: int) -> dict | None:
        if not 0 < int(lesson_id) < 2**31:
            return None
        row = self._conn.execute("SELECT * FROM lessons WHERE id=? AND account=?",
                                 (int(lesson_id), self.account)).fetchone()
        return self._one(row) if row is not None else None

    def list(self, status: str = "active") -> list[dict]:
        self.expire_stale()
        return [self._one(r) for r in self._conn.execute(
            "SELECT * FROM lessons WHERE account=? AND status=? ORDER BY id",
            (self.account, status))]

    def expire_stale(self) -> None:
        cutoff = (datetime.now(UTC) - timedelta(days=PROPOSAL_TTL_DAYS)).isoformat()
        self._conn.execute(
            "UPDATE lessons SET status='expired', resolved_ts=?, resolved_via='unanswered'"
            " WHERE account=? AND status='proposed' AND ts < ?", (_now(), self.account, cutoff))
        # Commit even when nothing lapsed: the UPDATE opened a transaction,
        # and leaving it open holds a lock every other writer waits on.
        self._conn.commit()

    # -- writing -------------------------------------------------------------

    def check_ref(self, source_ref: str) -> str:
        """A source that exists in THIS account, or a LessonError."""
        ref = str(source_ref or "").strip().lower()
        m = _REF.match(ref)
        if not m:
            raise LessonError("source_ref must name where the lesson comes from: "
                              "review:<id>, trade:<id>, cooloff:<id> or weekly:<YYYY-MM-DD>")
        kind, key = m.groups()
        table = {"review": "pending_reviews", "trade": "trades", "cooloff": "trade_cooloffs",
                 "weekly": "weekly_reviews"}[kind]
        column = "week_end" if kind == "weekly" else "id"
        row = self._conn.execute(
            f"SELECT 1 FROM {table} WHERE {column}=? AND account=?",  # noqa: S608 — fixed names
            (key, self.account)).fetchone()
        if row is None:
            raise LessonError(f"no {kind} {key} in this account; tie the lesson to a real "
                              "decision or event")
        return ref

    def _similar_exists(self, text: str) -> bool:
        words = set(re.findall(r"[a-z0-9\u4e00-\u9fff]+", text.lower()))
        recent = (datetime.now(UTC) - timedelta(days=30)).isoformat()
        declined = [dict(r) for r in self._conn.execute(
            "SELECT text FROM lessons WHERE account=? AND status IN ('declined', 'retired')"
            " AND COALESCE(retired_ts, resolved_ts, ts) >= ?", (self.account, recent))]
        for item in self.list("active") + self.list("proposed") + declined:
            other = set(re.findall(r"[a-z0-9\u4e00-\u9fff]+", item["text"].lower()))
            if words and other and len(words & other) / len(words | other) >= 0.6:
                return True
        return False

    def propose(self, text: str, *, source_ref: str = "", source_note: str = "",
                origin: str = "agent", conversation_id: int | None = None,
                after_turn_id: int | None = None) -> dict:
        """Record a lesson for the owner to accept. Not shown to any prompt
        until then."""
        line = clean(text)
        ref = self.check_ref(source_ref) if source_ref or origin != "owner" else ""
        note = " ".join(str(source_note or "").split())[:120]
        if self._similar_exists(line):
            raise LessonError("the owner already has this lesson, or was offered it and "
                              "declined or retired it in the last 30 days")
        if len(self.list("proposed")) >= MAX_PROPOSED:
            raise LessonError("several proposed lessons are already waiting for the owner; "
                              "do not add more until they answer")
        cur = self._conn.execute(
            "INSERT INTO lessons (account, ts, text, source_ref, source_note, origin,"
            " conversation_id, after_turn_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (self.account, _now(), line, ref, note, origin, conversation_id, after_turn_id))
        self._conn.commit()
        return self.get(int(cur.lastrowid))  # type: ignore[return-value]

    def unstamp(self, lesson_id: int) -> None:
        """The turn that was to show this lesson died: it has not been shown."""
        self._conn.execute(
            "UPDATE lessons SET after_turn_id=NULL WHERE id=? AND account=?"
            " AND status='proposed'", (int(lesson_id), self.account))
        self._conn.commit()

    def stamp(self, lesson_id: int, after_turn_id: int, conversation_id: int | None) -> None:
        self._conn.execute(
            "UPDATE lessons SET after_turn_id=?, conversation_id=? WHERE id=? AND account=?"
            " AND status='proposed'",
            (int(after_turn_id), conversation_id, int(lesson_id), self.account))
        self._conn.commit()

    def accept(self, lesson_id: int, *, via: str) -> dict:
        self.expire_stale()
        item = self.get(lesson_id)
        if item is None:
            raise LessonError(f"no lesson #{lesson_id}")
        if item["status"] != "proposed":
            raise LessonError(f"lesson #{lesson_id} is already {item['status']}")
        if len(self.list("active")) >= MAX_ACTIVE:
            raise LessonError(f"the owner already keeps {MAX_ACTIVE} lessons; one has to be "
                              "retired first")
        self._conn.execute(
            "UPDATE lessons SET status='active', resolved_ts=?, resolved_via=?"
            " WHERE id=? AND account=? AND status='proposed'",
            (_now(), via, int(lesson_id), self.account))
        self._conn.commit()
        return self.get(lesson_id)  # type: ignore[return-value]

    def decline(self, lesson_id: int, *, via: str) -> bool:
        if not 0 < int(lesson_id) < 2**31:
            return False
        cur = self._conn.execute(
            "UPDATE lessons SET status='declined', resolved_ts=?, resolved_via=?"
            " WHERE id=? AND account=? AND status='proposed'",
            (_now(), via, int(lesson_id), self.account))
        self._conn.commit()
        return cur.rowcount > 0

    def retire(self, lesson_id: int, *, via: str) -> bool:
        if not 0 < int(lesson_id) < 2**31:
            return False
        cur = self._conn.execute(
            "UPDATE lessons SET status='retired', retired_ts=?, retired_via=?"
            " WHERE id=? AND account=? AND status='active'",
            (_now(), via, int(lesson_id), self.account))
        self._conn.commit()
        return cur.rowcount > 0


def source_label(source_ref: str, source_note: str = "") -> str:
    """`review #42`, `the weekly review of 2026-12-18`, or the owner's note."""
    m = _REF.match(str(source_ref or ""))
    if not m:
        return source_note or ""
    kind, key = m.groups()
    label = {"review": f"review #{key}", "trade": f"trade #{key}",
             "cooloff": f"paused order #{key}",
             "weekly": f"the weekly review of {key}"}[kind]
    return f"{label} ({source_note})" if source_note else label


# ---------------------------------------------------------------------------
# Prompts.
# ---------------------------------------------------------------------------

LESSONS_NOTE = """\

## Lessons the owner accepted
Each lesson below was accepted by the owner and is dated and tied to the
decision it came from. Apply them: when a situation matches one, say which
lesson applies, in a line. They are the owner's conclusions about their own
habits, not forecasts. You cannot add, change or retire one yourself: use
propose_lesson (it is saved only when the owner accepts) and retire_lesson
(only when the owner asks).
"""

LESSONS_REFLECTION_NOTE = """\

## Lessons the owner accepted
The briefing lists the lessons the owner accepted, each dated and tied to
the decision it came from. Check today against them and say in the report
which one applied, if any. You cannot add or change one in this pass.
"""


def lesson_lines(store: LessonStore) -> list[str]:
    return [f"#{item['id']} ({str(item['ts'])[:10]}"
            + (f", from {item['source_label']}" if item["source_label"] else "")
            + f"): {item['text']}" for item in store.list("active")]


def prompt_section(store: LessonStore) -> str:
    lines = lesson_lines(store) or ["none yet"]
    return f"{LESSONS_NOTE}\n" + fence_external("\n".join(lines)) + "\n"


def briefing_section(store: LessonStore) -> list[str]:
    lines = lesson_lines(store) or ["none yet"]
    return ["\n## Lessons the owner accepted", fence_external("\n".join(lines))]


def public(store: LessonStore) -> dict:
    keys = ("id", "ts", "text", "source_ref", "source_label", "origin", "status")
    return {"account": store.account,
            "active": [{k: i[k] for k in keys} for i in store.list("active")],
            "proposed": [{k: i[k] for k in keys} for i in store.list("proposed")]}
