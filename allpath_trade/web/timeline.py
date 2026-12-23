"""The unified "what happened" feed (V2 Track A, milestone A2).

One read-only query layer over the tables the system already writes --
`rule_fires`, `pending_reviews` (created and resolved), `trades` (orders and
fills), `reports`, `memory_log`, `strategy_versions`, `observations` -- that
turns their rows into one event shape:

    {"id": "fire:12", "ts": "...", "kind": "rule_fire", "account": "paper",
     "title": "...", "detail": "...", "ticker": "NVDA", "strategy_id": "...",
     "rule_id": "...", "review_id": 3, "link": "/day/2026-12-17", "tone": "warn"}

Nothing here writes. Every query is scoped to one account. Rows are coarse-
filtered in SQL on the ISO timestamp string (padded a day each side, so a
row written with a different offset spelling is never lost) and then
filtered precisely in Python on parsed datetimes.

`day_view` builds the day page: each review created that day becomes a
"story" (trigger -> agent analysis -> decision -> fill), and the rest of
the day's events are listed in order beside it.
"""

from __future__ import annotations

import difflib
import json
import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta

from allpath_trade.scheduler import ET
from allpath_trade.web import plain
from allpath_trade.web.card_words import when_words

KINDS = ("rule_fire", "review_created", "review_resolved", "order", "fill",
         "report", "memory", "strategy_version", "observation", "plan_edit")

# Bookkeeping a reader can fold away: what the agent wrote to its memory, and
# each saved copy of a strategy file.
MINOR_KINDS = {"memory", "strategy_version"}

# `sentinel` observations restate a rule fire the feed already shows from
# `rule_fires`; `sentinel_error` repeats on every tick while a data source is
# down. Both stay in the database -- they are just not timeline events.
_QUIET_OBSERVATION_SOURCES = {"sentinel", "sentinel_error"}

_DETAIL_MAX = 400

_MEMORY_WORDS = {"owner_edit": "You edited a memory", "owner_forget": "You removed a memory"}


def parse_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_bound(raw: str | None) -> datetime | None:
    """`since`/`until` from a query string: a full ISO timestamp, or a bare
    `YYYY-MM-DD` read as midnight ET of that day."""
    if not raw:
        return None
    raw = raw.strip()
    if len(raw) == 10:
        try:
            d = date.fromisoformat(raw)
        except ValueError:
            return None
        return datetime.combine(d, time(0), tzinfo=ET).astimezone(UTC)
    return parse_ts(raw.replace(" ", "+").replace("Z", "+00:00"))


def et_day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(0), tzinfo=ET)
    end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=ET)
    return start.astimezone(UTC), end.astimezone(UTC)


def et_date_of(ts: str | None) -> str | None:
    parsed = parse_ts(ts)
    return parsed.astimezone(ET).date().isoformat() if parsed else None


def _clip(text: str | None, limit: int = _DETAIL_MAX) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _range_sql(column: str, since: datetime | None, until: datetime | None) -> tuple[str, list]:
    clauses, params = [], []
    if since is not None:
        clauses.append(f"{column} >= ?")
        params.append((since - timedelta(days=1)).isoformat())
    if until is not None:
        clauses.append(f"{column} <= ?")
        params.append((until + timedelta(days=1)).isoformat())
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


def _in_range(ts: datetime | None, since: datetime | None, until: datetime | None) -> bool:
    if ts is None:
        return False
    if since is not None and ts < since:
        return False
    return not (until is not None and ts >= until)


def _loads(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _money(value) -> str:
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)


