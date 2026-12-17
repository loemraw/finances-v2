"""HTTP endpoints for monthly budgets, their targets, and account inclusion."""

from __future__ import annotations

from fastapi import APIRouter, Response, status

from ..schemas import (
    BudgetAccountSettingIn,
    BudgetAccountSettingOut,
    BudgetTargetIn,
    BudgetTargetOut,
    BudgetTargetsIn,
    MonthlyBudgetOut,
)
from ..services import budget_report, budgets
from ..services.errors import DomainError
from .deps import DbSession, raise_http_for_domain_error

router = APIRouter(prefix="/budgets", tags=["budgets"])


@router.get("/settings/accounts")
def list_budget_account_settings(db: DbSession) -> list[BudgetAccountSettingOut]:
    return budgets.list_account_settings(db)


@router.put("/settings/accounts/{account_id}")
def set_budget_account_inclusion(
    account_id: int, body: BudgetAccountSettingIn, db: DbSession
) -> BudgetAccountSettingOut:
    try:
        return budgets.set_account_inclusion(db, account_id, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.get("/{month}")
def get_monthly_budget(
    month: str, db: DbSession, quote_asset_id: int | None = None
) -> MonthlyBudgetOut:
    try:
        return budget_report.get_monthly_budget(db, month, quote_asset_id=quote_asset_id)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.put("/{month}/categories/{category_id}")
def set_budget_target(
    month: str, category_id: int, body: BudgetTargetIn, db: DbSession
) -> BudgetTargetOut:
    try:
        return budgets.set_targets(db, month, {category_id: body}, reason=body.reason)[0]
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.put("/{month}/targets")
def set_budget_targets(month: str, body: BudgetTargetsIn, db: DbSession) -> list[BudgetTargetOut]:
    try:
        targets = {item.category_id: item for item in body.targets}
        return budgets.set_targets(db, month, targets, reason=body.reason)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.delete(
    "/{month}/categories/{category_id}/override",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_budget_override(
    month: str, category_id: int, db: DbSession, reason: str = "Delete budget override"
) -> Response:
    try:
        budgets.delete_override(db, month, category_id, reason=reason)
    except DomainError as exc:
        raise_http_for_domain_error(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
