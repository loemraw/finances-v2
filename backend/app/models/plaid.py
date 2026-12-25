"""ORM models linking Plaid items, accounts, securities, holdings, and transactions to
the universal provider-free tables.

Plaid's account and transaction IDs belong to one item: a bank that is disconnected and added
again may reuse them, so always look them up together with the item.
"""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class PlaidItem(Base):
    """One Plaid Item (a login at one institution) and its encrypted access token."""

    __tablename__ = "plaid_item"
    __table_args__ = (
        UniqueConstraint("external_item_id", name="uq_plaid_item_external_item_id"),
        CheckConstraint(
            "status IN ('active', 'login_required', 'error', 'disconnected')",
            name="ck_plaid_item_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    external_item_id: Mapped[str] = mapped_column(String(128), nullable=False)
    access_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    institution_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    institution_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="active", server_default=text("'active'")
    )
    products_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default=text("'[]'")
    )
    available_products_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default=text("'[]'")
    )
    transactions_cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_synced_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_sync_error_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    disconnected_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)


class PlaidAccount(Base):
    """1:1 link from a Plaid account_id to a universal account."""

    __tablename__ = "plaid_account"
    __table_args__ = (
        UniqueConstraint("account_id", name="uq_plaid_account_account_id"),
        UniqueConstraint(
            "plaid_item_id", "external_account_id", name="uq_plaid_account_item_external_account_id"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plaid_item_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("plaid_item.id", name="fk_plaid_account_plaid_item_id"),
        nullable=False,
        index=True,
    )
    account_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("account.id", name="fk_plaid_account_account_id"),
        nullable=False,
    )
    external_account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    plaid_name: Mapped[str] = mapped_column(String(120), nullable=False)
    official_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    plaid_type: Mapped[str] = mapped_column(String(32), nullable=False)
    plaid_subtype: Mapped[str | None] = mapped_column(String(64), nullable=True)
    iso_currency_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    unofficial_currency_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)


class PlaidSecurity(Base):
    """Many-to-one mapping from a Plaid security_id to a universal asset.

    `own_asset_id` is the asset made for this security alone because Plaid sent nothing that
    identifies it. It stays set if Plaid identifies the security later. `asset_id` is null for a
    cash security that only its holdings give a currency.
    """

    __tablename__ = "plaid_security"
    __table_args__ = (
        UniqueConstraint("external_security_id", name="uq_plaid_security_external_security_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    external_security_id: Mapped[str] = mapped_column(String(128), nullable=False)
    asset_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("asset.id", name="fk_plaid_security_asset_id"),
        nullable=True,
        index=True,
    )
    own_asset_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("asset.id", name="fk_plaid_security_own_asset_id"),
        nullable=True,
    )
    ticker_symbol: Mapped[str | None] = mapped_column(String(32), nullable=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    plaid_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_cash_equivalent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    iso_currency_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    unofficial_currency_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cusip: Mapped[str | None] = mapped_column(String(32), nullable=True)
    isin: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)


class PlaidHolding(Base):
    """Links one synced Plaid balance or security position on a Plaid account to a holding.

    `imported_asset_id` is the asset Plaid last assigned, so a user's manual change of
    `holding.asset_id` is detectable and preserved across re-syncs.
    """

    __tablename__ = "plaid_holding"
    __table_args__ = (
        UniqueConstraint("plaid_account_id", "external_key", name="uq_plaid_holding_account_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plaid_account_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("plaid_account.id", name="fk_plaid_holding_plaid_account_id"),
        nullable=False,
        index=True,
    )
    external_key: Mapped[str] = mapped_column(String(160), nullable=False)
    holding_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("holding.id", name="fk_plaid_holding_holding_id"),
        nullable=False,
        index=True,
    )
    imported_asset_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("asset.id", name="fk_plaid_holding_imported_asset_id"),
        nullable=False,
        index=True,
    )
    iso_currency_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    unofficial_currency_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)


class PlaidTransaction(Base):
    """1:1 mapping from a Plaid transaction_id to a universal transaction plus Plaid metadata.

    Always holds Plaid's latest values, so comparing `raw_amount`, `raw_date`, and
    `imported_asset_id` with the transaction shows which fields the user changed.
    """

    __tablename__ = "plaid_transaction"
    __table_args__ = (
        UniqueConstraint("transaction_id", name="uq_plaid_transaction_transaction_id"),
        UniqueConstraint(
            "plaid_item_id",
            "external_transaction_id",
            name="uq_plaid_transaction_item_external_transaction_id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plaid_item_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("plaid_item.id", name="fk_plaid_transaction_plaid_item_id"),
        nullable=False,
        index=True,
    )
    transaction_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("transaction.id", name="fk_plaid_transaction_transaction_id"),
        nullable=False,
    )
    external_transaction_id: Mapped[str] = mapped_column(String(128), nullable=False)
    plaid_account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    imported_asset_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("asset.id", name="fk_plaid_transaction_imported_asset_id"),
        nullable=False,
        index=True,
    )
    raw_date: Mapped[str] = mapped_column(String(10), nullable=False)
    iso_currency_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    unofficial_currency_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    authorized_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    plaid_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    merchant_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    personal_finance_category_primary: Mapped[str | None] = mapped_column(String(64), nullable=True)
    personal_finance_category_detailed: Mapped[str | None] = mapped_column(
        String(96), nullable=True
    )
    payment_channel: Mapped[str | None] = mapped_column(String(32), nullable=True)
    raw_amount: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)
