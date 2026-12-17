"""Domain services for point-in-time asset conversion rates and effective-rate lookup."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..ledger import ledger_commit
from ..models import Asset, AssetRate
from ..schemas import AssetRateCreateIn, AssetRateOut, EffectiveAssetRateOut
from ..validation import in_int64_range, normalize_reason, normalize_utc_timestamp, utc_now_iso
from .accounts import load_asset
from .errors import DomainValidationError, NotFoundError
from .system import get_base_asset_id


def _to_rate_out(rate: AssetRate) -> AssetRateOut:
    return AssetRateOut(
        id=rate.id,
        asset_id=rate.asset_id,
        quote_asset_id=rate.quote_asset_id,
        rate=rate.rate,
        as_of=rate.as_of,
        source=rate.source,
        note=rate.note,
        created_at=rate.created_at,
    )


def _normalize_optional_timestamp(raw: str | None, *, field: str) -> str | None:
    if raw is None:
        return None
    try:
        return normalize_utc_timestamp(raw, field=field)
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc


def create_asset_rate(
    session: Session, asset_id: int, payload: AssetRateCreateIn, *, actor: str = "user"
) -> AssetRateOut:
    load_asset(session, asset_id)
    quote_asset_id = (
        payload.quote_asset_id if payload.quote_asset_id is not None else get_base_asset_id(session)
    )
    if quote_asset_id == asset_id:
        raise DomainValidationError(
            f"Asset {asset_id} cannot be quoted in itself (its implicit rate is 1)"
        )
    load_asset(session, quote_asset_id)

    now = utc_now_iso()
    with ledger_commit(
        session,
        actor=actor,
        reason=payload.reason,
        metadata={"entity": "asset_rate", "asset_id": asset_id, "quote_asset_id": quote_asset_id},
    ):
        rate = AssetRate(
            asset_id=asset_id,
            quote_asset_id=quote_asset_id,
            rate=payload.rate,
            as_of=payload.as_of if payload.as_of is not None else now,
            source="manual",
            note=payload.note,
            created_at=now,
        )
        session.add(rate)
        session.flush()

    return _to_rate_out(rate)


def list_asset_rates(
    session: Session,
    asset_id: int,
    *,
    quote_asset_id: int | None = None,
    limit: int = 100,
    start: str | None = None,
    end: str | None = None,
) -> list[AssetRateOut]:
    if limit < 1 or limit > 500:
        raise DomainValidationError("limit must be between 1 and 500")
    start_utc = _normalize_optional_timestamp(start, field="start")
    end_utc = _normalize_optional_timestamp(end, field="end")
    if start_utc is not None and end_utc is not None and start_utc > end_utc:
        raise DomainValidationError("start must be less than or equal to end")

    load_asset(session, asset_id)
    stmt = select(AssetRate).where(AssetRate.asset_id == asset_id)
    if quote_asset_id is not None:
        load_asset(session, quote_asset_id)
        stmt = stmt.where(AssetRate.quote_asset_id == quote_asset_id)
    if start_utc is not None:
        stmt = stmt.where(AssetRate.as_of >= start_utc)
    if end_utc is not None:
        stmt = stmt.where(AssetRate.as_of <= end_utc)
    stmt = stmt.order_by(AssetRate.as_of.desc(), AssetRate.id.desc()).limit(limit)
    return [_to_rate_out(r) for r in session.scalars(stmt).all()]


def delete_asset_rate(
    session: Session,
    asset_id: int,
    rate_id: int,
    *,
    reason: str = "Delete asset rate",
    actor: str = "user",
) -> None:
    try:
        clean_reason = normalize_reason(reason)
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc

    load_asset(session, asset_id)
    if not in_int64_range(rate_id):
        raise NotFoundError(f"Rate {rate_id} not found for asset {asset_id}")
    rate = session.scalars(
        select(AssetRate).where(AssetRate.id == rate_id, AssetRate.asset_id == asset_id)
    ).one_or_none()
    if rate is None:
        raise NotFoundError(f"Rate {rate_id} not found for asset {asset_id}")

    with ledger_commit(
        session,
        actor=actor,
        reason=clean_reason,
        metadata={"entity": "asset_rate", "asset_id": asset_id, "rate_id": rate_id},
    ):
        session.delete(rate)


def list_effective_asset_rates(
    session: Session, *, quote_asset_id: int | None = None, as_of: str | None = None
) -> list[EffectiveAssetRateOut]:
    """Latest rate per catalog asset into the quote asset, optionally as of a UTC cutoff."""
    cutoff = _normalize_optional_timestamp(as_of, field="as_of")
    if quote_asset_id is None:
        quote_asset_id = get_base_asset_id(session)
    load_asset(session, quote_asset_id)

    recency = (
        func.row_number()
        .over(
            partition_by=AssetRate.asset_id,
            order_by=(AssetRate.as_of.desc(), AssetRate.id.desc()),
        )
        .label("recency")
    )
    ranked = select(AssetRate.id, recency).where(AssetRate.quote_asset_id == quote_asset_id)
    if cutoff is not None:
        ranked = ranked.where(AssetRate.as_of <= cutoff)
    ranked_sub = ranked.subquery()
    latest_rows = session.scalars(
        select(AssetRate)
        .join(ranked_sub, ranked_sub.c.id == AssetRate.id)
        .where(ranked_sub.c.recency == 1)
    ).all()
    latest_by_asset = {r.asset_id: r for r in latest_rows}

    out: list[EffectiveAssetRateOut] = []
    for asset_id in session.scalars(select(Asset.id).order_by(Asset.name.asc(), Asset.id.asc())):
        if asset_id == quote_asset_id:
            out.append(
                EffectiveAssetRateOut(
                    asset_id=asset_id,
                    quote_asset_id=quote_asset_id,
                    rate="1",
                    as_of=None,
                    source="identity",
                    is_identity=True,
                )
            )
            continue
        latest = latest_by_asset.get(asset_id)
        out.append(
            EffectiveAssetRateOut(
                asset_id=asset_id,
                quote_asset_id=quote_asset_id,
                rate=latest.rate if latest else None,
                as_of=latest.as_of if latest else None,
                source=latest.source if latest else None,
                is_identity=False,
            )
        )
    return out
