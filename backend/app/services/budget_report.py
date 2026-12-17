"""Monthly planned and actual amounts valued in a single quote asset."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Asset, Transaction
from ..money import (
    MAX_DECIMAL_FRACTIONAL_DIGITS,
    MAX_DECIMAL_TOTAL_DIGITS,
    amount_sign,
    scaled_int_to_canonical_str,
)
from ..schemas import BudgetCategoryOut, BudgetSummaryOut, BudgetValuationOut, MonthlyBudgetOut
from .asset_rates import load_daily_rates, resolve_quote_asset, resolve_rate
from .budget_targets import counted_in, month_end, resolve_targets
from .budgets import validate_month
from .categories import ordered_categories


@dataclass
class _Total:
    """Exact sum of converted amounts, and the assets that could not be converted."""

    amount: Decimal = Decimal(0)
    missing: set[int] = field(default_factory=set)
    unknown: set[int] = field(default_factory=set)

    def rounded(self) -> int:
        """Round once to the output scale, as an int scaled by 10**18."""
        scaled = self.amount.scaleb(MAX_DECIMAL_FRACTIONAL_DIGITS)
        return int(scaled.to_integral_value(rounding=ROUND_HALF_UP))


def _valuation(*totals: _Total) -> BudgetValuationOut:
    missing = set().union(*(total.missing for total in totals))
    unknown = set().union(*(total.unknown for total in totals))
    return BudgetValuationOut(
        is_valuation_complete=not missing and not unknown,
        missing_rate_asset_ids=sorted(missing),
        unknown_asset_ids=sorted(unknown),
    )


type _Entry = tuple[_Total, int, str, str]  # total to add to, asset, date, amount


def _add_converted(session: Session, entries: list[_Entry], quote: int, base: int | None) -> None:
    """Add each entry's amount to its total in the quote asset, at the rates of its own date."""
    # Zero is worth zero in any asset, so it needs no rate.
    entries = [entry for entry in entries if entry[-1] != "0"]
    unknown_asset = session.scalar(select(Asset.id).where(Asset.is_unknown.is_(True)))
    rates = load_daily_rates(
        session, {(asset_id, date) for _, asset_id, date, _ in entries}, quote=quote, base=base
    )
    for total, asset_id, date, amount in entries:
        if asset_id == unknown_asset:
            total.unknown.add(asset_id)
        elif (rate := resolve_rate(asset_id, quote, base, rates[date])) is None:
            total.missing.add(asset_id)
        else:
            total.amount += Decimal(amount) * rate


def get_monthly_budget(
    session: Session, month: str, *, quote_asset_id: int | None = None
) -> MonthlyBudgetOut:
    validate_month(month)
    # SQLite's legacy driver does not start a read transaction on SELECT. A
    # connection savepoint pins one snapshot and nests inside a caller's work.
    with session.connection().begin_nested():
        return _read_month(session, month, quote_asset_id)


def _read_month(session: Session, month: str, quote_asset_id: int | None) -> MonthlyBudgetOut:
    quote, base = resolve_quote_asset(session, quote_asset_id)
    categories = session.scalars(ordered_categories()).all()
    targets = resolve_targets(session, month, [category.id for category in categories])
    transactions = session.execute(
        select(
            Transaction.category_id, Transaction.asset_id, Transaction.date, Transaction.amount
        ).where(*counted_in(month))
    ).all()

    plans: dict[int, _Total] = defaultdict(_Total)
    actuals: dict[int, _Total] = defaultdict(_Total)
    uncategorized_in = _Total()
    uncategorized_out = _Total()
    entries: list[_Entry] = []
    for category_id, asset_id, date, amount in transactions:
        if category_id is not None:
            total = actuals[category_id]
        else:
            total = uncategorized_out if amount_sign(amount) < 0 else uncategorized_in
        entries.append((total, asset_id, date, amount))
    for target in targets.values():
        if target.target_amount is not None and target.target_asset_id is not None:
            plan = plans[target.category_id]
            entries.append((plan, target.target_asset_id, month_end(month), target.target_amount))

    # A converted amount has at most three factors: the amount, a rate, and the inverse of
    # another rate. Leave room for all their digits and for the carry from adding them up.
    digits = 3 * (MAX_DECIMAL_TOTAL_DIGITS + MAX_DECIMAL_FRACTIONAL_DIGITS) + len(str(len(entries)))
    with localcontext(prec=digits, rounding=ROUND_HALF_UP):
        _add_converted(session, entries, quote, base)

        rows = []
        planned_amounts = []
        actual_amounts = []
        for category in categories:
            target = targets[category.id]
            active = category.status == "active" and category.group.status == "active"
            if not active and target.target_amount is None and category.id not in actuals:
                continue
            plan, total = plans[category.id], actuals[category.id]
            planned, actual = plan.rounded(), total.rounded()
            planned_amounts.append(planned)
            actual_amounts.append(actual)
            rows.append(
                BudgetCategoryOut(
                    **target.model_dump(),
                    **_valuation(plan, total).model_dump(),
                    category_name=category.name,
                    group_id=category.group_id,
                    group_name=category.group.name,
                    planned=scaled_int_to_canonical_str(planned),
                    actual=scaled_int_to_canonical_str(actual),
                    difference=scaled_int_to_canonical_str(actual - planned),
                )
            )

        uncategorized_inflow = uncategorized_in.rounded()
        uncategorized_outflow = uncategorized_out.rounded()

    planned_inflow = sum(amount for amount in planned_amounts if amount > 0)
    planned_outflow = sum(amount for amount in planned_amounts if amount < 0)
    inflow = sum(amount for amount in actual_amounts if amount > 0) + uncategorized_inflow
    outflow = sum(amount for amount in actual_amounts if amount < 0) + uncategorized_outflow
    valuation = _valuation(uncategorized_in, uncategorized_out, *plans.values(), *actuals.values())
    summary = BudgetSummaryOut(
        **valuation.model_dump(),
        planned_inflow=scaled_int_to_canonical_str(planned_inflow),
        planned_outflow=scaled_int_to_canonical_str(planned_outflow),
        planned_net=scaled_int_to_canonical_str(planned_inflow + planned_outflow),
        inflow=scaled_int_to_canonical_str(inflow),
        outflow=scaled_int_to_canonical_str(outflow),
        net=scaled_int_to_canonical_str(inflow + outflow),
        outflow_difference=scaled_int_to_canonical_str(outflow - planned_outflow),
        uncategorized_inflow=scaled_int_to_canonical_str(uncategorized_inflow),
        uncategorized_outflow=scaled_int_to_canonical_str(uncategorized_outflow),
    )
    return MonthlyBudgetOut(month=month, quote_asset_id=quote, summary=summary, categories=rows)
