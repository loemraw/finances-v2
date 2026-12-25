"""Domain services for manual assets, accounts, holdings, and holding snapshots."""

from __future__ import annotations

from typing import cast

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from ..ledger import ledger_commit
from ..models import Account, AllocationEdge, Asset, Holding, HoldingSnapshot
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
    UnknownAssetEnsureIn,
)
from ..validation import (
    in_int64_range,
    normalize_reason,
    normalize_utc_timestamp,
    utc_now_iso,
)
from .errors import ConflictError, DomainValidationError, NotFoundError
from .plaid_links import change_holding_asset, require_not_plaid_owned

UNKNOWN_ASSET_NAME = "Unknown Currency"

_UNIQUE_ASSET_SYMBOL_ERR = "UNIQUE constraint failed: asset.symbol"
_UNIQUE_UNKNOWN_ASSET_ERR = "UNIQUE constraint failed: asset.is_unknown"
_UNIQUE_HOLDING_ACCOUNT_ASSET_ERR = "UNIQUE constraint failed: holding.account_id, holding.asset_id"


class _UnknownAssetAlreadyExistsError(Exception):
    """Internal signal to roll back a racing commit when the unknown asset already exists."""

    def __init__(self, asset_id: int) -> None:
        self.asset_id = asset_id


_in_int64_range = in_int64_range


def _is_unique_violation(exc: IntegrityError, constraint_fragment: str) -> bool:
    return constraint_fragment in str(exc.orig)


def to_asset_out(asset: Asset) -> AssetOut:
    return AssetOut(
        id=asset.id,
        name=asset.name,
        symbol=asset.symbol,
        is_unknown=asset.is_unknown,
        notes=asset.notes,
        created_at=asset.created_at,
        updated_at=asset.updated_at,
    )


def _to_snapshot_out(snapshot: HoldingSnapshot) -> HoldingSnapshotOut:
    return HoldingSnapshotOut(
        id=snapshot.id,
        holding_id=snapshot.holding_id,
        quantity=snapshot.quantity,
        as_of=snapshot.as_of,
        source=snapshot.source,
        note=snapshot.note,
        created_at=snapshot.created_at,
    )


def _to_holding_out(holding: Holding) -> HoldingOut:
    return HoldingOut(
        id=holding.id,
        account_id=holding.account_id,
        asset=to_asset_out(holding.asset),
        source=holding.source,
        quantity=holding.quantity,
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
        notes=account.notes,
        created_at=account.created_at,
        updated_at=account.updated_at,
        holdings=[_to_holding_out(h) for h in ordered_holdings],
    )


def load_asset(
    session: Session,
    asset_id: int,
    *,
    allow_unknown: bool = True,
    unknown_error: str | None = None,
) -> Asset:
    """Return the asset or raise NotFoundError (including for IDs outside int64).

    When allow_unknown is False, raises DomainValidationError if the asset is the system
    unknown placeholder.
    """
    if not _in_int64_range(asset_id):
        raise NotFoundError(f"Asset {asset_id} not found")
    asset = session.get(Asset, asset_id)
    if asset is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    if not allow_unknown and asset.is_unknown:
        raise DomainValidationError(
            unknown_error or f"Asset {asset_id} is the system unknown placeholder"
        )
    return asset


def _find_unknown_asset(session: Session) -> Asset | None:
    return session.scalars(
        select(Asset)
        .where(Asset.is_unknown.is_(True))
        .limit(1)
        .execution_options(populate_existing=True)
    ).one_or_none()


def get_or_create_unknown_asset(session: Session, *, now: str | None = None) -> Asset:
    """Return the singleton unknown placeholder asset, creating it in the active ledger_commit."""
    existing = _find_unknown_asset(session)
    if existing is not None:
        return existing

    timestamp = now if now is not None else utc_now_iso()
    asset = Asset(
        name=UNKNOWN_ASSET_NAME,
        symbol=None,
        is_unknown=True,
        notes=None,
        created_at=timestamp,
        updated_at=timestamp,
    )
    session.add(asset)
    session.flush()
    return asset


def ensure_unknown_asset(
    session: Session,
    payload: UnknownAssetEnsureIn | None = None,
    *,
    actor: str = "user",
) -> tuple[AssetOut, bool]:
    """Ensure the singleton unknown placeholder asset exists; returns (asset, created)."""
    body = payload if payload is not None else UnknownAssetEnsureIn()
    existing = _find_unknown_asset(session)
    if existing is not None:
        return to_asset_out(existing), False

    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=body.reason,
            metadata={"entity": "asset", "is_unknown": True},
        ):
            existing_in_tx = _find_unknown_asset(session)
            if existing_in_tx is not None:
                raise _UnknownAssetAlreadyExistsError(existing_in_tx.id)
            asset = get_or_create_unknown_asset(session)
    except _UnknownAssetAlreadyExistsError as exc:
        return to_asset_out(load_asset(session, exc.asset_id)), False
    except IntegrityError as exc:
        if _is_unique_violation(exc, _UNIQUE_UNKNOWN_ASSET_ERR):
            existing = _find_unknown_asset(session)
            if existing is not None:
                return to_asset_out(existing), False
        raise

    return to_asset_out(asset), True


