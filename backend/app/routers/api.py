"""Core HTTP API router delegating to app.services."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from ..config import Settings
from ..schemas import HealthOut, LedgerCommitOut, SettingOut, SettingUpdateIn
from ..services import system

router = APIRouter(prefix="/api")


def get_db(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    with factory() as session:
        yield session


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


DbSession = Annotated[Session, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]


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
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/history/commits", response_model=list[LedgerCommitOut], tags=["history"])
def history_commits(
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 25,
    table_name: Annotated[str | None, Query()] = None,
) -> list[LedgerCommitOut]:
    return system.list_ledger_commits(db, limit=limit, table_name=table_name)
