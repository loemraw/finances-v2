"""Strict SQLite trigger-enforced git-like database history engine.

Every write to a domain table must execute inside `ledger_commit(session, actor=..., reason=...)`.
SQLite triggers enforce this at the database layer:
  1. BEFORE INSERT/UPDATE/DELETE triggers abort any write without an active commit context.
  2. AFTER INSERT/UPDATE/DELETE triggers append exact before/after JSON snapshots to `ledger_patch`.
  3. BEFORE UPDATE/DELETE triggers on `ledger_commit` and `ledger_patch` refuse all mutations.
  4. A BEFORE INSERT trigger on `ledger_commit` enforces an unbroken linear `parent_id` chain.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Column,
    Connection,
    ForeignKey,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    inspect,
    text,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base

SYSTEM_TABLES: frozenset[str] = frozenset(
    {
        "alembic_version",
        "ledger_commit",
        "ledger_patch",
        "_ledger_active_commit",
    }
)

# Register `(table_name, column_name)` pairs here to redact encrypted/secret fields
# inside append-only patch logs while still recording that a rotation occurred.
REDACTED_COLUMNS: frozenset[tuple[str, str]] = frozenset()


def _utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class LedgerCommit(Base):
    """Immutable commit node forming a linear git-like chain over all DB writes."""

    __tablename__ = "ledger_commit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("ledger_commit.id", name="fk_ledger_commit_parent_id"), default=None
    )
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class LedgerPatch(Base):
    """Immutable row-level change captured by SQLite triggers for a given commit."""

    __tablename__ = "ledger_patch"
    __table_args__ = (CheckConstraint("op IN ('insert', 'update', 'delete')", name="ck_patch_op"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    commit_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("ledger_commit.id", name="fk_ledger_patch_commit_id"),
        nullable=False,
        index=True,
    )
    table_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    row_pk: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    op: Mapped[str] = mapped_column(String(16), nullable=False)
    before_json: Mapped[str | None] = mapped_column(Text, default=None)
    after_json: Mapped[str | None] = mapped_column(Text, default=None)


class LedgerActiveCommit(Base):
    """Single-row sentinel holding the commit_id active inside the current write transaction."""

    __tablename__ = "_ledger_active_commit"
    __table_args__ = (CheckConstraint("singleton = 1", name="ck_ledger_active_singleton"),)

    singleton: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    commit_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("ledger_commit.id", name="fk_ledger_active_commit_id"),
        nullable=False,
    )


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _pk_expr(table: Table, prefix: str) -> str:
    pk_cols = list(table.primary_key.columns)
    if not pk_cols:
        raise ValueError(f"Tracked table {table.name!r} must have a primary key")
    parts = [f"CAST({prefix}.{_quote_ident(col.name)} AS TEXT)" for col in pk_cols]
    return " || ':' || ".join(parts)


def _json_snapshot_expr(
    table: Table,
    prefix: str,
    *,
    other_prefix: str | None = None,
    redacted_columns: frozenset[tuple[str, str]] = REDACTED_COLUMNS,
) -> str:
    pairs: list[str] = []
    for col in table.columns:
        col_ident = _quote_ident(col.name)
        key_literal = "'" + col.name.replace("'", "''") + "'"
        if (table.name, col.name) in redacted_columns:
            if other_prefix is not None:
                marker = "'[REDACTED:prev]'" if prefix == "OLD" else "'[REDACTED:next]'"
                expr = (
                    f"CASE WHEN {prefix}.{col_ident} IS NULL THEN NULL "
                    f"WHEN OLD.{col_ident} IS NEW.{col_ident} THEN '[REDACTED]' "
                    f"ELSE {marker} END"
                )
            else:
                expr = f"CASE WHEN {prefix}.{col_ident} IS NULL THEN NULL ELSE '[REDACTED]' END"
        else:
            expr = f"{prefix}.{col_ident}"
        pairs.append(f"{key_literal}, {expr}")
    return f"json_object({', '.join(pairs)})"


def _expected_table_triggers(table_name: str) -> tuple[str, ...]:
    return (
        f"trg_ledger_req_ins_{table_name}",
        f"trg_ledger_req_upd_{table_name}",
        f"trg_ledger_req_del_{table_name}",
        f"trg_ledger_ins_{table_name}",
        f"trg_ledger_upd_{table_name}",
        f"trg_ledger_del_{table_name}",
    )


HISTORY_GUARD_TRIGGERS: tuple[str, ...] = (
    "trg_ledger_commit_parent_chain",
    "trg_ledger_commit_no_update",
    "trg_ledger_commit_no_delete",
    "trg_ledger_patch_no_update",
    "trg_ledger_patch_no_delete",
)


def build_ledger_trigger_statements(
    metadata: MetaData = Base.metadata,
    *,
    redacted_columns: frozenset[tuple[str, str]] = REDACTED_COLUMNS,
) -> list[str]:
    """Generate idempotent SQLite DDL statements for all history & audit triggers."""
    stmts: list[str] = [
        """
        CREATE TRIGGER IF NOT EXISTS trg_ledger_commit_parent_chain
        BEFORE INSERT ON ledger_commit
        WHEN (
            (SELECT COUNT(*) FROM ledger_commit) = 0 AND NEW.parent_id IS NOT NULL
        ) OR (
            (SELECT COUNT(*) FROM ledger_commit) > 0
            AND NEW.parent_id IS NOT (SELECT MAX(id) FROM ledger_commit)
        )
        BEGIN
            SELECT RAISE(ABORT, 'ledger: commit parent_id must match current HEAD');
        END;
        """,
        """
        CREATE TRIGGER IF NOT EXISTS trg_ledger_commit_no_update
        BEFORE UPDATE ON ledger_commit
        BEGIN
            SELECT RAISE(ABORT, 'ledger: ledger_commit history is append-only');
        END;
        """,
        """
        CREATE TRIGGER IF NOT EXISTS trg_ledger_commit_no_delete
        BEFORE DELETE ON ledger_commit
        BEGIN
            SELECT RAISE(ABORT, 'ledger: ledger_commit history is append-only');
        END;
        """,
        """
        CREATE TRIGGER IF NOT EXISTS trg_ledger_patch_no_update
        BEFORE UPDATE ON ledger_patch
        BEGIN
            SELECT RAISE(ABORT, 'ledger: ledger_patch history is append-only');
        END;
        """,
        """
        CREATE TRIGGER IF NOT EXISTS trg_ledger_patch_no_delete
        BEFORE DELETE ON ledger_patch
        BEGIN
            SELECT RAISE(ABORT, 'ledger: ledger_patch history is append-only');
        END;
        """,
    ]

    for table in metadata.sorted_tables:
        if table.name in SYSTEM_TABLES:
            continue
        tname = table.name
        qtable = _quote_ident(tname)
        new_pk = _pk_expr(table, "NEW")
        old_pk = _pk_expr(table, "OLD")
        new_json = _json_snapshot_expr(table, "NEW", redacted_columns=redacted_columns)
        old_json = _json_snapshot_expr(table, "OLD", redacted_columns=redacted_columns)
        upd_old_json = _json_snapshot_expr(
            table, "OLD", other_prefix="NEW", redacted_columns=redacted_columns
        )
        upd_new_json = _json_snapshot_expr(
            table, "NEW", other_prefix="OLD", redacted_columns=redacted_columns
        )
        diff_cond = " OR ".join(
            f"OLD.{_quote_ident(col.name)} IS NOT NEW.{_quote_ident(col.name)}"
            for col in table.columns
        )

        # Drop and recreate domain triggers so column changes in migrations always stay in sync.
        for trig in _expected_table_triggers(tname):
            stmts.append(f"DROP TRIGGER IF EXISTS {_quote_ident(trig)};")

        req_err = f"ledger: write to {tname} requires an active ledger_commit() context"
        stmts.extend(
            [
                f"""
                CREATE TRIGGER {_quote_ident(f"trg_ledger_req_ins_{tname}")}
                BEFORE INSERT ON {qtable}
                WHEN (SELECT commit_id FROM _ledger_active_commit WHERE singleton = 1) IS NULL
                BEGIN
                    SELECT RAISE(ABORT, '{req_err}');
                END;
                """,
                f"""
                CREATE TRIGGER {_quote_ident(f"trg_ledger_req_upd_{tname}")}
                BEFORE UPDATE ON {qtable}
                WHEN (SELECT commit_id FROM _ledger_active_commit WHERE singleton = 1) IS NULL
                BEGIN
                    SELECT RAISE(ABORT, '{req_err}');
                END;
                """,
                f"""
                CREATE TRIGGER {_quote_ident(f"trg_ledger_req_del_{tname}")}
                BEFORE DELETE ON {qtable}
                WHEN (SELECT commit_id FROM _ledger_active_commit WHERE singleton = 1) IS NULL
                BEGIN
                    SELECT RAISE(ABORT, '{req_err}');
                END;
                """,
                f"""
                CREATE TRIGGER {_quote_ident(f"trg_ledger_ins_{tname}")}
                AFTER INSERT ON {qtable}
                BEGIN
                    INSERT INTO ledger_patch (
                        commit_id, table_name, row_pk, op, before_json, after_json
                    )
                    VALUES (
                        (SELECT commit_id FROM _ledger_active_commit WHERE singleton = 1),
                        '{tname}',
                        {new_pk},
                        'insert',
                        NULL,
                        {new_json}
                    );
                END;
                """,
                f"""
                CREATE TRIGGER {_quote_ident(f"trg_ledger_upd_{tname}")}
                AFTER UPDATE ON {qtable}
                WHEN {diff_cond}
                BEGIN
                    INSERT INTO ledger_patch (
                        commit_id, table_name, row_pk, op, before_json, after_json
                    )
                    VALUES (
                        (SELECT commit_id FROM _ledger_active_commit WHERE singleton = 1),
                        '{tname}',
                        {new_pk},
                        'update',
                        {upd_old_json},
                        {upd_new_json}
                    );
                END;
                """,
                f"""
                CREATE TRIGGER {_quote_ident(f"trg_ledger_del_{tname}")}
                AFTER DELETE ON {qtable}
                BEGIN
                    INSERT INTO ledger_patch (
                        commit_id, table_name, row_pk, op, before_json, after_json
                    )
                    VALUES (
                        (SELECT commit_id FROM _ledger_active_commit WHERE singleton = 1),
                        '{tname}',
                        {old_pk},
                        'delete',
                        {old_json},
                        NULL
                    );
                END;
                """,
            ]
        )
    return stmts


def install_ledger_triggers(
    conn: Connection,
    metadata: MetaData = Base.metadata,
    *,
    redacted_columns: frozenset[tuple[str, str]] = REDACTED_COLUMNS,
) -> None:
    """Install all append-only guards and domain audit triggers on the SQLite connection."""
    for stmt in build_ledger_trigger_statements(metadata, redacted_columns=redacted_columns):
        conn.execute(text(stmt))


def install_ledger_triggers_for_current_schema(
    conn: Connection,
    *,
    redacted_columns: frozenset[tuple[str, str]] = REDACTED_COLUMNS,
) -> None:
    """Reflect currently existing tables and columns on conn and reinstall all ledger triggers."""
    inspector = inspect(conn)
    metadata = MetaData()
    for table_name in inspector.get_table_names():
        Table(
            table_name,
            metadata,
            *(Column(col["name"], col["type"]) for col in inspector.get_columns(table_name)),
            PrimaryKeyConstraint(*inspector.get_pk_constraint(table_name)["constrained_columns"]),
        )
    install_ledger_triggers(conn, metadata, redacted_columns=redacted_columns)


def verify_ledger_triggers(conn: Connection) -> list[str]:
    """Return a list of missing trigger or untracked table violations (empty means healthy)."""
    violations: list[str] = []
    tables = {
        row[0]
        for row in conn.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
        )
    }
    triggers = {
        row[0]
        for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'trigger'"))
    }
    for guard in HISTORY_GUARD_TRIGGERS:
        if guard not in triggers:
            violations.append(f"Missing history guard trigger: {guard}")

    for tname in sorted(tables - SYSTEM_TABLES):
        for expected in _expected_table_triggers(tname):
            if expected not in triggers:
                violations.append(f"Domain table '{tname}' is missing trigger '{expected}'")
    return violations


def _begin_immediate_if_idle(session: Session) -> bool:
    """Take SQLite's write lock up front unless the driver connection is already in a transaction.

    pysqlite's legacy transaction control defers BEGIN until the first DML statement, so
    without this the HEAD read in `_open_commit` could go stale before the write lock is held
    and concurrent writers would fail the parent_id chain trigger instead of waiting on
    busy_timeout.
    Returns True when this call issued BEGIN IMMEDIATE.
    """
    conn = session.connection()
    if conn.dialect.name != "sqlite":
        return False
    driver_conn = conn.connection.driver_connection
    if driver_conn is None or driver_conn.in_transaction:
        return False
    conn.exec_driver_sql("BEGIN IMMEDIATE")
    return True


def _open_commit(
    session: Session,
    *,
    actor: str,
    reason: str,
    metadata: dict[str, Any] | None,
) -> int:
    active = session.execute(
        text("SELECT commit_id FROM _ledger_active_commit WHERE singleton = 1")
    ).scalar_one_or_none()
    if active is not None:
        raise RuntimeError(
            f"Nested ledger_commit() is not allowed (commit #{active} is already active)"
        )

    parent_id = session.execute(text("SELECT MAX(id) FROM ledger_commit")).scalar_one_or_none()
    meta_str = json.dumps(metadata or {}, sort_keys=True)
    commit_id = int(
        session.execute(
            text(
                "INSERT INTO ledger_commit (parent_id, created_at, actor, reason, metadata_json) "
                "VALUES (:parent_id, :created_at, :actor, :reason, :metadata_json) "
                "RETURNING id"
            ),
            {
                "parent_id": parent_id,
                "created_at": _utc_now_iso(),
                "actor": actor,
                "reason": reason,
                "metadata_json": meta_str,
            },
        ).scalar_one()
    )
    session.execute(
        text("INSERT INTO _ledger_active_commit (singleton, commit_id) VALUES (1, :commit_id)"),
        {"commit_id": commit_id},
    )
    return commit_id


@contextmanager
def ledger_commit(
    session: Session,
    *,
    actor: str,
    reason: str,
    metadata: dict[str, Any] | None = None,
) -> Iterator[int]:
    """Open an atomic, trigger-enforced git-like ledger commit.

    All ORM or SQL writes executed inside this context are tagged under the created
    `ledger_commit.id`. On exception, the entire SQLite transaction rolls back atomically.
    """
    clean_actor = actor.strip()
    clean_reason = reason.strip()
    if not clean_actor:
        raise ValueError("ledger_commit requires a non-empty actor")
    if not clean_reason:
        raise ValueError("ledger_commit requires a non-empty reason")

    began_write_lock = _begin_immediate_if_idle(session)
    try:
        commit_id = _open_commit(session, actor=clean_actor, reason=clean_reason, metadata=metadata)
    except BaseException:
        if began_write_lock:
            session.rollback()
        raise

    try:
        yield commit_id
        session.flush()
        session.execute(text("DELETE FROM _ledger_active_commit WHERE singleton = 1"))
        session.commit()
    except BaseException:
        session.rollback()
        raise


def compute_patch_diff(
    before_json: str | None, after_json: str | None
) -> dict[str, dict[str, Any]]:
    """Return a git-like field-level diff mapping changed columns to {old, new}."""
    before: dict[str, Any] = json.loads(before_json) if before_json else {}
    after: dict[str, Any] = json.loads(after_json) if after_json else {}
    diff: dict[str, dict[str, Any]] = {}
    for key in sorted(set(before) | set(after)):
        old_val = before.get(key)
        new_val = after.get(key)
        if old_val != new_val:
            diff[key] = {"old": old_val, "new": new_val}
    return diff
