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
import re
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
REDACTED_COLUMNS: frozenset[tuple[str, str]] = frozenset({("plaid_item", "access_token_encrypted")})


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


def _reflect_current_metadata(conn: Connection) -> MetaData:
    """Reflect the tables and columns that currently exist on conn into fresh metadata."""
    inspector = inspect(conn)
    metadata = MetaData()
    for table_name in inspector.get_table_names():
        Table(
            table_name,
            metadata,
            *(Column(col["name"], col["type"]) for col in inspector.get_columns(table_name)),
            PrimaryKeyConstraint(*inspector.get_pk_constraint(table_name)["constrained_columns"]),
        )
    return metadata


def install_ledger_triggers_for_current_schema(
    conn: Connection,
    *,
    redacted_columns: frozenset[tuple[str, str]] = REDACTED_COLUMNS,
) -> None:
    """Reflect currently existing tables and columns on conn and reinstall all ledger triggers."""
    install_ledger_triggers(
        conn, _reflect_current_metadata(conn), redacted_columns=redacted_columns
    )


_CREATE_TRIGGER_RE = re.compile(
    r'^CREATE\s+TRIGGER\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:"((?:[^"]|"")+)"|(\w+))', re.IGNORECASE
)
_IF_NOT_EXISTS_RE = re.compile(r"^(CREATE\s+TRIGGER)\s+IF\s+NOT\s+EXISTS\b", re.IGNORECASE)


def _canonical_trigger_sql(sql: str) -> str:
    """Normalize a CREATE TRIGGER statement to the form SQLite stores in sqlite_master."""
    stripped = sql.strip().removesuffix(";").strip()
    return " ".join(_IF_NOT_EXISTS_RE.sub(r"\1", stripped).split())


def _expected_trigger_sql(statements: list[str]) -> dict[str, str]:
    expected: dict[str, str] = {}
    for stmt in statements:
        match = _CREATE_TRIGGER_RE.match(stmt.strip())
        if match is None:
            continue
        name = match.group(1).replace('""', '"') if match.group(1) else match.group(2)
        expected[name] = _canonical_trigger_sql(stmt)
    return expected


def verify_ledger_triggers(
    conn: Connection,
    *,
    redacted_columns: frozenset[tuple[str, str]] = REDACTED_COLUMNS,
) -> list[str]:
    """Compare installed ledger triggers with the ones the current schema requires.

    Returns actionable violations (empty means healthy): missing, stale or tampered triggers,
    orphaned `trg_ledger_*` triggers, untracked tables, and domain tables without a primary key.
    """
    violations: list[str] = []
    metadata = _reflect_current_metadata(conn)
    fix_install = "Fix: run install_ledger_triggers_for_current_schema(conn)."

    for table in list(metadata.sorted_tables):
        if table.name not in SYSTEM_TABLES and not table.primary_key.columns:
            violations.append(
                f"Domain table '{table.name}' has no primary key, so ledger triggers cannot "
                "track it. Fix: recreate the table with a primary key."
            )
            metadata.remove(table)

    expected = _expected_trigger_sql(
        build_ledger_trigger_statements(metadata, redacted_columns=redacted_columns)
    )
    installed = {
        row[0]: _canonical_trigger_sql(row[1])
        for row in conn.execute(
            text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND sql IS NOT NULL")
        )
    }

    for guard in HISTORY_GUARD_TRIGGERS:
        if guard not in installed:
            violations.append(f"Missing history guard trigger: {guard}. {fix_install}")
        elif installed[guard] != expected[guard]:
            violations.append(
                f"History guard trigger '{guard}' does not match its expected definition. "
                f"Fix: run DROP TRIGGER {_quote_ident(guard)}, then "
                "install_ledger_triggers_for_current_schema(conn) "
                "(installing never replaces an existing guard)."
            )

    for table in metadata.sorted_tables:
        if table.name in SYSTEM_TABLES:
            continue
        for name in _expected_table_triggers(table.name):
            if name not in installed:
                violations.append(
                    f"Domain table '{table.name}' is missing trigger '{name}'. {fix_install}"
                )
            elif installed[name] != expected[name]:
                violations.append(
                    f"Trigger '{name}' on domain table '{table.name}' is stale: its body differs "
                    f"from the table's current columns, primary key, or redacted columns. "
                    f"{fix_install}"
                )

    for name in sorted(installed.keys() - expected.keys()):
        if name.startswith("trg_ledger_"):
            violations.append(
                f"Unexpected orphaned trigger '{name}' (no current table or guard owns it). "
                f"Fix: run DROP TRIGGER {_quote_ident(name)}; installers never drop orphans. "
                "If a table was renamed, also run install_ledger_triggers_for_current_schema(conn)."
            )
    return violations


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

    active = session.execute(
        text("SELECT commit_id FROM _ledger_active_commit WHERE singleton = 1")
    ).scalar_one_or_none()
    if active is not None:
        raise RuntimeError(
            f"Nested ledger_commit() is not allowed (commit #{active} is already active)"
        )

    meta_str = json.dumps(metadata or {}, sort_keys=True)
    # This INSERT waits for SQLite's write lock, so it must also read HEAD. A parent read before
    # it would be stale whenever another writer commits during the wait.
    commit_id = int(
        session.execute(
            text(
                "INSERT INTO ledger_commit (parent_id, created_at, actor, reason, metadata_json) "
                "VALUES ((SELECT MAX(id) FROM ledger_commit), "
                ":created_at, :actor, :reason, :metadata_json) "
                "RETURNING id"
            ),
            {
                "created_at": _utc_now_iso(),
                "actor": clean_actor,
                "reason": clean_reason,
                "metadata_json": meta_str,
            },
        ).scalar_one()
    )
    session.execute(
        text("INSERT INTO _ledger_active_commit (singleton, commit_id) VALUES (1, :commit_id)"),
        {"commit_id": commit_id},
    )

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
