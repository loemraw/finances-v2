"""Alembic 0006: drop account.include_in_net_worth and category.exclude_from_totals."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from app import models
from app.db import Base, build_engine, build_session_factory
from app.ledger import (
    SYSTEM_TABLES,
    LedgerPatch,
    compute_patch_diff,
    install_ledger_triggers,
    install_ledger_triggers_for_current_schema,
    ledger_commit,
    verify_ledger_triggers,
)
from app.models import Account
from app.schemas import CategoryCreateIn
from app.services.categories import create_category
from app.validation import utc_now_iso
from sqlalchemy import (
    Connection,
    Engine,
    MetaData,
    create_engine,
    event,
    inspect,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import Pool

_ = models.__all__

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent / "backend"
REV_0005 = "0005_transactions_asset_and_amount"
REV_0006 = "0006_drop_account_category_flags"
T1 = "2026-11-01T10:00:00Z"
T2 = "2026-11-15T14:30:00Z"
T3 = "2026-12-01T09:15:00Z"

_FLAGS = {"account": "include_in_net_worth", "category": "exclude_from_totals"}
_FLAG_DEFAULTS = {"account": 1, "category": 0}
_REBUILT_TABLES = tuple(_FLAGS)
_ACCOUNT_COLUMNS = [
    "id",
    "name",
    "source",
    "institution_name",
    "mask",
    "status",
    "archived_at",
    "notes",
    "created_at",
    "updated_at",
]
_CATEGORY_COLUMNS = [
    "id",
    "group_id",
    "name",
    "sort_order",
    "status",
    "archived_at",
    "created_at",
    "updated_at",
]
_WRITE_VERBS = frozenset({"CREATE", "DROP", "ALTER", "INSERT", "UPDATE", "DELETE"})

_SNAPSHOT_PAIR_RE = re.compile(r"'(\w+)', (?:CASE WHEN )?(NEW|OLD)\.\"(\w+)\"")
_DIFF_RE = re.compile(r'OLD\."(\w+)" IS NOT NEW\."(\w+)"')


# ---------------------------------------------------------------------------
# Helpers: in-process Alembic, database copies, dumps, and write interception
# ---------------------------------------------------------------------------


def _migrate(db_path: Path, step: Callable[[Config, str], None], revision: str) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    step(cfg, revision)


def _upgrade(db_path: Path) -> None:
    _migrate(db_path, command.upgrade, REV_0006)


def _downgrade(db_path: Path) -> None:
    _migrate(db_path, command.downgrade, REV_0005)


def _copy_db(source: Path, target: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{target}{suffix}").unlink(missing_ok=True)
    src = sqlite3.connect(source)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _dump(db_path: Path) -> list[str]:
    con = sqlite3.connect(db_path)
    try:
        return list(con.iterdump())
    finally:
        con.close()


class _InjectedFailure(Exception):
    pass


@contextmanager
def _watch_writes(fail_at: int | None = None) -> Iterator[list[str]]:
    seen: list[str] = []

    def before_cursor_execute(*args: Any) -> None:
        statement = str(args[2]).strip()
        if statement.split(None, 1)[0].upper() in _WRITE_VERBS:
            seen.append(statement)
            if len(seen) == fail_at:
                raise _InjectedFailure(statement)

    event.listen(Engine, "before_cursor_execute", before_cursor_execute)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", before_cursor_execute)


def _insert_rows(
    session: Session,
    table: str,
    rows: list[dict[str, Any]],
    **shared: Any,
) -> None:
    """Raw INSERT so the flag columns the current ORM models lack can be populated."""
    dict_rows = [{**shared, **row} for row in rows]
    names = list(dict_rows[0])
    session.execute(
        text(
            f'INSERT INTO "{table}" ({", ".join(names)}) '
            f"VALUES ({', '.join(':' + n for n in names)})"
        ),
        dict_rows,
    )


def _version(conn: Connection) -> str:
    return str(
        conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    )


# ---------------------------------------------------------------------------
# Snapshots: rows, history, and the full shape of the rebuilt tables
# ---------------------------------------------------------------------------


def _rows(conn: Connection, table: str) -> list[dict[str, Any]]:
    result = conn.execute(text(f'SELECT * FROM "{table}" ORDER BY rowid'))
    return [dict(row._mapping) for row in result]


def _all_rows(db_path: Path) -> dict[str, list[dict[str, Any]]]:
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            tables = inspect(conn).get_table_names()
            return {
                table: _rows(conn, table)
                for table in tables
                if table != "alembic_version"
            }
    finally:
        engine.dispose()


def _without_flags(
    rows: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    return {
        table: [
            {k: v for k, v in row.items() if k != _FLAGS.get(table)}
            for row in table_rows
        ]
        for table, table_rows in rows.items()
    }


def _table_shape(conn: Connection, table: str) -> dict[str, Any]:
    """Everything SQLite knows about a table apart from its rows and ledger triggers."""
    insp = inspect(conn)
    table_sql = conn.execute(
        text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t"),
        {"t": table},
    ).scalar_one()
    return {
        # (name, declared type, NOT NULL, server default, primary key position)
        "columns": [
            tuple(r)[1:] for r in conn.exec_driver_sql(f'PRAGMA table_info("{table}")')
        ],
        "autoincrement": "AUTOINCREMENT" in table_sql.upper(),
        # (referred table, from, to, ON UPDATE, ON DELETE, MATCH)
        "foreign_keys": sorted(
            tuple(r)[2:]
            for r in conn.exec_driver_sql(f'PRAGMA foreign_key_list("{table}")')
        ),
        "foreign_key_names": sorted(fk["name"] for fk in insp.get_foreign_keys(table)),
        "checks": sorted(
            (c["name"], c["sqltext"]) for c in insp.get_check_constraints(table)
        ),
    }


def _referencing_foreign_keys(conn: Connection) -> set[tuple[Any, ...]]:
    """Every foreign key in the database that points at a rebuilt table."""
    refs: set[tuple[Any, ...]] = set()
    for table in inspect(conn).get_table_names():
        for fk in conn.exec_driver_sql(f'PRAGMA foreign_key_list("{table}")'):
            if fk[2] in _REBUILT_TABLES:
                refs.add((table, *tuple(fk)[2:]))
    return refs


def _schema(db_path: Path) -> dict[str, Any]:
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            master = conn.execute(
                text(
                    "SELECT type, name, tbl_name, sql FROM sqlite_master "
                    "WHERE type IN ('table', 'index') ORDER BY name"
                )
            ).all()
            return {
                "shapes": {t: _table_shape(conn, t) for t in _REBUILT_TABLES},
                "referencing": _referencing_foreign_keys(conn),
                # Every index in the database, expression indexes included.
                "indexes": [
                    (r.name, r.tbl_name, r.sql) for r in master if r.type == "index"
                ],
                "other_tables": {
                    r.name: r.sql
                    for r in master
                    if r.type == "table" and r.name not in _REBUILT_TABLES
                },
            }
    finally:
        engine.dispose()


def _rebuilt_tables(schema: dict[str, Any]) -> dict[str, Any]:
    """The part of a schema snapshot that the current models define for the rebuilt tables."""
    return {"shapes": schema["shapes"], "referencing": schema["referencing"]}


def _drop_flag_column(shape: dict[str, Any], flag: str) -> dict[str, Any]:
    return {**shape, "columns": [c for c in shape["columns"] if c[0] != flag]}


def _table_definitions(db_path: Path) -> dict[str, tuple[list[str], set[str]]]:
    """Each rebuilt table's CREATE TABLE body: column definitions in order, plus its table
    constraints, whose relative order SQLAlchemy does not keep stable when it emits DDL."""
    con = sqlite3.connect(db_path)
    try:
        rows = con.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name IN (?, ?)",
            _REBUILT_TABLES,
        ).fetchall()
    finally:
        con.close()
    definitions: dict[str, tuple[list[str], set[str]]] = {}
    for name, sql in rows:
        body = sql[sql.index("(") + 1 : sql.rindex(")")]
        items = [line.strip().rstrip(",") for line in body.splitlines() if line.strip()]
        table_level = ("CONSTRAINT ", "PRIMARY KEY ")
        definitions[name] = (
            [item for item in items if not item.startswith(table_level)],
            {item for item in items if item.startswith(table_level)},
        )
    return definitions


def _flag_column_ddl(table: str) -> str:
    return f"{_FLAGS[table]} BOOLEAN DEFAULT {_FLAG_DEFAULTS[table]} NOT NULL"


def _snapshot_pairs(sql: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for key, prefix, column in _SNAPSHOT_PAIR_RE.findall(sql):
        assert key == column, sql
        pairs.append((prefix, column))
    return pairs


def _assert_triggers_capture_every_column(conn: Connection) -> dict[str, list[str]]:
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
    captured: dict[str, list[str]] = {}
    for table in tables:
        if table in SYSTEM_TABLES:
            continue
        columns = [
            row[1] for row in conn.execute(text(f'PRAGMA table_info("{table}")'))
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
        assert [a for a, b in _DIFF_RE.findall(update) if a == b] == columns, table
        captured[table] = columns
    return captured


def _assert_migrated_database_is_healthy(conn: Connection) -> dict[str, list[str]]:
    tables = conn.execute(
        text("SELECT name FROM sqlite_master WHERE type = 'table'")
    ).scalars()
    # No leftover batch tables, and no AUTOINCREMENT counter table was introduced.
    assert not [
        t for t in tables if t.startswith("_alembic_tmp_") or t == "sqlite_sequence"
    ]
    assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
    assert verify_ledger_triggers(conn) == []
    for table in _REBUILT_TABLES:
        # id is still the rowid alias, so existing and new ids keep rowid semantics.
        assert (
            conn.execute(
                text(f"SELECT COUNT(*) FROM {table} WHERE rowid IS NOT id")
            ).scalar_one()
            == 0
        )
    return _assert_triggers_capture_every_column(conn)


# ---------------------------------------------------------------------------
# Fixture: a genuine 0005 database with flag values, references, and history
# ---------------------------------------------------------------------------


def _bootstrap_0005(db_path: Path) -> None:
    """Create a genuine 0005 schema database starting from 0001 and running 0002..0005."""
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        bootstrap = MetaData()
        for tname in (
            "ledger_commit",
            "ledger_patch",
            "_ledger_active_commit",
            "app_setting",
        ):
            Base.metadata.tables[tname].to_metadata(bootstrap)
        with engine.begin() as conn:
            bootstrap.create_all(conn)
            install_ledger_triggers(conn, bootstrap)
            conn.execute(
                text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            )
            conn.execute(
                text("INSERT INTO alembic_version VALUES ('0001_initial_schema')")
            )
    finally:
        engine.dispose()
    _migrate(db_path, command.upgrade, REV_0005)


def _build_populated_0005(db_path: Path) -> None:
    _bootstrap_0005(db_path)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        factory = build_session_factory(engine)
        with factory() as session:
            with ledger_commit(session, actor="seed", reason="Populate 0005"):
                _insert_rows(
                    session,
                    "asset",
                    [
                        {"id": 1, "name": "US Dollar", "symbol": "USD"},
                        {
                            "id": 2,
                            "name": "Vanguard Total Stock Market ETF",
                            "symbol": "VTI",
                        },
                    ],
                    created_at=T1,
                    updated_at=T1,
                )
                _insert_rows(
                    session,
                    "category_group",
                    [
                        {
                            "id": 1,
                            "name": "Expenses",
                            "kind": "expense",
                            "sort_order": 10,
                        },
                        {"id": 2, "name": "Income", "kind": "income", "sort_order": 20},
                    ],
                    created_at=T1,
                    updated_at=T1,
                )
                # Ids have a gap (no 3 or 4) so the rebuild must keep them, not renumber them.
                _insert_rows(
                    session,
                    "account",
                    [
                        {
                            "id": 1,
                            "name": "Checking",
                            "source": "manual",
                            "institution_name": "Mercury",
                            "mask": "4821",
                            "status": "active",
                            "archived_at": None,
                            "include_in_net_worth": 1,
                            "notes": "Everyday account",
                            "updated_at": T1,
                        },
                        {
                            "id": 2,
                            "name": "Old Card",
                            "source": "manual",
                            "institution_name": None,
                            "mask": None,
                            "status": "archived",
                            "archived_at": T2,
                            "include_in_net_worth": 0,
                            "notes": None,
                            "updated_at": T2,
                        },
                        {
                            "id": 5,
                            "name": "Brokerage",
                            "source": "simplefin",
                            "institution_name": "Vanguard",
                            "mask": "7732",
                            "status": "active",
                            "archived_at": None,
                            "include_in_net_worth": 1,
                            "notes": None,
                            "updated_at": T1,
                        },
                    ],
                    created_at=T1,
                )
                _insert_rows(
                    session,
                    "category",
                    [
                        {
                            "id": 1,
                            "group_id": 1,
                            "name": "Groceries",
                            "exclude_from_totals": 0,
                            "sort_order": 10,
                            "status": "active",
                            "archived_at": None,
                            "updated_at": T1,
                        },
                        {
                            "id": 2,
                            "group_id": 1,
                            "name": "Reimbursable",
                            "exclude_from_totals": 1,
                            "sort_order": 20,
                            "status": "active",
                            "archived_at": None,
                            "updated_at": T1,
                        },
                        {
                            "id": 7,
                            "group_id": 2,
                            "name": "Salary",
                            "exclude_from_totals": 0,
                            "sort_order": 5,
                            "status": "archived",
                            "archived_at": T2,
                            "updated_at": T2,
                        },
                    ],
                    created_at=T1,
                )
                _insert_rows(
                    session,
                    "holding",
                    [
                        {"id": 1, "account_id": 1, "asset_id": 1, "quantity": "100"},
                        {"id": 2, "account_id": 5, "asset_id": 2, "quantity": "10.5"},
                    ],
                    as_of=T1,
                    created_at=T1,
                    updated_at=T1,
                )
                _insert_rows(
                    session,
                    "holding_snapshot",
                    [
                        {"id": 1, "holding_id": 1, "quantity": "100"},
                        {"id": 2, "holding_id": 2, "quantity": "10.5"},
                    ],
                    as_of=T1,
                    created_at=T1,
                )
                _insert_rows(
                    session,
                    "transaction",
                    [
                        {"id": 1, "account_id": 1, "amount": "-12.5", "category_id": 1},
                        {"id": 2, "account_id": 2, "amount": "-40", "category_id": 2},
                        {"id": 3, "account_id": 5, "amount": "2500", "category_id": 7},
                    ],
                    date="2026-11-05",
                    asset_id=1,
                    created_at=T1,
                    updated_at=T1,
                )

            # History that changes the flags themselves, leaving a mix of default and
            # non-default values behind.
            with ledger_commit(session, actor="user", reason="Flip flags"):
                session.execute(
                    text(
                        "UPDATE account SET include_in_net_worth = 0, updated_at = :t "
                        "WHERE id = 1"
                    ),
                    {"t": T3},
                )
                session.execute(
                    text(
                        "UPDATE category SET exclude_from_totals = 1, updated_at = :t "
                        "WHERE id = 1"
                    ),
                    {"t": T3},
                )
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def populated_0005(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db_path = tmp_path_factory.mktemp("migration_0006") / "populated_0005.db"
    _build_populated_0005(db_path)
    return db_path


def test_fixture_is_a_genuine_0005_database_with_mixed_flags(
    populated_0005: Path,
) -> None:
    rows = _all_rows(populated_0005)
    assert [(r["id"], r["include_in_net_worth"]) for r in rows["account"]] == [
        (1, 0),
        (2, 0),
        (5, 1),
    ]
    assert [(r["id"], r["exclude_from_totals"]) for r in rows["category"]] == [
        (1, 1),
        (2, 1),
        (7, 0),
    ]
    flag_patches = [
        p for p in rows["ledger_patch"] if p["op"] == "update" and p["commit_id"] == 2
    ]
    assert {p["table_name"] for p in flag_patches} == {"account", "category"}
    schema = _schema(populated_0005)
    definitions = _table_definitions(populated_0005)
    for table, flag in _FLAGS.items():
        assert _flag_column_ddl(table) in definitions[table][0]
        assert (flag, "BOOLEAN", 1, str(_FLAG_DEFAULTS[table]), 0) in schema["shapes"][
            table
        ]["columns"]
    assert (
        "uq_category_group_id_name_lower",
        "category",
        (
            "CREATE UNIQUE INDEX "
            "uq_category_group_id_name_lower ON category (group_id, LOWER(name))"
        ),
    ) in schema["indexes"]


# ---------------------------------------------------------------------------
# Idempotence: tables already in the target shape are left alone
# ---------------------------------------------------------------------------


def _create_all_db(db_path: Path, *, tables: set[str] | None = None) -> Path:
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            if tables is None:
                Base.metadata.create_all(conn)
                install_ledger_triggers(conn, Base.metadata)
            else:
                Base.metadata.create_all(
                    conn, tables=[Base.metadata.tables[t] for t in tables]
                )
                install_ledger_triggers_for_current_schema(conn)
    finally:
        engine.dispose()
    return db_path


@pytest.mark.parametrize("revision", [REV_0006, "head"])
def test_fresh_database_already_in_0006_shape_is_left_alone(
    tmp_path: Path, revision: str
) -> None:
    # 0001 builds a fresh database from the current models, so 0006 finds no flag columns and
    # must not rebuild anything.
    migrated = tmp_path / "fresh_alembic.db"
    with _watch_writes() as writes:
        _migrate(migrated, command.upgrade, revision)
    created = _create_all_db(tmp_path / "fresh_create_all.db")

    assert not [w for w in writes if "_alembic_tmp_" in w or w.startswith("DROP INDEX")]
    assert _table_definitions(migrated) == _table_definitions(created)
    migrated_schema = _schema(migrated)
    assert _rebuilt_tables(migrated_schema) == _rebuilt_tables(_schema(created))
    shapes = migrated_schema["shapes"]
    assert [c[0] for c in shapes["account"]["columns"]] == _ACCOUNT_COLUMNS
    assert [c[0] for c in shapes["category"]["columns"]] == _CATEGORY_COLUMNS

    engine = build_engine(f"sqlite:///{migrated}")
    try:
        with engine.connect() as conn:
            scripts = ScriptDirectory(str(BACKEND_DIR / "migrations"))
            assert _version(conn) == scripts.get_revision(revision).revision
            captured = _assert_migrated_database_is_healthy(conn)
            assert captured["account"] == _ACCOUNT_COLUMNS
            assert captured["category"] == _CATEGORY_COLUMNS
            assert set(captured) == set(Base.metadata.tables) - SYSTEM_TABLES
            assert (
                conn.execute(text("SELECT COUNT(*) FROM ledger_commit")).scalar() == 0
            )
    finally:
        engine.dispose()


def test_0006_downgrade_leaves_tables_that_still_have_their_flags_alone(
    populated_0005: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "stamped.db"
    _copy_db(populated_0005, db_path)
    con = sqlite3.connect(db_path)
    try:
        with con:
            con.execute("UPDATE alembic_version SET version_num = ?", (REV_0006,))
    finally:
        con.close()
    before = _dump(db_path)

    with _watch_writes() as writes:
        _downgrade(db_path)

    # Only the ledger triggers are reinstalled and the version stamp moves.
    assert writes
    assert all(
        re.match(r"(DROP|CREATE) TRIGGER ", w) or w.startswith("UPDATE alembic_version")
        for w in writes
    )
    assert _dump(db_path) == [line.replace(REV_0006, REV_0005) for line in before]


# ---------------------------------------------------------------------------
# Populated 0005 -> 0006 -> 0005 -> 0006
# ---------------------------------------------------------------------------


def _assert_rebuilt_tables_enforce_constraints(session: Session) -> None:
    """CHECKs, NOT NULL, the expression index, and foreign keys both ways still hold."""
    rejected = (
        ("UPDATE account SET status = 'deleted' WHERE id = 1", "ck_account_status"),
        ("UPDATE account SET name = NULL WHERE id = 1", "NOT NULL constraint failed"),
        ("UPDATE category SET status = 'deleted' WHERE id = 1", "ck_category_status"),
        (
            (
                "INSERT INTO category (group_id, name, created_at, updated_at) "
                "VALUES (1, 'GROCERIES', :t, :t)"
            ),
            "uq_category_group_id_name_lower",
        ),
        (
            (
                "INSERT INTO category (group_id, name, created_at, updated_at) "
                "VALUES (404, 'Orphan', :t, :t)"
            ),
            "FOREIGN KEY constraint failed",
        ),
        (
            (
                "INSERT INTO holding (account_id, asset_id, quantity, created_at, updated_at) "
                "VALUES (404, 1, '1', :t, :t)"
            ),
            "FOREIGN KEY constraint failed",
        ),
        (
            (
                'INSERT INTO "transaction" (account_id, date, asset_id, amount, category_id, '
                "created_at, updated_at) VALUES (1, '2026-12-01', 1, '-1', 404, :t, :t)"
            ),
            "FOREIGN KEY constraint failed",
        ),
        ("DELETE FROM account WHERE id = 5", "FOREIGN KEY constraint failed"),
        ("DELETE FROM category WHERE id = 7", "FOREIGN KEY constraint failed"),
    )
    for statement, match in rejected:
        with (
            pytest.raises(IntegrityError, match=match),
            ledger_commit(session, actor="test", reason="Rejected write"),
        ):
            session.execute(text(statement), {"t": T3})
    for table in _REBUILT_TABLES:
        with pytest.raises(IntegrityError, match="requires an active ledger_commit"):
            session.execute(text(f"UPDATE {table} SET updated_at = 'x'"))
        session.rollback()


def _id_allocation(db_path: Path, table: str) -> list[int]:
    """Ids SQLite hands out for insert, delete-newest, insert on a throwaway copy."""
    probe = db_path.with_name(f"{db_path.stem}_{table}_ids.db")
    _copy_db(db_path, probe)
    insert = {
        "account": "INSERT INTO account (name, created_at, updated_at) "
        "VALUES ('Probe', :t, :t) RETURNING id",
        "category": "INSERT INTO category (group_id, name, created_at, updated_at) "
        "VALUES (1, 'Probe', :t, :t) RETURNING id",
    }[table]
    engine = build_engine(f"sqlite:///{probe}")
    try:
        with Session(engine) as session:
            ids: list[int] = []
            with ledger_commit(session, actor="test", reason="Probe ids"):
                ids.append(session.execute(text(insert), {"t": T3}).scalar_one())
                session.execute(
                    text(f"DELETE FROM {table} WHERE id = :id"), {"id": ids[0]}
                )
                ids.append(session.execute(text(insert), {"t": T3}).scalar_one())
            return ids
    finally:
        engine.dispose()


# Reflection warns when it skips something it cannot read; nothing may be skipped silently.
@pytest.mark.filterwarnings("error::sqlalchemy.exc.SAWarning")
def test_0006_roundtrip_preserves_rows_schema_and_history(
    populated_0005: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "roundtrip.db"
    _copy_db(populated_0005, db_path)
    definitions_0005 = _table_definitions(db_path)
    schema_0005 = _schema(db_path)
    rows_0005 = _all_rows(db_path)
    ids_0005 = {t: _id_allocation(db_path, t) for t in _REBUILT_TABLES}
    assert ids_0005 == {"account": [6, 6], "category": [8, 8]}

    # Upgrade: only the flag columns disappear; rows, ids, history, and shape are untouched.
    _upgrade(db_path)
    schema_0006 = _schema(db_path)
    assert schema_0006 == {
        **schema_0005,
        "shapes": {
            table: _drop_flag_column(schema_0005["shapes"][table], flag)
            for table, flag in _FLAGS.items()
        },
    }
    # Compare all references from the tables present in 0006. Later migrations
    # may add more tables with foreign keys to account and category.
    models_db = _create_all_db(tmp_path / "models.db", tables=set(rows_0005))
    assert _rebuilt_tables(schema_0006) == _rebuilt_tables(_schema(models_db))
    definitions_0006 = _table_definitions(db_path)
    assert definitions_0006 == {
        table: (
            [c for c in columns if c != _flag_column_ddl(table)],
            constraints,
        )
        for table, (columns, constraints) in definitions_0005.items()
    }
    assert definitions_0006 == _table_definitions(models_db)
    assert _all_rows(db_path) == _without_flags(rows_0005)
    assert {t: _id_allocation(db_path, t) for t in _REBUILT_TABLES} == ids_0005

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            assert _version(conn) == REV_0006
            captured = _assert_migrated_database_is_healthy(conn)
            assert captured["account"] == _ACCOUNT_COLUMNS
            assert captured["category"] == _CATEGORY_COLUMNS
            trigger_sql = "\n".join(
                conn.execute(
                    text("SELECT sql FROM sqlite_master WHERE type = 'trigger'")
                )
                .scalars()
                .all()
            )
            for flag in _FLAGS.values():
                assert flag not in trigger_sql

        factory = build_session_factory(engine)
        with factory() as session:
            _assert_rebuilt_tables_enforce_constraints(session)
            assert _all_rows(db_path) == _without_flags(rows_0005)

            # The ORM and the triggers both work against the rebuilt tables.
            brokerage = session.get(Account, 5)
            assert brokerage is not None and brokerage.name == "Brokerage"
            with ledger_commit(session, actor="user", reason="Rename"):
                checking = session.get(Account, 1)
                assert checking is not None
                checking.name = "Main Checking"
                checking.updated_at = utc_now_iso()
            created = create_category(
                session, CategoryCreateIn(group_id=2, name="Bonus", reason="Add bonus")
            )
            assert created.id == 8
            patches = session.scalars(
                select(LedgerPatch)
                .where(LedgerPatch.commit_id > 2)
                .order_by(LedgerPatch.id)
            ).all()
            assert [(p.commit_id, p.table_name, p.row_pk, p.op) for p in patches] == [
                (3, "account", "1", "update"),
                (4, "category", "8", "insert"),
            ]
            rename, insert = patches
            assert list(json.loads(rename.before_json or "{}")) == _ACCOUNT_COLUMNS
            diff = compute_patch_diff(rename.before_json, rename.after_json)
            assert set(diff) == {"name", "updated_at"}
            assert diff["name"] == {"old": "Checking", "new": "Main Checking"}
            assert list(json.loads(insert.after_json or "{}")) == _CATEGORY_COLUMNS
    finally:
        engine.dispose()
    rows_before_downgrade = _all_rows(db_path)

    # Downgrade: the flags come back NOT NULL with their server defaults in their original
    # position, and the tables match a genuine 0005 database again.
    _downgrade(db_path)
    assert _table_definitions(db_path) == definitions_0005
    assert _schema(db_path) == schema_0005
    restored = _all_rows(db_path)
    assert _without_flags(restored) == rows_before_downgrade
    for table, flag in _FLAGS.items():
        assert {row[flag] for row in restored[table]} == {_FLAG_DEFAULTS[table]}

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            assert _version(conn) == REV_0005
            captured = _assert_migrated_database_is_healthy(conn)
            assert captured["account"] == [
                *_ACCOUNT_COLUMNS[:7],
                _FLAGS["account"],
                *_ACCOUNT_COLUMNS[7:],
            ]
            assert captured["category"] == [
                *_CATEGORY_COLUMNS[:3],
                _FLAGS["category"],
                *_CATEGORY_COLUMNS[3:],
            ]
        with Session(engine) as session:
            _assert_rebuilt_tables_enforce_constraints(session)
            # Downgraded triggers record the restored columns again.
            with ledger_commit(session, actor="test", reason="Legacy flags"):
                session.execute(
                    text("UPDATE account SET include_in_net_worth = 0 WHERE id = 2")
                )
                session.execute(
                    text("UPDATE category SET exclude_from_totals = 1 WHERE id = 2")
                )
            latest = session.scalars(
                select(LedgerPatch).order_by(LedgerPatch.id.desc()).limit(2)
            ).all()
            assert [
                compute_patch_diff(p.before_json, p.after_json)
                for p in reversed(latest)
            ] == [
                {"include_in_net_worth": {"old": 1, "new": 0}},
                {"exclude_from_totals": {"old": 0, "new": 1}},
            ]
    finally:
        engine.dispose()
    rows_before_reupgrade = _all_rows(db_path)

    # Re-upgrade lands on the same 0006 shape with every row intact.
    _upgrade(db_path)
    assert _table_definitions(db_path) == definitions_0006
    assert _schema(db_path) == schema_0006
    assert _all_rows(db_path) == _without_flags(rows_before_reupgrade)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            assert _version(conn) == REV_0006
            _assert_migrated_database_is_healthy(conn)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Atomicity and guards: a failure leaves the starting revision exactly as it was
# ---------------------------------------------------------------------------


def _assert_each_write_failure_rolls_back(
    start: Path, work: Path, run: Callable[[Path], None]
) -> list[str]:
    """Fail `run` at each of its write statements in turn.

    After every failure the database must dump identically to `start`, and a plain retry must
    dump identically to an uninterrupted run.
    """
    _copy_db(start, work)
    with _watch_writes() as writes:
        run(work)
    expected = _dump(work)
    start_dump = _dump(start)
    assert expected != start_dump

    for position, statement in enumerate(writes, start=1):
        _copy_db(start, work)
        with _watch_writes(fail_at=position), pytest.raises(_InjectedFailure):
            run(work)
        assert _dump(work) == start_dump, f"write {position} left changes: {statement}"
        run(work)
        assert _dump(work) == expected, f"retry after write {position} diverged"
    return writes


def test_0006_upgrade_failure_at_any_write_leaves_0005_and_retry_succeeds(
    populated_0005: Path, tmp_path: Path
) -> None:
    writes = _assert_each_write_failure_rolls_back(
        populated_0005, tmp_path / "upgrade.db", _upgrade
    )
    joined = "\n".join(writes)
    for expected in (
        "DROP INDEX uq_category_group_id_name_lower",
        "CREATE TABLE _alembic_tmp_account",
        "INSERT INTO _alembic_tmp_account",
        "DROP TABLE account",
        "ALTER TABLE _alembic_tmp_category RENAME TO category",
        "CREATE INDEX ix_category_group_id ON category (group_id)",
        (
            "CREATE UNIQUE INDEX uq_category_group_id_name_lower ON category "
            "(group_id, LOWER(name))"
        ),
        'CREATE TRIGGER "trg_ledger_upd_category"',
    ):
        assert expected in joined
    assert not [
        w for w in writes if w.startswith(("INSERT INTO ledger_", "UPDATE ledger_"))
    ]
    assert writes[-1].startswith(f"UPDATE alembic_version SET version_num='{REV_0006}'")


def test_0006_downgrade_failure_at_any_write_leaves_0006_and_retry_succeeds(
    populated_0005: Path, tmp_path: Path
) -> None:
    head = tmp_path / "head.db"
    _copy_db(populated_0005, head)
    _upgrade(head)
    writes = _assert_each_write_failure_rolls_back(
        head, tmp_path / "downgrade.db", _downgrade
    )
    joined = "\n".join(writes)
    for expected in (
        "CREATE TABLE _alembic_tmp_account",
        "include_in_net_worth BOOLEAN DEFAULT 1 NOT NULL",
        "exclude_from_totals BOOLEAN DEFAULT 0 NOT NULL",
        "ALTER TABLE _alembic_tmp_account RENAME TO account",
        (
            "CREATE UNIQUE INDEX uq_category_group_id_name_lower ON category "
            "(group_id, LOWER(name))"
        ),
        'CREATE TRIGGER "trg_ledger_ins_account"',
    ):
        assert expected in joined
    assert writes[-1].startswith(f"UPDATE alembic_version SET version_num='{REV_0005}'")


# Every foreign key into or out of a rebuilt table: (table, column, row id, valid value).
_ORPHAN_CASES = [
    ("holding", "account_id", 1, 1),
    ("transaction", "account_id", 1, 1),
    ("transaction", "category_id", 1, 1),
    ("category", "group_id", 2, 1),
]


def test_orphan_cases_cover_every_foreign_key_touching_the_rebuilt_tables(
    populated_0005: Path,
) -> None:
    con = sqlite3.connect(populated_0005)
    try:
        tables = [
            row[0]
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        ]
        foreign_keys = {
            (table, fk[3])
            for table in tables
            for fk in con.execute(f'PRAGMA foreign_key_list("{table}")')
            if table in _REBUILT_TABLES or fk[2] in _REBUILT_TABLES
        }
    finally:
        con.close()
    # account holds no foreign key of its own; only tables referencing it can hold orphans.
    assert not [fk for fk in foreign_keys if fk[0] == "account"]
    assert foreign_keys == {(table, column) for table, column, _, _ in _ORPHAN_CASES}


@pytest.mark.parametrize(
    ("table", "column", "row_id", "valid_value"),
    _ORPHAN_CASES,
    ids=[f"{table}.{column}" for table, column, _, _ in _ORPHAN_CASES],
)
def test_0006_orphan_reference_trips_fk_guard_without_changes_then_upgrades_after_repair(
    populated_0005: Path,
    tmp_path: Path,
    table: str,
    column: str,
    row_id: int,
    valid_value: int,
) -> None:
    db_path = tmp_path / "orphan.db"
    _copy_db(populated_0005, db_path)
    update = text(f'UPDATE "{table}" SET {column} = :value WHERE id = :id')

    # Connections without PRAGMA foreign_keys (sqlite3 CLI, migrations) can leave orphans.
    lax_engine = create_engine(f"sqlite:///{db_path}")
    try:
        with (
            Session(lax_engine) as session,
            ledger_commit(session, actor="test", reason=f"Orphan {table}.{column}"),
        ):
            session.execute(update, {"value": 404, "id": row_id})
    finally:
        lax_engine.dispose()
    orphaned = _dump(db_path)

    with pytest.raises(
        RuntimeError,
        match=rf"Foreign key violations after rebuilding account and category \({table}\)",
    ):
        _upgrade(db_path)
    assert _dump(db_path) == orphaned

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with (
            Session(engine) as session,
            ledger_commit(session, actor="test", reason=f"Repair {table}.{column}"),
        ):
            session.execute(update, {"value": valid_value, "id": row_id})
    finally:
        engine.dispose()

    _upgrade(db_path)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            assert _version(conn) == REV_0006
            _assert_migrated_database_is_healthy(conn)
    finally:
        engine.dispose()


def _enable_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
    dbapi_connection.execute("PRAGMA foreign_keys = ON")


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_0006_refuses_to_rebuild_with_foreign_keys_enforced(
    populated_0005: Path, tmp_path: Path, direction: str
) -> None:
    db_path = tmp_path / f"fk_on_{direction}.db"
    _copy_db(populated_0005, db_path)
    if direction == "downgrade":
        _upgrade(db_path)
    run = _upgrade if direction == "upgrade" else _downgrade
    before = _dump(db_path)

    # Dropping account would otherwise cascade into holding and transaction checks.
    event.listen(Pool, "connect", _enable_foreign_keys)
    try:
        with pytest.raises(RuntimeError, match="requires PRAGMA foreign_keys=OFF"):
            run(db_path)
    finally:
        event.remove(Pool, "connect", _enable_foreign_keys)
    assert _dump(db_path) == before
