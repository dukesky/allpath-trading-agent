"""Account scope of the research exports (allpath_trade/research/accounts.py):
every `allpath-research` command exports the paper account only by default;
`--include-shadow` / `--accounts paper,shadow` brings the shadow account
back. All data here is synthetic (made-up tickers PAPR and SHDW)."""

from __future__ import annotations

import csv
import json
from datetime import datetime

import pytest

from allpath_trade.research import accounts
from allpath_trade.research import bars as bars_module
from allpath_trade.research.bars import BarCache, DailyBar
from allpath_trade.research.cli import build_parser, main
from allpath_trade.research.db import open_readonly
from allpath_trade.research.replay import replay_rows
from allpath_trade.research.revision_edits import revision_edit_rows, threshold_move
from tests.research_fixtures import DBBuilder, rule, strategy_yaml

TICKERS = {"paper": "PAPR", "shadow": "SHDW"}
RANGE = ["--from", "2026-11-09", "--to", "2026-11-13"]
COMMANDS = {
    "regime-metrics": [],
    "rule-outcomes": ["--sources", "all"],
    "replay-rules": ["--asof", "2026-11-13"],
    "revision-edits": [],
}


def _fill(b: DBBuilder, account: str) -> None:
    """The same activity for one account: two revisions, an order with its
    trade, a rule fire, a report, LLM usage, a thread message, card text."""
    from allpath_trade.store.order_threads import OrderThreadStore

    ticker = TICKERS[account]
    v1 = strategy_yaml("s1", ticker=ticker, rules=[
        rule("stop", "price < 95", "sell all"),
        rule("trim", "price > 120", "sell 25%"),
        rule("dip", "price < 90")])
    v2 = strategy_yaml("s1", ticker=ticker, rules=[
        rule("stop", "price < 98", "sell all"),            # stop tightened
        rule("trim", "price > 120", "sell 50%"),           # action edit
        rule("dip", "price < 90", state="triggered"),      # state edit
        rule("add", "price > 104")])                       # rule added
    v3 = strategy_yaml("s1", ticker=ticker, rules=[
        rule("stop", "price < 90", "sell all"),            # stop loosened
        rule("trim", "price > 120", "sell 50%"),
        rule("add", "price > 104")])                       # dip removed
    applied = b.review(ts="2026-11-10T21:00:00+00:00", account=account, ticker=ticker,
                       resolved_ts="2026-11-10T21:01:00+00:00", old_yaml=v1, new_yaml=v2)
    vetoed = b.review(ts="2026-11-11T21:00:00+00:00", account=account, ticker=ticker,
                      status="rejected", resolved_ts="2026-11-11T22:00:00+00:00",
                      old_yaml=v2, new_yaml=v3)
    b.observation(ts="2026-11-10T21:01:00+00:00", account=account,
                  source="reflection_auto_apply",
                  text=f"revision #{applied} for s1 auto-applied")
    b.conn.execute("UPDATE pending_reviews SET hold_reason = ? WHERE id = ?",
                   ("loosens sell rule stop (price < 98 -> price < 90)", vetoed))
    order = b.review(ts="2026-11-12T15:00:00+00:00", account=account, ticker=ticker,
                     kind="order", source="sentinel", rule_id="add", status="pending")
    b.conn.execute("UPDATE pending_reviews SET decision_brief = ?, brief_drop = ?"
                   " WHERE id = ?",
                   (json.dumps({"origin": "model", "why": "w", "risk": "r", "plan": "p"}),
                    json.dumps({"origin": "model", "kept_brief": True, "reason": "x",
                                "missing": ["1"], "raw": {"why": "w"}}), order))
    b.trade(ts="2026-11-12T15:30:00+00:00", account=account, ticker=ticker,
            reason="strategy s1 rule add: price > 104 -> buy $1000")
    b.observation(ts="2026-11-12T15:30:05+00:00", account=account, source="sentinel",
                  text="s1/add price > 104: executed")
    b.report(date="2026-11-10", account=account)
    b.llm_usage(ts="2026-11-10T21:00:00+00:00", tier="memory", model="m",
                purpose=f"reflection:{account}")
    OrderThreadStore(b.conn, account).log_message(
        review_id=order, card_message_id=1, telegram_message_id=2, chat_id="1",
        user_id="1", text="hm", forwarded=False,
        now=datetime.fromisoformat("2026-11-12T15:10:00+00:00"))
    b.conn.execute(
        "INSERT INTO trade_consults (ts, account, ticker, side, flags, floor)"
        " VALUES ('2026-11-12T16:00:00+00:00', ?, ?, 'buy', '[\"fomo\"]', 'caution')",
        (account, ticker))
    b.conn.commit()


