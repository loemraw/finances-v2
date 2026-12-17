"""Alembic 0005: transactions asset_id + exact decimal amount migration, history, and atomicity."""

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
from app.models import Asset, Transaction
from app.services.transaction_history import get_transaction_history
from app.validation import MIN_INT64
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
REV_0004 = "0004_asset_rates_and_base_asset"
REV_0005 = "0005_transactions_asset_and_amount"
T1 = "2026-11-01T10:00:00Z"
T2 = "2026-11-15T14:30:00Z"
T3 = "2026-12-01T09:15:00Z"

_TX_COLUMNS = (
    "id, account_id, parent_transaction_id, is_split_parent, date, asset_id, amount, "
    "payee, note, category_id, status, reviewed, is_transfer, transfer_transaction_id, "
    "source, deleted_at, deleted_with_parent, created_at, updated_at"
)
_LEGACY_TX_COLUMNS = (
    "id, account_id, parent_transaction_id, is_split_parent, date, amount_cents, currency, "
    "payee, note, category_id, status, reviewed, is_transfer, transfer_transaction_id, "
    "source, deleted_at, deleted_with_parent, created_at, updated_at"
)
_WRITE_VERBS = frozenset({"CREATE", "DROP", "ALTER", "INSERT", "UPDATE", "DELETE"})

_SNAPSHOT_PAIR_RE = re.compile(r"'(\w+)', (?:CASE WHEN )?(NEW|OLD)\.\"(\w+)\"")
_DIFF_RE = re.compile(r'OLD\."(\w+)" IS NOT NEW\."(\w+)"')


def _columns(spec: str) -> list[str]:
    return [c.strip() for c in spec.split(",")]


def _migrate(db_path: Path, step: Callable[[Config, str], None], revision: str) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    step(cfg, revision)


def _upgrade(db_path: Path) -> None:
    _migrate(db_path, command.upgrade, REV_0005)


def _upgrade_head(db_path: Path) -> None:
    _migrate(db_path, command.upgrade, "head")


def _downgrade_0004(db_path: Path) -> None:
    _migrate(db_path, command.downgrade, REV_0004)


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


def _bootstrap_0004(db_path: Path) -> None:
    """Create a genuine 0004 schema database starting from 0001 and running 0002..0004."""
    db_url = f"sqlite:///{db_path}"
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
    _migrate(db_path, command.upgrade, REV_0004)


