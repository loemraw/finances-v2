"""HTTP endpoints for manual assets, accounts, holdings, and holding snapshots."""

from __future__ import annotations

from typing import Annotated, NoReturn

from fastapi import APIRouter, HTTPException, Query, Response, status

from ..schemas import (
    AccountCreateIn,
    AccountOut,
    AccountUpdateIn,
    AssetCreateIn,
    AssetOut,
    AssetUpdateIn,
    HoldingCreateIn,
    HoldingOut,
    HoldingSnapshotCreateIn,
    HoldingSnapshotOut,
    HoldingUpdateIn,
)
from ..services import accounts as accounts_service
from ..services.errors import ConflictError, DomainError, DomainValidationError, NotFoundError
from .deps import DbSession

router = APIRouter()


def _raise_http(exc: DomainError) -> NoReturn:
    if isinstance(exc, NotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, ConflictError):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if isinstance(exc, DomainValidationError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/assets", response_model=list[AssetOut], tags=["assets"])
def list_assets(db: DbSession) -> list[AssetOut]:
    return accounts_service.list_assets(db)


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
