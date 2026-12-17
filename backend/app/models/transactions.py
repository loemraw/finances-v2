"""ORM models for category groups, categories, tags, transactions, and transaction tags."""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base
from .accounts import Account, Asset


class CategoryGroup(Base):
    """Top-level grouping of income or expense categories (soft-archived only)."""

    __tablename__ = "category_group"
    __table_args__ = (
        CheckConstraint("kind IN ('expense', 'income')", name="ck_category_group_kind"),
        CheckConstraint("status IN ('active', 'archived')", name="ck_category_group_status"),
        Index("uq_category_group_name_lower", text("LOWER(name)"), unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default=text("'active'")
    )
    archived_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)

    categories: Mapped[list[Category]] = relationship(back_populates="group")


class Category(Base):
    """Transaction category belonging to a category group (soft-archived only)."""

    __tablename__ = "category"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'archived')", name="ck_category_status"),
        Index("uq_category_group_id_name_lower", "group_id", text("LOWER(name)"), unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("category_group.id", name="fk_category_group_id"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    exclude_from_totals: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default=text("'active'")
    )
    archived_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)

    group: Mapped[CategoryGroup] = relationship(back_populates="categories")


class Tag(Base):
    """Cross-cutting label attached to leaf transactions (soft-archived only)."""

    __tablename__ = "tag"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'archived')", name="ck_tag_status"),
        Index("uq_tag_name_lower", text("LOWER(name)"), unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default=text("'active'")
    )
    archived_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)


class Transaction(Base):
    """Account cash-flow transaction supporting 1-level splits, transfers, and soft-delete."""

    __tablename__ = "transaction"
    __table_args__ = (
        UniqueConstraint("transfer_transaction_id", name="uq_transaction_transfer_transaction_id"),
        CheckConstraint(
            "status IN ('pending', 'cleared', 'reconciled')", name="ck_transaction_status"
        ),
        CheckConstraint(
            "NOT (is_split_parent = 1 AND parent_transaction_id IS NOT NULL)",
            name="ck_transaction_split_depth",
        ),
        CheckConstraint(
            "NOT (is_split_parent = 1 AND category_id IS NOT NULL)",
            name="ck_transaction_split_parent_no_category",
        ),
        CheckConstraint(
            "NOT (is_split_parent = 1 AND is_transfer = 1)",
            name="ck_transaction_split_parent_no_transfer",
        ),
        CheckConstraint(
            "NOT (is_transfer = 1 AND category_id IS NOT NULL)",
            name="ck_transaction_transfer_no_category",
        ),
        CheckConstraint(
            "transfer_transaction_id IS NULL OR is_transfer = 1",
            name="ck_transaction_transfer_link_requires_flag",
        ),
        CheckConstraint(
            "transfer_transaction_id IS NULL OR transfer_transaction_id != id",
            name="ck_transaction_no_self_transfer",
        ),
        CheckConstraint(
            "parent_transaction_id IS NULL OR parent_transaction_id != id",
            name="ck_transaction_no_self_parent",
        ),
        CheckConstraint(
            "deleted_with_parent = 0 "
            "OR (parent_transaction_id IS NOT NULL AND deleted_at IS NOT NULL)",
            name="ck_transaction_deleted_with_parent",
        ),
        Index("ix_transaction_account_date_id", "account_id", "date", "id"),
        Index("ix_transaction_date_id", "date", "id"),
        Index("ix_transaction_parent_deleted", "parent_transaction_id", "deleted_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("account.id", name="fk_transaction_account_id"),
        nullable=False,
    )
    parent_transaction_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("transaction.id", name="fk_transaction_parent_transaction_id"),
        nullable=True,
    )
    is_split_parent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    date: Mapped[str] = mapped_column(String(10), nullable=False)
    asset_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("asset.id", name="fk_transaction_asset_id"),
        nullable=False,
        index=True,
    )
    amount: Mapped[str] = mapped_column(Text, nullable=False)
    payee: Mapped[str | None] = mapped_column(String(160), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    category_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("category.id", name="fk_transaction_category_id"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="cleared", server_default=text("'cleared'")
    )
    reviewed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    is_transfer: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    transfer_transaction_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("transaction.id", name="fk_transaction_transfer_transaction_id"),
        nullable=True,
    )
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="manual", server_default=text("'manual'")
    )
    deleted_at: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    deleted_with_parent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)

    account: Mapped[Account] = relationship(foreign_keys=[account_id])
    asset: Mapped[Asset] = relationship(foreign_keys=[asset_id])
    category: Mapped[Category | None] = relationship(foreign_keys=[category_id])


class TransactionTag(Base):
    """Many-to-many join linking leaf transactions to tags."""

    __tablename__ = "transaction_tag"

    transaction_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("transaction.id", name="fk_transaction_tag_transaction_id"),
        primary_key=True,
        nullable=False,
    )
    tag_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tag.id", name="fk_transaction_tag_tag_id"),
        primary_key=True,
        nullable=False,
        index=True,
    )
