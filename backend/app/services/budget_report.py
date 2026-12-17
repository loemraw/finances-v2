"""Monthly expense budgets valued in a single quote asset."""

from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import BudgetExcludedAccount, CategoryGroup, Transaction
from ..money import (
    MAX_DECIMAL_FRACTIONAL_DIGITS,
    MAX_DECIMAL_TOTAL_DIGITS,
    scaled_int_to_canonical_str,
)
from ..schemas import BudgetCategoryOut, BudgetSummaryOut, MonthlyBudgetOut
from .accounts import load_asset
from .asset_rates import daily_conversion_rates
from .budgets import resolve_targets, validate_month
from .categories import ordered_categories
from .system import find_base_asset_id, get_base_asset_id


def _rounded_units(value: Decimal) -> int:
    """Round a complete category or income subtotal once, at the output scale."""
    return int(
        value.scaleb(MAX_DECIMAL_FRACTIONAL_DIGITS).to_integral_value(rounding=ROUND_HALF_UP)
    )


@dataclass
class _Total:
    amount: Decimal = Decimal(0)
    missing: set[int] = field(default_factory=set)

    def add(self, amount: Decimal, asset_id: int, rate: Decimal | None) -> None:
        if rate is None:
            self.missing.add(asset_id)
        else:
            self.amount += amount * rate


def get_monthly_budget(
    session: Session, month: str, *, quote_asset_id: int | None = None
) -> MonthlyBudgetOut:
    validate_month(month)
    # SQLite's legacy driver does not start a read transaction on SELECT. A
    # connection savepoint pins one snapshot and nests inside a caller's work.
    with session.no_autoflush, session.connection().begin_nested():
        return _read_month(session, month, quote_asset_id)


def _read_month(session: Session, month: str, quote_asset_id: int | None) -> MonthlyBudgetOut:
    last_day = monthrange(int(month[:4]), int(month[5:]))[1]
    end = f"{month}-{last_day:02d}"
    base_asset_id: int | None
    if quote_asset_id is None:
        quote_asset_id = get_base_asset_id(session)
        base_asset_id = quote_asset_id
    else:
        base_asset_id = find_base_asset_id(session)
    load_asset(session, quote_asset_id)

    categories = session.scalars(ordered_categories().where(CategoryGroup.kind == "expense")).all()
    targets = resolve_targets(session, month, {cat.id for cat in categories})
    transactions = session.execute(
        select(Transaction.category_id, Transaction.asset_id, Transaction.date, Transaction.amount)
        .where(
            Transaction.date.between(f"{month}-01", end),
            Transaction.deleted_at.is_(None),
            Transaction.is_split_parent.is_(False),
            Transaction.is_transfer.is_(False),
            Transaction.account_id.not_in(select(BudgetExcludedAccount.account_id)),
        )
        .order_by(Transaction.date, Transaction.id)
    ).all()
    requests = {(tx.asset_id, tx.date) for tx in transactions}
    requests.update(
        (target.target_asset_id, end)
        for target in targets.values()
        if target.target_asset_id is not None
    )

    with localcontext(prec=MAX_DECIMAL_TOTAL_DIGITS, rounding=ROUND_HALF_UP) as ctx:
        rates = daily_conversion_rates(
            session, requests, quote_asset_id=quote_asset_id, base_asset_id=base_asset_id
        )
        # A product has at most three factors (amount and two rates). Leave
        # room for their integer and fractional places plus carry from the sum.
        ctx.prec = 3 * (MAX_DECIMAL_TOTAL_DIGITS + MAX_DECIMAL_FRACTIONAL_DIGITS) + len(
            str(len(transactions))
        )
        expenses: dict[int, _Total] = defaultdict(_Total)
        income = _Total()
        outflow = _Total()
        inflow = _Total()
        for category_id, asset_id, day, raw_amount in transactions:
            amount = Decimal(raw_amount)
            rate = rates.get((asset_id, day))
            if category_id is None:
                if amount < 0:
                    outflow.add(-amount, asset_id, rate)
                else:
                    inflow.add(amount, asset_id, rate)
            elif category_id in targets:
                expenses[category_id].add(-amount, asset_id, rate)
            else:
                income.add(amount, asset_id, rate)

        # Round each displayed component once so the summary adds up to the rows.
        uncategorized_outflow = _rounded_units(outflow.amount)
        uncategorized_inflow = _rounded_units(inflow.amount)
        categorized_income = _rounded_units(income.amount)
        actual_income = categorized_income + uncategorized_inflow
        actual_expense = uncategorized_outflow
        planned_expense = 0
        missing = income.missing | outflow.missing | inflow.missing
        rows = []
        for category in categories:
            target = targets[category.id]
            plan = _Total()
            if target.target_asset_id is not None:
                asset_id = target.target_asset_id
                plan.add(Decimal(target.target_amount), asset_id, rates.get((asset_id, end)))
            planned = _rounded_units(plan.amount)
            unpriced_plan = bool(plan.missing) and target.target_amount != "0"
            if (
                (category.status != "active" or category.group.status != "active")
                and category.id not in expenses
                and planned == 0
                and not unpriced_plan
            ):
                continue
            actual = expenses[category.id]
            row_missing = plan.missing | actual.missing
            missing.update(row_missing)
            spent = _rounded_units(actual.amount)
            planned_expense += planned
            actual_expense += spent
            rows.append(
                BudgetCategoryOut(
                    **target.model_dump(),
                    category_name=category.name,
                    group_id=category.group_id,
                    group_name=category.group.name,
                    planned=scaled_int_to_canonical_str(planned),
                    spent=scaled_int_to_canonical_str(spent),
                    remaining=scaled_int_to_canonical_str(planned - spent),
                    is_valuation_complete=not row_missing,
                    missing_rate_asset_ids=sorted(row_missing),
                )
            )

        summary = BudgetSummaryOut(
            planned_expense=scaled_int_to_canonical_str(planned_expense),
            actual_expense=scaled_int_to_canonical_str(actual_expense),
            remaining_expense=scaled_int_to_canonical_str(planned_expense - actual_expense),
            actual_income_categorized=scaled_int_to_canonical_str(categorized_income),
            uncategorized_outflow=scaled_int_to_canonical_str(uncategorized_outflow),
            uncategorized_inflow=scaled_int_to_canonical_str(uncategorized_inflow),
            actual_income=scaled_int_to_canonical_str(actual_income),
            actual_net_cash_flow=scaled_int_to_canonical_str(actual_income - actual_expense),
            is_valuation_complete=not missing,
            missing_rate_asset_ids=sorted(missing),
        )
        return MonthlyBudgetOut(
            month=month, quote_asset_id=quote_asset_id, summary=summary, categories=rows
        )
