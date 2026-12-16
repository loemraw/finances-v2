"""Domain services for manual assets, accounts, holdings, and holding snapshots."""

from __future__ import annotations

from typing import cast

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from ..ledger import ledger_commit
from ..models import Account, Asset, Holding, HoldingSnapshot
from ..schemas import (
    AccountCreateIn,
    AccountOut,
    AccountStatus,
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
from ..validation import normalize_reason, normalize_utc_timestamp, utc_now_iso
from .errors import ConflictError, DomainValidationError, NotFoundError


def _to_asset_out(asset: Asset) -> AssetOut:
    return AssetOut(
        id=asset.id,
        name=asset.name,
        symbol=asset.symbol,
        notes=asset.notes,
        created_at=asset.created_at,
        updated_at=asset.updated_at,
    )


def _to_snapshot_out(snapshot: HoldingSnapshot) -> HoldingSnapshotOut:
    return HoldingSnapshotOut(
        id=snapshot.id,
        holding_id=snapshot.holding_id,
        quantity=snapshot.quantity,
        market_value_cents=snapshot.market_value_cents,
        valuation_currency=snapshot.valuation_currency,
        as_of=snapshot.as_of,
        source=snapshot.source,
        note=snapshot.note,
        created_at=snapshot.created_at,
    )


def _to_holding_out(holding: Holding) -> HoldingOut:
    return HoldingOut(
        id=holding.id,
        account_id=holding.account_id,
        asset=_to_asset_out(holding.asset),
        source=holding.source,
        quantity=holding.quantity,
        market_value_cents=holding.market_value_cents,
        valuation_currency=holding.valuation_currency,
        as_of=holding.as_of,
        notes=holding.notes,
        created_at=holding.created_at,
        updated_at=holding.updated_at,
    )


def _to_account_out(account: Account) -> AccountOut:
    ordered_holdings = sorted(account.holdings, key=lambda h: (h.asset.name, h.id))
    return AccountOut(
        id=account.id,
        name=account.name,
        source=account.source,
        institution_name=account.institution_name,
        mask=account.mask,
        status=cast(AccountStatus, account.status),
        archived_at=account.archived_at,
        include_in_net_worth=account.include_in_net_worth,
        notes=account.notes,
        created_at=account.created_at,
        updated_at=account.updated_at,
        holdings=[_to_holding_out(h) for h in ordered_holdings],
    )


def _load_account(session: Session, account_id: int) -> Account:
    stmt = (
        select(Account)
        .where(Account.id == account_id)
        .options(selectinload(Account.holdings).joinedload(Holding.asset))
        .execution_options(populate_existing=True)
    )
    account = session.scalars(stmt).unique().one_or_none()
    if account is None:
        raise NotFoundError(f"Account {account_id} not found")
    return account


def _load_holding(session: Session, account_id: int, holding_id: int) -> tuple[Account, Holding]:
    account = session.get(Account, account_id)
    if account is None:
        raise NotFoundError(f"Account {account_id} not found")
    stmt = (
        select(Holding)
        .where(Holding.id == holding_id, Holding.account_id == account_id)
        .options(joinedload(Holding.asset))
        .execution_options(populate_existing=True)
    )
    holding = session.scalars(stmt).unique().one_or_none()
    if holding is None:
        raise NotFoundError(f"Holding {holding_id} not found for account {account_id}")
    return account, holding


def _require_active_account(account: Account) -> None:
    if account.status != "active":
        raise ConflictError(f"Account {account.id} is archived and cannot be modified")


def _recompute_holding_from_snapshots(session: Session, holding: Holding, *, now: str) -> None:
    latest = session.scalars(
        select(HoldingSnapshot)
        .where(HoldingSnapshot.holding_id == holding.id)
        .order_by(HoldingSnapshot.as_of.desc(), HoldingSnapshot.id.desc())
        .limit(1)
    ).first()
    if latest is not None:
        holding.quantity = latest.quantity
        holding.market_value_cents = latest.market_value_cents
        holding.valuation_currency = latest.valuation_currency
        holding.as_of = latest.as_of
    else:
        holding.quantity = "0"
        holding.market_value_cents = None
        holding.valuation_currency = None
        holding.as_of = None
    holding.updated_at = now


def list_assets(session: Session) -> list[AssetOut]:
    rows = session.scalars(select(Asset).order_by(Asset.name.asc(), Asset.id.asc())).all()
    return [_to_asset_out(a) for a in rows]


def create_asset(session: Session, payload: AssetCreateIn, *, actor: str = "user") -> AssetOut:
    if payload.symbol is not None:
        dup = session.scalar(select(Asset.id).where(Asset.symbol == payload.symbol).limit(1))
        if dup is not None:
            raise ConflictError(f"Asset with symbol {payload.symbol!r} already exists")

    now = utc_now_iso()
    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "asset"},
        ):
            asset = Asset(
                name=payload.name,
                symbol=payload.symbol,
                notes=payload.notes,
                created_at=now,
                updated_at=now,
            )
            session.add(asset)
            session.flush()
    except IntegrityError as exc:
        raise ConflictError(f"Asset with symbol {payload.symbol!r} already exists") from exc

    return _to_asset_out(asset)


