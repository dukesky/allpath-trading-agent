"""Which accounts an export covers.

The study is the paper account. The shadow account is the owner's personal
investing and is not research data (ruling of 2026-11-21), so every
`allpath-research` export covers paper only unless the caller opts in with
`--accounts paper,shadow` or `--include-shadow`.

A row belongs to the account in its `account` column. `llm_daily.csv` has no
such column; there a purpose of the form `<what>:<account>` names it. A row
with neither (system-wide LLM usage and failures) belongs to no account and
is always kept.
"""
from __future__ import annotations

from typing import Any

KNOWN_ACCOUNTS = ("paper", "shadow")
DEFAULT_ACCOUNTS = ("paper",)
# Columns that only describe the shadow account; left out of a paper-only file.
SHADOW_ONLY_COLUMNS = frozenset({"shadow_segment"})


def parse_accounts(value: str | None, *, include_shadow: bool = False) -> tuple[str, ...]:
    """`--accounts`: a comma list of account names, in KNOWN_ACCOUNTS order.
    `include_shadow` adds shadow. Raises ValueError on an unknown or empty list."""
    names = {n.strip().lower() for n in (value or "").split(",") if n.strip()}
    if include_shadow:
        names.add("shadow")
    unknown = sorted(names - set(KNOWN_ACCOUNTS))
    if unknown:
        raise ValueError(f"unknown account(s): {', '.join(unknown)} "
                         f"(known: {', '.join(KNOWN_ACCOUNTS)})")
    if not names:
        raise ValueError("no account selected")
    return tuple(a for a in KNOWN_ACCOUNTS if a in names)


def row_account(row: dict[str, Any]) -> str | None:
    """The account a row belongs to, or None for a system-wide row."""
    account = row.get("account")
    if account is not None:
        return str(account)
    _, sep, tail = str(row.get("purpose") or "").rpartition(":")
    return tail if sep and tail in KNOWN_ACCOUNTS else None


def select(rows: list[dict[str, Any]],
           accounts: tuple[str, ...]) -> tuple[list[dict[str, Any]], int]:
    """`(rows of the selected accounts plus system-wide rows, rows left out)`."""
    kept = [row for row in rows if (a := row_account(row)) is None or a in accounts]
    return kept, len(rows) - len(kept)


def columns_for(columns: list[str], accounts: tuple[str, ...]) -> list[str]:
    """`columns` without the shadow-only ones when shadow is not selected."""
    if "shadow" in accounts:
        return columns
    return [c for c in columns if c not in SHADOW_ONLY_COLUMNS]
