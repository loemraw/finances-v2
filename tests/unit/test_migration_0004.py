"""Alembic 0004: asset_rate history, quantity-only holding tables, and revision atomicity."""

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
    LedgerCommit,
    LedgerPatch,
    install_ledger_triggers,
    ledger_commit,
    verify_ledger_triggers,
)
from app.models import AppSetting, AssetRate
from sqlalchemy import (
    Connection,
    Engine,
    MetaData,
    create_engine,
    event,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

_ = models.__all__

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent / "backend"
REV_0003 = "0003_transactions_categories_tags"
REV_0004 = "0004_asset_rates_and_base_asset"
NOW = "2026-12-01T12:00:00Z"

_HOLDING_COLUMNS = (
    "id, account_id, asset_id, source, quantity, as_of, notes, created_at, updated_at"
)
_SNAPSHOT_COLUMNS = "id, holding_id, quantity, as_of, source, note, created_at"
_ASSET_RATE_COLUMNS = (
    "id, asset_id, quote_asset_id, rate, as_of, source, note, created_at"
)
_WRITE_VERBS = frozenset({"CREATE", "DROP", "ALTER", "INSERT", "UPDATE", "DELETE"})


def _columns(spec: str) -> list[str]:
    return [c.strip() for c in spec.split(",")]


# ---------------------------------------------------------------------------
# Helpers: in-process Alembic, database copies, dumps, and write interception
# ---------------------------------------------------------------------------


def _migrate(db_path: Path, step: Callable[[Config, str], None], revision: str) -> None:
    """Run an Alembic command in-process so engine events can observe its statements."""
    cfg = Config()
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    step(cfg, revision)


def _upgrade(db_path: Path) -> None:
    _migrate(db_path, command.upgrade, REV_0004)


def _upgrade_head(db_path: Path) -> None:
    _migrate(db_path, command.upgrade, "head")


def _downgrade(db_path: Path) -> None:
    _migrate(db_path, command.downgrade, REV_0003)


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
    """Full SQL dump: schema, rows, indexes, and triggers, including alembic_version."""
    con = sqlite3.connect(db_path)
    try:
        return list(con.iterdump())
    finally:
        con.close()


class _InjectedFailure(Exception):
    pass


@contextmanager
def _watch_writes(fail_at: int | None = None) -> Iterator[list[str]]:
    """Record write statements on every engine; raise instead of running write `fail_at`."""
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
    rows: list[dict[str, Any]] | list[tuple[Any, ...]],
    *,
    columns: tuple[str, ...] | None = None,
    **shared: Any,
) -> None:
    """Raw INSERT so legacy columns the current ORM models lack can be populated."""
    dict_rows = [
        {**shared, **(dict(zip(columns, row, strict=True)) if columns else row)}
        for row in rows
    ]
    names = list(dict_rows[0])
    session.execute(
        text(
            f'INSERT INTO "{table}" ({", ".join(names)}) '
            f"VALUES ({', '.join(':' + n for n in names)})"
        ),
        dict_rows,
    )


def _holding_and_snapshot_rows(conn: Connection | Session) -> tuple[list[Any], ...]:
    holdings = conn.execute(text(f"SELECT {_HOLDING_COLUMNS} FROM holding ORDER BY id"))
    snapshots = conn.execute(
        text(f"SELECT {_SNAPSHOT_COLUMNS} FROM holding_snapshot ORDER BY id")
    )
    return [tuple(r) for r in holdings], [tuple(r) for r in snapshots]


def _latest_patch_after(session: Session, table_name: str) -> dict[str, Any]:
    after_json = session.scalars(
        select(LedgerPatch.after_json)
        .where(LedgerPatch.table_name == table_name)
        .order_by(LedgerPatch.id.desc())
        .limit(1)
    ).one()
    assert after_json is not None
    parsed: dict[str, Any] = json.loads(after_json)
    return parsed


# ---------------------------------------------------------------------------
# Schema assertions shared by fresh and migrated databases
# ---------------------------------------------------------------------------


