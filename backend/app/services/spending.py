"""The spending plan for one month, projected from the budget's signed lines."""

from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from collections.abc import Iterable, Sequence
from decimal import ROUND_HALF_UP, Decimal, localcontext

from ..books import rows
from ..money import difference, plain
from ..schemas import (
    LineOut,
    SpendingDayOut,
    SpendingLineOut,
    SpendingOut,
    SpendingSummaryOut,
    TotalOut,
)
from .prices import rounded
from .tally import Tally

# Enough to sum and prorate the full amounts from hledger before rounding a day's pace.
_DIGITS = 100


def spending_view(
    tally: Tally,
    lines: Sequence[LineOut],
    outflows: set[str],
    targetable: Sequence[str],
    blocked: set[str],
    daily: str,
    decimals: int,
) -> SpendingOut:
    """A zero budget counts even when a refund gives the original line direction 'in'."""
    places = tally.places
    targets = {line.id for line in lines if line.target and places.is_place(line.id)}
    included, outside = [], []
    for line in lines:
        if is_income(line.id) or not places.is_place(line.id):
            continue
        spent = _reverse(line.actual)
        if line.target and (line.direction == "out" or line.target.amount.quantity == "0"):
            budgeted = _reverse(line.target.value)
            included.append(
                SpendingLineOut(
                    id=line.id,
                    budgeted=budgeted,
                    spent=spent,
                    remaining=_remaining(budgeted, spent),
                )
            )
        elif line.id in outflows or (
            line.id.partition(":")[0].casefold() == "expenses"
            and (spent.value != "0" or spent.missing)
        ):
            outside.append(SpendingLineOut(id=line.id, budgeted=None, spent=spent, remaining=None))

    # A hand-written rule may prevent a change even when it has no payment due this month.
    conflicts = targets | blocked
    eligible = [
        name
        for name in targetable
        if not is_income(name) and not any(places.add_up(name, other) for other in conflicts)
    ]
    with localcontext(prec=_DIGITS):
        summary = None
        if included:
            plan = _sum(tally, (line.budgeted for line in included if line.budgeted))
            actual = _sum(tally, (line.spent for line in included))
            remaining = _remaining(plan, actual)
            days = None
            if remaining and plan.value is not None:
                names = {line.id for line in included}
                days = _days(tally, targets, names, daily, Decimal(plan.value), decimals)
            summary = SpendingSummaryOut(
                budgeted=plan, spent=actual, remaining=remaining, days=days
            )
        return SpendingOut(
            today=str(tally.today),
            included=included,
            outside=outside,
            outside_spent=_sum(tally, (line.spent for line in outside)),
            eligible=eligible,
            summary=summary,
        )


def is_income(name: str) -> bool:
    return name.partition(":")[0].casefold() == "income"


def _reverse(total: TotalOut) -> TotalOut:
    value = None if total.value is None else plain(Decimal(total.value).copy_negate())
    return TotalOut(value=value, missing=total.missing)


def _sum(tally: Tally, totals: Iterable[TotalOut]) -> TotalOut:
    known = []
    missing: set[str] = set()
    for total in totals:
        missing.update(total.missing)
        if total.value is not None:
            known.append(Decimal(total.value))
    value = plain(sum(known, Decimal(0))) if known or not missing else None
    return TotalOut(value=value, missing=sorted(missing, key=tally.by_name))


def _remaining(budgeted: TotalOut, spent: TotalOut) -> TotalOut | None:
    if budgeted.missing or spent.missing or budgeted.value is None or spent.value is None:
        return None
    left = difference(Decimal(budgeted.value), Decimal(spent.value))
    return TotalOut(value=plain(left), missing=[])


def _days(
    tally: Tally,
    targets: set[str],
    included: set[str],
    daily: str,
    budget: Decimal,
    decimals: int,
) -> list[SpendingDayOut] | None:
    """Use every place from the daily report, even one that nets to zero for the month."""
    length = monthrange(tally.start.year, tally.start.month)[1]
    by_line: defaultdict[str, list[Decimal]] = defaultdict(lambda: [Decimal(0)] * length)
    for name, asset, *values in rows(daily):
        line = tally.places.line_of(name, targets)
        if line not in included:
            continue
        for index, amount in enumerate(map(Decimal, values)):
            if asset != tally.main and amount:
                return None
            by_line[line][index] -= amount

    unit = Decimal(1).scaleb(-decimals)
    points = []
    for day in range(1, length + 1):
        when = tally.start.replace(day=day)
        amount = sum((rounded(line[day - 1]) for line in by_line.values()), Decimal(0))
        pace = budget if day == length else (budget * day / length).quantize(unit, ROUND_HALF_UP)
        points.append(
            SpendingDayOut(
                date=str(when),
                spent=plain(amount) if when <= tally.today else None,
                pace=plain(pace),
            )
        )
    return points