def get_asset(session: Session, asset_id: int) -> AssetOut:
    asset = session.get(Asset, asset_id)
    if asset is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    return _to_asset_out(asset)


def update_asset(
    session: Session, asset_id: int, payload: AssetUpdateIn, *, actor: str = "user"
) -> AssetOut:
    asset = session.get(Asset, asset_id)
    if asset is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    if "symbol" in payload.model_fields_set and payload.symbol is not None:
        dup = session.scalar(
            select(Asset.id).where(Asset.symbol == payload.symbol, Asset.id != asset_id).limit(1)
        )
        if dup is not None:
            raise ConflictError(f"Asset with symbol {payload.symbol!r} already exists")

    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "asset", "asset_id": asset_id},
        ):
            changed = False
            if (
                "name" in payload.model_fields_set
                and payload.name is not None
                and payload.name != asset.name
            ):
                asset.name = payload.name
                changed = True
            if "symbol" in payload.model_fields_set and payload.symbol != asset.symbol:
                asset.symbol = payload.symbol
                changed = True
            if "notes" in payload.model_fields_set and payload.notes != asset.notes:
                asset.notes = payload.notes
                changed = True
            if changed:
                asset.updated_at = utc_now_iso()
    except IntegrityError as exc:
        raise ConflictError(f"Asset with symbol {payload.symbol!r} already exists") from exc

    return _to_asset_out(asset)


def list_accounts(session: Session, *, include_archived: bool = False) -> list[AccountOut]:
    stmt = (
        select(Account)
        .options(selectinload(Account.holdings).joinedload(Holding.asset))
        .order_by(Account.name.asc(), Account.id.asc())
    )
    if not include_archived:
        stmt = stmt.where(Account.status == "active")
    rows = session.scalars(stmt).unique().all()
    return [_to_account_out(a) for a in rows]


def create_account(
    session: Session, payload: AccountCreateIn, *, actor: str = "user"
) -> AccountOut:
    requested_asset_ids = [item.asset_id for item in payload.initial_holdings]
    if len(set(requested_asset_ids)) != len(requested_asset_ids):
        raise DomainValidationError("Duplicate asset_id in initial_holdings")

    if requested_asset_ids:
        existing_asset_ids = set(
            session.scalars(select(Asset.id).where(Asset.id.in_(requested_asset_ids))).all()
        )
        for asset_id in requested_asset_ids:
            if asset_id not in existing_asset_ids:
                raise NotFoundError(f"Asset {asset_id} not found")

    now = utc_now_iso()
    with ledger_commit(
        session,
        actor=actor,
        reason=payload.reason,
        metadata={"entity": "account"},
    ):
        account = Account(
            name=payload.name,
            source="manual",
            institution_name=payload.institution_name,
            mask=payload.mask,
            status="active",
            archived_at=None,
            include_in_net_worth=payload.include_in_net_worth,
            notes=payload.notes,
            created_at=now,
            updated_at=now,
        )
        session.add(account)
        session.flush()

        for item in payload.initial_holdings:
            as_of = item.as_of if item.as_of is not None else now
            holding = Holding(
                account_id=account.id,
                asset_id=item.asset_id,
                source="manual",
                quantity=item.quantity,
                market_value_cents=item.market_value_cents,
                valuation_currency=item.valuation_currency,
                as_of=as_of,
                notes=item.notes,
                created_at=now,
                updated_at=now,
            )
            session.add(holding)
            session.flush()

            snapshot = HoldingSnapshot(
                holding_id=holding.id,
                quantity=item.quantity,
                market_value_cents=item.market_value_cents,
                valuation_currency=item.valuation_currency,
                as_of=as_of,
                source="manual",
                note=item.note,
                created_at=now,
            )
            session.add(snapshot)

    return _to_account_out(_load_account(session, account.id))