def _index_shapes(conn: Connection, table: str) -> set[tuple[str, tuple[str, ...]]]:
    return {
        (i["name"], tuple(i["column_names"])) for i in inspect(conn).get_indexes(table)
    }


def _assert_head_schema(conn: Connection) -> None:
    insp = inspect(conn)
    assert [c["name"] for c in insp.get_columns("holding")] == _columns(
        _HOLDING_COLUMNS
    )
    assert [c["name"] for c in insp.get_columns("holding_snapshot")] == _columns(
        _SNAPSHOT_COLUMNS
    )
    assert [c["name"] for c in insp.get_columns("asset_rate")] == _columns(
        _ASSET_RATE_COLUMNS
    )
    assert insp.get_check_constraints("holding") == []
    assert insp.get_check_constraints("holding_snapshot") == []
    assert {
        (fk["name"], fk["referred_table"], tuple(fk["constrained_columns"]))
        for fk in insp.get_foreign_keys("holding")
    } == {
        ("fk_holding_account_id", "account", ("account_id",)),
        ("fk_holding_asset_id", "asset", ("asset_id",)),
    }
    assert [
        (fk["name"], fk["referred_table"])
        for fk in insp.get_foreign_keys("holding_snapshot")
    ] == [("fk_holding_snapshot_holding_id", "holding")]
    assert {
        (fk["name"], fk["referred_table"], tuple(fk["constrained_columns"]))
        for fk in insp.get_foreign_keys("asset_rate")
    } == {
        ("fk_asset_rate_asset_id", "asset", ("asset_id",)),
        ("fk_asset_rate_quote_asset_id", "asset", ("quote_asset_id",)),
    }
    assert [
        (uc["name"], uc["column_names"])
        for uc in insp.get_unique_constraints("holding")
    ] == [("uq_holding_account_asset", ["account_id", "asset_id"])]
    assert _index_shapes(conn, "holding") == {
        ("ix_holding_account_id", ("account_id",)),
        ("ix_holding_asset_id", ("asset_id",)),
    }
    assert _index_shapes(conn, "holding_snapshot") == {
        ("ix_holding_snapshot_as_of", ("as_of",)),
        ("ix_holding_snapshot_holding_as_of_id", ("holding_id", "as_of", "id")),
    }
    assert _index_shapes(conn, "asset_rate") == {
        (
            "ix_asset_rate_asset_quote_as_of_id",
            ("asset_id", "quote_asset_id", "as_of", "id"),
        ),
        ("ix_asset_rate_quote_asset_id", ("quote_asset_id",)),
        ("ix_asset_rate_as_of", ("as_of",)),
    }
    assert [c["name"] for c in insp.get_check_constraints("asset_rate")] == [
        "ck_asset_rate_distinct_assets"
    ]
    assert not [t for t in insp.get_table_names() if t.startswith("_rebuild_")]
    assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
    assert verify_ledger_triggers(conn) == []


_SNAPSHOT_PAIR_RE = re.compile(r"'(\w+)', (?:CASE WHEN )?(NEW|OLD)\.\"(\w+)\"")
_DIFF_RE = re.compile(r'OLD\."(\w+)" IS NOT NEW\."(\w+)"')


def _snapshot_pairs(sql: str) -> list[tuple[str, str]]:
    """(row prefix, column) for each json_object entry; each key must name its own column."""
    pairs: list[tuple[str, str]] = []
    for key, prefix, column in _SNAPSHOT_PAIR_RE.findall(sql):
        assert key == column, sql
        pairs.append((prefix, column))
    return pairs


def _assert_triggers_capture_every_column(conn: Connection) -> dict[str, list[str]]:
    """Every ledgered table's AFTER triggers snapshot and diff exactly its current columns."""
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


# ---------------------------------------------------------------------------
# Fixtures: a genuine, populated 0003 database and its head upgrade
# ---------------------------------------------------------------------------