def _amount(value) -> str:
    """An order's dollar size: "$6,000" when whole, else "$6,000.50"."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"${f:,.0f}" if f == int(f) else f"${f:,.2f}"


def _number(value) -> float | None:
    try:
        return float(value) or None
    except (TypeError, ValueError):
        return None


def _qty(value) -> str:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{f:,.4f}".rstrip("0").rstrip(".")


def _intent_words(row) -> str:
    """'Buy $40,000 NVDA' from an order row's stored intent ('' when it
    cannot be read). A chat order's `action` is its whole reason, too long
    for a title; the reason goes in the detail instead."""
    intent = _loads(row["intent"]) if "intent" in row.keys() else None  # noqa: SIM118
    if not isinstance(intent, dict):
        return ""
    side = str(intent.get("side") or "").lower()
    verb = {"buy": "Buy", "sell": "Sell"}.get(side)
    if verb is None:
        return ""
    if intent.get("notional") not in (None, ""):
        try:
            value = float(intent["notional"])
        except (TypeError, ValueError):
            return ""
        size = f"${value:,.0f}" if value == int(value) else f"${value:,.2f}"
    elif intent.get("qty") not in (None, ""):
        size = f"{_qty(intent['qty'])} sh"
    else:
        return ""
    return f"{verb} {size} {row['ticker']}"


def _intent_reason(row) -> str:
    intent = _loads(row["intent"]) if "intent" in row.keys() else None  # noqa: SIM118
    return str(intent.get("reason") or "").strip() if isinstance(intent, dict) else ""


def review_title(row) -> str:
    kind = row["kind"]
    if kind == "strategy_revision":
        return f"Strategy change proposed for {row['strategy_id']}"
    if kind == "shadow_edit":
        return f"Change to your real holdings proposed: {row['action']}"
    if kind == "option_order":
        return f"Option order proposed: {row['action']} {row['ticker']}"
    short = _intent_words(row) if row["source"] == "chat" else ""
    if short:
        return f"Order proposed: {short}"
    return f"Order proposed: {row['action']} {row['ticker']}"


def review_what(row, snapshot: dict) -> str:
    """What a card is about, in words: `Buy $2,000 of NVDA`, `New strategy
    for MSFT`."""
    kind, ticker = row["kind"], row["ticker"]
    if kind == "strategy_revision":
        return (f"New strategy for {ticker}" if snapshot.get("is_new")
                else f"Change to your {ticker} strategy")
    if kind == "shadow_edit":
        return str(row["action"])
    if kind == "option_order":
        return f"{plain.action_words(row['action'])}, {ticker}"
    intent = _loads(row["intent"]) or {}
    side, size = str(intent.get("side") or ""), intent.get("notional") or intent.get("qty")
    if side and size:
        amount = _amount(size) if intent.get("notional") else _qty(size)
        return plain.what_words(f"{side} {amount}", ticker)
    return plain.what_words(row["action"], ticker) if row["source"] != "chat" \
        else f"Order for {ticker}"


def _with_reason(row, detail: str) -> str:
    """A chat order's reason (now out of its title) leads the detail."""
    reason = _intent_reason(row) if row["kind"] == "order" and row["source"] == "chat" else ""
    if reason and _intent_words(row) and reason not in (detail or ""):
        return f"{reason} {detail or ''}".strip()
    return detail


# Order cards, paused orders and plan edits are numbered separately: say which.
_KIND_WORDS = {"order": "order card", "option_order": "option order card",
               "strategy_revision": "strategy draft", "shadow_edit": "ledger change"}

_PROPOSED_BY = {"sentinel": "a rule that fired", "reflection": "the nightly review",
                "chat": "the agent, in your conversation"}

_RESOLVED_WORD = {"approved": "Approved", "rejected": "Rejected",
                  "superseded": "Replaced by a newer proposal", "expired": "Expired",
                  "auto_applied": "Applied by the agent"}


def _resolved_tone(status: str) -> str:
    return {"approved": "up", "auto_applied": "up", "rejected": "down"}.get(status, "info")


