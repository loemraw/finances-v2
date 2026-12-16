"""Add manual assets, accounts, holdings, and holding_snapshot tables.

Revision ID: 0002_accounts_and_holdings
Revises: 0001_initial_schema
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app import models
from app.db import Base
from app.ledger import install_ledger_triggers

_ = models.__all__

revision: str = "0002_accounts_and_holdings"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    existing_tables = set(sa.inspect(bind).get_table_names())

    if "asset" not in existing_tables:
        op.create_table(
            "asset",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("name", sa.String(length=120), nullable=False),
            sa.Column("symbol", sa.String(length=32), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("updated_at", sa.String(length=32), nullable=False),
            sa.UniqueConstraint("symbol", name="uq_asset_symbol"),
        )

    if "account" not in existing_tables:
        op.create_table(
            "account",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("name", sa.String(length=120), nullable=False),
            sa.Column(
                "source", sa.String(length=32), nullable=False, server_default=sa.text("'manual'")
            ),
            sa.Column("institution_name", sa.String(length=120), nullable=True),
            sa.Column("mask", sa.String(length=16), nullable=True),
            sa.Column(
                "status", sa.String(length=16), nullable=False, server_default=sa.text("'active'")
            ),
            sa.Column("archived_at", sa.String(length=32), nullable=True),
            sa.Column(
                "include_in_net_worth",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
            ),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("updated_at", sa.String(length=32), nullable=False),
            sa.CheckConstraint("status IN ('active', 'archived')", name="ck_account_status"),
        )

    if "holding" not in existing_tables:
        op.create_table(
            "holding",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("account_id", sa.Integer(), nullable=False),
            sa.Column("asset_id", sa.Integer(), nullable=False),
            sa.Column(
                "source", sa.String(length=32), nullable=False, server_default=sa.text("'manual'")
            ),
            sa.Column("quantity", sa.Text(), nullable=False),
            sa.Column("market_value_cents", sa.Integer(), nullable=True),
            sa.Column("valuation_currency", sa.String(length=3), nullable=True),
            sa.Column("as_of", sa.String(length=32), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("updated_at", sa.String(length=32), nullable=False),
            sa.ForeignKeyConstraint(["account_id"], ["account.id"], name="fk_holding_account_id"),
            sa.ForeignKeyConstraint(["asset_id"], ["asset.id"], name="fk_holding_asset_id"),
            sa.UniqueConstraint("account_id", "asset_id", name="uq_holding_account_asset"),
            sa.CheckConstraint(
                "(market_value_cents IS NULL AND valuation_currency IS NULL) "
                "OR (market_value_cents IS NOT NULL AND valuation_currency IS NOT NULL)",
                name="ck_holding_valuation_pair",
            ),
        )
        op.create_index("ix_holding_account_id", "holding", ["account_id"], unique=False)
        op.create_index("ix_holding_asset_id", "holding", ["asset_id"], unique=False)

    if "holding_snapshot" not in existing_tables:
        op.create_table(
            "holding_snapshot",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("holding_id", sa.Integer(), nullable=False),
            sa.Column("quantity", sa.Text(), nullable=False),
            sa.Column("market_value_cents", sa.Integer(), nullable=True),
            sa.Column("valuation_currency", sa.String(length=3), nullable=True),
            sa.Column("as_of", sa.String(length=32), nullable=False),
            sa.Column(
                "source", sa.String(length=32), nullable=False, server_default=sa.text("'manual'")
            ),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.ForeignKeyConstraint(
                ["holding_id"], ["holding.id"], name="fk_holding_snapshot_holding_id"
            ),
            sa.CheckConstraint(
                "(market_value_cents IS NULL AND valuation_currency IS NULL) "
                "OR (market_value_cents IS NOT NULL AND valuation_currency IS NOT NULL)",
                name="ck_holding_snapshot_valuation_pair",
            ),
        )
        op.create_index(
            "ix_holding_snapshot_holding_id", "holding_snapshot", ["holding_id"], unique=False
        )
        op.create_index("ix_holding_snapshot_as_of", "holding_snapshot", ["as_of"], unique=False)
        op.create_index(
            "ix_holding_snapshot_holding_as_of_id",
            "holding_snapshot",
            ["holding_id", "as_of", "id"],
            unique=False,
        )

    install_ledger_triggers(bind, Base.metadata)


def downgrade() -> None:
    bind = op.get_bind()
    existing_tables = set(sa.inspect(bind).get_table_names())

    for table_name in ("holding_snapshot", "holding", "account", "asset"):
        if table_name in existing_tables:
            op.drop_table(table_name)

    remaining_tables = set(sa.inspect(bind).get_table_names())
    remaining_meta = sa.MetaData()
    for table in Base.metadata.sorted_tables:
        if table.name in remaining_tables:
            table.to_metadata(remaining_meta)
    install_ledger_triggers(bind, remaining_meta)
