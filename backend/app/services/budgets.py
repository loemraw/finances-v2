"""Category target edits and account inclusion for monthly budgets."""

from __future__ import annotations

import re
from collections.abc import Mapping

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.orm import Session

from ..ledger import ledger_commit
from ..models import Account, BudgetAmount, BudgetExcludedAccount
from ..schemas import (
    BudgetAccountSettingIn,
    BudgetAccountSettingOut,
    BudgetTargetFields,
    BudgetTargetOut,
)
from ..validation import in_int64_range, normalize_reason, utc_now_iso
from .accounts import load_asset
from .budget_targets import resolve_targets
from .categories import load_categories, require_active_category
from .errors import DomainValidationError
from .funds import load_node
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


def set_account_inclusion(
    session: Session, account_id: int, payload: BudgetAccountSettingIn, *, actor: str = "user"
) -> BudgetAccountSettingOut:
    account = load_node(session, Account, account_id, active=True)
    excluded = session.get(BudgetExcludedAccount, account_id)
    if payload.included != (excluded is None):
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "budget_excluded_account", "account_id": account_id},
        ):
            account = load_node(session, Account, account_id, active=True, refresh=True)
            excluded = session.get(BudgetExcludedAccount, account_id, populate_existing=True)
            if payload.included:
                if excluded is not None:
                    session.delete(excluded)
            elif excluded is None:
                session.add(BudgetExcludedAccount(account_id=account_id, created_at=utc_now_iso()))

    return BudgetAccountSettingOut(
        account_id=account_id, account_name=account.name, included=payload.included
    )


def _target_asset_id(session: Session, target: BudgetTargetFields) -> int | None:
    if target.amount is None:
        return None
    asset_id = target.asset_id
    if asset_id is None:
        asset_id = get_base_asset_id(session, explicit_field="asset_id")
    load_asset(
        session,
        asset_id,
        allow_unknown=False,
        unknown_error="Budget targets cannot use the system unknown placeholder asset",
    )
    return asset_id


def _plan_target_writes(
    session: Session, month: str, targets: Mapping[int, BudgetTargetFields]
) -> tuple[dict[int, int | None], dict[int, BudgetAmount], list[BudgetAmount]]:
    """Validate targets against stored rows without writing anything.

    Returns the asset to save for each category whose row must change, the rows already stored
    at the targets' own month and scope, and the rows the targets remove.
    """
    for category in load_categories(session, set(targets)).values():
        require_active_category(category)
    asset_ids = {key: _target_asset_id(session, target) for key, target in targets.items()}

    clearing = [key for key, target in targets.items() if target.clear_future]
    affected = (
        select(BudgetAmount)
        .where(
            or_(
                and_(BudgetAmount.category_id.in_(targets), BudgetAmount.month == month),
                and_(BudgetAmount.category_id.in_(clearing), BudgetAmount.month > month),
            )
        )
        .execution_options(populate_existing=True)
    )
    stored: dict[int, BudgetAmount] = {}
    removed: list[BudgetAmount] = []
    for row in session.scalars(affected):
        if row.month == month and row.applies == targets[row.category_id].applies:
            stored[row.category_id] = row
        elif row.month > month or row.applies == "this_month":
            removed.append(row)

    changed = {
        key: asset_ids[key]
        for key, target in targets.items()
        if key not in stored
        or (stored[key].amount, stored[key].asset_id) != (target.amount, asset_ids[key])
    }
    return changed, stored, removed


def set_targets(
    session: Session,
    month: str,
    targets: Mapping[int, BudgetTargetFields],
    *,
    reason: str,
    actor: str = "user",
) -> list[BudgetTargetOut]:
    validate_month(month)
    changed, _, removed = _plan_target_writes(session, month, targets)
    if changed or removed:
        with ledger_commit(
            session,
            actor=actor,
            reason=reason,
            metadata={"entity": "budget_amount", "month": month, "category_ids": list(targets)},
        ):
            # A category may have been archived, or its targets changed, since the check above.
            changed, stored, removed = _plan_target_writes(session, month, targets)
            now = utc_now_iso()
            for key, asset_id in changed.items():
                saved = stored.get(key)
                if saved is None:
                    saved = BudgetAmount(
                        category_id=key, month=month, applies=targets[key].applies, created_at=now
                    )
                    session.add(saved)
                saved.amount = targets[key].amount
                saved.asset_id = asset_id
                saved.updated_at = now
            for row in removed:
                session.delete(row)
            session.flush()
            resolved = resolve_targets(session, month, targets.keys())
    else:
        resolved = resolve_targets(session, month, targets.keys())
    return [BudgetTargetOut(month=month, **resolved[key].model_dump()) for key in targets]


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
    override = (
        BudgetAmount.category_id == category_id,
        BudgetAmount.month == month,
        BudgetAmount.applies == "this_month",
    )
    if session.scalar(select(BudgetAmount.id).where(*override)) is None:
        return
    with ledger_commit(
        session,
        actor=actor,
        reason=reason,
        metadata={"entity": "budget_amount", "month": month, "category_id": category_id},
    ):
        session.execute(delete(BudgetAmount).where(*override))