def get_account(session: Session, account_id: int) -> AccountOut:
    return _to_account_out(_load_account(session, account_id))


def update_account(
    session: Session, account_id: int, payload: AccountUpdateIn, *, actor: str = "user"
) -> AccountOut:
    account = _load_account(session, account_id)

    with ledger_commit(
        session,
        actor=actor,
        reason=payload.reason,
        metadata={"entity": "account", "account_id": account_id},
    ):
        now = utc_now_iso()
        changed = False
        if (
            "name" in payload.model_fields_set
            and payload.name is not None
            and payload.name != account.name
        ):
            account.name = payload.name
            changed = True
        if (
            "institution_name" in payload.model_fields_set
            and payload.institution_name != account.institution_name
        ):
            account.institution_name = payload.institution_name
            changed = True
        if "mask" in payload.model_fields_set and payload.mask != account.mask:
            account.mask = payload.mask
            changed = True
        if (
            "include_in_net_worth" in payload.model_fields_set
            and payload.include_in_net_worth is not None
            and payload.include_in_net_worth != account.include_in_net_worth
        ):
            account.include_in_net_worth = payload.include_in_net_worth
            changed = True
        if "notes" in payload.model_fields_set and payload.notes != account.notes:
            account.notes = payload.notes
            changed = True
        if (
            "status" in payload.model_fields_set
            and payload.status is not None
            and payload.status != account.status
        ):
            account.status = payload.status
            account.archived_at = now if payload.status == "archived" else None
            changed = True
        if changed:
            account.updated_at = now

    return _to_account_out(_load_account(session, account_id))


def add_holding(
    session: Session, account_id: int, payload: HoldingCreateIn, *, actor: str = "user"
) -> HoldingOut:
    account = session.get(Account, account_id)
    if account is None:
        raise NotFoundError(f"Account {account_id} not found")
    _require_active_account(account)

    asset = session.get(Asset, payload.asset_id)
    if asset is None:
        raise NotFoundError(f"Asset {payload.asset_id} not found")

    dup = session.scalar(
        select(Holding.id)
        .where(Holding.account_id == account_id, Holding.asset_id == payload.asset_id)
        .limit(1)
    )
    if dup is not None:
        raise ConflictError(f"Account {account_id} already holds asset {payload.asset_id}")

    now = utc_now_iso()
    as_of = payload.as_of if payload.as_of is not None else now
    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={
                "entity": "holding",
                "account_id": account_id,
                "asset_id": payload.asset_id,
            },
        ):
            holding = Holding(
                account_id=account_id,
                asset_id=payload.asset_id,
                source="manual",
                quantity=payload.quantity,
                market_value_cents=payload.market_value_cents,
                valuation_currency=payload.valuation_currency,
                as_of=as_of,
                notes=payload.notes,
                created_at=now,
                updated_at=now,
            )
            session.add(holding)
            session.flush()

            snapshot = HoldingSnapshot(
                holding_id=holding.id,
                quantity=payload.quantity,
                market_value_cents=payload.market_value_cents,
                valuation_currency=payload.valuation_currency,
                as_of=as_of,
                source="manual",
                note=payload.note,
                created_at=now,
            )
            session.add(snapshot)
    except IntegrityError as exc:
        raise ConflictError(f"Account {account_id} already holds asset {payload.asset_id}") from exc

    _, loaded_holding = _load_holding(session, account_id, holding.id)
    return _to_holding_out(loaded_holding)