@pytest.fixture()
def db(tmp_path):
    b = DBBuilder(tmp_path / "t.db")
    for account in ("paper", "shadow"):
        _fill(b, account)
    b.llm_usage(ts="2026-11-10T15:00:00+00:00", tier="chat", model="m")  # system-wide
    b.llm_failure(ts="2026-11-10T15:00:00+00:00", tier="chat")
    b.conn.execute(
        "INSERT INTO shadow_syncs (ts, source, before, after, n_new)"
        " VALUES ('2026-11-12T18:00:00+00:00', 'paste', '{}', '{}', 1)")
    b.conn.commit()
    return b.close()


class _Fetch:
    def __init__(self) -> None:
        self.tickers: list[str] = []

    def __call__(self, ticker: str, start: str, end: str) -> list[DailyBar]:
        self.tickers.append(ticker)
        days = [f"2026-11-{d:02d}" for d in (9, 10, 11, 12, 13)]
        return [DailyBar(d, 100, 101, 85, 88) for d in days if start <= d <= end]


@pytest.fixture()
def fetch(monkeypatch):
    fake = _Fetch()
    monkeypatch.setattr(bars_module, "yfinance_fetch", fake)
    return fake


def _run(command: str, db, out, *extra: str) -> None:
    assert main([command, "--db", str(db), "--out", str(out), *RANGE,
                 *COMMANDS[command], *extra]) == 0


def _tables(out) -> dict[str, tuple[list[str], list[dict]]]:
    tables = {}
    for path in sorted(out.glob("*.csv")):
        with path.open() as f:
            reader = csv.DictReader(f)
            tables[path.name] = (list(reader.fieldnames or []), list(reader))
    return tables


def _shadow_rows(rows: list[dict]) -> list[dict]:
    return [r for r in rows if accounts.row_account(r) == "shadow"]


def _paper_rows(rows: list[dict]) -> list[dict]:
    return [{k: v for k, v in r.items() if k != "shadow_segment"}
            for r in rows if accounts.row_account(r) != "shadow"]


@pytest.mark.parametrize("command", list(COMMANDS))
def test_default_export_is_paper_only_and_opt_in_restores_shadow(
        command, db, tmp_path, fetch, capsys):
    out = tmp_path / "paper"
    _run(command, db, out)
    assert "accounts: paper (" in capsys.readouterr().out
    paper = _tables(out)
    assert paper
    for name, (columns, rows) in paper.items():
        assert _shadow_rows(rows) == [], name
        assert "shadow_segment" not in columns, name
        assert not any("SHDW" in str(v) for r in rows for v in r.values()), name
    assert not (out / "shadow_syncs.csv").exists()
    for summary in out.glob("*.md"):
        assert "shadow" not in summary.read_text().replace("prop_chat_shadow_edit", "")
    assert fetch.tickers in ([], ["PAPR"])
    assert not list(out.rglob("SHDW*"))

    both = tmp_path / "both"
    _run(command, db, both, "--include-shadow")
    assert "accounts: paper, shadow (0 row(s)" in capsys.readouterr().out
    opted = _tables(both)
    for name, (_columns, rows) in opted.items():
        if name not in paper:
            continue
        # Paper rows are the same either way; the opt-in only adds shadow's.
        assert _paper_rows(rows) == _paper_rows(paper[name][1]), name
        if any("account" in r for r in rows):
            assert _shadow_rows(rows), name
            assert paper[name][1], name   # the paper-only file was not empty
    if command == "regime-metrics":
        assert len(opted["shadow_syncs.csv"][1]) == 1
        assert "shadow_segment" in opted["regime_metrics_daily.csv"][0]
        assert "shadow_segment" in opted["trade_consults.csv"][0]
        assert _shadow_rows(opted["llm_daily.csv"][1])
        # System-wide LLM rows carry no account and stay in a paper-only run.
        assert {r["purpose"] for r in paper["llm_daily.csv"][1]} == {
            "chat", "reflection:paper"}
        assert len(paper["llm_failures_daily.csv"][1]) == 1

    # `--accounts` is the long form of the same opt-in.
    listed = tmp_path / "listed"
    _run(command, db, listed, "--accounts", "paper,shadow")
    assert _tables(listed) == opted


def test_paper_only_rerun_removes_a_shadow_syncs_file_left_behind(db, tmp_path, capsys):
    out = tmp_path / "out"
    _run("regime-metrics", db, out, "--include-shadow")
    assert (out / "shadow_syncs.csv").exists()
    _run("regime-metrics", db, out)
    assert not (out / "shadow_syncs.csv").exists()
    assert "removed" in capsys.readouterr().out
    assert all(_shadow_rows(rows) == [] for _c, rows in _tables(out).values())


def test_shadow_study_end_still_applies_when_shadow_is_included(db, tmp_path, capsys):
    out = tmp_path / "cut"
    _run("regime-metrics", db, out, "--include-shadow",
         "--shadow-study-end", "2026-11-11T00:00:00Z")
    assert "shadow study end 2026-11-11T00:00:00+00:00: dropped" in capsys.readouterr().out
    revisions = _tables(out)["revisions.csv"][1]
    assert sorted((r["account"], r["proposed_date_et"]) for r in revisions) == [
        ("paper", "2026-11-10"), ("paper", "2026-11-11"), ("shadow", "2026-11-10")]


