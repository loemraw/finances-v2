"""Expense target ownership and account inclusion for monthly budgets."""

from __future__ import annotations

import re
from collections.abc import Mapping

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.orm import Session

from ..ledger import ledger_commit, serialized_ledger_write
from ..models import Account, BudgetAmount, BudgetExcludedAccount
from ..schemas import (
    BudgetAccountSettingIn,
    BudgetAccountSettingOut,
    BudgetTargetFields,
    BudgetTargetOut,
    ResolvedBudgetTarget,
)
from ..validation import in_int64_range, normalize_reason, utc_now_iso
from .accounts import load_account, require_active_account, require_assets
from .categories import load_categories, require_active_category
from .errors import DomainValidationError
from .system import get_base_asset_id


def validate_month(month: str) -> None:
    if not re.fullmatch(r"(?:19[0-9]{2}|[2-9][0-9]{3})-(?:0[1-9]|1[0-2])", month):
        raise DomainValidationError("month must be YYYY-MM between 1900-01 and 9999-12")


def list_account_settings(session: Session) -> list[BudgetAccountSettingOut]:
    stmt = (
        select(Account.id, Account.name, BudgetExcludedAccount.account_id.is_(None))
        .outerjoin(BudgetExcludedAccount)
        .where(Account.status == "active")
        .order_by(Account.name, Account.id)
    )
    return [
        BudgetAccountSettingOut(account_id=account_id, account_name=name, included=included)
        for account_id, name, included in session.execute(stmt)
    ]


@serialized_ledger_write
def set_account_inclusion(
    session: Session, account_id: int, payload: BudgetAccountSettingIn, *, actor: str = "user"
) -> BudgetAccountSettingOut:
    account = load_account(session, account_id)
    require_active_account(account)
    excluded = session.get(BudgetExcludedAccount, account_id)
    if payload.included != (excluded is None):
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "budget_excluded_account", "account_id": account_id},
        ):
            if excluded is None:
                session.add(BudgetExcludedAccount(account_id=account_id, created_at=utc_now_iso()))
            else:
                session.delete(excluded)

    return BudgetAccountSettingOut(
        account_id=account_id, account_name=account.name, included=payload.included
    )


def resolve_targets(
    session: Session, month: str, category_ids: set[int]
) -> dict[int, ResolvedBudgetTarget]:
    """Load at most the current override and latest applicable baseline for each category."""
    latest_baselines = (
        select(BudgetAmount.category_id, func.max(BudgetAmount.month))
        .where(BudgetAmount.applies == "onward", BudgetAmount.month <= month)
        .group_by(BudgetAmount.category_id)
    )
    stmt = select(BudgetAmount).where(
        BudgetAmount.category_id.in_(category_ids),
        or_(
            and_(BudgetAmount.month == month, BudgetAmount.applies == "this_month"),
            and_(
                BudgetAmount.applies == "onward",
                tuple_(BudgetAmount.category_id, BudgetAmount.month).in_(latest_baselines),
            ),
        ),
    )
    rows = {(row.category_id, row.applies): row for row in session.scalars(stmt)}
    targets = {}
    for category_id in category_ids:
        baseline = rows.get((category_id, "onward"))
        override = rows.get((category_id, "this_month"))
        current = override or baseline
        targets[category_id] = ResolvedBudgetTarget(
            category_id=category_id,
            target_amount=current.amount if current else "0",
            target_asset_id=current.asset_id if current else None,
            target_source="this_month" if override else "onward" if baseline else "default_zero",
            baseline_effective_from=baseline.month if baseline else None,
        )
    return targets


@serialized_ledger_write
def set_targets(
    session: Session,
    month: str,
    targets: Mapping[int, BudgetTargetFields],
    *,
    reason: str,
    actor: str = "user",
) -> list[BudgetTargetOut]:
    validate_month(month)
    category_ids = set(targets)
    categories = load_categories(session, category_ids)
    for category in categories.values():
        require_active_category(category)
        if category.group.kind != "expense":
            raise DomainValidationError("Budget targets require an expense category")

    asset_ids: dict[int, int] = {}
    base = None
    for category_id, item in targets.items():
        if item.asset_id is None:
            if base is None:
                base = get_base_asset_id(session, explicit_field="asset_id")
            asset_ids[category_id] = base
        else:
            asset_ids[category_id] = item.asset_id
    require_assets(session, list(dict.fromkeys(asset_ids.values())))

    # Compare authored rows. A matching amount inherited from an earlier month
    # does not establish ownership of this month or protect a future baseline.
    clear = {key for key, item in targets.items() if item.clear_future}
    affected = select(BudgetAmount).where(
        or_(
            and_(BudgetAmount.category_id.in_(category_ids), BudgetAmount.month == month),
            and_(BudgetAmount.category_id.in_(clear), BudgetAmount.month > month),
        )
    )
    current: dict[int, BudgetAmount] = {}
    removals: list[BudgetAmount] = []
    for row in session.scalars(affected):
        if row.month > month:
            removals.append(row)
        elif row.applies == targets[row.category_id].applies:
            current[row.category_id] = row
        elif row.applies == "this_month":
            removals.append(row)

    changed = [
        key
        for key, item in targets.items()
        if key not in current
        or current[key].asset_id != asset_ids[key]
        or current[key].amount != item.amount
    ]
    if changed or removals:
        with ledger_commit(
            session,
            actor=actor,
            reason=reason,
            metadata={"entity": "budget_amount", "month": month, "category_ids": list(targets)},
        ):
            now = utc_now_iso()
            for key in changed:
                item = targets[key]
                target = current.get(key)
                if target is None:
                    target = BudgetAmount(
                        category_id=key, month=month, applies=item.applies, created_at=now
                    )
                    session.add(target)
                target.amount = item.amount
                target.asset_id = asset_ids[key]
                target.updated_at = now
            for row in removals:
                session.delete(row)
            session.flush()
            effective = resolve_targets(session, month, category_ids)
    else:
        effective = resolve_targets(session, month, category_ids)
    return [BudgetTargetOut(month=month, **effective[key].model_dump()) for key in targets]


@serialized_ledger_write
def delete_override(
    session: Session,
    month: str,
    category_id: int,
    *,
    reason: str,
    actor: str = "user",
) -> None:
    validate_month(month)
    try:
        reason = normalize_reason(reason)
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc
    if not in_int64_range(category_id):
        return
    override = session.scalar(
        select(BudgetAmount).where(
            BudgetAmount.category_id == category_id,
            BudgetAmount.month == month,
            BudgetAmount.applies == "this_month",
        )
    )
    if override is not None:
        with ledger_commit(
            session,
            actor=actor,
            reason=reason,
            metadata={"entity": "budget_amount", "month": month, "category_id": category_id},
        ):
            session.delete(override)
