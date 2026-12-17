"""Exercise the budget migration on an existing 0008 database and its ledger."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.db import Base, build_engine, build_session_factory
from app.ledger import (
    install_ledger_triggers,
    ledger_commit,
    verify_ledger_triggers,
)
from app.models import (
    Account,
    Asset,
    BudgetAmount,
    BudgetExcludedAccount,
    Category,
    CategoryGroup,
    LedgerPatch,
)
from sqlalchemy import Engine, MetaData, inspect, select, text
from sqlalchemy.exc import IntegrityError

BEFORE = "0008_unknown_asset"
AFTER = "0009_monthly_budgets"
TABLES = {"budget_amount", "budget_excluded_account"}
NOW = "2026-07-01T00:00:00Z"


def _shapes(engine: Engine) -> dict[str, object]:
    """Columns, constraints and indexes of every table 0009 creates or rebuilds."""
    shapes: dict[str, object] = {}
    with engine.connect() as conn:
        inspector = inspect(conn)
        for table in (*sorted(TABLES), "category_group"):
            indexes = conn.execute(
                text(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :t"
                ),
                {"t": table},
            )
            shapes[table] = (
                [
                    tuple(row)
                    for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")
                ],
                sorted(
                    (c["name"], c["sqltext"])
                    for c in inspector.get_check_constraints(table)
                ),
                sorted(fk["name"] for fk in inspector.get_foreign_keys(table)),
                sorted(tuple(row) for row in indexes if row.sql),
            )
    return shapes


def _shapes_from_models(db_path: Path) -> dict[str, object]:
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        Base.metadata.create_all(engine)
        return _shapes(engine)
    finally:
        engine.dispose()


def test_monthly_budgets_upgrade_existing_schema_and_roundtrip(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'legacy.db'}"
    cfg = Config()
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.set_main_option(
        "script_location", str(Path(__file__).parents[2] / "backend" / "migrations")
    )
    engine = build_engine(url)
    sessions = build_session_factory(engine)
    try:
        # 0001 uses current metadata. Start from only its original tables to
        # exercise the CREATE TABLE path against real migrations 0002..0006.
        metadata = MetaData()
        for name in (
            "app_setting",
            "ledger_patch",
            "ledger_commit",
            "_ledger_active_commit",
        ):
            Base.metadata.tables[name].to_metadata(metadata)
        with engine.begin() as conn:
            metadata.create_all(conn)
            install_ledger_triggers(conn, metadata)
        command.stamp(cfg, "0001_initial_schema")
        command.upgrade(cfg, BEFORE)
        assert TABLES.isdisjoint(inspect(engine).get_table_names())
        stamps = {"created_at": NOW, "updated_at": NOW}
        with sessions() as session:
            with ledger_commit(session, actor="test", reason="Before upgrade"):
                session.add_all(
                    [
                        Account(name="Card", **stamps),
                        Asset(name="Cash", **stamps),
                        Asset(name="Shares", **stamps),
                    ]
                )
                session.execute(
                    text(
                        "INSERT INTO category_group (name, kind, created_at, updated_at) "
                        "VALUES ('Life', 'income', :created_at, :updated_at)"
                    ),
                    stamps,
                )
                session.flush()
                session.add(Category(group_id=1, name="Pets", **stamps))
            before = session.execute(
                select(LedgerPatch.id, LedgerPatch.after_json)
            ).all()

        command.upgrade(cfg, AFTER)
        inspector = inspect(engine)
        assert TABLES <= set(inspector.get_table_names())
        assert {index["name"] for index in inspector.get_indexes("budget_amount")} == {
            "ix_budget_amount_cat_month",
            "ix_budget_amount_asset_id",
        }
        assert {
            fk["referred_table"] for fk in inspector.get_foreign_keys("budget_amount")
        } == {"category", "asset"}
        assert (
            inspector.get_foreign_keys("budget_excluded_account")[0]["referred_table"]
            == "account"
        )
        assert _shapes(engine) == _shapes_from_models(tmp_path / "models.db")
        with engine.connect() as conn:
            assert verify_ledger_triggers(conn) == []
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
            assert (
                conn.execute(select(LedgerPatch.id, LedgerPatch.after_json)).all()
                == before
            )

        target = dict(
            category_id=1, month="2026-07", amount="123.4", applies="onward", **stamps
        )
        with sessions() as session:
            for row in (
                BudgetExcludedAccount(account_id=1, created_at=NOW),
                BudgetAmount(asset_id=1, **target),
            ):
                with pytest.raises(IntegrityError, match="active ledger_commit"):
                    session.add(row)
                    session.flush()
                session.rollback()

            with ledger_commit(
                session, actor="test", reason="After upgrade"
            ) as commit_id:
                session.add(BudgetAmount(asset_id=1, **target))
                session.add(BudgetExcludedAccount(account_id=1, created_at=NOW))
            patches = session.scalars(
                select(LedgerPatch).where(LedgerPatch.commit_id == commit_id)
            )
            assert {p.table_name: json.loads(p.after_json) for p in patches} == {
                "budget_amount": {"id": 1, "asset_id": 1, **target},
                "budget_excluded_account": {"account_id": 1, "created_at": NOW},
            }

            for changes, expected_error in [
                ({}, "UNIQUE"),
                ({"month": "2026-1"}, "ck_budget_amount_month_fmt"),
                ({"applies": "past"}, "ck_budget_amount_applies"),
                ({"amount": None}, "ck_budget_amount_asset_with_amount"),
                ({"asset_id": None}, "ck_budget_amount_asset_with_amount"),
            ]:
                with (
                    pytest.raises(IntegrityError, match=expected_error),
                    ledger_commit(session, actor="test", reason="Check constraints"),
                ):
                    session.add(BudgetAmount(**(target | {"asset_id": 2} | changes)))
            with ledger_commit(session, actor="test", reason="Not budgeted"):
                session.add(
                    BudgetAmount(
                        **(target | {"month": "2026-08", "amount": None}),
                        asset_id=None,
                    )
                )

            # The rebuilt category_group keeps its rows, constraints and triggers.
            assert session.scalar(select(CategoryGroup.name)) == "Life"
            with (
                pytest.raises(IntegrityError, match="uq_category_group_name_lower"),
                ledger_commit(session, actor="test", reason="Duplicate group"),
            ):
                session.add(CategoryGroup(name="LIFE", **stamps))
            with pytest.raises(IntegrityError, match="active ledger_commit"):
                session.execute(text("UPDATE category_group SET sort_order = 1"))
            session.rollback()

        command.downgrade(cfg, BEFORE)
        assert TABLES.isdisjoint(inspect(engine).get_table_names())
        with engine.connect() as conn:
            assert verify_ledger_triggers(conn) == []
            assert conn.scalar(select(Category.name)) == "Pets"
            assert conn.execute(
                text("SELECT name, kind FROM category_group")
            ).all() == [("Life", "expense")]
            assert conn.scalar(
                select(LedgerPatch.id).where(LedgerPatch.commit_id == commit_id)
            )
        command.upgrade(cfg, AFTER)
        with engine.connect() as conn:
            assert verify_ledger_triggers(conn) == []
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
        assert _shapes(engine) == _shapes_from_models(tmp_path / "models.db")
    finally:
        engine.dispose()