def test_replay_never_fetches_bars_for_an_account_left_out(db, tmp_path):
    fake = _Fetch()
    rows = replay_rows(open_readonly(db), BarCache(tmp_path / "bars", fetch=fake),
                       asof="2026-11-13", accounts=("paper",))
    assert rows and {r["account"] for r in rows} == {"paper"}
    assert set(fake.tickers) == {"PAPR"}
    assert sorted(p.name for p in (tmp_path / "bars").iterdir()) == ["PAPR.csv", "PAPR.range"]


def test_parse_accounts():
    assert accounts.parse_accounts("paper") == ("paper",)
    assert accounts.parse_accounts("shadow, paper") == ("paper", "shadow")
    assert accounts.parse_accounts("paper", include_shadow=True) == ("paper", "shadow")
    assert accounts.parse_accounts("shadow") == ("shadow",)
    for bad in ("", "paper,real", "all"):
        with pytest.raises(ValueError):
            accounts.parse_accounts(bad)
    for command in COMMANDS:
        args = build_parser().parse_args([command, "--db", "x", "--out", "y"])
        assert args.accounts == "paper" and args.include_shadow is False


def test_cli_rejects_an_unknown_account(db, tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["rule-outcomes", "--db", str(db), "--out", str(tmp_path / "o"),
              "--accounts", "paper,real"])
    assert exc.value.code == 2
    assert "unknown account(s): real" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()


def test_threshold_move():
    assert threshold_move("price < 95", "price < 98") == ("fires_more", 1)
    assert threshold_move("price < 98", "price < 90") == ("fires_less", 1)
    assert threshold_move("pnl_pct <= -8", "pnl_pct <= -5") == ("fires_more", 1)
    assert threshold_move("price > 120", "price > 110") == ("fires_more", 1)
    assert threshold_move("price < 95 and price > 80", "price < 98 and price > 85") == (
        "mixed", 2)
    assert threshold_move("price < 95", "price < 95 and pnl_pct < 0") == ("restructured", 0)
    assert threshold_move("price < 95", "price <") == ("unparseable", 0)
    assert threshold_move("price < 95", "price  <  95") == ("none", 0)


def test_revision_edit_rows_by_kind_and_stop_direction(db, tmp_path):
    rows = revision_edit_rows(open_readonly(db), "2026-11-09", "2026-11-13",
                              accounts=("paper",))
    assert {r["account"] for r in rows} == {"paper"}
    got = sorted((r["proposed_date_et"], r["rule_id"], r["edit_kind"], r["applied"],
                  r["is_stop"], r["threshold_move"], r["direction"]) for r in rows)
    assert got == [
        ("2026-11-10", "add", "rule_added", 1, 0, "", ""),
        ("2026-11-10", "dip", "state", 1, 0, "", ""),
        ("2026-11-10", "stop", "condition", 1, 1, "fires_more", "tightened"),
        ("2026-11-10", "trim", "action", 1, 0, "", ""),
        ("2026-11-11", "dip", "rule_removed", 0, 0, "", ""),
        ("2026-11-11", "stop", "condition", 0, 1, "fires_less", "loosened"),
    ]
    stop = next(r for r in rows if r["direction"] == "tightened")
    assert (stop["old"], stop["new"], stop["side"], stop["resolver"]) == (
        "price < 95", "price < 98", "sell", "auto")
    state = next(r for r in rows if r["edit_kind"] == "state")
    assert (state["old"], state["new"], state["side"]) == ("armed", "triggered", "buy")
    # Only the day asked for; only the source asked for.
    assert len(revision_edit_rows(open_readonly(db), "2026-11-11", "2026-11-11",
                                  accounts=("paper",))) == 2
    assert revision_edit_rows(open_readonly(db), "2026-11-09", "2026-11-13",
                              sources=("chat",)) == []

    out = tmp_path / "edits"
    _run("revision-edits", db, out)
    summary = (out / "revision_edits_summary.md").read_text()
    # window A', paper, reflection: 1 applied revision (condition 1, action 1,
    # state 1, added 1) and 1 vetoed (condition 1, removed 1).
    assert "| A' | paper | reflection | applied | 1 | 1 | 1 | 1 | 0 | 0 | 1 | 0 |" in summary
    assert "| A' | paper | reflection | rejected | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 |" in summary
    # Stop edits: tightened / loosened / mixed / restructured / other.
    assert "| A' | paper | reflection | applied | 1 | 1 | 0 | 0 | 0 | 0 |" in summary
    assert "| A' | paper | reflection | rejected | 1 | 0 | 1 | 0 | 0 | 0 |" in summary
