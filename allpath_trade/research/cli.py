"""`allpath-research`: read-only exports for the paper.

    allpath-research regime-metrics --db allpath-trade.db --from 2026-08-11 \\
        --to 2026-10-02 --out research/tdsc/out

Every export covers the paper account only; the shadow account is personal
investing, not research data, and is left out unless `--include-shadow` (or
`--accounts paper,shadow`) is passed.

Unlike `allpath-trade`, this never loads `.env`, never migrates files and
never opens the DB for writing, so it is safe to point at the live
production DB on the Air or at a copy."""
from __future__ import annotations

import argparse
import csv
import sys
from datetime import date, datetime
from pathlib import Path

from allpath_trade.research.db import ET, open_readonly


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


class _Scope:
    """What one export run covers: the accounts (`--accounts`, paper only by
    default; allpath_trade/research/accounts.py) and, when shadow is one of
    them, the end of its study period (`--shadow-study-end`;
    allpath_trade/research/study_cut.py). Call it on every table; it counts
    what it left out."""

    def __init__(self, args: argparse.Namespace) -> None:
        from allpath_trade.research import accounts, study_cut

        self._select, self._columns, self._apply = (
            accounts.select, accounts.columns_for, study_cut.apply)
        self.accounts: tuple[str, ...] = args.accounts
        self.shadow = "shadow" in self.accounts
        self.cut = study_cut.parse_cut(args.shadow_study_end) if self.shadow else None
        self.excluded = 0
        self.dropped = 0

    def __call__(self, rows: list[dict]) -> list[dict]:
        rows, excluded = self._select(rows, self.accounts)
        self.excluded += excluded
        kept, dropped = self._apply(rows, self.cut)
        self.dropped += dropped
        return kept

    def columns(self, columns: list[str]) -> list[str]:
        return self._columns(columns, self.accounts)

    def note(self) -> str:
        head = (f"accounts: {', '.join(self.accounts)} "
                f"({self.excluded} row(s) of other accounts left out)")
        if not self.shadow:
            return head
        if self.cut is None:
            return head + "\nshadow study end: none (all shadow rows kept)"
        return (f"{head}\nshadow study end {self.cut.isoformat()}: dropped {self.dropped} "
                "shadow row(s) after it; paper rows untouched")


def _date(s: str) -> str:
    return date.fromisoformat(s).isoformat()


def _sources(value: str) -> tuple[str, ...] | None:
    return None if value == "all" else tuple(value.split(","))


def cmd_regime_metrics(args: argparse.Namespace) -> int:
    from allpath_trade.research import regime_metrics as rm

    conn = open_readonly(args.db)
    out = Path(args.out)
    scope = _Scope(args)
    daily = scope(rm.daily_rows(conn, args.start, args.end))
    write_csv(out / "regime_metrics_daily.csv", scope.columns(rm.DAILY_COLUMNS), daily)
    write_csv(out / "revisions.csv", rm.REVISION_COLUMNS,
              scope(rm.revision_rows(conn, args.start, args.end)))
    write_csv(out / "orders.csv", rm.ORDER_COLUMNS,
              scope(rm.order_rows(conn, args.start, args.end)))
    usage, failures = rm.llm_rows(conn, args.start, args.end)
    write_csv(out / "llm_daily.csv", rm.LLM_COLUMNS, scope(usage))
    write_csv(out / "llm_failures_daily.csv", rm.LLM_FAILURE_COLUMNS, failures)
    write_csv(out / "order_threads.csv", rm.ORDER_THREAD_COLUMNS,
              scope(rm.order_thread_rows(conn, args.start, args.end)))
    write_csv(out / "card_briefs.csv", rm.CARD_BRIEF_COLUMNS,
              scope(rm.card_brief_rows(conn, args.start, args.end)))
    write_csv(out / "card_brief_drops.csv", rm.CARD_BRIEF_DROP_COLUMNS,
              scope(rm.card_brief_drop_rows(conn, args.start, args.end)))
    write_csv(out / "card_formats.csv", rm.CARD_FORMAT_COLUMNS,
              scope(rm.card_format_rows(conn, args.start, args.end)))
    # Advisory-period tables: not part of the study, so never cut. Both are
    # about the shadow account: shadow_syncs.csv has no other rows and is
    # only written when shadow is exported; a copy left by an earlier run
    # is removed so a paper-only directory holds no shadow file.
    syncs = out / "shadow_syncs.csv"
    if scope.shadow:
        write_csv(syncs, rm.SHADOW_SYNC_COLUMNS,
                  rm.shadow_sync_rows(conn, args.start, args.end))
    elif syncs.exists():
        syncs.unlink()
        print(f"removed {syncs} (left by an earlier run that exported shadow)")
    consults, left_out = scope._select(
        rm.trade_consult_rows(conn, args.start, args.end), scope.accounts)
    scope.excluded += left_out
    write_csv(out / "trade_consults.csv", scope.columns(rm.TRADE_CONSULT_COLUMNS), consults)
    holds = scope(rm.hold_rows(conn, args.start, args.end))
    write_csv(out / "holds.csv", rm.HOLD_COLUMNS, holds)
    (out / "summary.md").write_text(rm.summary_markdown(
        daily, db_label=Path(args.db).name, start=args.start, end=args.end,
        holds=holds, accounts=scope.accounts))
    conn.close()
    print(f"wrote {len(daily)} account-days to {out}")
    print(scope.note())
    return 0


