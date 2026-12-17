"""HTTP endpoints for the Plaid connection lifecycle and item sync."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Query, status

from ..schemas import (
    PlaidBatchSyncIn,
    PlaidBatchSyncOut,
    PlaidCompleteUpdateIn,
    PlaidCompleteUpdateOut,
    PlaidDisconnectIn,
    PlaidExchangeOut,
    PlaidExchangePublicTokenIn,
    PlaidItemOut,
    PlaidLinkTokenCreateIn,
    PlaidLinkTokenOut,
    PlaidStatusOut,
    PlaidSyncIn,
    PlaidSyncItemResultOut,
)
from ..services import plaid as plaid_service
from ..services.errors import DomainError
from .deps import AppSettings, DbSession, raise_http_for_domain_error

router = APIRouter(prefix="/plaid", tags=["plaid"])
_raise_http = raise_http_for_domain_error


@router.get("/status", response_model=PlaidStatusOut)
def get_status(db: DbSession, settings: AppSettings) -> PlaidStatusOut:
    return plaid_service.get_status(db, settings)


@router.post("/link-tokens", response_model=PlaidLinkTokenOut)
def create_link_token(
    db: DbSession,
    settings: AppSettings,
    body: Annotated[PlaidLinkTokenCreateIn | None, Body()] = None,
) -> PlaidLinkTokenOut:
    try:
        return plaid_service.create_link_token(db, settings, body or PlaidLinkTokenCreateIn())
    except DomainError as exc:
        _raise_http(exc)


@router.post(
    "/items/exchange", response_model=PlaidExchangeOut, status_code=status.HTTP_201_CREATED
)
def exchange_public_token(
    body: PlaidExchangePublicTokenIn, db: DbSession, settings: AppSettings
) -> PlaidExchangeOut:
    try:
        return plaid_service.exchange_public_token(db, settings, body)
    except DomainError as exc:
        _raise_http(exc)


@router.get("/items", response_model=list[PlaidItemOut])
def list_items(
    db: DbSession, include_disconnected: Annotated[bool, Query()] = False
) -> list[PlaidItemOut]:
    return plaid_service.list_items(db, include_disconnected=include_disconnected)


@router.get("/items/{item_id}", response_model=PlaidItemOut)
def get_item(item_id: int, db: DbSession) -> PlaidItemOut:
    try:
        return plaid_service.get_item(db, item_id)
    except DomainError as exc:
        _raise_http(exc)


@router.post("/items/{item_id}/complete-update", response_model=PlaidCompleteUpdateOut)
def complete_update(
    item_id: int,
    db: DbSession,
    settings: AppSettings,
    body: Annotated[PlaidCompleteUpdateIn | None, Body()] = None,
) -> PlaidCompleteUpdateOut:
    try:
        return plaid_service.complete_update(db, settings, item_id, body or PlaidCompleteUpdateIn())
    except DomainError as exc:
        _raise_http(exc)


@router.post("/items/{item_id}/sync", response_model=PlaidSyncItemResultOut)
def sync_item(
    item_id: int,
    db: DbSession,
    settings: AppSettings,
    body: Annotated[PlaidSyncIn | None, Body()] = None,
) -> PlaidSyncItemResultOut:
    try:
        return plaid_service.sync_item(db, settings, item_id, body or PlaidSyncIn())
    except DomainError as exc:
        _raise_http(exc)


@router.post("/sync", response_model=PlaidBatchSyncOut)
def sync_all_items(
    db: DbSession,
    settings: AppSettings,
    body: Annotated[PlaidBatchSyncIn | None, Body()] = None,
) -> PlaidBatchSyncOut:
    try:
        return plaid_service.sync_all_items(db, settings, body or PlaidBatchSyncIn())
    except DomainError as exc:
        _raise_http(exc)


@router.post("/items/{item_id}/disconnect", response_model=PlaidItemOut)
def disconnect_item(
    item_id: int,
    db: DbSession,
    settings: AppSettings,
    body: Annotated[PlaidDisconnectIn | None, Body()] = None,
) -> PlaidItemOut:
    try:
        return plaid_service.disconnect_item(db, settings, item_id, body or PlaidDisconnectIn())
    except DomainError as exc:
        _raise_http(exc)
