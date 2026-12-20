"""Pre-deploy fix: a failed migration stops startup instead of being swallowed."""

from __future__ import annotations

import sqlite3

import pytest

from allpath_trade.store import db

_NEW_COLUMNS = ("reject_reason", "reject_reason_text", "expires_ts", "resolved_by",
                "queued_broker")


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def test_duplicate_columns_are_fine_and_connect_is_idempotent(tmp_path):
    path = tmp_path / "t.db"
    for _ in range(3):
        conn = db.connect(path)
        assert set(_NEW_COLUMNS) <= _columns(conn, "pending_reviews")
        for table in db._REQUIRED_TABLES:
            assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?",
                                (table,)).fetchone()
        conn.close()


def test_every_migration_column_is_checked():
    checked = {db._added_column(s) for s in db._MIGRATIONS}
    assert None not in checked
    assert {("pending_reviews", c) for c in _NEW_COLUMNS} <= checked


def test_a_failed_alter_raises_clearly(tmp_path, monkeypatch):
    real = db.LockedConnection.execute

    def flaky(self, sql, parameters=()):
        if "ADD COLUMN queued_broker" in sql:
            raise sqlite3.OperationalError("database is locked")
        return real(self, sql, parameters)

    monkeypatch.setattr(db.LockedConnection, "execute", flaky)
    with pytest.raises(db.MigrationError) as info:
        db.connect(tmp_path / "t.db")
    message = str(info.value)
    assert "pending_reviews.queued_broker" in message
    assert "database is locked" in message


def test_a_missing_table_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_REQUIRED_TABLES", db._REQUIRED_TABLES + ("no_such_table",))
    with pytest.raises(db.MigrationError, match="table no_such_table"):
        db.connect(tmp_path / "t.db")