def update_holding(
    session: Session,
    account_id: int,
    holding_id: int,
    payload: HoldingUpdateIn,
    *,
    actor: str = "user",
) -> HoldingOut:
    account, holding = _load_holding(session, account_id, holding_id)
    _require_active_account(account)

    with ledger_commit(
        session,
        actor=actor,
        reason=payload.reason,
        metadata={"entity": "holding", "account_id": account_id, "holding_id": holding_id},
    ):
        if "notes" in payload.model_fields_set and payload.notes != holding.notes:
            holding.notes = payload.notes
            holding.updated_at = utc_now_iso()

    return _to_holding_out(holding)


def list_holding_snapshots(
    session: Session,
    account_id: int,
    holding_id: int,
    *,
    limit: int = 100,
    start: str | None = None,
    end: str | None = None,
) -> list[HoldingSnapshotOut]:
    if limit < 1 or limit > 500:
        raise DomainValidationError("limit must be between 1 and 500")
    try:
        start_utc = normalize_utc_timestamp(start, field="start") if start is not None else None
        end_utc = normalize_utc_timestamp(end, field="end") if end is not None else None
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc

    if start_utc is not None and end_utc is not None and start_utc > end_utc:
        raise DomainValidationError("start must be less than or equal to end")

    _load_holding(session, account_id, holding_id)

    stmt = select(HoldingSnapshot).where(HoldingSnapshot.holding_id == holding_id)
    if start_utc is not None:
        stmt = stmt.where(HoldingSnapshot.as_of >= start_utc)
    if end_utc is not None:
        stmt = stmt.where(HoldingSnapshot.as_of <= end_utc)
    stmt = stmt.order_by(HoldingSnapshot.as_of.desc(), HoldingSnapshot.id.desc()).limit(limit)

    rows = session.scalars(stmt).all()
    return [_to_snapshot_out(s) for s in rows]


def create_holding_snapshot(
    session: Session,
    account_id: int,
    holding_id: int,
    payload: HoldingSnapshotCreateIn,
    *,
    actor: str = "user",
) -> HoldingSnapshotOut:
    account, holding = _load_holding(session, account_id, holding_id)
    _require_active_account(account)

    now = utc_now_iso()
    as_of = payload.as_of if payload.as_of is not None else now
    with ledger_commit(
        session,
        actor=actor,
        reason=payload.reason,
        metadata={
            "entity": "holding_snapshot",
            "account_id": account_id,
            "holding_id": holding_id,
        },
    ):
        snapshot = HoldingSnapshot(
            holding_id=holding.id,
            quantity=payload.quantity,
            market_value_cents=payload.market_value_cents,
            valuation_currency=payload.valuation_currency,
            as_of=as_of,
            source="manual",
            note=payload.note,
            created_at=now,
        )
        session.add(snapshot)
        session.flush()
        _recompute_holding_from_snapshots(session, holding, now=now)

    return _to_snapshot_out(snapshot)


def delete_holding_snapshot(
    session: Session,
    account_id: int,
    holding_id: int,
    snapshot_id: int,
    *,
    reason: str = "Delete holding snapshot",
    actor: str = "user",
) -> None:
    try:
        clean_reason = normalize_reason(reason)
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc

    account, holding = _load_holding(session, account_id, holding_id)
    snapshot = session.scalars(
        select(HoldingSnapshot).where(
            HoldingSnapshot.id == snapshot_id,
            HoldingSnapshot.holding_id == holding.id,
        )
    ).one_or_none()
    if snapshot is None:
        raise NotFoundError(f"Snapshot {snapshot_id} not found for holding {holding_id}")
    _require_active_account(account)

    now = utc_now_iso()
    with ledger_commit(
        session,
        actor=actor,
        reason=clean_reason,
        metadata={
            "entity": "holding_snapshot",
            "account_id": account_id,
            "holding_id": holding_id,
            "snapshot_id": snapshot_id,
        },
    ):
        session.delete(snapshot)
        session.flush()
        _recompute_holding_from_snapshots(session, holding, now=now)
