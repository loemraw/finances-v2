"""Add asset_rate history and make holding / holding_snapshot quantity-only.

Revision ID: 0004_asset_rates_and_base_asset
Revises: 0003_transactions_categories_tags
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.ledger import install_ledger_triggers

revision: str = "0004_asset_rates_and_base_asset"
down_revision: str | Sequence[str] | None = "0003_transactions_categories_tags"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_VALUATION_COLUMNS = ("market_value_cents", "valuation_currency")
_VALUATION_PAIR_SQL = (
    "(market_value_cents IS NULL AND valuation_currency IS NULL) "
    "OR (market_value_cents IS NOT NULL AND valuation_currency IS NOT NULL)"
)


def _valuation_items(
    with_valuation: bool, check_name: str
) -> tuple[list[sa.Column], list[sa.CheckConstraint]]:
    if not with_valuation:
        return [], []
    return (
        [
            sa.Column("market_value_cents", sa.Integer(), nullable=True),
            sa.Column("valuation_currency", sa.String(length=3), nullable=True),
        ],
        [sa.CheckConstraint(_VALUATION_PAIR_SQL, name=check_name)],
    )


def _holding_schema(*, with_valuation: bool) -> list[sa.SchemaItem]:
    columns, checks = _valuation_items(with_valuation, "ck_holding_valuation_pair")
    return [
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column(
            "source", sa.String(length=32), nullable=False, server_default=sa.text("'manual'")
        ),
        sa.Column("quantity", sa.Text(), nullable=False),
        *columns,
        sa.Column("as_of", sa.String(length=32), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.Column("updated_at", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["account.id"], name="fk_holding_account_id"),
        sa.ForeignKeyConstraint(["asset_id"], ["asset.id"], name="fk_holding_asset_id"),
        sa.UniqueConstraint("account_id", "asset_id", name="uq_holding_account_asset"),
        *checks,
    ]


def _holding_snapshot_schema(*, with_valuation: bool) -> list[sa.SchemaItem]:
    columns, checks = _valuation_items(with_valuation, "ck_holding_snapshot_valuation_pair")
    return [
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("holding_id", sa.Integer(), nullable=False),
        sa.Column("quantity", sa.Text(), nullable=False),
        *columns,
        sa.Column("as_of", sa.String(length=32), nullable=False),
        sa.Column(
            "source", sa.String(length=32), nullable=False, server_default=sa.text("'manual'")
        ),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ["holding_id"], ["holding.id"], name="fk_holding_snapshot_holding_id"
        ),
        *checks,
    ]


_REBUILT_TABLES = (
    (
        "holding",
        _holding_schema,
        (("ix_holding_account_id", ["account_id"]), ("ix_holding_asset_id", ["asset_id"])),
    ),
    (
        "holding_snapshot",
        _holding_snapshot_schema,
        (
            ("ix_holding_snapshot_as_of", ["as_of"]),
            ("ix_holding_snapshot_holding_as_of_id", ["holding_id", "as_of", "id"]),
        ),
    ),
)


def _set_valuation_columns(bind: sa.Connection, *, present: bool) -> None:
    """Rebuild holding tables with or without the valuation columns, preserving every row.

    SQLite cannot drop a column named in a table CHECK constraint, so this follows SQLite's
    create-copy-drop-rename procedure. It relies on foreign key enforcement being off (env.py
    never enables it): dropping `holding` would otherwise trip `holding_snapshot`'s reference.
    """
    if bind.exec_driver_sql("PRAGMA foreign_keys").scalar():
        raise RuntimeError("Rebuilding holding tables requires PRAGMA foreign_keys=OFF")
    for name, schema_factory, indexes in _REBUILT_TABLES:
        existing_columns = {col["name"] for col in sa.inspect(bind).get_columns(name)}
        if ("market_value_cents" in existing_columns) == present:
            continue
        schema = schema_factory(with_valuation=present)
        copied = ", ".join(
            item.name
            for item in schema
            if isinstance(item, sa.Column) and item.name not in _VALUATION_COLUMNS
        )
        tmp_name = f"_rebuild_{name}"
        op.create_table(tmp_name, *schema)
        op.execute(f"INSERT INTO {tmp_name} ({copied}) SELECT {copied} FROM {name}")
        op.drop_table(name)
        op.rename_table(tmp_name, name)
        for index_name, index_columns in indexes:
            op.create_index(index_name, name, index_columns, unique=False)

    for name, _, _ in _REBUILT_TABLES:
        violations = bind.exec_driver_sql(f"PRAGMA foreign_key_check({name})").fetchall()
        if violations:
            raise RuntimeError(f"Foreign key violations after rebuilding {name}: {violations}")


def _install_triggers_for_current_schema(bind: sa.Connection) -> None:
    """Regenerate ledger triggers from the columns that actually exist.

    Triggers snapshot every column, and downgrade() restores columns the ORM models no longer
    declare, so the live model metadata cannot describe the schema on both sides of this revision.
    """
    inspector = sa.inspect(bind)
    metadata = sa.MetaData()
    for table_name in inspector.get_table_names():
        sa.Table(
            table_name,
            metadata,
            *(sa.Column(col["name"], col["type"]) for col in inspector.get_columns(table_name)),
            sa.PrimaryKeyConstraint(
                *inspector.get_pk_constraint(table_name)["constrained_columns"]
            ),
        )
    install_ledger_triggers(bind, metadata)


def _begin_revision_transaction(bind: sa.Connection) -> None:
    """Run this whole revision, including Alembic's version stamp, in one SQLite transaction.

    Alembic treats SQLite DDL as non-transactional, and the sqlite3 driver only opens a
    transaction before DML, so without this each CREATE/DROP/ALTER autocommits and a failure
    part-way leaves a half-migrated database. Alembic's per-migration commit or rollback ends the
    transaction opened here. IMMEDIATE takes the write lock up front so the schema inspected below
    cannot change before it is rewritten.
    """
    if not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")


def upgrade() -> None:
    bind = op.get_bind()
    _begin_revision_transaction(bind)

    if "asset_rate" not in set(sa.inspect(bind).get_table_names()):
        op.create_table(
            "asset_rate",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("asset_id", sa.Integer(), nullable=False),
            sa.Column("quote_asset_id", sa.Integer(), nullable=False),
            sa.Column("rate", sa.Text(), nullable=False),
            sa.Column("as_of", sa.String(length=32), nullable=False),
            sa.Column(
                "source", sa.String(length=32), nullable=False, server_default=sa.text("'manual'")
            ),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.ForeignKeyConstraint(["asset_id"], ["asset.id"], name="fk_asset_rate_asset_id"),
            sa.ForeignKeyConstraint(
                ["quote_asset_id"], ["asset.id"], name="fk_asset_rate_quote_asset_id"
            ),
            sa.CheckConstraint("asset_id != quote_asset_id", name="ck_asset_rate_distinct_assets"),
        )
        op.create_index(
            "ix_asset_rate_asset_quote_as_of_id",
            "asset_rate",
            ["asset_id", "quote_asset_id", "as_of", "id"],
            unique=False,
        )
        op.create_index(
            "ix_asset_rate_quote_asset_id", "asset_rate", ["quote_asset_id"], unique=False
        )
        op.create_index("ix_asset_rate_as_of", "asset_rate", ["as_of"], unique=False)

    _set_valuation_columns(bind, present=False)
    _install_triggers_for_current_schema(bind)


def downgrade() -> None:
    bind = op.get_bind()
    _begin_revision_transaction(bind)

    if "asset_rate" in set(sa.inspect(bind).get_table_names()):
        op.drop_table("asset_rate")

    _set_valuation_columns(bind, present=True)
    _install_triggers_for_current_schema(bind)
