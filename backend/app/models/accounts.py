"""ORM models for universal assets, accounts, holdings, and holding snapshots."""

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


class Asset(Base):
    """Universal catalog entry for anything that can be held (currency, ETF, property, etc.)."""

    __tablename__ = "asset"
    __table_args__ = (UniqueConstraint("symbol", name="uq_asset_symbol"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    symbol: Mapped[str | None] = mapped_column(String(32), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)

    holdings: Mapped[list[Holding]] = relationship(back_populates="asset")


class Account(Base):
    """Pure abstract container holding zero or more asset positions."""

    __tablename__ = "account"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'archived')", name="ck_account_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="manual", server_default="manual"
    )
    institution_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    mask: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    archived_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    include_in_net_worth: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)

    holdings: Mapped[list[Holding]] = relationship(back_populates="account")


class Holding(Base):
    """Unique (account, asset) position caching the latest holding snapshot."""

    __tablename__ = "holding"
    __table_args__ = (
        UniqueConstraint("account_id", "asset_id", name="uq_holding_account_asset"),
        CheckConstraint(
            "(market_value_cents IS NULL AND valuation_currency IS NULL) "
            "OR (market_value_cents IS NOT NULL AND valuation_currency IS NOT NULL)",
            name="ck_holding_valuation_pair",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("account.id", name="fk_holding_account_id"),
        nullable=False,
        index=True,
    )
    asset_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("asset.id", name="fk_holding_asset_id"),
        nullable=False,
        index=True,
    )
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="manual", server_default="manual"
    )
    quantity: Mapped[str] = mapped_column(Text, nullable=False)
    market_value_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    valuation_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    as_of: Mapped[str | None] = mapped_column(String(32), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)

    account: Mapped[Account] = relationship(back_populates="holdings")
    asset: Mapped[Asset] = relationship(back_populates="holdings")
    snapshots: Mapped[list[HoldingSnapshot]] = relationship(back_populates="holding")


class HoldingSnapshot(Base):
    """Point-in-time observation of a holding's quantity and optional valuation."""

    __tablename__ = "holding_snapshot"
    __table_args__ = (
        Index("ix_holding_snapshot_holding_as_of_id", "holding_id", "as_of", "id"),
        CheckConstraint(
            "(market_value_cents IS NULL AND valuation_currency IS NULL) "
            "OR (market_value_cents IS NOT NULL AND valuation_currency IS NOT NULL)",
            name="ck_holding_snapshot_valuation_pair",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    holding_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("holding.id", name="fk_holding_snapshot_holding_id"),
        nullable=False,
        index=True,
    )
    quantity: Mapped[str] = mapped_column(Text, nullable=False)
    market_value_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    valuation_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    as_of: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="manual", server_default="manual"
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)

    holding: Mapped[Holding] = relationship(back_populates="snapshots")
