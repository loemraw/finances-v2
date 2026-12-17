"""HTTP endpoints for asset conversion rate history and effective-rate lookup."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response, status

from ..schemas import AssetRateCreateIn, AssetRateOut, EffectiveAssetRateOut
from ..services import asset_rates as asset_rates_service
from ..services.errors import DomainError
from .deps import DbSession, raise_http_for_domain_error

router = APIRouter()
_raise_http = raise_http_for_domain_error


@router.get(
    "/assets/{asset_id}/rates",
    response_model=list[AssetRateOut],
    tags=["asset-rates"],
)
def list_asset_rates(
    asset_id: int,
    db: DbSession,
    quote_asset_id: Annotated[int | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    start: Annotated[str | None, Query()] = None,
    end: Annotated[str | None, Query()] = None,
) -> list[AssetRateOut]:
    try:
        return asset_rates_service.list_asset_rates(
            db, asset_id, quote_asset_id=quote_asset_id, limit=limit, start=start, end=end
        )
    except DomainError as exc:
        _raise_http(exc)


@router.post(
    "/assets/{asset_id}/rates",
    response_model=AssetRateOut,
    status_code=status.HTTP_201_CREATED,
    tags=["asset-rates"],
)
def create_asset_rate(asset_id: int, body: AssetRateCreateIn, db: DbSession) -> AssetRateOut:
    try:
        return asset_rates_service.create_asset_rate(db, asset_id, body)
    except DomainError as exc:
        _raise_http(exc)


@router.delete(
    "/assets/{asset_id}/rates/{rate_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    tags=["asset-rates"],
)
def delete_asset_rate(
    asset_id: int,
    rate_id: int,
    db: DbSession,
    reason: Annotated[str, Query()] = "Delete asset rate",
) -> Response:
    try:
        asset_rates_service.delete_asset_rate(db, asset_id, rate_id, reason=reason)
    except DomainError as exc:
        _raise_http(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/asset-rates/latest",
    response_model=list[EffectiveAssetRateOut],
    tags=["asset-rates"],
)
def list_effective_asset_rates(
    db: DbSession,
    quote_asset_id: Annotated[int | None, Query()] = None,
    as_of: Annotated[str | None, Query()] = None,
) -> list[EffectiveAssetRateOut]:
    try:
        return asset_rates_service.list_effective_asset_rates(
            db, quote_asset_id=quote_asset_id, as_of=as_of
        )
    except DomainError as exc:
        _raise_http(exc)
