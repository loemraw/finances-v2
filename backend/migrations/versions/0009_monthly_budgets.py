"""Drop category_group.kind and add monthly budget targets and account opt-outs.

Downgrade marks every category group as an expense group.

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
    """Run this whole revision, including Alembic's version stamp, in one SQLite transaction."""
    bind = op.get_bind()
    if not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")
    return bind


def _set_group_kind(bind: sa.Connection, *, present: bool) -> None:
    """Rebuild category_group with or without kind.

    Dropping the old table relies on foreign key enforcement being off (env.py never enables
    it): `category` references it.
    """
    if bind.exec_driver_sql("PRAGMA foreign_keys").scalar():
        raise RuntimeError("Rebuilding category_group requires PRAGMA foreign_keys=OFF")
    # SQLAlchemy cannot reflect expression indexes on SQLite, so the rebuild would lose this one.
    op.drop_index("uq_category_group_name_lower", table_name="category_group")
    with op.batch_alter_table("category_group", recreate="always") as batch_op:
        if present:
            batch_op.add_column(
                sa.Column("kind", sa.String(16), nullable=False, server_default="expense"),
                insert_after="name",
            )
            batch_op.create_check_constraint(
                "ck_category_group_kind", "kind IN ('expense', 'income')"
            )
        else:
            batch_op.drop_constraint("ck_category_group_kind", type_="check")
            batch_op.drop_column("kind")
    op.create_index(
        "uq_category_group_name_lower", "category_group", [sa.text("LOWER(name)")], unique=True
    )


def upgrade() -> None:
    bind = _begin_revision_transaction()
    # 0001 creates a fresh database from the current ORM metadata, which is already in this shape.
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "kind" in {column["name"] for column in inspector.get_columns("category_group")}:
        _set_group_kind(bind, present=False)

    if "budget_amount" not in tables:
        op.create_table(
            "budget_amount",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("category_id", sa.Integer(), nullable=False),
            sa.Column("asset_id", sa.Integer(), nullable=True),
            sa.Column("month", sa.String(7), nullable=False),
            sa.Column("applies", sa.String(16), nullable=False),
            sa.Column("amount", sa.Text(), nullable=True),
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
            sa.CheckConstraint(
                "(amount IS NULL) = (asset_id IS NULL)", name="ck_budget_amount_asset_with_amount"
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
    _set_group_kind(bind, present=True)
    install_ledger_triggers_for_current_schema(bind)
