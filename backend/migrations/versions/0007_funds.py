"""Add Funds settings and the allocation graph.

Revision ID: 0007_funds
Revises: 0006_drop_account_category_flags
Create Date: 2026-12-17
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.ledger import install_ledger_triggers_for_current_schema

revision: str = "0007_funds"
down_revision: str | Sequence[str] | None = "0006_drop_account_category_flags"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RULE_CHECK = (
    "(rule_kind='asset' AND asset_id IS NOT NULL AND quantity IS NULL"
    " AND percent IS NULL AND priority IS NULL)"
    " OR (rule_kind='fixed' AND asset_id IS NOT NULL AND quantity IS NOT NULL"
    " AND CAST(quantity AS REAL)>0 AND percent IS NULL"
    " AND priority IS NOT NULL AND priority>=1)"
    " OR (rule_kind='percent' AND asset_id IS NULL AND quantity IS NULL AND priority IS NULL"
    " AND percent IS NOT NULL AND CAST(percent AS REAL)>0 AND CAST(percent AS REAL)<=100)"
    " OR (rule_kind='remainder' AND asset_id IS NULL AND quantity IS NULL"
    " AND priority IS NULL AND percent IS NULL)"
)


def _create_allocation_node_table(table_name: str) -> None:
    op.create_table(
        table_name,
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("archived_at", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.Column("updated_at", sa.String(length=32), nullable=False),
        sa.CheckConstraint("status IN ('active','archived')", name=f"ck_{table_name}_status"),
        sa.CheckConstraint("length(notes) <= 2000", name=f"ck_{table_name}_notes"),
    )
    op.create_index(
        f"uq_{table_name}_name_lower", table_name, [sa.text("lower(name)")], unique=True
    )


def upgrade() -> None:
    bind = op.get_bind()
    if not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")

    # Revision 0001 creates all current tables on fresh installs; create any missing ones here.
    existing_tables = set(sa.inspect(bind).get_table_names())

    for node_table in ("fund", "allocation_pool"):
        if node_table not in existing_tables:
            _create_allocation_node_table(node_table)

    if "fund_excluded_account" not in existing_tables:
        op.create_table(
            "fund_excluded_account",
            sa.Column("account_id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.ForeignKeyConstraint(
                ["account_id"], ["account.id"], name="fk_fund_excluded_account_account_id"
            ),
        )

    if "allocation_edge" not in existing_tables:
        op.create_table(
            "allocation_edge",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("source_account_id", sa.Integer(), nullable=True),
            sa.Column("source_pool_id", sa.Integer(), nullable=True),
            sa.Column("target_pool_id", sa.Integer(), nullable=True),
            sa.Column("target_fund_id", sa.Integer(), nullable=True),
            sa.Column("rule_kind", sa.String(length=16), nullable=False),
            sa.Column("asset_id", sa.Integer(), nullable=True),
            sa.Column("quantity", sa.Text(), nullable=True),
            sa.Column("percent", sa.Text(), nullable=True),
            sa.Column("priority", sa.Integer(), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("updated_at", sa.String(length=32), nullable=False),
            sa.CheckConstraint(
                "(source_account_id IS NULL) != (source_pool_id IS NULL)",
                name="ck_allocation_edge_single_source",
            ),
            sa.CheckConstraint(
                "(target_fund_id IS NULL) != (target_pool_id IS NULL)",
                name="ck_allocation_edge_single_target",
            ),
            sa.CheckConstraint(
                "source_pool_id != target_pool_id", name="ck_allocation_edge_no_self_loop"
            ),
            sa.CheckConstraint("length(note) <= 500", name="ck_allocation_edge_note"),
            sa.CheckConstraint(_RULE_CHECK, name="ck_allocation_edge_rule"),
            sa.ForeignKeyConstraint(
                ["source_account_id"], ["account.id"], name="fk_allocation_edge_source_account_id"
            ),
            sa.ForeignKeyConstraint(
                ["source_pool_id"],
                ["allocation_pool.id"],
                name="fk_allocation_edge_source_pool_id",
            ),
            sa.ForeignKeyConstraint(
                ["target_pool_id"],
                ["allocation_pool.id"],
                name="fk_allocation_edge_target_pool_id",
            ),
            sa.ForeignKeyConstraint(
                ["target_fund_id"], ["fund.id"], name="fk_allocation_edge_target_fund_id"
            ),
            sa.ForeignKeyConstraint(["asset_id"], ["asset.id"], name="fk_allocation_edge_asset_id"),
        )
        for col in ("source_account_id", "source_pool_id", "target_pool_id", "target_fund_id"):
            op.create_index(f"ix_allocation_edge_{col}", "allocation_edge", [col], unique=False)
        for source in ("source_account_id", "source_pool_id"):
            for kind, fields in (
                ("asset", ["asset_id"]),
                ("fixed", ["priority"]),
                ("remainder", []),
            ):
                op.create_index(
                    f"uq_allocation_edge_{source}_{kind}",
                    "allocation_edge",
                    [source, *fields],
                    unique=True,
                    sqlite_where=sa.text(f"rule_kind = '{kind}' AND {source} IS NOT NULL"),
                )

    install_ledger_triggers_for_current_schema(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")

    existing_tables = set(sa.inspect(bind).get_table_names())
    for table_name in ("allocation_edge", "fund_excluded_account", "allocation_pool", "fund"):
        if table_name in existing_tables:
            op.drop_table(table_name)

    install_ledger_triggers_for_current_schema(bind)