def _build_populated_0003(db_path: Path) -> None:
    db_url = f"sqlite:///{db_path}"
    # Genuine 0003 shape: 0002 creates holding tables with valuation columns + CHECKs.
    engine = build_engine(db_url)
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
    _migrate(db_path, command.upgrade, REV_0003)

    engine = build_engine(db_url)
    try:
        with engine.begin() as conn:
            # Old code generated holding triggers from models that still had the valuation pair.
            legacy = MetaData()
            legacy.reflect(conn, only=["holding", "holding_snapshot"])
            install_ledger_triggers(conn, legacy)
            assert (
                "market_value_cents"
                in conn.execute(
                    text(
                        "SELECT sql FROM sqlite_master WHERE name = 'trg_ledger_upd_holding'"
                    )
                ).scalar_one()
            )

        factory = build_session_factory(engine)
        with factory() as session:
            with ledger_commit(session, actor="test", reason="Populate 0003"):
                _insert_rows(
                    session, "app_setting", [{"key": "currency", "value": "USD"}]
                )
                _insert_rows(
                    session,
                    "asset",
                    [
                        {"id": 1, "name": "US Dollar", "symbol": "USD"},
                        {"id": 2, "name": "VTI", "symbol": "VTI"},
                        {"id": 3, "name": "House", "symbol": None},
                    ],
                    created_at=NOW,
                    updated_at=NOW,
                )
                _insert_rows(
                    session,
                    "account",
                    [{"id": 1, "name": "Checking"}, {"id": 2, "name": "Brokerage"}],
                    created_at=NOW,
                    updated_at=NOW,
                )
                _insert_rows(
                    session,
                    "holding",
                    [
                        (1, 1, 1, "100", 10000, "USD", NOW, "Cash"),
                        (2, 2, 2, "10.5", 300000, "USD", NOW, None),
                        (5, 2, 3, "0", None, None, None, None),
                    ],
                    columns=(
                        "id",
                        "account_id",
                        "asset_id",
                        "quantity",
                        "market_value_cents",
                        "valuation_currency",
                        "as_of",
                        "notes",
                    ),
                    created_at=NOW,
                    updated_at=NOW,
                )
                _insert_rows(
                    session,
                    "holding_snapshot",
                    [
                        (1, 1, "50", 5000, "USD", "2026-11-01T12:00:00Z", "Nov"),
                        (2, 1, "100", 10000, "USD", NOW, None),
                        (3, 2, "9", None, None, "2026-11-01T12:00:00Z", None),
                        (4, 2, "10.5", 300000, "USD", NOW, "Dec"),
                        (7, 2, "1", 1, "EUR", "2026-10-01T12:00:00Z", None),
                    ],
                    columns=(
                        "id",
                        "holding_id",
                        "quantity",
                        "market_value_cents",
                        "valuation_currency",
                        "as_of",
                        "note",
                    ),
                    created_at=NOW,
                )
                _insert_rows(
                    session,
                    "transaction",
                    [{"account_id": 1, "date": "2026-12-01", "amount_cents": -500}],
                    created_at=NOW,
                    updated_at=NOW,
                )
            with ledger_commit(session, actor="test", reason="Drop a snapshot"):
                session.execute(text("DELETE FROM holding_snapshot WHERE id = 3"))
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def populated_0003(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db_path = tmp_path_factory.mktemp("migration_0004") / "populated_0003.db"
    _build_populated_0003(db_path)
    return db_path


def _rows_and_commit_count(db_path: Path) -> tuple[tuple[list[Any], ...], int | None]:
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            commits = conn.scalar(select(func.count(LedgerCommit.id)))
            return _holding_and_snapshot_rows(conn), commits
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Fresh databases: create_all and a fresh Alembic upgrade both build the head shape
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("builder", ["create_all", "alembic"])
def test_fresh_database_has_head_schema_and_full_trigger_capture(
    tmp_path: Path, builder: str
) -> None:
    db_path = tmp_path / f"fresh_{builder}.db"
    if builder == "alembic":
        _upgrade_head(db_path)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        if builder == "create_all":
            with engine.begin() as conn:
                Base.metadata.create_all(conn)
                install_ledger_triggers(conn, Base.metadata)
        with engine.connect() as conn:
            _assert_head_schema(conn)
            captured = _assert_triggers_capture_every_column(conn)
        assert set(captured) == set(Base.metadata.tables) - SYSTEM_TABLES
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Populated 0003 -> head -> 0003 -> head
# ---------------------------------------------------------------------------


def test_0004_upgrades_populated_0003_and_downgrades(
    populated_0003: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "roundtrip.db"
    _copy_db(populated_0003, db_path)
    before_rows, commits_before = _rows_and_commit_count(db_path)

    _upgrade(db_path)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            _assert_head_schema(conn)
            _assert_triggers_capture_every_column(conn)
        factory = build_session_factory(engine)
        with factory() as session:
            assert _holding_and_snapshot_rows(session) == before_rows
            # Schema migration writes no ledger history; legacy settings are left untouched.
            assert session.scalar(select(func.count(LedgerCommit.id))) == commits_before
            assert session.get(AppSetting, "currency") is not None

            with pytest.raises(
                IntegrityError, match="requires an active ledger_commit"
            ):
                session.execute(text("UPDATE holding SET quantity = '1'"))
            session.rollback()
            with (
                pytest.raises(IntegrityError, match="uq_holding_account_asset|UNIQUE"),
                ledger_commit(session, actor="test", reason="Duplicate holding"),
            ):
                session.execute(
                    text(
                        "INSERT INTO holding (account_id, asset_id, quantity, created_at, "
                        f"updated_at) VALUES (1, 1, '1', '{NOW}', '{NOW}')"
                    )
                )
            with ledger_commit(session, actor="test", reason="Post-0004 writes"):
                session.execute(
                    text("UPDATE holding SET quantity = '101' WHERE id = 1")
                )
                session.execute(
                    text("UPDATE holding_snapshot SET note = 'Edited' WHERE id = 1")
                )
                session.add(
                    AssetRate(
                        asset_id=2,
                        quote_asset_id=1,
                        rate="295",
                        as_of=NOW,
                        created_at=NOW,
                    )
                )
            assert set(_latest_patch_after(session, "holding")) == set(
                _columns(_HOLDING_COLUMNS)
            )
            snapshot_patch = _latest_patch_after(session, "holding_snapshot")
            assert set(snapshot_patch) == set(_columns(_SNAPSHOT_COLUMNS))
            assert snapshot_patch["note"] == "Edited"
            assert _latest_patch_after(session, "asset_rate")["rate"] == "295"
            with ledger_commit(session, actor="test", reason="Restore rows"):
                session.execute(
                    text("UPDATE holding SET quantity = '100' WHERE id = 1")
                )
                session.execute(
                    text("UPDATE holding_snapshot SET note = 'Nov' WHERE id = 1")
                )
    finally:
        engine.dispose()

    _downgrade(db_path)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            insp = inspect(conn)
            assert "asset_rate" not in insp.get_table_names()
            holding_cols = [c["name"] for c in insp.get_columns("holding")]
            assert holding_cols[5:7] == ["market_value_cents", "valuation_currency"]
            assert {c["name"] for c in insp.get_check_constraints("holding")} == {
                "ck_holding_valuation_pair"
            }
            assert {
                c["name"] for c in insp.get_check_constraints("holding_snapshot")
            } == {"ck_holding_snapshot_valuation_pair"}
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
            assert verify_ledger_triggers(conn) == []
            captured = _assert_triggers_capture_every_column(conn)
            assert captured["holding_snapshot"][3:5] == [
                "market_value_cents",
                "valuation_currency",
            ]
            assert (
                conn.execute(
                    text(
                        "SELECT COUNT(*) FROM holding WHERE market_value_cents IS NOT NULL"
                    )
                ).scalar_one()
                == 0
            )
        factory = build_session_factory(engine)
        with factory() as session:
            assert _holding_and_snapshot_rows(session) == before_rows
            # Downgraded triggers capture the restored valuation columns again.
            with ledger_commit(session, actor="test", reason="Legacy valuation"):
                session.execute(
                    text(
                        "UPDATE holding SET market_value_cents = 10000, "
                        "valuation_currency = 'USD' WHERE id = 1"
                    )
                )
            assert (
                _latest_patch_after(session, "holding")["market_value_cents"] == 10000
            )
            with (
                pytest.raises(
                    IntegrityError, match="ck_holding_snapshot_valuation_pair"
                ),
                ledger_commit(session, actor="test", reason="Half valuation"),
            ):
                session.execute(
                    text(
                        "INSERT INTO holding_snapshot (holding_id, quantity, "
                        "valuation_currency, as_of, created_at) VALUES "
                        f"(1, '1', 'USD', '{NOW}', '{NOW}')"
                    )
                )
    finally:
        engine.dispose()

    _upgrade(db_path)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            _assert_head_schema(conn)
            _assert_triggers_capture_every_column(conn)
            assert _holding_and_snapshot_rows(conn) == before_rows
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Atomicity: a failure at any write leaves the starting revision intact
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


def test_0004_upgrade_failure_at_any_write_leaves_0003_and_retry_succeeds(
    populated_0003: Path, tmp_path: Path
) -> None:
    writes = _assert_each_write_failure_rolls_back(
        populated_0003, tmp_path / "upgrade.db", _upgrade
    )
    joined = "\n".join(writes)
    for expected in (
        "CREATE TABLE asset_rate",
        "CREATE INDEX ix_asset_rate_as_of",
        "INSERT INTO _rebuild_holding ",
        "DROP TABLE holding_snapshot",
        "ALTER TABLE _rebuild_holding_snapshot RENAME TO holding_snapshot",
        'CREATE TRIGGER "trg_ledger_upd_holding_snapshot"',
    ):
        assert expected in joined
    # The version stamp is the last write, so it commits or rolls back with the schema change.
    assert writes[-1].startswith("UPDATE alembic_version SET version_num='0004_")


def test_0004_downgrade_failure_at_any_write_leaves_head_and_retry_succeeds(
    populated_0003: Path, tmp_path: Path
) -> None:
    head = tmp_path / "head.db"
    _copy_db(populated_0003, head)
    _upgrade(head)
    writes = _assert_each_write_failure_rolls_back(
        head, tmp_path / "downgrade.db", _downgrade
    )
    joined = "\n".join(writes)
    for expected in (
        "DROP TABLE asset_rate",
        "INSERT INTO _rebuild_holding_snapshot ",
        "ALTER TABLE _rebuild_holding RENAME TO holding",
        'CREATE TRIGGER "trg_ledger_ins_holding"',
    ):
        assert expected in joined
    assert writes[-1].startswith(f"UPDATE alembic_version SET version_num='{REV_0003}'")


def test_0004_orphan_snapshot_trips_guard_without_changes_then_upgrades_after_repair(
    populated_0003: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "orphan.db"
    _copy_db(populated_0003, db_path)
    before_rows, _ = _rows_and_commit_count(db_path)

    # Connections without PRAGMA foreign_keys (sqlite3 CLI, migrations) can leave orphans.
    lax_engine = create_engine(f"sqlite:///{db_path}")
    try:
        with (
            Session(lax_engine) as session,
            ledger_commit(session, actor="test", reason="Orphan snapshot"),
        ):
            _insert_rows(
                session,
                "holding_snapshot",
                [{"id": 99, "holding_id": 404, "quantity": "1", "as_of": NOW}],
                created_at=NOW,
            )
    finally:
        lax_engine.dispose()
    orphaned = _dump(db_path)

    with pytest.raises(
        RuntimeError, match="Foreign key violations after rebuilding holding_snapshot"
    ):
        _upgrade(db_path)
    assert _dump(db_path) == orphaned

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with (
            Session(engine) as session,
            ledger_commit(session, actor="test", reason="Remove orphan snapshot"),
        ):
            session.execute(text("DELETE FROM holding_snapshot WHERE id = 99"))
    finally:
        engine.dispose()

    _upgrade(db_path)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            _assert_head_schema(conn)
            _assert_triggers_capture_every_column(conn)
            assert _holding_and_snapshot_rows(conn) == before_rows
            assert (
                conn.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
                == "0004_asset_rates_and_base_asset"
            )
    finally:
        engine.dispose()
