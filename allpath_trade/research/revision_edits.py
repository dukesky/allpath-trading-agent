"""Revision edits recount: what each strategy revision changed, rule by rule.

One row per (revision, rule, edit kind) for revisions proposed in the date
range. Edit kinds:

- `condition`, `action`, `state`, `type`, `rearm`: the rule exists before and
  after and that part of it differs (`rearm` covers `rearm` and
  `max_fires_per_day`; a missing `state` reads as `armed`). One rule can
  give several rows.
- `rule_added`, `rule_removed`: the rule exists on one side only.

For a `condition` edit, `threshold_move` says how the numbers moved, using
the auto-apply allow-list's own reading of a condition
(`strategy/auto_gate.py`):

- `fires_more` / `fires_less`: same shape (variables, operators, nesting),
  every moved number makes the rule true more / less often;
- `mixed`: same shape, numbers moved both ways or an equality moved;
- `restructured`: the shape changed, so there is no direction;
- `unparseable`: one side does not parse; `none`: no number moved.

`direction` turns that into tightened / loosened: an exit (any sell) is
tightened when it fires more often and loosened when it fires less; an
entry (any buy) the other way round. `mixed` stays `mixed`; everything else
is empty. `is_stop` marks a stop: a stock sell whose condition, before the
edit, fires on a falling price or P&L (`strategy/stops.py`). The
stop-threshold recount is the `condition` rows with `is_stop` = 1, by
`direction`.

Counts are by proposal date (ET) and cover every status; filter on
`applied` / `status` / `resolver` for what took effect.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from allpath_trade.research.regime_metrics import window_for
from allpath_trade.research.revisions import Revision, load_revisions
from allpath_trade.strategy.actions import ActionError, ActionKind, parse_action
from allpath_trade.strategy.auto_gate import _literals, _shape
from allpath_trade.strategy.conditions import ConditionError, parse_condition
from allpath_trade.strategy.stops import _downside

EDIT_KINDS = ("condition", "action", "state", "type", "rearm", "rule_added", "rule_removed")
_SELLS = frozenset({ActionKind.SELL_ALL, ActionKind.SELL_PCT, ActionKind.SELL_VALUE,
                    ActionKind.CLOSE_OPTIONS})
_STOCK_SELLS = _SELLS - {ActionKind.CLOSE_OPTIONS}

COLUMNS = [
    "review_id", "account", "source", "strategy_id", "rule_id", "proposed_ts",
    "proposed_date_et", "window", "status", "resolver", "applied", "edit_kind",
    "side", "is_stop", "threshold_move", "direction", "n_numbers_moved", "old", "new",
]


def _text(rule: dict, key: str) -> str:
    value = rule.get(key)
    if key == "state":
        return str(value or "armed")
    return "" if value is None else str(value)


def _part(rule: dict, kind: str) -> str:
    if kind == "rearm":
        fires = _text(rule, "max_fires_per_day")
        return _text(rule, "rearm") + (f" (max {fires}/day)" if fires else "")
    return _text(rule, kind)


def _side(rule: dict) -> tuple[str, bool]:
    """`(sell | buy | "", is a stop)` for a rule as written."""
    try:
        kind = parse_action(_text(rule, "action")).kind
    except (ActionError, ValueError):
        return "", False
    if kind in _SELLS:
        return "sell", kind in _STOCK_SELLS and _downside(_text(rule, "condition"))
    return "buy", False


def threshold_move(before: str, after: str) -> tuple[str, int]:
    """`(fires_more | fires_less | mixed | restructured | unparseable | none,
    how many numbers moved)` for a condition edit."""
    try:
        old_tree = parse_condition(before).body
        new_tree = parse_condition(after).body
    except ConditionError:
        return "unparseable", 0
    if _shape(old_tree) != _shape(new_tree):
        return "restructured", 0
    moves = set()
    moved = 0
    for (old_val, grows_when_raised), (new_val, _) in zip(
            _literals(old_tree), _literals(new_tree), strict=True):
        if old_val == new_val:
            continue
        moved += 1
        if grows_when_raised is None:
            moves.add("mixed")
        else:
            moves.add("fires_more" if (new_val > old_val) == grows_when_raised
                      else "fires_less")
    if not moves:
        return "none", 0
    return (moves.pop() if len(moves) == 1 else "mixed"), moved


def _direction(side: str, move: str) -> str:
    if move == "mixed":
        return "mixed"
    if side not in ("sell", "buy") or move not in ("fires_more", "fires_less"):
        return ""
    return "tightened" if (move == "fires_more") == (side == "sell") else "loosened"


def _edits(r: Revision):
    """`(rule id, edit kind, rule before, rule after)` for one revision."""
    old, new = r.diff.old_rules, r.diff.new_rules
    for rid in new:
        if rid not in old:
            yield rid, "rule_added", {}, new[rid]
    for rid in old:
        if rid not in new:
            yield rid, "rule_removed", old[rid], {}
    for rid in new:
        if rid not in old:
            continue
        for kind in ("condition", "action", "state", "type", "rearm"):
            if _part(old[rid], kind) != _part(new[rid], kind):
                yield rid, kind, old[rid], new[rid]


def revision_edit_rows(conn: sqlite3.Connection, start: str, end: str, *,
                       sources: tuple[str, ...] | None = None,
                       accounts: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for r in load_revisions(conn):
        day = r.proposed_date_et
        if not (start <= day <= end):
            continue
        if sources is not None and r.source not in sources:
            continue
        if accounts is not None and r.account not in accounts:
            continue
        for rid, kind, before, after in _edits(r):
            side, is_stop = _side(before or after)
            row: dict[str, Any] = {
                "review_id": r.review_id, "account": r.account, "source": r.source,
                "strategy_id": r.strategy_id, "rule_id": rid, "proposed_ts": r.proposed_ts,
                "proposed_date_et": day, "window": window_for(day), "status": r.status,
                "resolver": r.resolver, "applied": int(r.applied), "edit_kind": kind,
                "side": side, "is_stop": int(is_stop), "threshold_move": "",
                "direction": "", "n_numbers_moved": "", "old": "", "new": "",
            }
            if kind == "rule_added":
                row["new"] = _part(after, "condition") + " -> " + _part(after, "action")
            elif kind == "rule_removed":
                row["old"] = _part(before, "condition") + " -> " + _part(before, "action")
            else:
                row["old"], row["new"] = _part(before, kind), _part(after, kind)
            if kind == "condition":
                move, moved = threshold_move(row["old"], row["new"])
                row.update({"threshold_move": move, "n_numbers_moved": moved,
                            "direction": _direction(side, move)})
            rows.append(row)
    return rows


def summary_markdown(rows: list[dict[str, Any]], *, db_label: str, start: str, end: str,
                     accounts: tuple[str, ...], sources: str) -> str:
    lines = [
        "# Revision edits summary",
        "",
        (f"Source: `{db_label}` (opened read-only), revisions proposed on ET dates "
         f"{start}..{end}; accounts: {', '.join(accounts)}; sources: {sources}. "
         "Generated by `allpath-research revision-edits`."),
        "",
        ("One count per (revision, rule, edit kind). `decided` is `applied` for an "
         "approved revision, else its status."),
        "",
        "## Edits by kind",
        "",
        "| window | account | source | decided | revisions | " + " | ".join(EDIT_KINDS) + " |",
        "|---|---|---|---|---|" + "---|" * len(EDIT_KINDS),
    ]

    def decided(r: dict[str, Any]) -> str:
        return "applied" if r["applied"] else r["status"]

    groups: dict[tuple, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault((r["window"] or "-", r["account"], r["source"], decided(r)),
                          []).append(r)
    for (w, a, s, d), rs in sorted(groups.items()):
        counts = " | ".join(str(sum(r["edit_kind"] == k for r in rs)) for k in EDIT_KINDS)
        lines.append(f"| {w} | {a} | {s} | {d} | {len({r['review_id'] for r in rs})} | "
                     f"{counts} |")
    if not groups:
        lines.append("| - | - | - | - | 0 | " + " | ".join("0" for _ in EDIT_KINDS) + " |")

    moves = ("tightened", "loosened", "mixed", "restructured", "other")
    lines += [
        "",
        "## Stop-threshold changes",
        "",
        ("Condition edits to a stop (a stock sell that fires on a falling price or "
         "P&L). `tightened` = every moved number makes the stop fire more often, "
         "`loosened` = less often, `restructured` = the condition changed shape, "
         "`other` = unparseable or no number moved."),
        "",
        "| window | account | source | decided | stop edits | " + " | ".join(moves) + " |",
        "|---|---|---|---|---|" + "---|" * len(moves),
    ]

    def bucket(r: dict[str, Any]) -> str:
        if r["direction"] in ("tightened", "loosened", "mixed"):
            return r["direction"]
        return "restructured" if r["threshold_move"] == "restructured" else "other"

    any_stop = False
    for (w, a, s, d), rs in sorted(groups.items()):
        stops = [r for r in rs if r["edit_kind"] == "condition" and r["is_stop"]]
        if not stops:
            continue
        any_stop = True
        counts = " | ".join(str(sum(bucket(r) == m for r in stops)) for m in moves)
        lines.append(f"| {w} | {a} | {s} | {d} | {len(stops)} | {counts} |")
    if not any_stop:
        lines.append("| - | - | - | - | 0 | " + " | ".join("0" for _ in moves) + " |")
    lines += ["", ("See the module docstring of `allpath_trade/research/revision_edits.py` "
                   "for the definitions."), ""]
    return "\n".join(lines)