def analysis_line(raw) -> str:
    analysis = _loads(raw) if isinstance(raw, str) else raw
    if not isinstance(analysis, dict):
        return ""
    rec = analysis.get("recommendation") or ""
    reasoning = analysis.get("reasoning") or ""
    if rec and reasoning:
        return f"Agent recommends {rec}: {reasoning}"
    return reasoning or (f"Agent recommends {rec}" if rec else "")


def events(conn: sqlite3.Connection, account: str, *, since: datetime | None = None,
           until: datetime | None = None, kinds: set[str] | None = None,
           limit: int = 500, keep: Callable[[dict], bool] | None = None,
           scan: int | None = None) -> list[dict]:
    """Every event for `account` in `[since, until)`, newest first, at most
    `limit`. `kinds` restricts to a subset of `KINDS`; `keep` sees each
    event before its detail is shortened and says whether it belongs, with
    `scan` as how many rows per table to look through for it."""
    rows_max = max(limit, scan or 0)
    want = set(KINDS) if not kinds else (set(kinds) & set(KINDS))
    out: list[dict] = []
    names = plain.Names(conn, account)

    def add(ev: dict) -> None:
        parsed = parse_ts(ev["ts"])
        if _in_range(parsed, since, until):
            ev.setdefault("account", account)
            for key in ("ticker", "strategy_id", "rule_id", "review_id", "link"):
                ev.setdefault(key, None)
            ev.setdefault("tone", "info")
            ev["minor"] = ev["kind"] in MINOR_KINDS
            ev["say"] = plain.event_title(names, ev)
            if keep is not None and not keep(ev):
                return
            ev["detail"] = _clip(ev.get("detail"))
            ev["et_date"] = parsed.astimezone(ET).date().isoformat()
            out.append(ev)

    if "rule_fire" in want:
        sql, params = _range_sql("ts", since, until)
        for r in conn.execute(
                "SELECT id, strategy_id, rule_id, ts FROM rule_fires WHERE account = ?"
                + sql + " ORDER BY id DESC LIMIT ?", [account, *params, rows_max * 2]):
            add({"id": f"fire:{r['id']}", "ts": r["ts"], "kind": "rule_fire",
                 "title": f"Rule fired: {r['strategy_id']} / {r['rule_id']}",
                 "detail": "", "strategy_id": r["strategy_id"],
                 "rule_id": r["rule_id"], "tone": "warn",
                 "link": f"/strategies/{r['strategy_id']}"})

    if want & {"review_created", "review_resolved"}:
        sql_c, params_c = _range_sql("ts", since, until)
        sql_r, params_r = _range_sql("resolved_ts", since, until)
        rows = {}
        if "review_created" in want:
            for r in conn.execute("SELECT * FROM pending_reviews WHERE account = ?" + sql_c
                                  + " ORDER BY id DESC LIMIT ?", [account, *params_c, rows_max * 2]):
                rows[r["id"]] = r
                snapshot = _loads(r["snapshot"]) or {}
                detail = analysis_line(r["agent_analysis"])
                if r["kind"] == "order" and snapshot.get("price"):
                    detail = (f"{when_words(r['condition'])} "
                              f"The price then was {_money(snapshot['price'])}. "
                              + detail).strip()
                elif r["kind"] == "strategy_revision":
                    detail = detail or str(snapshot.get("rationale") or "")
                add({"id": f"review:{r['id']}", "ts": r["ts"], "kind": "review_created",
                     "title": review_title(r), "what": review_what(r, snapshot),
                     "detail": _with_reason(r, detail),
                     "ticker": r["ticker"],
                     "strategy_id": r["strategy_id"], "rule_id": r["rule_id"],
                     "review_id": r["id"], "source": r["source"],
                     "review_kind": r["kind"], "status": r["status"],
                     "tone": "warn" if r["status"] == "pending" else "info",
                     "link": "/reviews" if r["status"] == "pending" else None})
        if "review_resolved" in want:
            for r in conn.execute(
                    "SELECT * FROM pending_reviews WHERE account = ? AND resolved_ts IS NOT NULL"
                    + sql_r + " ORDER BY id DESC LIMIT ?", [account, *params_r, rows_max * 2]):
                word = _RESOLVED_WORD.get(r["status"], r["status"].replace("_", " ").title())
                # Track B records who resolved it; say so when it was not the owner.
                if "resolved_by" in r.keys() and r["resolved_by"] == "agent":  # noqa: SIM118
                    word += " by the agent"
                note = (r["resolution_note"] or "").strip()
                if note and r["status"] == "rejected":
                    # The note is the owner's own (or the agent's): label it,
                    # so it does not run on after the order's reason.
                    by_agent = "resolved_by" in r.keys() and r["resolved_by"] == "agent"  # noqa: SIM118
                    note = f"{'Note' if by_agent else 'Your note'}: {note}"
                result = _loads(r["execution_result"])
                tone = _resolved_tone(r["status"])
                if isinstance(result, dict) and result.get("error"):
                    note = f"{note} Execution failed: {result['error']}".strip()
                elif (r["status"] == "approved" and r["kind"] == "order"
                      and isinstance(result, dict) and result.get("submitted") is False):
                    # Stored as approved with nothing placed: say it plainly.
                    from allpath_trade import safety_words

                    word = "Approved, not placed"
                    note = f"{note} {safety_words.blocked_sentence((result.get('decision') or {}).get('reasons') or [])}".strip()
                    tone = "down"
                add({"id": f"resolved:{r['id']}", "ts": r["resolved_ts"],
                     "kind": "review_resolved",
                     "title": (f"{word}: {review_title(r).split(': ', 1)[-1]} "
                               f"({_KIND_WORDS.get(r['kind'], 'item')} {r['id']})"),
                     "detail": _with_reason(r, note), "ticker": r["ticker"],
                     "strategy_id": r["strategy_id"], "rule_id": r["rule_id"],
                     "review_id": r["id"], "status": r["status"],
                     "what": review_what(r, _loads(r["snapshot"]) or {}), "decided": word,
                     "review_kind": r["kind"], "tone": tone})

    if want & {"order", "fill"}:
        # An order placed on Friday evening can fill on Monday: look at both
        # dates, or the fill is missing from the day it happened.
        sql, params = _range_sql("ts", since, until)
        if sql:
            sql_f, params_f = _range_sql("filled_at", since, until)
            sql = f" AND ((1=1{sql}) OR (1=1{sql_f}))"
            params = [*params, *params_f]
        for r in conn.execute("SELECT * FROM trades WHERE account = ?" + sql
                              + " ORDER BY id DESC LIMIT ?", [account, *params, rows_max * 2]):
            # Whole dollars as the order card's title says them ("$6,000").
            size = (f"{_qty(r['qty'])} sh" if r["qty"] else _amount(r["notional"]))
            side = (r["side"] or "").lower()
            verb = "Buy" if side == "buy" else "Sell" if side == "sell" else side.title()
            status = r["status"]
            reasons = _loads(r["risk_reasons"]) or []
            what = plain.what_words(
                f"{verb} {_qty(r['qty']) if r['qty'] else _amount(r['notional'])}", r["ticker"])
            if "order" in want:
                tone = "down" if status in ("rejected", "error") else "info"
                detail = r["reason"] or ""
                # The stored status says "rejected" for an order the safety
                # limits stopped; to the owner "rejected" reads as their own
                # decision, so the title says what happened (display only).
                state, stopped = f"({status})", False
                if reasons and status in ("rejected", "error"):
                    from allpath_trade import safety_words

                    stopped = True
                    state = "— stopped by the safety limits, not placed"
                    detail = (f"{detail} Not placed: stopped by the safety limits ("
                              f"{'; '.join(safety_words.plain_reasons(list(map(str, reasons))))}).").strip()
                add({"id": f"order:{r['id']}", "ts": r["ts"], "kind": "order",
                     "title": f"{verb} {size} {r['ticker']} {state}",
                     "detail": detail, "ticker": r["ticker"],
                     "strategy_id": r["strategy_id"], "status": status, "what": what,
                     "stopped": stopped, "filled_qty": _number(r["filled_qty"]),
                     "filled_price": _number(r["filled_avg_price"]),
                     "side": side, "tone": tone})
            if "fill" in want and r["filled_at"] and r["filled_avg_price"]:
                add({"id": f"fill:{r['id']}", "ts": r["filled_at"], "kind": "fill",
                     "title": (f"Filled: {verb.lower()} {_qty(r['filled_qty'] or r['qty'])}"
                               f" {r['ticker']} at {_money(r['filled_avg_price'])}"),
                     "detail": r["reason"] or "", "ticker": r["ticker"],
                     "strategy_id": r["strategy_id"], "side": side,
                     "price": float(r["filled_avg_price"]),
                     "tone": "up" if side == "buy" else "down"})

    if "report" in want:
        sql, params = _range_sql("created_at", since, until)
        for r in conn.execute("SELECT id, date, summary, status, created_at FROM reports"
                              " WHERE account = ?" + sql + " ORDER BY id DESC LIMIT ?",
                              [account, *params, rows_max]):
            add({"id": f"report:{r['id']}", "ts": r["created_at"], "kind": "report",
                 "title": f"Nightly review for {r['date']}"
                          + ("" if r["status"] == "ok" else f" ({r['status']})"),
                 "detail": r["summary"], "link": f"/reports/{r['date']}",
                 "report_date": r["date"]})

    if "memory" in want:
        sql, params = _range_sql("ts", since, until)
        for r in conn.execute("SELECT id, ts, layer, key, action, before, after FROM memory_log"
                              " WHERE account = ?" + sql + " ORDER BY id DESC LIMIT ?",
                              [account, *params, rows_max]):
            where = f"{r['layer']}/{r['key']}" if r["key"] else r["layer"]
            add({"id": f"memory:{r['id']}", "ts": r["ts"], "kind": "memory",
                 "title": f"{_MEMORY_WORDS.get(r['action'], 'Memory ' + r['action'])}: {where}",
                 "detail": memory_change(r["before"], r["after"]),
                 "memory_layer": r["layer"], "memory_key": r["key"],
                 "memory_action": r["action"],
                 "link": "/memory"})

    if "strategy_version" in want:
        sql, params = _range_sql("ts", since, until)
        for r in conn.execute("SELECT id, strategy_id, version, ts, reason, EXISTS (SELECT 1 FROM"
                              " strategy_versions p WHERE p.account = v.account AND p.strategy_id"
                              " = v.strategy_id AND p.version = v.version AND p.id < v.id) AS again"
                              " FROM strategy_versions v WHERE account = ?" + sql + " ORDER BY id DESC LIMIT ?",
                              [account, *params, rows_max]):
            add({"id": f"version:{r['id']}", "ts": r["ts"], "kind": "strategy_version",
                 "title": f"{r['strategy_id']} saved as v{r['version']}",
                 "detail": plain.reason_words(r["reason"]), "strategy_id": r["strategy_id"],
                 "version": r["version"], "version_row": r["id"],
                 "same_version": bool(r["again"]), "link": f"/strategies/{r['strategy_id']}"})

    if "observation" in want:
        sql, params = _range_sql("ts", since, until)
        marks = ",".join("?" * len(_QUIET_OBSERVATION_SOURCES))
        for r in conn.execute(
                "SELECT id, ts, source, subject, text FROM observations WHERE account = ?"
                f" AND source NOT IN ({marks})" + sql + " ORDER BY id DESC LIMIT ?",
                [account, *sorted(_QUIET_OBSERVATION_SOURCES), *params, rows_max]):
            add({"id": f"obs:{r['id']}", "ts": r["ts"], "kind": "observation",
                 "title": f"Note ({r['source']})" + (f": {r['subject']}" if r["subject"] else ""),
                 "detail": names.plain(r["text"]), "note_from": r["source"],
                 "ticker": r["subject"] if r["subject"]
                 and r["subject"].isupper() and len(r["subject"]) <= 8 else None})

    if "plan_edit" in want:
        # PLAN_PROFILE: the owner accepted or declined a plan edit. Rows
        # exist only on an install that had the flag on.
        sql, params = _range_sql("resolved_ts", since, until)
        try:
            rows = list(conn.execute(
                "SELECT id, status, resolved_ts, summary, applied_version FROM plan_edits"
                " WHERE account = ? AND status IN ('accepted', 'declined')"
                " AND resolved_ts IS NOT NULL" + sql + " ORDER BY id DESC LIMIT ?",
                [account, *params, rows_max]))
        except sqlite3.OperationalError:  # no plan_edits table on this install
            rows = []
        for r in rows:
            from allpath_trade.plan_profile import owner_summary

            accepted = r["status"] == "accepted"
            lines = owner_summary(_loads(r["summary"]) or [])
            title = (f"Plan saved: you accepted plan edit {r['id']}" if accepted
                     else f"Plan unchanged: you declined plan edit {r['id']}")
            add({"id": f"plan_edit:{r['id']}", "ts": r["resolved_ts"], "kind": "plan_edit",
                 "title": title,
                 "detail": ("\n".join(lines) if accepted
                            else "Not saved: " + "; ".join(lines) if lines else ""),
                 "link": "/plan", "tone": "up" if accepted else "info"})

    out.sort(key=lambda e: (parse_ts(e["ts"]), e["id"]), reverse=True)
    return out[:limit]