def _build_populated_0004(db_path: Path) -> None:
    _bootstrap_0004(db_path)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        factory = build_session_factory(engine)
        with factory() as session:
            with ledger_commit(session, actor="seed", reason="Initial 0004 data"):
                _insert_rows(
                    session,
                    "asset",
                    [
                        {"id": 1, "name": "US Dollar", "symbol": "USD"},
                        {"id": 2, "name": "Euro", "symbol": "EUR"},
                        # Same name as GBP, but symbol is NULL — migration must match by symbol only!
                        {"id": 3, "name": "GBP", "symbol": None},
                    ],
                    created_at=T1,
                    updated_at=T1,
                )
                _insert_rows(
                    session,
                    "app_setting",
                    [{"key": "base_asset_id", "value": "1"}],
                )
                _insert_rows(
                    session,
                    "account",
                    [
                        {"id": 1, "name": "Checking"},
                        {"id": 2, "name": "Travel Card"},
                    ],
                    created_at=T1,
                    updated_at=T1,
                )
                _insert_rows(
                    session,
                    "tag",
                    [{"id": 1, "name": "paris"}],
                    created_at=T1,
                    updated_at=T1,
                )
                _insert_rows(
                    session,
                    "transaction",
                    [
                        # 1: Active USD tx (will also be edited in commit #2)
                        {
                            "id": 1,
                            "account_id": 1,
                            "parent_transaction_id": None,
                            "is_split_parent": 0,
                            "date": "2026-11-05",
                            "amount_cents": -1250,
                            "currency": "USD",
                            "payee": "Coffee Shop",
                            "note": "Initial note",
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": None,
                            "deleted_with_parent": 0,
                            "created_at": T1,
                            "updated_at": T1,
                        },
                        # 2: Active EUR tx (-4850 -> "-48.5")
                        {
                            "id": 2,
                            "account_id": 2,
                            "parent_transaction_id": None,
                            "is_split_parent": 0,
                            "date": "2026-11-12",
                            "amount_cents": -4850,
                            "currency": "EUR",
                            "payee": "Cafe de Flore",
                            "note": "Paris pastries",
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": None,
                            "deleted_with_parent": 0,
                            "created_at": T1,
                            "updated_at": T2,
                        },
                        # 3: Soft-deleted tx in missing currency JPY (-500 -> "-5")
                        {
                            "id": 3,
                            "account_id": 2,
                            "parent_transaction_id": None,
                            "is_split_parent": 0,
                            "date": "2026-11-13",
                            "amount_cents": -500,
                            "currency": "JPY",
                            "payee": "Tokyo Ramen",
                            "note": None,
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": T2,
                            "deleted_with_parent": 0,
                            "created_at": T1,
                            "updated_at": T2,
                        },
                        # 4: Active split parent in missing symbol GBP (-10000 -> "-100")
                        {
                            "id": 4,
                            "account_id": 1,
                            "parent_transaction_id": None,
                            "is_split_parent": 1,
                            "date": "2026-11-14",
                            "amount_cents": -10000,
                            "currency": "GBP",
                            "payee": "London Dept Store",
                            "note": "Split receipt",
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": None,
                            "deleted_with_parent": 0,
                            "created_at": T1,
                            "updated_at": T1,
                        },
                        # 5 & 6: Active GBP split children (-6005 -> "-60.05", -3995 -> "-39.95")
                        {
                            "id": 5,
                            "account_id": 1,
                            "parent_transaction_id": 4,
                            "is_split_parent": 0,
                            "date": "2026-11-14",
                            "amount_cents": -6005,
                            "currency": "GBP",
                            "payee": "London Dept Store",
                            "note": "Clothing",
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": None,
                            "deleted_with_parent": 0,
                            "created_at": T1,
                            "updated_at": T1,
                        },
                        {
                            "id": 6,
                            "account_id": 1,
                            "parent_transaction_id": 4,
                            "is_split_parent": 0,
                            "date": "2026-11-14",
                            "amount_cents": -3995,
                            "currency": "GBP",
                            "payee": "London Dept Store",
                            "note": "Books",
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": None,
                            "deleted_with_parent": 0,
                            "created_at": T1,
                            "updated_at": T1,
                        },
                        # 7: Superseded (soft-deleted) GBP split child
                        {
                            "id": 7,
                            "account_id": 1,
                            "parent_transaction_id": 4,
                            "is_split_parent": 0,
                            "date": "2026-11-14",
                            "amount_cents": -4000,
                            "currency": "GBP",
                            "payee": "London Dept Store",
                            "note": "Old child",
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": T2,
                            "deleted_with_parent": 0,
                            "created_at": T1,
                            "updated_at": T2,
                        },
                        # 8 & 9: Paired USD transfer
                        {
                            "id": 8,
                            "account_id": 1,
                            "parent_transaction_id": None,
                            "is_split_parent": 0,
                            "date": "2026-11-20",
                            "amount_cents": -25000,
                            "currency": "USD",
                            "payee": "Card Payment",
                            "note": None,
                            "is_transfer": 1,
                            "transfer_transaction_id": None,
                            "deleted_at": None,
                            "deleted_with_parent": 0,
                            "created_at": T2,
                            "updated_at": T2,
                        },
                        {
                            "id": 9,
                            "account_id": 2,
                            "parent_transaction_id": None,
                            "is_split_parent": 0,
                            "date": "2026-11-20",
                            "amount_cents": 25000,
                            "currency": "USD",
                            "payee": "Card Payment",
                            "note": None,
                            "is_transfer": 1,
                            "transfer_transaction_id": 8,
                            "deleted_at": None,
                            "deleted_with_parent": 0,
                            "created_at": T2,
                            "updated_at": T2,
                        },
                        # 10: Zero amount (0 -> "0") and 11: Small fraction (5 -> "0.05")
                        {
                            "id": 10,
                            "account_id": 1,
                            "parent_transaction_id": None,
                            "is_split_parent": 0,
                            "date": "2026-11-21",
                            "amount_cents": 0,
                            "currency": "USD",
                            "payee": "Zero Check",
                            "note": None,
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": None,
                            "deleted_with_parent": 0,
                            "created_at": T2,
                            "updated_at": T2,
                        },
                        {
                            "id": 11,
                            "account_id": 1,
                            "parent_transaction_id": None,
                            "is_split_parent": 0,
                            "date": "2026-11-22",
                            "amount_cents": 5,
                            "currency": "USD",
                            "payee": "Nickel Interest",
                            "note": None,
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": None,
                            "deleted_with_parent": 0,
                            "created_at": T2,
                            "updated_at": T2,
                        },
                        # 12: Deleted split parent + 13: deleted_with_parent child
                        {
                            "id": 12,
                            "account_id": 1,
                            "parent_transaction_id": None,
                            "is_split_parent": 1,
                            "date": "2026-11-23",
                            "amount_cents": -200,
                            "currency": "EUR",
                            "payee": "Deleted Split",
                            "note": None,
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": T3,
                            "deleted_with_parent": 0,
                            "created_at": T2,
                            "updated_at": T3,
                        },
                        {
                            "id": 13,
                            "account_id": 1,
                            "parent_transaction_id": 12,
                            "is_split_parent": 0,
                            "date": "2026-11-23",
                            "amount_cents": -200,
                            "currency": "EUR",
                            "payee": "Deleted Split",
                            "note": None,
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": T3,
                            "deleted_with_parent": 1,
                            "created_at": T2,
                            "updated_at": T3,
                        },
                        # 14: Extreme MIN_INT64 cents converts exactly without SQLite abs() overflow.
                        {
                            "id": 14,
                            "account_id": 1,
                            "parent_transaction_id": None,
                            "is_split_parent": 0,
                            "date": "2026-11-24",
                            "amount_cents": MIN_INT64,
                            "currency": "USD",
                            "payee": "Extreme Min",
                            "note": None,
                            "is_transfer": 0,
                            "transfer_transaction_id": None,
                            "deleted_at": None,
                            "deleted_with_parent": 0,
                            "created_at": T2,
                            "updated_at": T2,
                        },
                    ],
                )
                session.execute(
                    text(
                        'UPDATE "transaction" SET transfer_transaction_id = 9 WHERE id = 8'
                    )
                )
                _insert_rows(
                    session, "transaction_tag", [{"transaction_id": 2, "tag_id": 1}]
                )

            # Commit #2: Pre-migration update to tx #1 so history has legacy currency/amount_cents diff.
            with ledger_commit(session, actor="user", reason="Adjust coffee amount"):
                session.execute(
                    text(
                        'UPDATE "transaction" '
                        "SET amount_cents = -1475, currency = 'EUR', updated_at = :ts "
                        "WHERE id = 1"
                    ),
                    {"ts": T3},
                )
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def populated_0004(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db_path = tmp_path_factory.mktemp("migration_0005") / "populated_0004.db"
    _build_populated_0004(db_path)
    return db_path


def _index_shapes(conn: Connection, table: str) -> set[tuple[str, tuple[str, ...]]]:
    return {
        (i["name"], tuple(i["column_names"])) for i in inspect(conn).get_indexes(table)
    }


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


def _assert_head_transaction_schema(conn: Connection) -> None:
    insp = inspect(conn)
    assert [c["name"] for c in insp.get_columns("transaction")] == _columns(_TX_COLUMNS)
    assert {
        (fk["name"], fk["referred_table"], tuple(fk["constrained_columns"]))
        for fk in insp.get_foreign_keys("transaction")
    } == {
        ("fk_transaction_account_id", "account", ("account_id",)),
        (
            "fk_transaction_parent_transaction_id",
            "transaction",
            ("parent_transaction_id",),
        ),
        ("fk_transaction_asset_id", "asset", ("asset_id",)),
        ("fk_transaction_category_id", "category", ("category_id",)),
        (
            "fk_transaction_transfer_transaction_id",
            "transaction",
            ("transfer_transaction_id",),
        ),
    }
    assert [
        (uc["name"], uc["column_names"])
        for uc in insp.get_unique_constraints("transaction")
    ] == [("uq_transaction_transfer_transaction_id", ["transfer_transaction_id"])]
    assert {c["name"] for c in insp.get_check_constraints("transaction")} == {
        "ck_transaction_status",
        "ck_transaction_split_depth",
        "ck_transaction_split_parent_no_category",
        "ck_transaction_split_parent_no_transfer",
        "ck_transaction_transfer_no_category",
        "ck_transaction_transfer_link_requires_flag",
        "ck_transaction_no_self_transfer",
        "ck_transaction_no_self_parent",
        "ck_transaction_deleted_with_parent",
    }
    assert _index_shapes(conn, "transaction") == {
        ("ix_transaction_asset_id", ("asset_id",)),
        ("ix_transaction_category_id", ("category_id",)),
        ("ix_transaction_deleted_at", ("deleted_at",)),
        ("ix_transaction_account_date_id", ("account_id", "date", "id")),
        ("ix_transaction_date_id", ("date", "id")),
        ("ix_transaction_parent_deleted", ("parent_transaction_id", "deleted_at")),
    }
    assert not [t for t in insp.get_table_names() if t.startswith("_rebuild_")]
    assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
    assert verify_ledger_triggers(conn) == []


# ---------------------------------------------------------------------------
# Fresh databases: create_all and fresh Alembic upgrade match head shape
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("builder", ["create_all", "alembic"])
def test_fresh_database_has_0005_schema_and_triggers(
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
            _assert_head_transaction_schema(conn)
            captured = _assert_triggers_capture_every_column(conn)
            assert conn.scalar(select(func.count(LedgerCommit.id))) == 0
        assert set(captured) == set(Base.metadata.tables) - SYSTEM_TABLES
        assert captured["transaction"] == _columns(_TX_COLUMNS)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Populated 0004 -> 0005: conversion, assets, unchanged metadata, history, triggers
# ---------------------------------------------------------------------------


def test_0005_upgrades_populated_0004_preserves_history_and_enforces_triggers(
    populated_0004: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "upgraded.db"
    _copy_db(populated_0004, db_path)

    # Snapshot pre-migration dates, timestamps, and commit count.
    pre_engine = build_engine(f"sqlite:///{db_path}")
    try:
        with pre_engine.connect() as conn:
            commits_before = int(conn.scalar(select(func.count(LedgerCommit.id))) or 0)
            head_before = int(conn.scalar(select(func.max(LedgerCommit.id))) or 0)
            pre_meta = {
                int(r[0]): tuple(r[1:])
                for r in conn.execute(
                    text(
                        "SELECT id, date, created_at, updated_at, deleted_at, deleted_with_parent "
                        'FROM "transaction" ORDER BY id'
                    )
                ).all()
            }
    finally:
        pre_engine.dispose()

    _upgrade(db_path)

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            _assert_head_transaction_schema(conn)
            _assert_triggers_capture_every_column(conn)
            assert (
                conn.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
                == REV_0005
            )

        factory = build_session_factory(engine)
        with factory() as session:
            # Exactly one new commit with actor="migration" linked to prior HEAD.
            commits = session.scalars(
                select(LedgerCommit).order_by(LedgerCommit.id)
            ).all()
            assert len(commits) == commits_before + 1
            mig_commit = commits[-1]
            assert mig_commit.actor == "migration"
            assert mig_commit.parent_id == head_before

            # Existing USD & EUR reused; missing GBP & JPY created with name == symbol == code.
            assets = session.execute(
                text("SELECT id, name, symbol FROM asset ORDER BY id")
            ).all()
            assets_by_symbol = {
                row.symbol: (row.id, row.name)
                for row in assets
                if row.symbol is not None
            }
            assert assets_by_symbol["USD"] == (1, "US Dollar")
            assert assets_by_symbol["EUR"] == (2, "Euro")
            assert assets_by_symbol["GBP"][1] == "GBP"
            assert (
                assets_by_symbol["GBP"][0] != 3
            )  # did not collide with symbol=None "GBP"
            assert assets_by_symbol["JPY"][1] == "JPY"
            assert len(assets) == 5

            # Verify every transaction's converted asset_id, exact amount, and unchanged timestamps.
            txs = {
                tx.id: tx
                for tx in session.scalars(
                    select(Transaction).order_by(Transaction.id)
                ).all()
            }
            assert len(txs) == 14
            expected_conversions = {
                1: (assets_by_symbol["EUR"][0], "-14.75"),
                2: (assets_by_symbol["EUR"][0], "-48.5"),
                3: (assets_by_symbol["JPY"][0], "-5"),
                4: (assets_by_symbol["GBP"][0], "-100"),
                5: (assets_by_symbol["GBP"][0], "-60.05"),
                6: (assets_by_symbol["GBP"][0], "-39.95"),
                7: (assets_by_symbol["GBP"][0], "-40"),
                8: (assets_by_symbol["USD"][0], "-250"),
                9: (assets_by_symbol["USD"][0], "250"),
                10: (assets_by_symbol["USD"][0], "0"),
                11: (assets_by_symbol["USD"][0], "0.05"),
                12: (assets_by_symbol["EUR"][0], "-2"),
                13: (assets_by_symbol["EUR"][0], "-2"),
                14: (assets_by_symbol["USD"][0], "-92233720368547758.08"),
            }
            for tx_id, (exp_asset_id, exp_amount) in expected_conversions.items():
                tx = txs[tx_id]
                assert tx.asset_id == exp_asset_id, tx_id
                assert tx.amount == exp_amount, tx_id
                assert (
                    tx.date,
                    tx.created_at,
                    tx.updated_at,
                    tx.deleted_at,
                    int(tx.deleted_with_parent),
                ) == pre_meta[tx_id], tx_id

            # Migration commit patches include the 2 created assets and all 14 transactions.
            mig_patches = session.scalars(
                select(LedgerPatch).where(LedgerPatch.commit_id == mig_commit.id)
            ).all()
            asset_patches = [p for p in mig_patches if p.table_name == "asset"]
            tx_patches = [p for p in mig_patches if p.table_name == "transaction"]
            assert len(asset_patches) == 2
            assert all(p.op == "insert" for p in asset_patches)
            assert len(tx_patches) == 14
            assert {int(p.row_pk) for p in tx_patches} == set(range(1, 15))
            assert all(p.op == "update" for p in tx_patches)

            # History on tx #1: pre-migration insert & update keep original currency/amount_cents;
            # migration commit sets asset_id (with "Euro" label) and amount ("-14.75")!
            hist_1 = get_transaction_history(session, 1)
            assert [e.commit_id for e in hist_1] == [mig_commit.id, 2, 1]
            # Migration entry (newest)
            assert hist_1[0].actor == "migration"
            mig_change = hist_1[0].changes[0]
            assert mig_change.kind == "transaction"
            assert mig_change.fields["asset_id"].old is None
            assert mig_change.fields["asset_id"].new == assets_by_symbol["EUR"][0]
            assert mig_change.fields["asset_id"].old_label is None
            assert mig_change.fields["asset_id"].new_label == "Euro"
            assert mig_change.fields["amount"].old is None
            assert mig_change.fields["amount"].new == "-14.75"
            # Pre-migration update entry (commit #2)
            pre_upd = hist_1[1].changes[0]
            assert pre_upd.kind == "transaction"
            assert pre_upd.fields["amount_cents"].old == -1250
            assert pre_upd.fields["amount_cents"].new == -1475
            assert pre_upd.fields["currency"].old == "USD"
            assert pre_upd.fields["currency"].new == "EUR"
            # Pre-migration insert entry (commit #1)
            pre_ins = hist_1[2].changes[0]
            assert pre_ins.kind == "transaction"
            assert pre_ins.fields["amount_cents"].new == -1250
            assert pre_ins.fields["currency"].new == "USD"

            # History on split parent #4 shows migration commit for parent AND all children with "GBP" label.
            hist_4 = get_transaction_history(session, 4)
            mig_entry_4 = next(e for e in hist_4 if e.actor == "migration")
            migrated_ids_4 = {c.target_transaction_id for c in mig_entry_4.changes}
            assert migrated_ids_4 == {4, 5, 6, 7}
            for ch in mig_entry_4.changes:
                assert ch.kind == "transaction"
                assert ch.fields["asset_id"].new == assets_by_symbol["GBP"][0]
                assert ch.fields["asset_id"].new_label == "GBP"

            # History on deleted tx #3 shows migration commit with "JPY" label.
            hist_3 = get_transaction_history(session, 3)
            mig_entry_3 = next(e for e in hist_3 if e.actor == "migration")
            assert mig_entry_3.changes[0].kind == "transaction"
            assert mig_entry_3.changes[0].fields["asset_id"].new_label == "JPY"
            assert mig_entry_3.changes[0].fields["amount"].new == "-5"

            # Strict ledger triggers are enforced after migration.
            with pytest.raises(
                IntegrityError, match="requires an active ledger_commit"
            ):
                session.execute(
                    text("UPDATE \"transaction\" SET amount = '0' WHERE id = 1")
                )
            session.rollback()

            # Tracked post-migration update works, records 19-column snapshot, and shows up in history.
            with ledger_commit(session, actor="user", reason="Post-migration edit"):
                tx_1 = session.get(Transaction, 1)
                assert tx_1 is not None
                tx_1.asset_id = assets_by_symbol["USD"][0]
                tx_1.amount = "-16.25"
                tx_1.updated_at = T3
            assert tx_1.asset_id == assets_by_symbol["USD"][0]
            assert tx_1.amount == "-16.25"
            latest_after = json.loads(
                session.scalars(
                    select(LedgerPatch.after_json)
                    .where(LedgerPatch.table_name == "transaction")
                    .order_by(LedgerPatch.id.desc())
                    .limit(1)
                ).one()
                or "{}"
            )
            assert set(latest_after) == set(_columns(_TX_COLUMNS))
            assert latest_after["asset_id"] == assets_by_symbol["USD"][0]
            assert latest_after["amount"] == "-16.25"

            post_hist_1 = get_transaction_history(session, 1)
            assert post_hist_1[0].reason == "Post-migration edit"
            edit_change = post_hist_1[0].changes[0]
            assert edit_change.kind == "transaction"
            assert edit_change.fields["asset_id"].old_label == "Euro"
            assert edit_change.fields["asset_id"].new_label == "US Dollar"
            assert edit_change.fields["amount"].old == "-14.75"
            assert edit_change.fields["amount"].new == "-16.25"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Empty-transactions 0004 DB: zero ledger commits recorded
# ---------------------------------------------------------------------------


def test_0005_empty_transactions_db_records_no_commit(tmp_path: Path) -> None:
    db_path = tmp_path / "empty_tx_0004.db"
    _bootstrap_0004(db_path)

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        factory = build_session_factory(engine)
        with (
            factory() as session,
            ledger_commit(session, actor="seed", reason="Seed account and asset only"),
        ):
            _insert_rows(
                session,
                "asset",
                [{"id": 1, "name": "US Dollar", "symbol": "USD"}],
                created_at=T1,
                updated_at=T1,
            )
            _insert_rows(
                session,
                "account",
                [{"id": 1, "name": "Checking"}],
                created_at=T1,
                updated_at=T1,
            )
    finally:
        engine.dispose()

    _upgrade(db_path)

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            _assert_head_transaction_schema(conn)
            _assert_triggers_capture_every_column(conn)
            commits = conn.execute(select(LedgerCommit.id, LedgerCommit.actor)).all()
            assert commits == [(1, "seed")]
            assert conn.scalar(select(func.count(Asset.id))) == 1
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Atomicity: failure at any write rolls back cleanly; orphan FK trips guard
# ---------------------------------------------------------------------------


def test_0005_upgrade_failure_at_any_write_rolls_back_and_retry_succeeds(
    populated_0004: Path, tmp_path: Path
) -> None:
    work = tmp_path / "atomic_upgrade.db"
    _copy_db(populated_0004, work)
    with _watch_writes() as writes:
        _upgrade(work)
    start_dump = _dump(populated_0004)
    assert _dump(work) != start_dump

    joined = "\n".join(writes)
    for expected in (
        'ALTER TABLE "transaction" ADD COLUMN asset_id',
        "INSERT INTO ledger_commit",
        "INSERT INTO asset",
        'UPDATE "transaction" SET asset_id',
        "CREATE TABLE _rebuild_transaction",
        'DROP TABLE "transaction"',
        'ALTER TABLE _rebuild_transaction RENAME TO "transaction"',
        'CREATE INDEX ix_transaction_asset_id ON "transaction"',
        'CREATE TRIGGER "trg_ledger_upd_transaction"',
    ):
        assert expected in joined
    assert writes[-1].startswith(f"UPDATE alembic_version SET version_num='{REV_0005}'")

    for position, statement in enumerate(writes, start=1):
        _copy_db(populated_0004, work)
        with _watch_writes(fail_at=position), pytest.raises(_InjectedFailure):
            _upgrade(work)
        assert _dump(work) == start_dump, f"write {position} left changes: {statement}"
        _upgrade(work)
        engine = build_engine(f"sqlite:///{work}")
        try:
            with engine.connect() as conn:
                _assert_head_transaction_schema(conn)
                assert (
                    conn.execute(
                        text("SELECT version_num FROM alembic_version")
                    ).scalar_one()
                    == REV_0005
                )
        finally:
            engine.dispose()


def test_0005_orphan_transaction_trips_fk_guard_and_rolls_back_atomically(
    populated_0004: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "orphan_tx.db"
    _copy_db(populated_0004, db_path)

    lax_engine = create_engine(f"sqlite:///{db_path}")
    try:
        with (
            Session(lax_engine) as session,
            ledger_commit(session, actor="test", reason="Insert orphan transaction"),
        ):
            _insert_rows(
                session,
                "transaction",
                [
                    {
                        "id": 999,
                        "account_id": 404,
                        "date": "2026-12-01",
                        "amount_cents": -100,
                        "currency": "USD",
                        "created_at": T3,
                        "updated_at": T3,
                    }
                ],
            )
    finally:
        lax_engine.dispose()
    orphaned_dump = _dump(db_path)

    with pytest.raises(
        RuntimeError, match="Foreign key violations after rebuilding transaction"
    ):
        _upgrade(db_path)
    assert _dump(db_path) == orphaned_dump

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with (
            Session(engine) as session,
            ledger_commit(session, actor="test", reason="Remove orphan transaction"),
        ):
            session.execute(text('DELETE FROM "transaction" WHERE id = 999'))
    finally:
        engine.dispose()

    _upgrade(db_path)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            _assert_head_transaction_schema(conn)
            assert (
                conn.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
                == REV_0005
            )
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Downgrade 0005 -> 0004 and re-upgrade roundtrip
# ---------------------------------------------------------------------------


def test_0005_downgrade_and_reupgrade_roundtrip(
    populated_0004: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "roundtrip.db"
    _copy_db(populated_0004, db_path)
    _upgrade(db_path)

    # Add transactions using symbol=None and non-3-letter symbol assets to test currency fallback.
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        factory = build_session_factory(engine)
        with (
            factory() as session,
            ledger_commit(
                session, actor="test", reason="Add non-ISO asset transactions"
            ),
        ):
            usdt_id = session.execute(
                text(
                    "INSERT INTO asset (name, symbol, created_at, updated_at) "
                    "VALUES (:name, :symbol, :t, :t) RETURNING id"
                ),
                {"name": "Tether", "symbol": "USDT", "t": T3},
            ).scalar_one()
            tx_no_sym = Transaction(
                account_id=1,
                date="2026-12-01",
                asset_id=3,  # existing asset with name="GBP", symbol=None
                amount="-12.34",
                payee="No Symbol Asset",
                created_at=T3,
                updated_at=T3,
            )
            tx_usdt = Transaction(
                account_id=1,
                date="2026-12-02",
                asset_id=usdt_id,
                amount="25.5",
                payee="Four-Letter Symbol Asset",
                created_at=T3,
                updated_at=T3,
            )
            session.add_all([tx_no_sym, tx_usdt])
            session.flush()
            tx_no_sym_id = tx_no_sym.id
            tx_usdt_id = tx_usdt.id
    finally:
        engine.dispose()

    _downgrade_0004(db_path)

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            insp = inspect(conn)
            assert [c["name"] for c in insp.get_columns("transaction")] == _columns(
                _LEGACY_TX_COLUMNS
            )
            assert "ix_transaction_asset_id" not in {
                i["name"] for i in insp.get_indexes("transaction")
            }
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
            assert verify_ledger_triggers(conn) == []
            _assert_triggers_capture_every_column(conn)
            tx2 = conn.execute(
                text('SELECT amount_cents, currency FROM "transaction" WHERE id = 2')
            ).one()
            assert tuple(tx2) == (-4850, "EUR")
            tx14 = conn.execute(
                text('SELECT amount_cents, currency FROM "transaction" WHERE id = 14')
            ).one()
            assert tuple(tx14) == (MIN_INT64, "USD")
            tx_no_sym_row = conn.execute(
                text(
                    'SELECT amount_cents, currency FROM "transaction" WHERE id = :tid'
                ),
                {"tid": tx_no_sym_id},
            ).one()
            assert tuple(tx_no_sym_row) == (-1234, "USD")
            tx_usdt_row = conn.execute(
                text(
                    'SELECT amount_cents, currency FROM "transaction" WHERE id = :tid'
                ),
                {"tid": tx_usdt_id},
            ).one()
            assert tuple(tx_usdt_row) == (2550, "USD")
    finally:
        engine.dispose()

    _upgrade(db_path)
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            _assert_head_transaction_schema(conn)
            _assert_triggers_capture_every_column(conn)
            tx2 = conn.execute(
                text('SELECT amount FROM "transaction" WHERE id = 2')
            ).scalar_one()
            assert tx2 == "-48.5"
    finally:
        engine.dispose()


def test_0005_downgrade_failure_at_any_write_rolls_back_and_retry_succeeds(
    populated_0004: Path, tmp_path: Path
) -> None:
    head = tmp_path / "head.db"
    _copy_db(populated_0004, head)
    _upgrade(head)
    start_dump = _dump(head)

    work = tmp_path / "atomic_downgrade.db"
    _copy_db(head, work)
    with _watch_writes() as writes:
        _downgrade_0004(work)
    expected = _dump(work)
    assert expected != start_dump

    joined = "\n".join(writes)
    for expected_stmt in (
        "CREATE TABLE _rebuild_transaction",
        "INSERT INTO _rebuild_transaction",
        'DROP TABLE "transaction"',
        'ALTER TABLE _rebuild_transaction RENAME TO "transaction"',
        'CREATE TRIGGER "trg_ledger_ins_transaction"',
    ):
        assert expected_stmt in joined
    assert writes[-1].startswith(f"UPDATE alembic_version SET version_num='{REV_0004}'")

    for position, statement in enumerate(writes, start=1):
        _copy_db(head, work)
        with _watch_writes(fail_at=position), pytest.raises(_InjectedFailure):
            _downgrade_0004(work)
        assert _dump(work) == start_dump, f"write {position} left changes: {statement}"
        _downgrade_0004(work)
        assert _dump(work) == expected, f"retry after write {position} diverged"


def test_0005_downgrade_rejects_out_of_int64_amount_atomically(
    populated_0004: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "overflow_downgrade.db"
    _copy_db(populated_0004, db_path)
    _upgrade(db_path)

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        factory = build_session_factory(engine)
        with (
            factory() as session,
            ledger_commit(session, actor="test", reason="Add 38-digit tx"),
        ):
            session.add(
                Transaction(
                    account_id=1,
                    date="2026-12-03",
                    asset_id=1,
                    amount="9" * 38,
                    payee="Huge Amount",
                    created_at=T3,
                    updated_at=T3,
                )
            )
    finally:
        engine.dispose()

    before_dump = _dump(db_path)
    with pytest.raises(RuntimeError, match="out of 64-bit signed integer range"):
        _downgrade_0004(db_path)
    assert _dump(db_path) == before_dump
