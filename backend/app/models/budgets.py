"""Monthly expense targets and the accounts excluded from budget actuals."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class BudgetAmount(Base):
    __tablename__ = "budget_amount"
    __table_args__ = (
        UniqueConstraint(
            "category_id", "month", "applies", name="uq_budget_amount_cat_month_applies"
        ),
        Index("ix_budget_amount_cat_month", "category_id", "month"),
        CheckConstraint(
            "LENGTH(month) = 7 AND substr(month, 5, 1) = '-'", name="ck_budget_amount_month_fmt"
        ),
        CheckConstraint("applies IN ('onward', 'this_month')", name="ck_budget_amount_applies"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category_id: Mapped[int] = mapped_column(
        ForeignKey("category.id", name="fk_budget_amount_category_id")
    )
    asset_id: Mapped[int] = mapped_column(
        ForeignKey("asset.id", name="fk_budget_amount_asset_id"), index=True
    )
    month: Mapped[str] = mapped_column(String(7))
    applies: Mapped[str] = mapped_column(String(16))
    amount: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))


class BudgetExcludedAccount(Base):
    __tablename__ = "budget_excluded_account"

    account_id: Mapped[int] = mapped_column(
        ForeignKey("account.id", name="fk_budget_excluded_account_account_id"),
        primary_key=True,
        autoincrement=False,
    )
    created_at: Mapped[str] = mapped_column(String(32))