def memory_change(before: str | None, after: str | None) -> str:
    """What one memory write changed, not the whole file after it: the
    lines it added, else the lines it removed (display only)."""
    def lines(text: str | None) -> list[str]:
        return [line.strip() for line in (text or "").splitlines() if line.strip()]

    old, new = lines(before), lines(after)
    if not old:
        return "\n".join(line.removeprefix("- ") for line in new)
    left = Counter(old)
    added = []
    for line in new:
        if left[line]:
            left[line] -= 1
        else:
            added.append(line.removeprefix("- "))
    if added:
        return "\n".join(added)
    gone = Counter(old) - Counter(new)
    removed = []
    for line in old:
        if gone[line] > 0:
            gone[line] -= 1
            removed.append(line.removeprefix("- "))
    return ("Removed: " + "\n".join(removed)) if removed else ""


def summarize(evts: list[dict]) -> dict:
    """Counts and the few headline events for a catch-up panel."""
    counts = Counter(e["kind"] for e in evts)
    pending_now = [e for e in evts if e["kind"] == "review_created"
                   and e.get("status") == "pending"]
    headline_kinds = ("fill", "review_resolved", "report", "rule_fire")
    headlines = [e for e in evts if e["kind"] in headline_kinds][:6]
    parts = []
    if counts["rule_fire"]:
        parts.append(f"{counts['rule_fire']} rule fire{'s' * (counts['rule_fire'] != 1)}")
    if counts["order"]:
        parts.append(f"{counts['order']} order{'s' * (counts['order'] != 1)}")
    if counts["fill"]:
        parts.append(f"{counts['fill']} fill{'s' * (counts['fill'] != 1)}")
    if counts["review_created"]:
        parts.append(f"{counts['review_created']} new proposal"
                     f"{'s' * (counts['review_created'] != 1)}")
    if counts["report"]:
        parts.append(f"{counts['report']} daily reflection{'s' * (counts['report'] != 1)}")
    if counts["memory"]:
        parts.append(f"{counts['memory']} memory change{'s' * (counts['memory'] != 1)}")
    if not parts:
        # Only quieter kinds: still not "nothing".
        for kind, word in (("review_resolved", "decision"), ("strategy_version", "strategy save"),
                           ("plan_edit", "plan decision"), ("observation", "note")):
            if counts[kind]:
                parts.append(f"{counts[kind]} {word}{'s' * (counts[kind] != 1)}")
    sentence = ", ".join(parts) if parts else "Nothing happened"
    return {"counts": dict(counts), "sentence": sentence,
            "pending_created": [e["review_id"] for e in pending_now],
            "headlines": headlines}


