"""Add monthly expense targets and budget account opt-outs.

Revision ID: 0009_monthly_budgets
Revises: 0008_unknown_asset
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.ledger import install_ledger_triggers_for_current_schema

revision = "0009_monthly_budgets"
down_revision = "0008_unknown_asset"
branch_labels = None
depends_on = None


def _begin_revision_transaction() -> sa.Connection:
    bind = op.get_bind()
    if not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")
    return bind


def upgrade() -> None:
    bind = _begin_revision_transaction()
    # 0001 creates a fresh database from the current ORM metadata.
    tables = set(sa.inspect(bind).get_table_names())
    if "budget_amount" not in tables:
        op.create_table(
            "budget_amount",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("category_id", sa.Integer(), nullable=False),
            sa.Column("asset_id", sa.Integer(), nullable=False),
            sa.Column("month", sa.String(7), nullable=False),
            sa.Column("applies", sa.String(16), nullable=False),
            sa.Column("amount", sa.Text(), nullable=False),
            sa.Column("created_at", sa.String(32), nullable=False),
            sa.Column("updated_at", sa.String(32), nullable=False),
            sa.ForeignKeyConstraint(
                ["category_id"], ["category.id"], name="fk_budget_amount_category_id"
            ),
            sa.ForeignKeyConstraint(["asset_id"], ["asset.id"], name="fk_budget_amount_asset_id"),
            sa.UniqueConstraint(
                "category_id", "month", "applies", name="uq_budget_amount_cat_month_applies"
            ),
            sa.CheckConstraint(
                "LENGTH(month) = 7 AND substr(month, 5, 1) = '-'", name="ck_budget_amount_month_fmt"
            ),
            sa.CheckConstraint(
                "applies IN ('onward', 'this_month')", name="ck_budget_amount_applies"
            ),
        )
        op.create_index("ix_budget_amount_cat_month", "budget_amount", ["category_id", "month"])
        op.create_index("ix_budget_amount_asset_id", "budget_amount", ["asset_id"])

    if "budget_excluded_account" not in tables:
        op.create_table(
            "budget_excluded_account",
            sa.Column("account_id", sa.Integer(), primary_key=True, autoincrement=False),
            sa.Column("created_at", sa.String(32), nullable=False),
            sa.ForeignKeyConstraint(
                ["account_id"], ["account.id"], name="fk_budget_excluded_account_account_id"
            ),
        )

    install_ledger_triggers_for_current_schema(bind)


def downgrade() -> None:
    bind = _begin_revision_transaction()
    op.drop_table("budget_excluded_account")
    op.drop_table("budget_amount")
    install_ledger_triggers_for_current_schema(bind)
