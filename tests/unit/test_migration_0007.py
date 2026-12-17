"""Fresh installs and 0006 upgrades both acquire the tracked allocation graph."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.db import Base, build_engine, build_session_factory
from app.ledger import install_ledger_triggers, ledger_commit, verify_ledger_triggers
from app.models import (
    Account,
    AllocationEdge,
    AllocationPool,
    Asset,
    Fund,
    FundExcludedAccount,
    Holding,
)
from sqlalchemy import Connection, inspect, text
from sqlalchemy.exc import IntegrityError

TABLES = ("fund", "allocation_pool", "fund_excluded_account", "allocation_edge")
EARLY = "2025-01-01T00:00:00Z"


def _alembic_cfg(db_path: Path) -> Config:
    cfg = Config()
    cfg.set_main_option(
        "script_location",
        str(Path(__file__).resolve().parents[2] / "backend/migrations"),
    )
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return cfg


def _funds_ddl(conn: Connection) -> dict[tuple[str, str], str]:
    rows = conn.execute(
        text(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE type IN ('table', 'index') "
            "AND tbl_name IN ('fund', 'allocation_pool', 'fund_excluded_account', 'allocation_edge') "
            "AND sql IS NOT NULL"
        )
    ).all()
    return {(row[0], row[1]): row[2] for row in rows}


def test_funds_migration_matches_models_and_enforces_triggers(tmp_path: Path) -> None:
    migrated_path = tmp_path / "funds.db"
    cfg = _alembic_cfg(migrated_path)
    engine = build_engine(f"sqlite:///{migrated_path}")

    models_path = tmp_path / "models.db"
    models_engine = build_engine(f"sqlite:///{models_path}")
    try:
        with models_engine.begin() as conn:
            Base.metadata.create_all(conn)
            install_ledger_triggers(conn, Base.metadata)
        with models_engine.connect() as conn:
            expected_ddl = _funds_ddl(conn)

        # Fresh install to 0007, then downgrade to 0006 so we can seed a populated 0006 DB.
        command.upgrade(cfg, "0007_funds")
        with engine.connect() as conn:
            assert _funds_ddl(conn) == expected_ddl
            assert verify_ledger_triggers(conn) == []

        command.downgrade(cfg, "0006_drop_account_category_flags")
        assert not set(TABLES).intersection(inspect(engine).get_table_names())

        with build_session_factory(engine)() as session:
            now = {"created_at": EARLY, "updated_at": EARLY}
            with ledger_commit(session, actor="test", reason="Seed 0006 state"):
                session.add(Asset(id=1, name="USD", **now))
                session.add(Account(id=1, name="Checking", **now))
                session.flush()
                session.add(
                    Holding(id=1, account_id=1, asset_id=1, quantity="100", **now)
                )

        with engine.connect() as conn:
            commits_before = conn.scalar(text("SELECT COUNT(*) FROM ledger_commit"))
            patches_before = conn.scalar(text("SELECT COUNT(*) FROM ledger_patch"))

        # Upgrade the populated 0006 DB to 0007 via the frozen migration DDL.
        command.upgrade(cfg, "0007_funds")
        with engine.connect() as conn:
            assert set(TABLES).issubset(inspect(conn).get_table_names())
            assert (
                conn.scalar(text("SELECT version_num FROM alembic_version"))
                == "0007_funds"
            )
            assert _funds_ddl(conn) == expected_ddl
            assert verify_ledger_triggers(conn) == []
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
            assert (
                conn.scalar(text("SELECT quantity FROM holding WHERE id = 1")) == "100"
            )
            assert (
                conn.scalar(text("SELECT COUNT(*) FROM ledger_commit"))
                == commits_before
            )
            assert (
                conn.scalar(text("SELECT COUNT(*) FROM ledger_patch")) == patches_before
            )

        # Direct untracked writes must be rejected by triggers on every new table.
        untracked = [
            f"INSERT INTO fund (name, created_at, updated_at) VALUES ('F', '{EARLY}', '{EARLY}')",
            (
                "INSERT INTO allocation_pool (name, created_at, updated_at) "
                f"VALUES ('P', '{EARLY}', '{EARLY}')"
            ),
            f"INSERT INTO fund_excluded_account (account_id, created_at) VALUES (1, '{EARLY}')",
            (
                "INSERT INTO allocation_edge "
                "(source_account_id, target_fund_id, rule_kind, created_at, updated_at) "
                f"VALUES (1, 1, 'remainder', '{EARLY}', '{EARLY}')"
            ),
        ]
        for stmt in untracked:
            with (
                pytest.raises(IntegrityError, match="ledger_commit"),
                engine.begin() as conn,
            ):
                conn.execute(text(stmt))

        # Tracked writes succeed, then downgrade drops the Funds tables cleanly.
        with build_session_factory(engine)() as session:
            now = {"created_at": EARLY, "updated_at": EARLY}
            with ledger_commit(session, actor="test", reason="Populate graph"):
                fund = Fund(name="Reserve", **now)
                pool = AllocationPool(name="Hub", **now)
                session.add_all([fund, pool])
                session.flush()
                session.add(FundExcludedAccount(account_id=1, created_at=EARLY))
                session.add(
                    AllocationEdge(
                        source_pool_id=pool.id,
                        target_fund_id=fund.id,
                        rule_kind="remainder",
                        **now,
                    )
                )

        command.downgrade(cfg, "0006_drop_account_category_flags")
        with engine.connect() as conn:
            assert not set(TABLES).intersection(inspect(conn).get_table_names())
            assert verify_ledger_triggers(conn) == []
            assert (
                conn.scalar(text("SELECT quantity FROM holding WHERE id = 1")) == "100"
            )
    finally:
        engine.dispose()
        models_engine.dispose()
