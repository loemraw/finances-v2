"""Alembic 0008: add Asset.is_unknown placeholder flag, constraints, and triggers."""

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
from app import models
from app.db import Base, build_engine, build_session_factory
from app.ledger import (
    SYSTEM_TABLES,
    LedgerPatch,
    compute_patch_diff,
    install_ledger_triggers,
    ledger_commit,
    verify_ledger_triggers,
)
from app.models import Asset
from app.schemas import HoldingCreateIn, UnknownAssetEnsureIn
from app.services.accounts import add_holding, ensure_unknown_asset, get_asset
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
REV_0007 = "0007_funds"
REV_0008 = "0008_unknown_asset"
T1 = "2026-11-01T10:00:00Z"
T2 = "2026-11-15T14:30:00Z"
T3 = "2026-12-01T09:15:00Z"

_ASSET_COLUMNS_0007 = ["id", "name", "symbol", "notes", "created_at", "updated_at"]
_ASSET_COLUMNS_0008 = [
    "id",
    "name",
    "symbol",
    "is_unknown",
    "notes",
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
    _migrate(db_path, command.upgrade, REV_0008)


def _downgrade(db_path: Path) -> None:
    _migrate(db_path, command.downgrade, REV_0007)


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
# Snapshots: rows, schema shape, triggers, and DDL comparison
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


def _without_is_unknown(
    rows: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    return {
        table: [
            {
                k: v
                for k, v in row.items()
                if not (table == "asset" and k == "is_unknown")
            }
            for row in table_rows
        ]
        for table, table_rows in rows.items()
    }


def _asset_shape(conn: Connection) -> dict[str, Any]:
    insp = inspect(conn)
    table_sql = conn.execute(
        text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'asset'")
    ).scalar_one()
    return {
        "columns": [
            tuple(r)[1:] for r in conn.exec_driver_sql('PRAGMA table_info("asset")')
        ],
        "autoincrement": "AUTOINCREMENT" in table_sql.upper(),
        "checks": sorted(
            (c["name"], c["sqltext"]) for c in insp.get_check_constraints("asset")
        ),
        "uniques": sorted(
            (u["name"], tuple(u["column_names"]))
            for u in insp.get_unique_constraints("asset")
        ),
        "indexes": sorted(
            (r[0], r[1])
            for r in conn.execute(
                text(
                    "SELECT name, sql FROM sqlite_master "
                    "WHERE type = 'index' AND tbl_name = 'asset' AND sql IS NOT NULL"
                )
            )
        ),
    }


def _referencing_foreign_keys(conn: Connection) -> set[tuple[Any, ...]]:
    refs: set[tuple[Any, ...]] = set()
    for table in inspect(conn).get_table_names():
        for fk in conn.exec_driver_sql(f'PRAGMA foreign_key_list("{table}")'):
            if fk[2] == "asset":
                refs.add((table, *tuple(fk)[2:]))
    return refs


def _table_definition(
    db_path: Path, table: str = "asset"
) -> tuple[list[str], set[str]]:
    con = sqlite3.connect(db_path)
    try:
        sql = con.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()[0]
    finally:
        con.close()
    body = sql[sql.index("(") + 1 : sql.rindex(")")]
    items = [line.strip().rstrip(",") for line in body.splitlines() if line.strip()]
    table_level = ("CONSTRAINT ", "PRIMARY KEY ")
    return (
        [item for item in items if not item.startswith(table_level)],
        {item for item in items if item.startswith(table_level)},
    )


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
    assert not [
        t
        for t in tables
        if t.startswith(("_alembic_tmp_", "_rebuild_")) or t == "sqlite_sequence"
    ]
    assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
    assert verify_ledger_triggers(conn) == []
    assert (
        conn.execute(
            text("SELECT COUNT(*) FROM asset WHERE rowid IS NOT id")
        ).scalar_one()
        == 0
    )
    return _assert_triggers_capture_every_column(conn)


# ---------------------------------------------------------------------------
# Fixture: a genuine 0007 database with references across all 4 FK tables
# ---------------------------------------------------------------------------


def _bootstrap_0007(db_path: Path) -> None:
    """Create a genuine 0007 schema database starting from 0001 and running 0002..0007."""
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
    _migrate(db_path, command.upgrade, REV_0007)


def _build_populated_0007(db_path: Path) -> None:
    _bootstrap_0007(db_path)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        factory = build_session_factory(engine)
        with factory() as session:
            with ledger_commit(session, actor="seed", reason="Populate 0007"):
                # Non-contiguous IDs (gap at 3, 4) prove rebuild preserves exact row IDs.
                _insert_rows(
                    session,
                    "asset",
                    [
                        {
                            "id": 1,
                            "name": "US Dollar",
                            "symbol": "USD",
                            "notes": "Base",
                        },
                        {
                            "id": 2,
                            "name": "Vanguard Total Stock Market ETF",
                            "symbol": "VTI",
                            "notes": None,
                        },
                        {
                            "id": 5,
                            "name": "123 Main St",
                            "symbol": None,
                            "notes": "Home",
                        },
                    ],
                    created_at=T1,
                    updated_at=T1,
                )
                _insert_rows(
                    session,
                    "account",
                    [
                        {"id": 1, "name": "Checking"},
                        {"id": 2, "name": "Brokerage"},
                    ],
                    created_at=T1,
                    updated_at=T1,
                )
                _insert_rows(
                    session,
                    "asset_rate",
                    [
                        {"id": 1, "asset_id": 2, "quote_asset_id": 1, "rate": "295"},
                        {"id": 2, "asset_id": 5, "quote_asset_id": 1, "rate": "500000"},
                    ],
                    as_of=T1,
                    created_at=T1,
                )
                _insert_rows(
                    session,
                    "holding",
                    [
                        {"id": 1, "account_id": 1, "asset_id": 1, "quantity": "1000"},
                        {"id": 2, "account_id": 2, "asset_id": 2, "quantity": "10.5"},
                        {"id": 3, "account_id": 2, "asset_id": 5, "quantity": "1"},
                    ],
                    as_of=T1,
                    created_at=T1,
                    updated_at=T1,
                )
                _insert_rows(
                    session,
                    "holding_snapshot",
                    [
                        {"id": 1, "holding_id": 1, "quantity": "1000"},
                        {"id": 2, "holding_id": 2, "quantity": "10.5"},
                        {"id": 3, "holding_id": 3, "quantity": "1"},
                    ],
                    as_of=T1,
                    created_at=T1,
                )
                _insert_rows(
                    session,
                    "transaction",
                    [
                        {"id": 1, "account_id": 1, "asset_id": 1, "amount": "-50"},
                        {"id": 2, "account_id": 2, "asset_id": 2, "amount": "1"},
                    ],
                    date="2026-11-05",
                    created_at=T1,
                    updated_at=T1,
                )
                _insert_rows(
                    session,
                    "fund",
                    [
                        {"id": 1, "name": "Reserve"},
                        {"id": 2, "name": "Growth"},
                    ],
                    created_at=T1,
                    updated_at=T1,
                )
                _insert_rows(
                    session,
                    "allocation_pool",
                    [{"id": 1, "name": "Hub"}],
                    created_at=T1,
                    updated_at=T1,
                )
                _insert_rows(
                    session,
                    "allocation_edge",
                    [
                        {
                            "id": 1,
                            "source_account_id": 1,
                            "source_pool_id": None,
                            "target_fund_id": 1,
                            "target_pool_id": None,
                            "rule_kind": "asset",
                            "asset_id": 1,
                            "quantity": None,
                            "priority": None,
                        },
                        {
                            "id": 2,
                            "source_account_id": 2,
                            "source_pool_id": None,
                            "target_fund_id": 2,
                            "target_pool_id": None,
                            "rule_kind": "fixed",
                            "asset_id": 2,
                            "quantity": "5",
                            "priority": 1,
                        },
                        {
                            "id": 3,
                            "source_account_id": 2,
                            "source_pool_id": None,
                            "target_fund_id": None,
                            "target_pool_id": 1,
                            "rule_kind": "remainder",
                            "asset_id": None,
                            "quantity": None,
                            "priority": None,
                        },
                    ],
                    created_at=T1,
                    updated_at=T1,
                )

            with ledger_commit(session, actor="user", reason="Update asset note"):
                session.execute(
                    text(
                        "UPDATE asset SET notes = 'Primary home', updated_at = :t WHERE id = 5"
                    ),
                    {"t": T2},
                )
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def populated_0007(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db_path = tmp_path_factory.mktemp("migration_0008") / "populated_0007.db"
    _build_populated_0007(db_path)
    return db_path


def _create_all_db(db_path: Path) -> Path:
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            install_ledger_triggers(conn, Base.metadata)
    finally:
        engine.dispose()
    return db_path


def test_fixture_is_a_genuine_0007_database(populated_0007: Path) -> None:
    engine = build_engine(f"sqlite:///{populated_0007}")
    try:
        with engine.connect() as conn:
            assert _version(conn) == REV_0007
            shape = _asset_shape(conn)
            assert [c[0] for c in shape["columns"]] == _ASSET_COLUMNS_0007
            assert shape["checks"] == []
            assert shape["indexes"] == []
            assert len(_rows(conn, "asset")) == 3
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Idempotence: tables already in target shape are left alone
# ---------------------------------------------------------------------------


def test_fresh_database_already_in_0008_shape_is_left_alone(tmp_path: Path) -> None:
    migrated = tmp_path / "fresh_alembic.db"
    with _watch_writes() as writes:
        _upgrade(migrated)
    created = _create_all_db(tmp_path / "fresh_create_all.db")

    assert not [w for w in writes if "_rebuild_asset" in w]
    assert _table_definition(migrated) == _table_definition(created)

    m_engine = build_engine(f"sqlite:///{migrated}")
    c_engine = build_engine(f"sqlite:///{created}")
    try:
        with m_engine.connect() as m_conn, c_engine.connect() as c_conn:
            assert _version(m_conn) == REV_0008
            assert _asset_shape(m_conn) == _asset_shape(c_conn)
            assert _referencing_foreign_keys(m_conn) == _referencing_foreign_keys(
                c_conn
            )
            captured = _assert_migrated_database_is_healthy(m_conn)
            assert captured["asset"] == _ASSET_COLUMNS_0008
            assert set(captured) == set(Base.metadata.tables) - SYSTEM_TABLES
            assert m_conn.execute(text("SELECT COUNT(*) FROM asset")).scalar() == 0
            assert (
                m_conn.execute(text("SELECT COUNT(*) FROM ledger_commit")).scalar() == 0
            )
    finally:
        m_engine.dispose()
        c_engine.dispose()


def test_0008_downgrade_leaves_asset_without_is_unknown_alone(
    populated_0007: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "stamped.db"
    _copy_db(populated_0007, db_path)
    con = sqlite3.connect(db_path)
    try:
        with con:
            con.execute("UPDATE alembic_version SET version_num = ?", (REV_0008,))
    finally:
        con.close()
    before = _dump(db_path)

    with _watch_writes() as writes:
        _downgrade(db_path)

    assert writes
    assert all(
        re.match(r"(DROP|CREATE) TRIGGER ", w) or w.startswith("UPDATE alembic_version")
        for w in writes
    )
    assert _dump(db_path) == [line.replace(REV_0008, REV_0007) for line in before]


# ---------------------------------------------------------------------------
# Populated 0007 -> 0008 -> 0007 -> 0008 roundtrip
# ---------------------------------------------------------------------------


def _id_allocation(db_path: Path) -> list[int]:
    probe = db_path.with_name(f"{db_path.stem}_ids.db")
    _copy_db(db_path, probe)
    engine = build_engine(f"sqlite:///{probe}")
    try:
        with Session(engine) as session:
            ids: list[int] = []
            with ledger_commit(session, actor="test", reason="Probe ids"):
                ids.append(
                    session.execute(
                        text(
                            "INSERT INTO asset (name, created_at, updated_at) "
                            "VALUES ('Probe', :t, :t) RETURNING id"
                        ),
                        {"t": T3},
                    ).scalar_one()
                )
                session.execute(
                    text("DELETE FROM asset WHERE id = :id"), {"id": ids[0]}
                )
                ids.append(
                    session.execute(
                        text(
                            "INSERT INTO asset (name, created_at, updated_at) "
                            "VALUES ('Probe', :t, :t) RETURNING id"
                        ),
                        {"t": T3},
                    ).scalar_one()
                )
            return ids
    finally:
        engine.dispose()


@pytest.mark.filterwarnings("error::sqlalchemy.exc.SAWarning")
def test_0008_roundtrip_preserves_rows_schema_and_history(
    populated_0007: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "roundtrip.db"
    _copy_db(populated_0007, db_path)
    def_0007 = _table_definition(db_path)
    rows_0007 = _all_rows(db_path)
    ids_0007 = _id_allocation(db_path)
    assert ids_0007 == [6, 6]

    with build_engine(f"sqlite:///{db_path}").connect() as conn:
        shape_0007 = _asset_shape(conn)
        refs_0007 = _referencing_foreign_keys(conn)

    # Upgrade 0007 -> 0008: adds is_unknown=0, check constraint, and partial unique index.
    _upgrade(db_path)
    models_db = _create_all_db(tmp_path / "models.db")
    assert _table_definition(db_path) == _table_definition(models_db)
    assert _id_allocation(db_path) == ids_0007

    rows_0008 = _all_rows(db_path)
    assert _without_is_unknown(rows_0008) == rows_0007
    assert [(r["id"], r["is_unknown"]) for r in rows_0008["asset"]] == [
        (1, 0),
        (2, 0),
        (5, 0),
    ]
    assert len(rows_0008["ledger_commit"]) == len(rows_0007["ledger_commit"])
    assert len(rows_0008["ledger_patch"]) == len(rows_0007["ledger_patch"])

    engine = build_engine(f"sqlite:///{db_path}")
    m_engine = build_engine(f"sqlite:///{models_db}")
    try:
        with engine.connect() as conn, m_engine.connect() as m_conn:
            assert _version(conn) == REV_0008
            assert _asset_shape(conn) == _asset_shape(m_conn)
            assert _referencing_foreign_keys(conn) == refs_0007
            captured = _assert_migrated_database_is_healthy(conn)
            assert captured["asset"] == _ASSET_COLUMNS_0008

        factory = build_session_factory(engine)
        with factory() as session:
            # Untracked write rejected.
            with pytest.raises(
                IntegrityError, match="requires an active ledger_commit"
            ):
                session.execute(text("UPDATE asset SET notes = 'bad' WHERE id = 1"))
            session.rollback()

            # Check constraint rejects is_unknown=1 with non-null symbol.
            with (
                pytest.raises(IntegrityError, match="ck_asset_unknown_no_symbol"),
                ledger_commit(session, actor="test", reason="Bad unknown with symbol"),
            ):
                session.execute(
                    text(
                        "INSERT INTO asset (name, symbol, is_unknown, created_at, updated_at) "
                        "VALUES ('Bad', 'UNK', 1, :t, :t)"
                    ),
                    {"t": T3},
                )

            # Duplicate non-null symbol and FK protection still hold.
            for stmt, match in (
                (
                    (
                        "INSERT INTO asset (name, symbol, created_at, updated_at) "
                        "VALUES ('Dup USD', 'USD', :t, :t)"
                    ),
                    "UNIQUE constraint failed: asset.symbol",
                ),
                ("DELETE FROM asset WHERE id = 1", "FOREIGN KEY constraint failed"),
            ):
                with (
                    pytest.raises(IntegrityError, match=match),
                    ledger_commit(session, actor="test", reason="Rejected write"),
                ):
                    session.execute(text(stmt), {"t": T3})

            # Ensure unknown asset via service works and records is_unknown in ledger_patch.
            unknown, created = ensure_unknown_asset(
                session, UnknownAssetEnsureIn(reason="Create unknown placeholder")
            )
            assert created is True
            assert unknown.id == 6
            assert unknown.is_unknown is True
            assert unknown.symbol is None
            assert get_asset(session, unknown.id).is_unknown is True

            # Second is_unknown=1 row rejected by partial unique index uq_asset_single_unknown.
            with (
                pytest.raises(
                    IntegrityError, match="UNIQUE constraint failed: asset.is_unknown"
                ),
                ledger_commit(session, actor="test", reason="Second unknown"),
            ):
                session.add(
                    Asset(
                        name="Second Unknown",
                        symbol=None,
                        is_unknown=True,
                        created_at=T3,
                        updated_at=T3,
                    )
                )

            # Multiple normal NULL-symbol assets still allowed.
            with ledger_commit(
                session, actor="test", reason="Normal null symbol asset"
            ):
                extra = Asset(
                    name="456 Oak Ave",
                    symbol=None,
                    is_unknown=False,
                    created_at=T3,
                    updated_at=T3,
                )
                session.add(extra)
                session.flush()
                extra_id = extra.id
            assert extra_id == 7

            # Attach a holding referencing the unknown asset before downgrading.
            add_holding(
                session,
                1,
                HoldingCreateIn(
                    asset_id=unknown.id,
                    quantity="42",
                    as_of=T3,
                    reason="Hold unknown asset",
                ),
            )

            latest_asset_patch = session.scalars(
                select(LedgerPatch)
                .where(
                    LedgerPatch.table_name == "asset",
                    LedgerPatch.row_pk == str(unknown.id),
                )
                .order_by(LedgerPatch.id.desc())
                .limit(1)
            ).one()
            after_json = json.loads(latest_asset_patch.after_json or "{}")
            assert list(after_json) == _ASSET_COLUMNS_0008
            assert after_json["is_unknown"] == 1
    finally:
        engine.dispose()
        m_engine.dispose()

    rows_before_downgrade = _all_rows(db_path)

    # Downgrade 0008 -> 0007: drops column, check, and partial index while preserving every row.
    _downgrade(db_path)
    assert _table_definition(db_path) == def_0007
    assert _all_rows(db_path) == _without_is_unknown(rows_before_downgrade)

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            assert _version(conn) == REV_0007
            assert _asset_shape(conn) == shape_0007
            assert _referencing_foreign_keys(conn) == refs_0007
            captured = _assert_migrated_database_is_healthy(conn)
            assert captured["asset"] == _ASSET_COLUMNS_0007
            trigger_sql = "\n".join(
                conn.execute(
                    text("SELECT sql FROM sqlite_master WHERE type = 'trigger'")
                )
                .scalars()
                .all()
            )
            assert "is_unknown" not in trigger_sql

        with Session(engine) as session:
            with ledger_commit(session, actor="test", reason="Post-downgrade edit"):
                session.execute(
                    text("UPDATE asset SET notes = 'Updated on 0007' WHERE id = 6")
                )
            patch = session.scalars(
                select(LedgerPatch).order_by(LedgerPatch.id.desc()).limit(1)
            ).one()
            assert list(json.loads(patch.after_json or "{}")) == _ASSET_COLUMNS_0007
            assert compute_patch_diff(patch.before_json, patch.after_json) == {
                "notes": {"old": None, "new": "Updated on 0007"}
            }
    finally:
        engine.dispose()

    rows_before_reupgrade = _all_rows(db_path)

    # Re-upgrade 0007 -> 0008 lands back on exact 0008 shape with every row intact.
    _upgrade(db_path)
    assert _table_definition(db_path) == _table_definition(models_db)
    assert _without_is_unknown(_all_rows(db_path)) == rows_before_reupgrade
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            assert _version(conn) == REV_0008
            _assert_migrated_database_is_healthy(conn)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Atomicity and guards: a failure at any write leaves starting revision intact
# ---------------------------------------------------------------------------


def _assert_each_write_failure_rolls_back(
    start: Path, work: Path, run: Callable[[Path], None]
) -> list[str]:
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


def test_0008_upgrade_failure_at_any_write_leaves_0007_and_retry_succeeds(
    populated_0007: Path, tmp_path: Path
) -> None:
    writes = _assert_each_write_failure_rolls_back(
        populated_0007, tmp_path / "upgrade.db", _upgrade
    )
    joined = "\n".join(writes)
    for expected in (
        "CREATE TABLE _rebuild_asset",
        "is_unknown BOOLEAN DEFAULT 0 NOT NULL",
        "ck_asset_unknown_no_symbol",
        "INSERT INTO _rebuild_asset",
        "DROP TABLE asset",
        "ALTER TABLE _rebuild_asset RENAME TO asset",
        "CREATE UNIQUE INDEX uq_asset_single_unknown ON asset (is_unknown) WHERE is_unknown = 1",
        'CREATE TRIGGER "trg_ledger_upd_asset"',
    ):
        assert expected in joined
    assert not [
        w for w in writes if w.startswith(("INSERT INTO ledger_", "UPDATE ledger_"))
    ]
    assert writes[-1].startswith(f"UPDATE alembic_version SET version_num='{REV_0008}'")


def test_0008_downgrade_failure_at_any_write_leaves_0008_and_retry_succeeds(
    populated_0007: Path, tmp_path: Path
) -> None:
    head = tmp_path / "head.db"
    _copy_db(populated_0007, head)
    _upgrade(head)
    writes = _assert_each_write_failure_rolls_back(
        head, tmp_path / "downgrade.db", _downgrade
    )
    joined = "\n".join(writes)
    for expected in (
        "CREATE TABLE _rebuild_asset",
        "INSERT INTO _rebuild_asset",
        "DROP TABLE asset",
        "ALTER TABLE _rebuild_asset RENAME TO asset",
        'CREATE TRIGGER "trg_ledger_ins_asset"',
    ):
        assert expected in joined
    assert "uq_asset_single_unknown" not in joined
    assert writes[-1].startswith(f"UPDATE alembic_version SET version_num='{REV_0007}'")


# Every foreign key touching asset: (table, column, row id, valid value).
_ORPHAN_CASES = [
    ("asset_rate", "asset_id", 1, 2),
    ("asset_rate", "quote_asset_id", 1, 1),
    ("holding", "asset_id", 1, 1),
    ("transaction", "asset_id", 1, 1),
    ("allocation_edge", "asset_id", 1, 1),
]


def test_orphan_cases_cover_every_foreign_key_touching_asset(
    populated_0007: Path,
) -> None:
    con = sqlite3.connect(populated_0007)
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
            if table == "asset" or fk[2] == "asset"
        }
    finally:
        con.close()
    assert not [fk for fk in foreign_keys if fk[0] == "asset"]
    assert foreign_keys == {(table, column) for table, column, _, _ in _ORPHAN_CASES}


@pytest.mark.parametrize(
    ("table", "column", "row_id", "valid_value"),
    _ORPHAN_CASES,
    ids=[f"{table}.{column}" for table, column, _, _ in _ORPHAN_CASES],
)
def test_0008_orphan_reference_trips_fk_guard_without_changes_then_upgrades_after_repair(
    populated_0007: Path,
    tmp_path: Path,
    table: str,
    column: str,
    row_id: int,
    valid_value: int,
) -> None:
    db_path = tmp_path / "orphan.db"
    _copy_db(populated_0007, db_path)
    update = text(f'UPDATE "{table}" SET {column} = :value WHERE id = :id')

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
        match=rf"Foreign key violations after rebuilding asset \({table}\)",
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
            assert _version(conn) == REV_0008
            _assert_migrated_database_is_healthy(conn)
    finally:
        engine.dispose()


def _enable_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
    dbapi_connection.execute("PRAGMA foreign_keys = ON")


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_0008_refuses_to_rebuild_with_foreign_keys_enforced(
    populated_0007: Path, tmp_path: Path, direction: str
) -> None:
    db_path = tmp_path / f"fk_on_{direction}.db"
    _copy_db(populated_0007, db_path)
    if direction == "downgrade":
        _upgrade(db_path)
    run = _upgrade if direction == "upgrade" else _downgrade
    before = _dump(db_path)

    event.listen(Pool, "connect", _enable_foreign_keys)
    try:
        with pytest.raises(RuntimeError, match="requires PRAGMA foreign_keys=OFF"):
            run(db_path)
    finally:
        event.remove(Pool, "connect", _enable_foreign_keys)
    assert _dump(db_path) == before