def _version_diffs(conn: sqlite3.Connection, account: str, since: datetime,
                   until: datetime) -> list[dict]:
    """Each strategy version saved in the window, diffed against the
    version saved before it (any day)."""
    rows = list(conn.execute(
        "SELECT id, strategy_id, version, ts, reason, content FROM strategy_versions"
        " WHERE account = ? ORDER BY id", (account,)))
    previous: dict[str, str] = {}
    seen: set[tuple[str, int]] = set()
    diffs = []
    names = plain.Names(conn, account)
    for r in rows:
        prior = previous.get(r["strategy_id"])
        previous[r["strategy_id"]] = r["content"]
        number = (r["strategy_id"], r["version"])
        again = number in seen
        seen.add(number)
        if not _in_range(parse_ts(r["ts"]), since, until):
            continue
        lines = []
        if prior is not None:
            lines = [line.rstrip("\n") for line in difflib.unified_diff(
                prior.splitlines(keepends=True), r["content"].splitlines(keepends=True),
                n=1)][2:]
        diffs.append({"strategy_id": r["strategy_id"], "version": r["version"],
                      "ts": r["ts"], "reason": plain.reason_words(r["reason"]),
                      "say": names.strategy(r["strategy_id"])
                             + ("" if again else f", version {r['version']}"),
                      "first": prior is None,
                      "lines": [{"text": line, "op": line[:1] if line[:1] in "+-@" else " "}
                                for line in lines][:200]})
    return diffs


