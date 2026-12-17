"""Core HTTP API router delegating to app.services."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from ..schemas import HealthOut, LedgerCommitOut, SettingOut, SettingUpdateIn
from ..services import system
from ..services.errors import DomainError
from .accounts import router as accounts_router
from .asset_rates import router as asset_rates_router
from .budgets import router as budgets_router
from .deps import (
    AppSettings,
    DbSession,
    get_app_settings,
    get_db,
    raise_http_for_domain_error,
)
from .funds import router as funds_router
from .plaid import router as plaid_router
from .transactions import router as transactions_router

__all__ = ["AppSettings", "DbSession", "get_app_settings", "get_db", "router"]

router = APIRouter(prefix="/api")


@router.get("/health", response_model=HealthOut, tags=["system"])
def health(db: DbSession, settings: AppSettings) -> HealthOut:
    return system.get_health(db, version=settings.app_version)


@router.get("/settings", response_model=list[SettingOut], tags=["system"])
def list_settings(db: DbSession) -> list[SettingOut]:
    return system.list_settings(db)


@router.put("/settings/{key}", response_model=SettingOut, tags=["system"])
def put_setting(key: str, body: SettingUpdateIn, db: DbSession) -> SettingOut:
    try:
        return system.upsert_setting(db, key=key, value=body.value, reason=body.reason)
    except DomainError as exc:
        raise_http_for_domain_error(exc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/history/commits", response_model=list[LedgerCommitOut], tags=["history"])
def history_commits(
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 25,
    table_name: Annotated[str | None, Query()] = None,
) -> list[LedgerCommitOut]:
    return system.list_ledger_commits(db, limit=limit, table_name=table_name)


router.include_router(accounts_router)
router.include_router(asset_rates_router)
router.include_router(transactions_router)
router.include_router(funds_router)
router.include_router(plaid_router)
router.include_router(budgets_router)
