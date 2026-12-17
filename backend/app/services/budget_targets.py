"""Target resolution and counted transactions, shared by budget edits, reports and archiving."""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Collection

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, tuple_
from sqlalchemy.orm import Session

from ..models import BudgetAmount, BudgetExcludedAccount, Transaction
from ..schemas import ResolvedBudgetTarget


def month_end(month: str) -> str:
    """Return the last calendar date of a YYYY-MM month."""
    return f"{month}-{monthrange(int(month[:4]), int(month[5:]))[1]}"


def _next_month(month: str) -> str:
    year, number = int(month[:4]), int(month[5:])
    return f"{year + number // 12:04d}-{number % 12 + 1:02d}"


def counted_in(month: str) -> tuple[ColumnElement[bool], ...]:
    """Filter transactions down to the ones a month's budget counts."""
    return (
        Transaction.date.between(f"{month}-01", month_end(month)),
        Transaction.deleted_at.is_(None),
        Transaction.is_split_parent.is_(False),
        Transaction.is_transfer.is_(False),
        Transaction.account_id.not_in(select(BudgetExcludedAccount.account_id)),
    )


def resolve_targets(
    session: Session, month: str, category_ids: Collection[int]
) -> dict[int, ResolvedBudgetTarget]:
    """Resolve each category's target: the month's override, else its latest baseline."""
    latest_baselines = (
        select(BudgetAmount.category_id, func.max(BudgetAmount.month))
        .where(BudgetAmount.applies == "onward", BudgetAmount.month <= month)
        .group_by(BudgetAmount.category_id)
    )
    stmt = select(
        BudgetAmount.category_id,
        BudgetAmount.applies,
        BudgetAmount.month,
        BudgetAmount.amount,
        BudgetAmount.asset_id,
    ).where(
        BudgetAmount.category_id.in_(category_ids),
        or_(
            and_(BudgetAmount.month == month, BudgetAmount.applies == "this_month"),
            and_(
                BudgetAmount.applies == "onward",
                tuple_(BudgetAmount.category_id, BudgetAmount.month).in_(latest_baselines),
            ),
        ),
    )
    rows = {(row.category_id, row.applies): row for row in session.execute(stmt)}
    targets = {}
    for category_id in category_ids:
        baseline = rows.get((category_id, "onward"))
        override = rows.get((category_id, "this_month"))
        current = override or baseline
        targets[category_id] = ResolvedBudgetTarget(
            category_id=category_id,
            target_amount=current.amount if current else None,
            target_asset_id=current.asset_id if current else None,
            target_source="this_month" if override else "onward" if baseline else "none",
            baseline_effective_from=baseline.month if baseline else None,
        )
    return targets


def stop_targets(session: Session, category_ids: Collection[int], *, now: str) -> None:
    """Clear archived categories' targets from their stop month on, inside a ledger_commit.

    The stop month is the current one, or the next if the current one has counted transactions.
    """
    this_month = now[:7]
    in_use = set(
        session.scalars(
            select(Transaction.category_id).where(
                Transaction.category_id.in_(category_ids), *counted_in(this_month)
            )
        )
    )
    for category_id in category_ids:
        stop = _next_month(this_month) if category_id in in_use else this_month
        rows = session.execute(
            select(BudgetAmount.month, BudgetAmount.applies, BudgetAmount.amount)
            .where(BudgetAmount.category_id == category_id)
            .order_by(BudgetAmount.month)
        ).all()
        baselines = {row.month: row.amount for row in rows if row.applies == "onward"}
        earlier = [amount for month, amount in baselines.items() if month < stop]
        carries_over = bool(earlier) and earlier[-1] is not None
        still_budgeted = (carries_over and stop not in baselines) or any(
            row.amount is not None for row in rows if row.month >= stop
        )
        if not still_budgeted:
            continue

        session.execute(
            delete(BudgetAmount).where(
                BudgetAmount.category_id == category_id, BudgetAmount.month >= stop
            )
        )
        if carries_over:
            session.add(
                BudgetAmount(
                    category_id=category_id,
                    month=stop,
                    applies="onward",
                    created_at=now,
                    updated_at=now,
                )
            )
