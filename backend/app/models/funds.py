"""Funds, intermediate allocation pools and their routing rules."""

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class AllocationNode:
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    notes: Mapped[str | None] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    archived_at: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))


def _node_constraints(table: str) -> tuple[Index, CheckConstraint, CheckConstraint]:
    return (
        Index(f"uq_{table}_name_lower", text("lower(name)"), unique=True),
        CheckConstraint("status IN ('active','archived')", name=f"ck_{table}_status"),
        CheckConstraint("length(notes) <= 2000", name=f"ck_{table}_notes"),
    )


class Fund(AllocationNode, Base):
    __tablename__ = "fund"
    __table_args__ = _node_constraints(__tablename__)


class AllocationPool(AllocationNode, Base):
    __tablename__ = "allocation_pool"
    __table_args__ = _node_constraints(__tablename__)


class FundExcludedAccount(Base):
    __tablename__ = "fund_excluded_account"
    account_id: Mapped[int] = mapped_column(
        ForeignKey("account.id", name="fk_fund_excluded_account_account_id"), primary_key=True
    )
    created_at: Mapped[str] = mapped_column(String(32))


def _source_indexes(source: str) -> list[Index]:
    return [
        Index(
            f"uq_allocation_edge_{source}_{kind}",
            source,
            *fields,
            unique=True,
            sqlite_where=text(f"rule_kind = '{kind}' AND {source} IS NOT NULL"),
        )
        for kind, fields in (("asset", ["asset_id"]), ("fixed", ["priority"]), ("remainder", []))
    ]


class AllocationEdge(Base):
    __tablename__ = "allocation_edge"
    __table_args__ = (
        CheckConstraint(
            "(source_account_id IS NULL) != (source_pool_id IS NULL)",
            name="ck_allocation_edge_single_source",
        ),
        CheckConstraint(
            "(target_fund_id IS NULL) != (target_pool_id IS NULL)",
            name="ck_allocation_edge_single_target",
        ),
        CheckConstraint("source_pool_id != target_pool_id", name="ck_allocation_edge_no_self_loop"),
        CheckConstraint("length(note) <= 500", name="ck_allocation_edge_note"),
        CheckConstraint(
            "(rule_kind='asset' AND asset_id IS NOT NULL AND quantity IS NULL"
            " AND percent IS NULL AND priority IS NULL)"
            " OR (rule_kind='fixed' AND asset_id IS NOT NULL AND quantity IS NOT NULL"
            " AND CAST(quantity AS REAL)>0 AND percent IS NULL"
            " AND priority IS NOT NULL AND priority>=1)"
            " OR (rule_kind='percent' AND asset_id IS NULL AND quantity IS NULL"
            " AND priority IS NULL AND percent IS NOT NULL"
            " AND CAST(percent AS REAL)>0 AND CAST(percent AS REAL)<=100)"
            " OR (rule_kind='remainder' AND asset_id IS NULL AND quantity IS NULL"
            " AND priority IS NULL AND percent IS NULL)",
            name="ck_allocation_edge_rule",
        ),
        *_source_indexes("source_account_id"),
        *_source_indexes("source_pool_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("account.id", name="fk_allocation_edge_source_account_id"), index=True
    )
    source_pool_id: Mapped[int | None] = mapped_column(
        ForeignKey("allocation_pool.id", name="fk_allocation_edge_source_pool_id"), index=True
    )
    target_pool_id: Mapped[int | None] = mapped_column(
        ForeignKey("allocation_pool.id", name="fk_allocation_edge_target_pool_id"), index=True
    )
    target_fund_id: Mapped[int | None] = mapped_column(
        ForeignKey("fund.id", name="fk_allocation_edge_target_fund_id"), index=True
    )
    rule_kind: Mapped[str] = mapped_column(String(16))
    asset_id: Mapped[int | None] = mapped_column(
        ForeignKey("asset.id", name="fk_allocation_edge_asset_id")
    )
    quantity: Mapped[str | None] = mapped_column(Text)
    percent: Mapped[str | None] = mapped_column(Text)
    priority: Mapped[int | None]
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))