def cmd_rule_outcomes(args: argparse.Namespace) -> int:
    from allpath_trade.research import rule_outcomes as ro

    conn = open_readonly(args.db)
    out = Path(args.out)
    scope = _Scope(args)
    rows = scope(ro.rule_outcome_rows(conn, sources=_sources(args.sources),
                                      start=args.start, end=args.end))
    write_csv(out / "rule_outcomes.csv", ro.COLUMNS, rows)
    (out / "rule_outcomes_summary.md").write_text(ro.summary_markdown(
        rows, db_label=Path(args.db).name, sources=args.sources))
    conn.close()
    print(f"wrote {len(rows)} rule-outcome rows to {out}")
    print(scope.note())
    return 0


def cmd_replay_rules(args: argparse.Namespace) -> int:
    from allpath_trade.research import replay as rp
    from allpath_trade.research.bars import BarCache, yfinance_fetch

    conn = open_readonly(args.db)
    out = Path(args.out)
    cache = BarCache(args.bars or out / "bars",
                     fetch=None if args.offline else yfinance_fetch)
    scope = _Scope(args)
    # The account filter runs inside the replay, before bars are fetched.
    rows = scope(rp.replay_rows(conn, cache, asof=args.asof, sources=_sources(args.sources),
                                start=args.start, end=args.end, accounts=scope.accounts))
    write_csv(out / "rule_replay.csv", rp.COLUMNS, rows)
    (out / "rule_replay_summary.md").write_text(rp.summary_markdown(
        rows, db_label=Path(args.db).name, asof=args.asof))
    conn.close()
    print(f"wrote {len(rows)} replay rows to {out} (bars cache: {cache.directory})")
    print(scope.note())
    return 0


def cmd_revision_edits(args: argparse.Namespace) -> int:
    from allpath_trade.research import revision_edits as re_

    conn = open_readonly(args.db)
    out = Path(args.out)
    scope = _Scope(args)
    rows = scope(re_.revision_edit_rows(conn, args.start, args.end,
                                        sources=_sources(args.sources)))
    write_csv(out / "revision_edits.csv", re_.COLUMNS, rows)
    (out / "revision_edits_summary.md").write_text(re_.summary_markdown(
        rows, db_label=Path(args.db).name, start=args.start, end=args.end,
        accounts=scope.accounts, sources=args.sources))
    conn.close()
    print(f"wrote {len(rows)} revision-edit rows to {out}")
    print(scope.note())
    return 0


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--db", required=True, help="SQLite file (opened read-only)")
    p.add_argument("--from", dest="start", type=_date, default="2026-08-11",
                   help="first ET date (default 2026-08-11)")
    p.add_argument("--to", dest="end", type=_date,
                   default=datetime.now(ET).date().isoformat(),
                   help="last ET date (default today)")
    p.add_argument("--out", required=True, help="output directory")
    from allpath_trade.research.accounts import DEFAULT_ACCOUNTS
    from allpath_trade.research.study_cut import DEFAULT_SHADOW_STUDY_END

    p.add_argument("--accounts", default=",".join(DEFAULT_ACCOUNTS),
                   help="accounts to export, comma-separated (default paper: the study "
                        "account). The shadow account is personal investing, not "
                        "research data; name it here only on purpose")
    p.add_argument("--include-shadow", action="store_true",
                   help="same as adding shadow to --accounts")
    p.add_argument("--shadow-study-end", default=DEFAULT_SHADOW_STUDY_END,
                   help="only when shadow is exported: drop shadow-account rows after "
                        "this ISO timestamp, when the account was reconciled with the "
                        f"real one (default {DEFAULT_SHADOW_STUDY_END}; 'none' keeps "
                        "all). Paper rows are never dropped")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="allpath-research", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    rm = sub.add_parser("regime-metrics", help="TDSC R4: per account per day CSV")
    _common(rm)
    rm.set_defaults(func=cmd_regime_metrics)
    ro = sub.add_parser("rule-outcomes", help="TDSC R3: did revised rules fire")
    _common(ro)
    ro.add_argument("--sources", default="reflection",
                    help="revision sources, comma-separated, or 'all' (default reflection)")
    ro.set_defaults(func=cmd_rule_outcomes)
    rp = sub.add_parser("replay-rules",
                        help="TDSC R2: vetoed and removed rules replayed on daily bars")
    _common(rp)
    rp.add_argument("--sources", default="all",
                    help="revision sources, comma-separated, or 'all' (default all)")
    rp.add_argument("--asof", type=_date, default=datetime.now(ET).date().isoformat(),
                    help="last bar date used (default today); fix it for reproducible reruns")
    rp.add_argument("--bars", help="bar cache directory (default <out>/bars)")
    rp.add_argument("--offline", action="store_true",
                    help="never fetch; fail rows whose bars are not cached")
    rp.set_defaults(func=cmd_replay_rules)
    ed = sub.add_parser("revision-edits",
                        help="recount: revision edits by kind, stop-threshold direction")
    _common(ed)
    ed.add_argument("--sources", default="all",
                    help="revision sources, comma-separated, or 'all' (default all)")
    ed.set_defaults(func=cmd_revision_edits)
    return p


def main(argv: list[str] | None = None) -> int:
    from allpath_trade.research.accounts import parse_accounts

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.accounts = parse_accounts(args.accounts, include_shadow=args.include_shadow)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        return args.func(args)
    except FileNotFoundError as exc:
        print(f"error: no such database: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
