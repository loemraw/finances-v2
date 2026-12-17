"""Mechanical schema invariant: every domain table must have strict ledger triggers installed."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from app import models
from app.db import Base, build_engine
from app.ledger import (
    SYSTEM_TABLES,
    install_ledger_triggers_for_current_schema,
    verify_ledger_triggers,
)
from sqlalchemy import Engine, inspect, text

_ = models.__all__

ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT / "backend"

POLICY_HINT = (
    "Database schema is missing strict ledger triggers. Pre-v1, 0001_initial_schema.py builds the "
    "schema from the ORM models and installs triggers; reset local databases with `just reset`. "
    "After v1, incremental Alembic revisions must call install_ledger_triggers_for_current_schema()."
)


def _alembic(db_path: Path, *args: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_path}"
    subprocess.run(
        ["uv", "run", "--project", str(BACKEND_DIR), "alembic", *args],
        cwd=str(BACKEND_DIR),
        env=env,
        check=True,
    )


@pytest.fixture(scope="module")
def migrated_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db_path = tmp_path_factory.mktemp("migrated") / "migrated.db"
    _alembic(db_path, "upgrade", "head")
    return db_path


@pytest.fixture
def engine(migrated_db: Path, tmp_path: Path) -> Iterator[Engine]:
    copy = tmp_path / "copy.db"
    copy.write_bytes(migrated_db.read_bytes())
    eng = build_engine(f"sqlite:///{copy}")
    yield eng
    eng.dispose()


def test_alembic_head_installs_triggers_for_every_domain_table(
    migrated_db: Path,
) -> None:
    engine = build_engine(f"sqlite:///{migrated_db}")
    try:
        with engine.connect() as conn:
            violations = verify_ledger_triggers(conn)
            assert violations == [], POLICY_HINT + "\n" + "\n".join(violations)
            assert set(inspect(conn).get_table_names()) - {"alembic_version"} == set(
                Base.metadata.tables
            )
    finally:
        engine.dispose()


def test_alembic_upgrade_downgrade_upgrade_roundtrip(tmp_path: Path) -> None:
    db_path = tmp_path / "roundtrip.db"
    _alembic(db_path, "upgrade", "head")
    _alembic(db_path, "downgrade", "base")
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            assert set(inspect(conn).get_table_names()) <= {"alembic_version"}
            assert (
                conn.scalar(
                    text("SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger'")
                )
                == 0
            )
    finally:
        engine.dispose()
    _alembic(db_path, "upgrade", "head")
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            assert verify_ledger_triggers(conn) == []
    finally:
        engine.dispose()


_SNAPSHOT_PAIR_RE = re.compile(r"'(\w+)', (?:CASE WHEN )?(NEW|OLD)\.\"(\w+)\"")
_DIFF_RE = re.compile(r'OLD\."(\w+)" IS NOT NEW\."(\w+)"')


def _snapshot_pairs(sql: str) -> list[tuple[str, str]]:
    """(row prefix, column) for each json_object entry; each key must name its own column."""
    pairs: list[tuple[str, str]] = []
    for key, prefix, column in _SNAPSHOT_PAIR_RE.findall(sql):
        assert key == column, sql
        pairs.append((prefix, column))
    return pairs


def test_triggers_capture_exactly_every_column_of_every_domain_table(
    migrated_db: Path,
) -> None:
    """Independent of the trigger generator: compare installed triggers with PRAGMA table_info."""
    engine = build_engine(f"sqlite:///{migrated_db}")
    try:
        with engine.connect() as conn:
            tables = (
                conn.execute(
                    text(
                        "SELECT name FROM sqlite_master WHERE type = 'table' "
                        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                    )
                )
                .scalars()
                .all()
            )
            domain = [t for t in tables if t not in SYSTEM_TABLES]
            assert set(domain) == set(Base.metadata.tables) - SYSTEM_TABLES
            for table in domain:
                columns = [
                    row[1]
                    for row in conn.execute(text(f'PRAGMA table_info("{table}")'))
                ]
                sql = dict(
                    conn.execute(
                        text(
                            "SELECT name, sql FROM sqlite_master "
                            "WHERE type = 'trigger' AND tbl_name = :table"
                        ),
                        {"table": table},
                    ).all()
                )
                old = [("OLD", column) for column in columns]
                new = [("NEW", column) for column in columns]
                assert _snapshot_pairs(sql[f"trg_ledger_ins_{table}"]) == new, table
                assert _snapshot_pairs(sql[f"trg_ledger_del_{table}"]) == old, table
                update = sql[f"trg_ledger_upd_{table}"]
                assert _snapshot_pairs(update) == old + new, table
                assert [a for a, b in _DIFF_RE.findall(update) if a == b] == columns, (
                    table
                )
    finally:
        engine.dispose()


def _exec(engine: Engine, *statements: str) -> None:
    with engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))


def _violations(
    engine: Engine, redacted_columns: frozenset[tuple[str, str]] | None = None
) -> list[str]:
    with engine.connect() as conn:
        if redacted_columns is None:
            return verify_ledger_triggers(conn)
        return verify_ledger_triggers(conn, redacted_columns=redacted_columns)


def _reinstall(
    engine: Engine, redacted_columns: frozenset[tuple[str, str]] | None = None
) -> None:
    with engine.begin() as conn:
        if redacted_columns is None:
            install_ledger_triggers_for_current_schema(conn)
        else:
            install_ledger_triggers_for_current_schema(
                conn, redacted_columns=redacted_columns
            )


def test_verify_catches_untracked_table(engine: Engine) -> None:
    _exec(engine, "CREATE TABLE rogue_untracked (id INTEGER PRIMARY KEY)")
    caught = _violations(engine)
    assert any(
        "rogue_untracked" in msg and "install_ledger_triggers" in msg for msg in caught
    )
    _reinstall(engine)
    assert _violations(engine) == []


def test_verify_catches_column_added_without_reinstalling_triggers(
    engine: Engine,
) -> None:
    _exec(engine, "ALTER TABLE tag ADD COLUMN extra TEXT")
    caught = _violations(engine)
    assert caught
    assert all("'tag'" in msg and "stale" in msg for msg in caught)
    _reinstall(engine)
    assert _violations(engine) == []


def test_verify_catches_tampered_history_guard(engine: Engine) -> None:
    _exec(
        engine,
        "DROP TRIGGER trg_ledger_commit_no_delete",
        "CREATE TRIGGER trg_ledger_commit_no_delete BEFORE DELETE ON ledger_commit "
        "BEGIN SELECT 1; END",
    )
    caught = _violations(engine)
    assert len(caught) == 1 and "trg_ledger_commit_no_delete" in caught[0]
    assert "DROP TRIGGER" in caught[0]

    # Installers create guards with IF NOT EXISTS, so reinstalling alone does not repair it.
    _reinstall(engine)
    assert _violations(engine) == caught

    _exec(engine, "DROP TRIGGER trg_ledger_commit_no_delete")
    assert (
        "Missing history guard trigger: trg_ledger_commit_no_delete"
        in _violations(engine)[0]
    )
    _reinstall(engine)
    assert _violations(engine) == []


def test_verify_catches_missing_trigger(engine: Engine) -> None:
    _exec(engine, "DROP TRIGGER trg_ledger_upd_tag")
    caught = _violations(engine)
    assert (
        len(caught) == 1 and "'tag'" in caught[0] and "trg_ledger_upd_tag" in caught[0]
    )
    _reinstall(engine)
    assert _violations(engine) == []


def test_verify_catches_redaction_mismatch(engine: Engine) -> None:
    redacted = frozenset({("app_setting", "value")})
    caught = _violations(engine, redacted)
    assert caught
    assert all("'app_setting'" in msg for msg in caught)

    _reinstall(engine, redacted)
    assert _violations(engine, redacted) == []
    # Without the redaction hook the redacting triggers are now the stale ones.
    assert _violations(engine)
    _reinstall(engine)
    assert _violations(engine) == []


def test_verify_catches_orphaned_ledger_trigger(engine: Engine) -> None:
    _exec(
        engine,
        "CREATE TRIGGER trg_ledger_ins_ghost AFTER INSERT ON tag BEGIN SELECT 1; END",
    )
    caught = _violations(engine)
    assert (
        len(caught) == 1
        and "trg_ledger_ins_ghost" in caught[0]
        and "DROP TRIGGER" in caught[0]
    )
    # Installers never drop orphans; only an explicit DROP clears it.
    _reinstall(engine)
    assert _violations(engine) == caught
    _exec(engine, "DROP TRIGGER trg_ledger_ins_ghost")
    assert _violations(engine) == []


def test_verify_catches_triggers_left_behind_by_table_rename(engine: Engine) -> None:
    _exec(engine, "ALTER TABLE tag RENAME TO tag_renamed")
    caught = "\n".join(_violations(engine))
    assert "trg_ledger_ins_tag" in caught
    assert "'tag_renamed'" in caught


def test_verify_reports_domain_table_without_primary_key(engine: Engine) -> None:
    _exec(engine, "CREATE TABLE no_pk (name TEXT)")
    caught = _violations(engine)
    assert len(caught) == 1
    assert "no_pk" in caught[0] and "primary key" in caught[0]
    with engine.begin() as conn, pytest.raises(ValueError, match="primary key"):
        install_ledger_triggers_for_current_schema(conn)


def test_system_tables_are_not_domain_tables() -> None:
    assert SYSTEM_TABLES == {
        "alembic_version",
        "ledger_commit",
        "ledger_patch",
        "_ledger_active_commit",
    }