def _stories(conn: sqlite3.Connection, account: str, since: datetime,
             until: datetime) -> list[dict]:
    """One story per review CREATED in the window: trigger -> analysis ->
    decision -> fill. A review resolved on a later day still shows its
    outcome here; that is the point of reading the day back."""
    stories = []
    names = plain.Names(conn, account)
    sql, params = _range_sql("ts", since, until)
    rows = list(conn.execute("SELECT * FROM pending_reviews WHERE account = ?" + sql
                             + " ORDER BY id", [account, *params]))
    for r in rows:
        created = parse_ts(r["ts"])
        if not _in_range(created, since, until):
            continue
        snapshot = _loads(r["snapshot"]) or {}
        steps = []
        if r["kind"] in ("order", "option_order") and r["source"] == "sentinel":
            price = snapshot.get("price")
            steps.append({"step": "trigger", "ts": r["ts"],
                          "title": f"{plain.label(r['rule_id'])} rule fired",
                          "detail": when_words(r["condition"])
                                    + (f" The price then was {_money(price)}." if price else "")})
        elif r["kind"] == "strategy_revision":
            steps.append({"step": "trigger", "ts": r["ts"],
                          "title": f"{'The nightly review' if r['source'] == 'reflection' else 'Chat'}"
                                   f" proposed a change to the {names.strategy(r['strategy_id'])}",
                          "detail": _clip(snapshot.get("rationale"), 600)})
        else:
            steps.append({"step": "trigger", "ts": r["ts"],
                          "title": "Proposed by " + _PROPOSED_BY.get(r["source"], str(r["source"])),
                          "detail": review_what(r, snapshot)})
        analysis = _loads(r["agent_analysis"])
        if isinstance(analysis, dict) and (analysis.get("reasoning") or analysis.get("recommendation")):
            steps.append({"step": "analysis", "ts": r["ts"],
                          "title": f"The agent says: {analysis.get('recommendation') or 'no clear answer'}",
                          "detail": _clip(analysis.get("reasoning"), 800)})
        if r["resolved_ts"]:
            word = _RESOLVED_WORD.get(r["status"], r["status"].replace("_", " ").title())
            steps.append({"step": "decision", "ts": r["resolved_ts"],
                          "title": word, "detail": r["resolution_note"] or "",
                          "tone": _resolved_tone(r["status"])})
        else:
            steps.append({"step": "decision", "ts": None, "title": "Waiting for you",
                          "detail": "Action needed: approve or reject it on the Desk.",
                          "tone": "warn"})
        result = _loads(r["execution_result"])
        if isinstance(result, dict):
            order = result.get("order") or {}
            if result.get("error"):
                steps.append({"step": "fill", "ts": r["resolved_ts"], "tone": "down",
                              "title": "Execution failed", "detail": str(result["error"])})
            elif order:
                # The order's own row knows what happened after the answer.
                row = conn.execute(
                    "SELECT status, filled_qty, filled_avg_price, filled_at FROM trades"
                    " WHERE account = ? AND broker_order_id = ? AND ticker = ?"
                    " ORDER BY id DESC LIMIT 1",
                    (account, str(order.get("id")), order.get("ticker"))).fetchone()
                if row is not None:
                    order = {**order, **dict(row)}
                filled = _number(order.get("filled_qty")) and order.get("filled_avg_price")
                state = plain.order_state(order.get("status", "submitted"),
                                          order.get("filled_qty"), filled)
                steps.append({"step": "fill", "ts": order.get("filled_at") or r["resolved_ts"],
                              "tone": "up" if filled else "info",
                              "title": (f"Filled {_qty(order.get('filled_qty'))} at {_money(filled)}"
                                        if filled and "partly" not in state
                                        else f"{state[:1].upper()}{state[1:]}"),
                              "detail": ""})
            elif result.get("submitted") is False:
                reasons = (result.get("decision") or {}).get("reasons") or []
                from allpath_trade import safety_words

                steps.append({"step": "fill", "ts": r["resolved_ts"], "tone": "down",
                              "title": "Not placed: stopped by the safety limits",
                              "detail": safety_words.blocked_sentence(reasons)})
        stories.append({"review_id": r["id"], "kind": r["kind"], "status": r["status"],
                        "ticker": r["ticker"], "strategy_id": r["strategy_id"],
                        "rule_id": r["rule_id"],
                        "title": review_title(r), "say": review_what(r, snapshot),
                        "steps": steps})
    return stories


