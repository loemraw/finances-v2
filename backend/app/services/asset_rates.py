"""Domain services for point-in-time asset conversion rates and effective-rate lookup."""

from __future__ import annotations

from decimal import Decimal
from itertools import batched

from sqlalchemy import Integer, String, column, func, select, values
from sqlalchemy.orm import Session

from ..ledger import ledger_commit
from ..models import Asset, AssetRate
from ..schemas import AssetRateCreateIn, AssetRateOut, EffectiveAssetRateOut
from ..validation import in_int64_range, normalize_reason, normalize_utc_timestamp, utc_now_iso
from .accounts import load_asset, normalize_history_window
from .errors import DomainValidationError, NotFoundError
from .system import find_base_asset_id, get_base_asset_id

type Rates = dict[tuple[int, int], Decimal]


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


def create_asset_rate(
    session: Session, asset_id: int, payload: AssetRateCreateIn, *, actor: str = "user"
) -> AssetRateOut:
    load_asset(
        session,
        asset_id,
        allow_unknown=False,
        unknown_error="Cannot record exchange rates for the system unknown placeholder asset",
    )
    quote_asset_id = (
        payload.quote_asset_id if payload.quote_asset_id is not None else get_base_asset_id(session)
    )
    if quote_asset_id == asset_id:
        raise DomainValidationError(
            f"Asset {asset_id} cannot be quoted in itself (its implicit rate is 1)"
        )
    load_asset(
        session,
        quote_asset_id,
        allow_unknown=False,
        unknown_error="Cannot quote exchange rates in the system unknown placeholder asset",
    )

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
    start_utc, end_utc = normalize_history_window(limit=limit, start=start, end=end)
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
    try:
        cutoff = normalize_utc_timestamp(as_of, field="as_of") if as_of is not None else None
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc
    quote_asset_id, _ = resolve_quote_asset(session, quote_asset_id)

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
    for asset_id in session.scalars(
        select(Asset.id)
        .where(Asset.is_unknown.is_(False))
        .order_by(Asset.name.asc(), Asset.id.asc())
    ):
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


def resolve_quote_asset(session: Session, quote_asset_id: int | None) -> tuple[int, int | None]:
    """Validate the quote asset, which defaults to the base asset, and return both."""
    base_asset_id = find_base_asset_id(session)
    if quote_asset_id is None:
        quote_asset_id = get_base_asset_id(session)
    load_asset(
        session,
        quote_asset_id,
        allow_unknown=False,
        unknown_error="quote_asset_id cannot be the system unknown placeholder asset",
    )
    return quote_asset_id, base_asset_id


def resolve_rate(asset: int, quote: int, base: int | None, rates: Rates) -> Decimal | None:
    """Convert asset to quote directly, else through both assets' rates into base."""
    if asset == quote:
        return Decimal(1)
    if (asset, quote) in rates:
        return rates[asset, quote]
    if base is None:
        return None
    numerator = Decimal(1) if asset == base else rates.get((asset, base))
    denominator = rates.get((quote, base), Decimal(0))
    if numerator is None or denominator <= 0:
        return None
    return numerator / denominator


def load_daily_rates(
    session: Session, requests: set[tuple[int, str]], *, quote: int, base: int | None
) -> dict[str, Rates]:
    """Load the rates resolve_rate needs for each (asset, day), as of the end of that UTC day."""
    destinations = {quote} if base is None else {quote, base}
    lookups = {
        (source, destination, day)
        for asset, day in requests
        for source in (asset, quote)
        for destination in destinations
        if source != destination
    }
    rates: dict[str, Rates] = {day: {} for _, day in requests}
    for batch in batched(lookups, 300):
        wanted = (
            values(column("source", Integer), column("destination", Integer), column("day", String))
            .data(list(batch))
            .cte("wanted")
        )
        latest = (
            select(AssetRate.rate)
            .where(
                AssetRate.asset_id == wanted.c.source,
                AssetRate.quote_asset_id == wanted.c.destination,
                AssetRate.as_of <= wanted.c.day + "T23:59:59Z",
            )
            .order_by(AssetRate.as_of.desc(), AssetRate.id.desc())
            .limit(1)
            .scalar_subquery()
        )
        for source, destination, day, rate in session.execute(select(wanted, latest)):
            if rate is not None:
                rates[day][source, destination] = Decimal(rate)
    return rates
