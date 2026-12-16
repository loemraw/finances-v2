"""Add category_group, category, tag, transaction, and transaction_tag tables.

Revision ID: 0003_transactions_categories_tags
Revises: 0002_accounts_and_holdings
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

revision: str = "0003_transactions_categories_tags"
down_revision: str | Sequence[str] | None = "0002_accounts_and_holdings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _install_triggers_for_existing_tables(bind: sa.Connection) -> None:
    existing_tables = set(sa.inspect(bind).get_table_names())
    filtered_meta = sa.MetaData()
    for table in Base.metadata.sorted_tables:
        if table.name in existing_tables:
            table.to_metadata(filtered_meta)
    install_ledger_triggers(bind, filtered_meta)


def upgrade() -> None:
    bind = op.get_bind()
    existing_tables = set(sa.inspect(bind).get_table_names())

    if "category_group" not in existing_tables:
        op.create_table(
            "category_group",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("name", sa.String(length=80), nullable=False),
            sa.Column("kind", sa.String(length=16), nullable=False),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column(
                "status", sa.String(length=16), nullable=False, server_default=sa.text("'active'")
            ),
            sa.Column("archived_at", sa.String(length=32), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("updated_at", sa.String(length=32), nullable=False),
            sa.CheckConstraint("kind IN ('expense', 'income')", name="ck_category_group_kind"),
            sa.CheckConstraint("status IN ('active', 'archived')", name="ck_category_group_status"),
        )
        op.create_index(
            "uq_category_group_name_lower",
            "category_group",
            [sa.text("LOWER(name)")],
            unique=True,
        )

    if "category" not in existing_tables:
        op.create_table(
            "category",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("group_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=80), nullable=False),
            sa.Column(
                "exclude_from_totals",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            ),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column(
                "status", sa.String(length=16), nullable=False, server_default=sa.text("'active'")
            ),
            sa.Column("archived_at", sa.String(length=32), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("updated_at", sa.String(length=32), nullable=False),
            sa.ForeignKeyConstraint(
                ["group_id"], ["category_group.id"], name="fk_category_group_id"
            ),
            sa.CheckConstraint("status IN ('active', 'archived')", name="ck_category_status"),
        )
        op.create_index("ix_category_group_id", "category", ["group_id"], unique=False)
        op.create_index(
            "uq_category_group_id_name_lower",
            "category",
            ["group_id", sa.text("LOWER(name)")],
            unique=True,
        )

    if "tag" not in existing_tables:
        op.create_table(
            "tag",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("name", sa.String(length=50), nullable=False),
            sa.Column(
                "status", sa.String(length=16), nullable=False, server_default=sa.text("'active'")
            ),
            sa.Column("archived_at", sa.String(length=32), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("updated_at", sa.String(length=32), nullable=False),
            sa.CheckConstraint("status IN ('active', 'archived')", name="ck_tag_status"),
        )
        op.create_index(
            "uq_tag_name_lower",
            "tag",
            [sa.text("LOWER(name)")],
            unique=True,
        )

    if "transaction" not in existing_tables:
        op.create_table(
            "transaction",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("account_id", sa.Integer(), nullable=False),
            sa.Column("parent_transaction_id", sa.Integer(), nullable=True),
            sa.Column(
                "is_split_parent",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            ),
            sa.Column("date", sa.String(length=10), nullable=False),
            sa.Column("amount_cents", sa.Integer(), nullable=False),
            sa.Column(
                "currency", sa.String(length=3), nullable=False, server_default=sa.text("'USD'")
            ),
            sa.Column("payee", sa.String(length=160), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("category_id", sa.Integer(), nullable=True),
            sa.Column(
                "status", sa.String(length=16), nullable=False, server_default=sa.text("'cleared'")
            ),
            sa.Column("reviewed", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("is_transfer", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("transfer_transaction_id", sa.Integer(), nullable=True),
            sa.Column(
                "source", sa.String(length=32), nullable=False, server_default=sa.text("'manual'")
            ),
            sa.Column("deleted_at", sa.String(length=32), nullable=True),
            sa.Column(
                "deleted_with_parent",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            ),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("updated_at", sa.String(length=32), nullable=False),
            sa.ForeignKeyConstraint(
                ["account_id"], ["account.id"], name="fk_transaction_account_id"
            ),
            sa.ForeignKeyConstraint(
                ["parent_transaction_id"],
                ["transaction.id"],
                name="fk_transaction_parent_transaction_id",
            ),
            sa.ForeignKeyConstraint(
                ["category_id"], ["category.id"], name="fk_transaction_category_id"
            ),
            sa.ForeignKeyConstraint(
                ["transfer_transaction_id"],
                ["transaction.id"],
                name="fk_transaction_transfer_transaction_id",
            ),
            sa.UniqueConstraint(
                "transfer_transaction_id", name="uq_transaction_transfer_transaction_id"
            ),
            sa.CheckConstraint(
                "status IN ('pending', 'cleared', 'reconciled')", name="ck_transaction_status"
            ),
            sa.CheckConstraint(
                "NOT (is_split_parent = 1 AND parent_transaction_id IS NOT NULL)",
                name="ck_transaction_split_depth",
            ),
            sa.CheckConstraint(
                "NOT (is_split_parent = 1 AND category_id IS NOT NULL)",
                name="ck_transaction_split_parent_no_category",
            ),
            sa.CheckConstraint(
                "NOT (is_split_parent = 1 AND is_transfer = 1)",
                name="ck_transaction_split_parent_no_transfer",
            ),
            sa.CheckConstraint(
                "NOT (is_transfer = 1 AND category_id IS NOT NULL)",
                name="ck_transaction_transfer_no_category",
            ),
            sa.CheckConstraint(
                "transfer_transaction_id IS NULL OR is_transfer = 1",
                name="ck_transaction_transfer_link_requires_flag",
            ),
            sa.CheckConstraint(
                "transfer_transaction_id IS NULL OR transfer_transaction_id != id",
                name="ck_transaction_no_self_transfer",
            ),
            sa.CheckConstraint(
                "parent_transaction_id IS NULL OR parent_transaction_id != id",
                name="ck_transaction_no_self_parent",
            ),
            sa.CheckConstraint(
                "deleted_with_parent = 0 "
                "OR (parent_transaction_id IS NOT NULL AND deleted_at IS NOT NULL)",
                name="ck_transaction_deleted_with_parent",
            ),
        )
        op.create_index("ix_transaction_account_id", "transaction", ["account_id"], unique=False)
        op.create_index(
            "ix_transaction_parent_transaction_id",
            "transaction",
            ["parent_transaction_id"],
            unique=False,
        )
        op.create_index("ix_transaction_date", "transaction", ["date"], unique=False)
        op.create_index("ix_transaction_category_id", "transaction", ["category_id"], unique=False)
        op.create_index("ix_transaction_deleted_at", "transaction", ["deleted_at"], unique=False)
        op.create_index(
            "ix_transaction_account_date_id",
            "transaction",
            ["account_id", "date", "id"],
            unique=False,
        )
        op.create_index("ix_transaction_date_id", "transaction", ["date", "id"], unique=False)
        op.create_index(
            "ix_transaction_parent_deleted",
            "transaction",
            ["parent_transaction_id", "deleted_at"],
            unique=False,
        )

    if "transaction_tag" not in existing_tables:
        op.create_table(
            "transaction_tag",
            sa.Column("transaction_id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("tag_id", sa.Integer(), primary_key=True, nullable=False),
            sa.ForeignKeyConstraint(
                ["transaction_id"], ["transaction.id"], name="fk_transaction_tag_transaction_id"
            ),
            sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name="fk_transaction_tag_tag_id"),
        )
        op.create_index("ix_transaction_tag_tag_id", "transaction_tag", ["tag_id"], unique=False)

    _install_triggers_for_existing_tables(bind)


def downgrade() -> None:
    bind = op.get_bind()
    existing_tables = set(sa.inspect(bind).get_table_names())

    for table_name in (
        "transaction_tag",
        "transaction",
        "tag",
        "category",
        "category_group",
    ):
        if table_name in existing_tables:
            op.drop_table(table_name)

    _install_triggers_for_existing_tables(bind)