def day_view(b, day: date) -> dict:
    """Everything the day page shows for bundle `b` on ET calendar day `day`."""
    since, until = et_day_bounds(day)
    conn, account = b.conn, b.account
    evts = events(conn, account, since=since, until=until, limit=1000)
    evts.reverse()  # the day reads top to bottom, oldest first
    report = b.reports.get(day.isoformat())
    memory = [e for e in evts if e["kind"] == "memory"]
    summary = summarize(evts)
    if report and not summary["counts"].get("report"):
        # Written after midnight, so its own event belongs to the next day.
        said = summary["sentence"]
        summary["sentence"] = ("1 daily reflection" if said == "Nothing happened"
                               else f"{said}, 1 daily reflection")
    return {
        "date": day.isoformat(), "account": account,
        "since": since.isoformat(), "until": until.isoformat(),
        "report": ({"date": report["date"], "summary": report["summary"],
                    "body": report["body"], "status": report["status"],
                    "model": report["model"], "created_at": report["created_at"],
                    "conversation_id": report["conversation_id"]} if report else None),
        "stories": _stories(conn, account, since, until),
        "events": evts,
        "diffs": _version_diffs(conn, account, since, until),
        "memory": memory,
        "summary": summary,
        "prev": (day - timedelta(days=1)).isoformat(),
        "next": (day + timedelta(days=1)).isoformat(),
    }
