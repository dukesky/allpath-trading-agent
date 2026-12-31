"""What the owner is asked, and the rules they asked not to hear about for a
while (MORNING_NOTE, allpath_trade/morning_note.py).

A matter is one row (account + topic + subject) for as long as it exists. An
answered or snoozed row opens again only on its snooze date, when its
deadline moved ahead of that date, or when its `sig` changes; `changed` then
says what is new."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from allpath_trade.market_hours import ET
from allpath_trade.store.accounts import is_valid_account

SHOWS = 2           # shown in this many notes without an answer, an ask steps back
QUIET_DAYS = 30
QUIET_MOVE = Decimal("0.10")
_JSON = ("why", "options", "facts", "undo")


def _row(raw: Any) -> dict:
    out = dict(raw)
    for key in _JSON:
        if key in out and out[key] is not None:
            out[key] = json.loads(out[key])
    return out


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def et_day(now: datetime) -> str:
    return now.astimezone(ET).date().isoformat()


class AskStore:
    def __init__(self, conn: sqlite3.Connection, account: str) -> None:
        if not is_valid_account(account):
            raise ValueError(f"invalid account: {account!r}")
        self._conn = conn
        self._account = account

    @staticmethod
    def account_of(conn: sqlite3.Connection, ask_id: int) -> str | None:
        """The account an ask belongs to, whichever it is (a Telegram tap
        names only the ask)."""
        row = conn.execute("SELECT account FROM asks WHERE id = ?", (int(ask_id),)).fetchone()
        return row["account"] if row is not None and is_valid_account(row["account"]) else None

    def get(self, ask_id: int) -> dict | None:
        row = self._conn.execute("SELECT * FROM asks WHERE account = ? AND id = ?",
                                 (self._account, int(ask_id))).fetchone()
        return _row(row) if row is not None else None

    def find(self, topic: str, subject: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM asks WHERE account = ? AND topic = ? AND subject = ?",
            (self._account, topic, subject)).fetchone()
        return _row(row) if row is not None else None

    def rows(self, *statuses: str) -> list[dict]:
        marks = ",".join("?" for _ in statuses)
        where = f" AND status IN ({marks})" if statuses else ""
        return [_row(r) for r in self._conn.execute(
            f"SELECT * FROM asks WHERE account = ?{where} ORDER BY id",
            (self._account, *statuses))]

    def open(self) -> list[dict]:
        """Open asks: by deadline, then by the money at stake. A view that
        runs out comes last whatever its deadline."""
        return sorted(self.rows("open"), key=lambda r: (
            r["topic"] == "view_expiring", r["due"] or "9999", -float(r["stake"]), r["id"]))

    def resolved_during(self, note_date: str) -> list[dict]:
        """What was answered, snoozed or closed while the note of
        `note_date` was the current one."""
        return [r for r in self.rows("answered", "snoozed", "expired")
                if r["note_date"] == note_date]

    def save(self, ask: Any, now: datetime, *, back: Any = None) -> int:
        """Insert or refresh the row of a found matter. `back(row, reason)`
        words why it is open again; reason is "date", "due" or "news", or
        "seen" for an unanswered one that had stepped back and has news."""
        fields = {"ticker": ask.ticker, "title": ask.title, "why": _dump(ask.lines),
                  "said": ask.said, "options": _dump(ask.options), "facts": _dump(ask.facts),
                  "sig": ask.sig, "news": ask.news, "due": ask.due, "stake": float(ask.stake)}
        old = self.find(ask.topic, ask.subject)
        if old is None:
            cols = ["account", "topic", "subject", "created_ts", *fields]
            cur = self._conn.execute(
                f"INSERT OR IGNORE INTO asks ({', '.join(cols)})"
                f" VALUES ({', '.join('?' for _ in cols)})",
                (self._account, ask.topic, ask.subject, now.isoformat(), *fields.values()))
            self._conn.commit()
            return int(cur.lastrowid)
        reason = ""
        if old["status"] in ("answered", "snoozed") and old["sig"] != ask.sig:
            reason = "news"
        elif old["status"] == "snoozed":
            today = now.astimezone(ET).date()
            if old["snooze_until"] and old["snooze_until"] <= today.isoformat():
                reason = "date"
            elif ask.due and today.isoformat() <= ask.due <= (old["snooze_until"] or ""):
                reason = "due"
        if old["status"] in ("answered", "snoozed") and not reason:
            return int(old["id"])
        if old["status"] != "open":
            fields |= {"status": "open", "answer": "", "answer_label": "", "result": "",
                       "undo": None, "view_id": None, "snooze_until": None, "asked_ts": None,
                       "short": "", "shown": 0, "shown_on": "",
                       "resolved_ts": None, "resolved_via": None,
                       "changed": back({**old, "news": ask.news}, reason)
                       if back is not None and reason else ""}
        elif old["sig"] != ask.sig:
            if old["shown"] >= SHOWS and back is not None and ask.news:
                fields["changed"] = back({**old, "news": ask.news}, "seen")
            fields |= {"shown": 0, "shown_on": ""}
        self._conn.execute(
            f"UPDATE asks SET {', '.join(f'{k} = ?' for k in fields)}"
            " WHERE account = ? AND id = ? AND status = ?",
            (*fields.values(), self._account, old["id"], old["status"]))
        self._conn.commit()
        return int(old["id"])

    def asked(self, ids: list[int], now: datetime) -> None:
        for ask_id in ids:
            self._conn.execute("UPDATE asks SET asked_ts = ? WHERE account = ? AND id = ?"
                               " AND asked_ts IS NULL", (now.isoformat(), self._account, ask_id))
        self._conn.commit()

    def on_show(self, ask_id: int, note_date: str) -> None:
        """Count one note in which the owner had this ask in front of them."""
        if note_date:
            self._conn.execute("UPDATE asks SET shown = shown + 1, shown_on = ? WHERE account = ?"
                               " AND id = ? AND shown_on != ?",
                               (note_date, self._account, int(ask_id), note_date))
            self._conn.commit()

    def resolve(self, ask_id: int, status: str, *, now: datetime, via: str, note_date: str = "",
                answer: str = "", label: str = "", result: str = "",
                short: str = "", snooze_until: str | None = None) -> bool:
        """Close an OPEN ask. False when someone else closed it first, so a
        second tap can never act twice."""
        cur = self._conn.execute(
            "UPDATE asks SET status = ?, answer = ?, answer_label = ?, result = ?,"
            " short = ?, snooze_until = ?, note_date = ?, resolved_ts = ?, resolved_via = ?, undo = NULL,"
            " view_id = NULL WHERE account = ? AND id = ? AND status = 'open'",
            (status, answer, label, result, short, snooze_until, note_date, now.isoformat(), via,
             self._account, int(ask_id)))
        self._conn.commit()
        return cur.rowcount == 1

    def record(self, ask_id: int, *, undo: dict | None, view_id: int | None = None,
               result: str | None = None) -> None:
        self._conn.execute(
            "UPDATE asks SET undo = ?, view_id = ?, result = COALESCE(?, result)"
            " WHERE account = ? AND id = ?",
            (None if undo is None else _dump(undo), view_id, result, self._account, int(ask_id)))
        self._conn.commit()

    def reopen(self, ask_id: int) -> bool:
        cur = self._conn.execute(
            "UPDATE asks SET status = 'open', answer = '', answer_label = '', result = '',"
            " short = '', undo = NULL, view_id = NULL, snooze_until = NULL, resolved_ts = NULL,"
            " resolved_via = NULL WHERE account = ? AND id = ?"
            " AND status IN ('answered', 'snoozed')", (self._account, int(ask_id)))
        self._conn.commit()
        return cur.rowcount == 1


class QuietStore:
    def __init__(self, conn: sqlite3.Connection, account: str) -> None:
        self._conn = conn
        self._account = account

    def add(self, *, strategy_id: str, rule_id: str, ticker: str, rule_text: str, price: Any,
            now: datetime) -> dict:
        current = self.active(strategy_id, rule_id, now)
        if current is not None:
            return current
        cur = self._conn.execute(
            "INSERT INTO quiet_rules (account, ts, until_ts, strategy_id, rule_id, ticker,"
            " rule_text, price) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (self._account, now.isoformat(), (now + timedelta(days=QUIET_DAYS)).isoformat(),
             strategy_id, rule_id, ticker, rule_text, str(price)))
        self._conn.commit()
        return self.get(int(cur.lastrowid))

    def get(self, quiet_id: int) -> dict | None:
        row = self._conn.execute("SELECT * FROM quiet_rules WHERE account = ? AND id = ?",
                                 (self._account, int(quiet_id))).fetchone()
        return dict(row) if row is not None else None

    def all_active(self, now: datetime) -> list[dict]:
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM quiet_rules WHERE account = ? AND ended_ts IS NULL AND until_ts > ?"
            " ORDER BY id", (self._account, now.isoformat()))]

    def active(self, strategy_id: str, rule_id: str, now: datetime) -> dict | None:
        return next((q for q in self.all_active(now) if q["strategy_id"] == strategy_id
                     and q["rule_id"] == rule_id), None)

    def end(self, quiet_id: int, why: str, now: datetime | None = None) -> bool:
        cur = self._conn.execute(
            "UPDATE quiet_rules SET ended_ts = ?, ended_why = ? WHERE account = ? AND id = ?"
            " AND ended_ts IS NULL",
            ((now or datetime.now(UTC)).isoformat(), why, self._account, int(quiet_id)))
        self._conn.commit()
        return cur.rowcount == 1

    def skipped(self, quiet_id: int, day: str) -> bool:
        """Count one check at which the quiet rule would have fired. True the
        first time each day, so it is logged once a day."""
        row = self.get(quiet_id)
        self._conn.execute("UPDATE quiet_rules SET skipped = skipped + 1, logged_on = ?"
                           " WHERE account = ? AND id = ?", (day, self._account, int(quiet_id)))
        self._conn.commit()
        return row is not None and row["logged_on"] != day