def _load_account(session: Session, account_id: int) -> Account:
    if not _in_int64_range(account_id):
        raise NotFoundError(f"Account {account_id} not found")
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
    if not _in_int64_range(account_id):
        raise NotFoundError(f"Account {account_id} not found")
    account = session.get(Account, account_id)
    if account is None:
        raise NotFoundError(f"Account {account_id} not found")
    if not _in_int64_range(holding_id):
        raise NotFoundError(f"Holding {holding_id} not found for account {account_id}")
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
        next_quantity = latest.quantity
        next_as_of: str | None = latest.as_of
    else:
        next_quantity = "0"
        next_as_of = None

    if holding.quantity == next_quantity and holding.as_of == next_as_of:
        return

    holding.quantity = next_quantity
    holding.as_of = next_as_of
    holding.updated_at = now


def list_assets(session: Session, *, include_unknown: bool = False) -> list[AssetOut]:
    stmt = select(Asset).order_by(Asset.name.asc(), Asset.id.asc())
    if not include_unknown:
        stmt = stmt.where(Asset.is_unknown.is_(False))
    rows = session.scalars(stmt).all()
    return [to_asset_out(a) for a in rows]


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
                is_unknown=False,
                notes=payload.notes,
                created_at=now,
                updated_at=now,
            )
            session.add(asset)
            session.flush()
    except IntegrityError as exc:
        if _is_unique_violation(exc, _UNIQUE_ASSET_SYMBOL_ERR):
            raise ConflictError(f"Asset with symbol {payload.symbol!r} already exists") from exc
        raise

    return to_asset_out(asset)


def get_asset(session: Session, asset_id: int) -> AssetOut:
    return to_asset_out(load_asset(session, asset_id))


def update_asset(
    session: Session, asset_id: int, payload: AssetUpdateIn, *, actor: str = "user"
) -> AssetOut:
    asset = load_asset(session, asset_id)
    if asset.is_unknown:
        raise ConflictError("The system unknown placeholder asset cannot be modified")

    next_name = (
        payload.name
        if "name" in payload.model_fields_set and payload.name is not None
        else asset.name
    )
    next_symbol = payload.symbol if "symbol" in payload.model_fields_set else asset.symbol
    next_notes = payload.notes if "notes" in payload.model_fields_set else asset.notes

    if next_symbol is not None and next_symbol != asset.symbol:
        dup = session.scalar(
            select(Asset.id).where(Asset.symbol == next_symbol, Asset.id != asset_id).limit(1)
        )
        if dup is not None:
            raise ConflictError(f"Asset with symbol {next_symbol!r} already exists")

    if next_name == asset.name and next_symbol == asset.symbol and next_notes == asset.notes:
        return to_asset_out(asset)

    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "asset", "asset_id": asset_id},
        ):
            asset.name = next_name
            asset.symbol = next_symbol
            asset.notes = next_notes
            asset.updated_at = utc_now_iso()
    except IntegrityError as exc:
        if _is_unique_violation(exc, _UNIQUE_ASSET_SYMBOL_ERR):
            raise ConflictError(f"Asset with symbol {next_symbol!r} already exists") from exc
        raise

    return to_asset_out(asset)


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
        for asset_id in requested_asset_ids:
            if not _in_int64_range(asset_id):
                raise NotFoundError(f"Asset {asset_id} not found")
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
    if not _in_int64_range(account_id):
        raise NotFoundError(f"Account {account_id} not found")
    account = session.get(Account, account_id)
    if account is None:
        raise NotFoundError(f"Account {account_id} not found")

    next_name = (
        payload.name
        if "name" in payload.model_fields_set and payload.name is not None
        else account.name
    )
    next_institution = (
        payload.institution_name
        if "institution_name" in payload.model_fields_set
        else account.institution_name
    )
    next_mask = payload.mask if "mask" in payload.model_fields_set else account.mask
    next_notes = payload.notes if "notes" in payload.model_fields_set else account.notes
    next_status = (
        payload.status
        if "status" in payload.model_fields_set and payload.status is not None
        else account.status
    )

    changed = (
        next_name != account.name
        or next_institution != account.institution_name
        or next_mask != account.mask
        or next_notes != account.notes
        or next_status != account.status
    )
    if not changed:
        return _to_account_out(_load_account(session, account_id))

    with ledger_commit(
        session,
        actor=actor,
        reason=payload.reason,
        metadata={"entity": "account", "account_id": account_id},
    ):
        now = utc_now_iso()
        if next_status == "archived":
            require_no_allocations(session, account_id)
        account.name = next_name
        account.institution_name = next_institution
        account.mask = next_mask
        account.notes = next_notes
        if next_status != account.status:
            account.status = next_status
            account.archived_at = now if next_status == "archived" else None
        account.updated_at = now

    return _to_account_out(_load_account(session, account_id))


