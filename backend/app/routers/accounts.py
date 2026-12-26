"""HTTP endpoints for manual assets, accounts, holdings, and holding snapshots."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Query, Response, status

from ..schemas import (
    AccountCreateIn,
    AccountOut,
    AccountsValuationOut,
    AccountUpdateIn,
    AssetCreateIn,
    AssetOut,
    AssetUpdateIn,
    HoldingCreateIn,
    HoldingOut,
    HoldingSnapshotCreateIn,
    HoldingSnapshotOut,
    HoldingUpdateIn,
    UnknownAssetEnsureIn,
)
from ..services import account_valuation as account_valuation_service
from ..services import accounts as accounts_service
from ..services.errors import DomainError
from .deps import DbSession, raise_http_for_domain_error

router = APIRouter()
_raise_http = raise_http_for_domain_error


@router.get("/assets", response_model=list[AssetOut], tags=["assets"])
def list_assets(
    db: DbSession,
    include_unknown: Annotated[bool, Query()] = False,
) -> list[AssetOut]:
    return accounts_service.list_assets(db, include_unknown=include_unknown)


@router.post(
    "/assets",
    response_model=AssetOut,
    status_code=status.HTTP_201_CREATED,
    tags=["assets"],
)
def create_asset(body: AssetCreateIn, db: DbSession) -> AssetOut:
    try:
        return accounts_service.create_asset(db, body)
    except DomainError as exc:
        _raise_http(exc)


@router.post(
    "/assets/unknown",
    response_model=AssetOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_200_OK: {
            "model": AssetOut,
            "description": "Existing unknown placeholder asset",
        }
    },
    tags=["assets"],
)
def ensure_unknown_asset(
    response: Response,
    db: DbSession,
    body: Annotated[UnknownAssetEnsureIn | None, Body()] = None,
) -> AssetOut:
    try:
        asset, created = accounts_service.ensure_unknown_asset(db, body)
    except DomainError as exc:
        _raise_http(exc)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return asset


@router.get("/assets/{asset_id}", response_model=AssetOut, tags=["assets"])
def get_asset(asset_id: int, db: DbSession) -> AssetOut:
    try:
        return accounts_service.get_asset(db, asset_id)
    except DomainError as exc:
        _raise_http(exc)


@router.patch("/assets/{asset_id}", response_model=AssetOut, tags=["assets"])
def update_asset(asset_id: int, body: AssetUpdateIn, db: DbSession) -> AssetOut:
    try:
        return accounts_service.update_asset(db, asset_id, body)
    except DomainError as exc:
        _raise_http(exc)


@router.get("/accounts", response_model=list[AccountOut], tags=["accounts"])
def list_accounts(
    db: DbSession,
    include_archived: Annotated[bool, Query()] = False,
) -> list[AccountOut]:
    return accounts_service.list_accounts(db, include_archived=include_archived)


@router.post(
    "/accounts",
    response_model=AccountOut,
    status_code=status.HTTP_201_CREATED,
    tags=["accounts"],
)
def create_account(body: AccountCreateIn, db: DbSession) -> AccountOut:
    try:
        return accounts_service.create_account(db, body)
    except DomainError as exc:
        _raise_http(exc)


@router.get("/accounts/valuation", response_model=AccountsValuationOut, tags=["accounts"])
def value_accounts(
    db: DbSession,
    include_archived: Annotated[bool, Query()] = False,
) -> AccountsValuationOut:
    try:
        return account_valuation_service.value_accounts(db, include_archived=include_archived)
    except DomainError as exc:
        _raise_http(exc)


@router.get("/accounts/{account_id}", response_model=AccountOut, tags=["accounts"])
def get_account(account_id: int, db: DbSession) -> AccountOut:
    try:
        return accounts_service.get_account(db, account_id)
    except DomainError as exc:
        _raise_http(exc)


@router.patch("/accounts/{account_id}", response_model=AccountOut, tags=["accounts"])
def update_account(account_id: int, body: AccountUpdateIn, db: DbSession) -> AccountOut:
    try:
        return accounts_service.update_account(db, account_id, body)
    except DomainError as exc:
        _raise_http(exc)


@router.post(
    "/accounts/{account_id}/holdings",
    response_model=HoldingOut,
    status_code=status.HTTP_201_CREATED,
    tags=["holdings"],
)
def add_holding(account_id: int, body: HoldingCreateIn, db: DbSession) -> HoldingOut:
    try:
        return accounts_service.add_holding(db, account_id, body)
    except DomainError as exc:
        _raise_http(exc)


@router.patch(
    "/accounts/{account_id}/holdings/{holding_id}",
    response_model=HoldingOut,
    tags=["holdings"],
)
def update_holding(
    account_id: int, holding_id: int, body: HoldingUpdateIn, db: DbSession
) -> HoldingOut:
    try:
        return accounts_service.update_holding(db, account_id, holding_id, body)
    except DomainError as exc:
        _raise_http(exc)


@router.get(
    "/accounts/{account_id}/holdings/{holding_id}/snapshots",
    response_model=list[HoldingSnapshotOut],
    tags=["snapshots"],
)
def list_holding_snapshots(
    account_id: int,
    holding_id: int,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    start: Annotated[str | None, Query()] = None,
    end: Annotated[str | None, Query()] = None,
) -> list[HoldingSnapshotOut]:
    try:
        return accounts_service.list_holding_snapshots(
            db, account_id, holding_id, limit=limit, start=start, end=end
        )
    except DomainError as exc:
        _raise_http(exc)


@router.post(
    "/accounts/{account_id}/holdings/{holding_id}/snapshots",
    response_model=HoldingSnapshotOut,
    status_code=status.HTTP_201_CREATED,
    tags=["snapshots"],
)
def create_holding_snapshot(
    account_id: int,
    holding_id: int,
    body: HoldingSnapshotCreateIn,
    db: DbSession,
) -> HoldingSnapshotOut:
    try:
        return accounts_service.create_holding_snapshot(db, account_id, holding_id, body)
    except DomainError as exc:
        _raise_http(exc)


@router.delete(
    "/accounts/{account_id}/holdings/{holding_id}/snapshots/{snapshot_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    tags=["snapshots"],
)
def delete_holding_snapshot(
    account_id: int,
    holding_id: int,
    snapshot_id: int,
    db: DbSession,
    reason: Annotated[str, Query()] = "Delete holding snapshot",
) -> Response:
    try:
        accounts_service.delete_holding_snapshot(
            db, account_id, holding_id, snapshot_id, reason=reason
        )
    except DomainError as exc:
        _raise_http(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
