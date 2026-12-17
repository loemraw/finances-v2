"""Add Plaid item, account, security, holding, and transaction link tables.

Revision ID: 0009_plaid_integration
Revises: 0008_unknown_asset
Create Date: 2026-12-17
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.ledger import install_ledger_triggers_for_current_schema

revision: str = "0009_plaid_integration"
down_revision: str | Sequence[str] | None = "0008_unknown_asset"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Dependency order: later tables reference earlier ones.
_TABLES = ("plaid_item", "plaid_account", "plaid_security", "plaid_holding", "plaid_transaction")


def _timestamps() -> list[sa.Column[str]]:
    return [
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.Column("updated_at", sa.String(length=32), nullable=False),
    ]


def _create_plaid_item() -> None:
    op.create_table(
        "plaid_item",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("external_item_id", sa.String(length=128), nullable=False),
        sa.Column("access_token_encrypted", sa.Text(), nullable=True),
        sa.Column("institution_id", sa.String(length=128), nullable=True),
        sa.Column("institution_name", sa.String(length=120), nullable=True),
        sa.Column(
            "status", sa.String(length=32), nullable=False, server_default=sa.text("'active'")
        ),
        sa.Column("products_json", sa.Text(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column(
            "available_products_json", sa.Text(), nullable=False, server_default=sa.text("'[]'")
        ),
        sa.Column("transactions_cursor", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("last_synced_at", sa.String(length=32), nullable=True),
        sa.Column("last_sync_error_at", sa.String(length=32), nullable=True),
        sa.Column("disconnected_at", sa.String(length=32), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("external_item_id", name="uq_plaid_item_external_item_id"),
        sa.CheckConstraint(
            "status IN ('active', 'login_required', 'error', 'disconnected')",
            name="ck_plaid_item_status",
        ),
    )


def _create_plaid_account() -> None:
    op.create_table(
        "plaid_account",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("plaid_item_id", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("external_account_id", sa.String(length=128), nullable=False),
        sa.Column("plaid_name", sa.String(length=120), nullable=False),
        sa.Column("official_name", sa.String(length=200), nullable=True),
        sa.Column("plaid_type", sa.String(length=32), nullable=False),
        sa.Column("plaid_subtype", sa.String(length=64), nullable=True),
        sa.Column("iso_currency_code", sa.String(length=16), nullable=True),
        sa.Column("unofficial_currency_code", sa.String(length=32), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("account_id", name="uq_plaid_account_account_id"),
        sa.UniqueConstraint("external_account_id", name="uq_plaid_account_external_account_id"),
        sa.ForeignKeyConstraint(
            ["plaid_item_id"], ["plaid_item.id"], name="fk_plaid_account_plaid_item_id"
        ),
        sa.ForeignKeyConstraint(["account_id"], ["account.id"], name="fk_plaid_account_account_id"),
    )
    op.create_index("ix_plaid_account_plaid_item_id", "plaid_account", ["plaid_item_id"])


def _create_plaid_security() -> None:
    op.create_table(
        "plaid_security",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("external_security_id", sa.String(length=128), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("ticker_symbol", sa.String(length=32), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=True),
        sa.Column("plaid_type", sa.String(length=64), nullable=True),
        sa.Column("is_cash_equivalent", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("iso_currency_code", sa.String(length=16), nullable=True),
        sa.Column("unofficial_currency_code", sa.String(length=32), nullable=True),
        sa.Column("cusip", sa.String(length=32), nullable=True),
        sa.Column("isin", sa.String(length=32), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("external_security_id", name="uq_plaid_security_external_security_id"),
        sa.ForeignKeyConstraint(["asset_id"], ["asset.id"], name="fk_plaid_security_asset_id"),
    )
    op.create_index("ix_plaid_security_asset_id", "plaid_security", ["asset_id"])


def _create_plaid_holding() -> None:
    op.create_table(
        "plaid_holding",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("plaid_account_id", sa.Integer(), nullable=False),
        sa.Column("external_key", sa.String(length=160), nullable=False),
        sa.Column("holding_id", sa.Integer(), nullable=False),
        sa.Column("imported_asset_id", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint(
            "plaid_account_id", "external_key", name="uq_plaid_holding_account_key"
        ),
        sa.ForeignKeyConstraint(
            ["plaid_account_id"], ["plaid_account.id"], name="fk_plaid_holding_plaid_account_id"
        ),
        sa.ForeignKeyConstraint(["holding_id"], ["holding.id"], name="fk_plaid_holding_holding_id"),
        sa.ForeignKeyConstraint(
            ["imported_asset_id"], ["asset.id"], name="fk_plaid_holding_imported_asset_id"
        ),
    )
    for col in ("plaid_account_id", "holding_id", "imported_asset_id"):
        op.create_index(f"ix_plaid_holding_{col}", "plaid_holding", [col])


def _create_plaid_transaction() -> None:
    op.create_table(
        "plaid_transaction",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("plaid_item_id", sa.Integer(), nullable=False),
        sa.Column("transaction_id", sa.Integer(), nullable=False),
        sa.Column("external_transaction_id", sa.String(length=128), nullable=False),
        sa.Column("plaid_account_id", sa.String(length=128), nullable=False),
        sa.Column("imported_asset_id", sa.Integer(), nullable=False),
        sa.Column("authorized_date", sa.String(length=10), nullable=True),
        sa.Column("plaid_name", sa.String(length=200), nullable=True),
        sa.Column("merchant_name", sa.String(length=160), nullable=True),
        sa.Column("personal_finance_category_primary", sa.String(length=64), nullable=True),
        sa.Column("personal_finance_category_detailed", sa.String(length=96), nullable=True),
        sa.Column("payment_channel", sa.String(length=32), nullable=True),
        sa.Column("raw_amount", sa.Text(), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("transaction_id", name="uq_plaid_transaction_transaction_id"),
        sa.UniqueConstraint(
            "external_transaction_id", name="uq_plaid_transaction_external_transaction_id"
        ),
        sa.ForeignKeyConstraint(
            ["plaid_item_id"], ["plaid_item.id"], name="fk_plaid_transaction_plaid_item_id"
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"], ["transaction.id"], name="fk_plaid_transaction_transaction_id"
        ),
        sa.ForeignKeyConstraint(
            ["imported_asset_id"], ["asset.id"], name="fk_plaid_transaction_imported_asset_id"
        ),
    )
    for col in ("plaid_item_id", "imported_asset_id"):
        op.create_index(f"ix_plaid_transaction_{col}", "plaid_transaction", [col])


_CREATORS = {
    "plaid_item": _create_plaid_item,
    "plaid_account": _create_plaid_account,
    "plaid_security": _create_plaid_security,
    "plaid_holding": _create_plaid_holding,
    "plaid_transaction": _create_plaid_transaction,
}


def _begin_revision_transaction(bind: sa.Connection) -> None:
    """Run this whole revision, including Alembic's version stamp, in one SQLite transaction."""
    if not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")


def upgrade() -> None:
    bind = op.get_bind()
    _begin_revision_transaction(bind)

    # Revision 0001 creates all current tables on fresh installs; create any missing ones here.
    existing_tables = set(sa.inspect(bind).get_table_names())
    for table_name in _TABLES:
        if table_name not in existing_tables:
            _CREATORS[table_name]()

    install_ledger_triggers_for_current_schema(bind)


def downgrade() -> None:
    bind = op.get_bind()
    _begin_revision_transaction(bind)

    existing_tables = set(sa.inspect(bind).get_table_names())
    for table_name in reversed(_TABLES):
        if table_name in existing_tables:
            op.drop_table(table_name)

    install_ledger_triggers_for_current_schema(bind)