def add_holding(
    session: Session, account_id: int, payload: HoldingCreateIn, *, actor: str = "user"
) -> HoldingOut:
    if not _in_int64_range(account_id):
        raise NotFoundError(f"Account {account_id} not found")
    account = session.get(Account, account_id)
    if account is None:
        raise NotFoundError(f"Account {account_id} not found")
    _require_active_account(account)
    require_not_plaid_owned(session, account_id)
    load_asset(session, payload.asset_id)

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
                as_of=as_of,
                source="manual",
                note=payload.note,
                created_at=now,
            )
            session.add(snapshot)
    except IntegrityError as exc:
        if _is_unique_violation(exc, _UNIQUE_HOLDING_ACCOUNT_ASSET_ERR):
            raise ConflictError(
                f"Account {account_id} already holds asset {payload.asset_id}"
            ) from exc
        raise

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

    next_asset_id = (
        payload.asset_id
        if "asset_id" in payload.model_fields_set and payload.asset_id is not None
        else holding.asset_id
    )
    next_notes = payload.notes if "notes" in payload.model_fields_set else holding.notes

    next_asset: Asset | None = None
    if next_asset_id != holding.asset_id:
        next_asset = load_asset(session, next_asset_id)
        dup = session.scalar(
            select(Holding.id)
            .where(
                Holding.account_id == account_id,
                Holding.asset_id == next_asset_id,
                Holding.id != holding.id,
            )
            .limit(1)
        )
        if dup is not None:
            raise ConflictError(f"Account {account_id} already holds asset {next_asset_id}")

    if next_asset is None and next_notes == holding.notes:
        return _to_holding_out(holding)

    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "holding", "account_id": account_id, "holding_id": holding_id},
        ):
            now = utc_now_iso()
            if next_asset is not None:
                change_holding_asset(session, holding, next_asset, now=now)
            holding.notes = next_notes
            holding.updated_at = now
    except IntegrityError as exc:
        if _is_unique_violation(exc, _UNIQUE_HOLDING_ACCOUNT_ASSET_ERR):
            raise ConflictError(
                f"Account {account_id} already holds asset {next_asset_id}"
            ) from exc
        raise

    _, reloaded = _load_holding(session, account_id, holding.id)
    return _to_holding_out(reloaded)


def normalize_history_window(
    *, limit: int, start: str | None, end: str | None
) -> tuple[str | None, str | None]:
    """Validate a point-in-time history query and return its bounds as canonical UTC strings."""
    if limit < 1 or limit > 500:
        raise DomainValidationError("limit must be between 1 and 500")
    try:
        start_utc = normalize_utc_timestamp(start, field="start") if start is not None else None
        end_utc = normalize_utc_timestamp(end, field="end") if end is not None else None
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc
    if start_utc is not None and end_utc is not None and start_utc > end_utc:
        raise DomainValidationError("start must be less than or equal to end")
    return start_utc, end_utc


def list_holding_snapshots(
    session: Session,
    account_id: int,
    holding_id: int,
    *,
    limit: int = 100,
    start: str | None = None,
    end: str | None = None,
) -> list[HoldingSnapshotOut]:
    start_utc, end_utc = normalize_history_window(limit=limit, start=start, end=end)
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
    require_not_plaid_owned(session, account_id)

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
    if not _in_int64_range(snapshot_id):
        raise NotFoundError(f"Snapshot {snapshot_id} not found for holding {holding_id}")
    snapshot = session.scalars(
        select(HoldingSnapshot).where(
            HoldingSnapshot.id == snapshot_id,
            HoldingSnapshot.holding_id == holding.id,
        )
    ).one_or_none()
    if snapshot is None:
        raise NotFoundError(f"Snapshot {snapshot_id} not found for holding {holding_id}")
    _require_active_account(account)
    require_not_plaid_owned(session, account_id)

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


def require_no_allocations(session: Session, account_id: int) -> None:
    if (
        session.scalar(
            select(AllocationEdge.id).where(AllocationEdge.source_account_id == account_id).limit(1)
        )
        is not None
    ):
        raise ConflictError("Clear the account's allocation rules first")
