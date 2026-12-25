"""Plaid connection lifecycle: status, Link tokens, token exchange, sync, and disconnect."""

from __future__ import annotations

import json
import logging
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import Settings
from ..ledger import ledger_commit
from ..models import Account, PlaidAccount, PlaidItem
from ..schemas import (
    AccountStatus,
    PlaidBatchSyncIn,
    PlaidBatchSyncOut,
    PlaidCompleteUpdateIn,
    PlaidCompleteUpdateOut,
    PlaidDisconnectIn,
    PlaidExchangeOut,
    PlaidExchangePublicTokenIn,
    PlaidItemOut,
    PlaidItemStatus,
    PlaidLinkedAccountOut,
    PlaidLinkTokenCreateIn,
    PlaidLinkTokenOut,
    PlaidStatusOut,
    PlaidSyncIn,
    PlaidSyncItemResultOut,
)
from ..validation import in_int64_range, utc_now_iso
from .accounts import require_no_allocations
from .errors import ConflictError, NotFoundError, ServiceUnavailableError, UpstreamProviderError
from .plaid_client import (
    PlaidApiError,
    PlaidClient,
    decrypt_access_token,
    encrypt_access_token,
    is_configured,
    load_credentials,
)
from .plaid_payloads import parse_item_meta, response_reader
from .plaid_sync import (
    ItemDisconnectedError,
    clip,
    item_commit,
    run_item_sync,
    sync_result,
)

logger = logging.getLogger(__name__)

TRANSACTIONS_DAYS_REQUESTED = 730  # Plaid's maximum
_UNIQUE_EXTERNAL_ITEM_ERR = "UNIQUE constraint failed: plaid_item.external_item_id"


def _load_item(session: Session, item_id: int) -> PlaidItem:
    if not in_int64_range(item_id):
        raise NotFoundError(f"Plaid item {item_id} not found")
    item = session.get(PlaidItem, item_id)
    if item is None:
        raise NotFoundError(f"Plaid item {item_id} not found")
    return item


def _require_connected(item: PlaidItem) -> None:
    if item.status == "disconnected":
        raise ItemDisconnectedError(item)


def _linked_accounts(session: Session, item: PlaidItem) -> list[tuple[PlaidAccount, Account]]:
    rows = session.execute(
        select(PlaidAccount, Account)
        .join(Account, Account.id == PlaidAccount.account_id)
        .where(PlaidAccount.plaid_item_id == item.id)
        .order_by(Account.name.asc(), Account.id.asc())
    ).all()
    return [(row[0], row[1]) for row in rows]


def _item_out(session: Session, item: PlaidItem) -> PlaidItemOut:
    return PlaidItemOut(
        id=item.id,
        external_item_id=item.external_item_id,
        institution_id=item.institution_id,
        institution_name=item.institution_name,
        status=cast(PlaidItemStatus, item.status),
        products=json.loads(item.products_json),
        available_products=json.loads(item.available_products_json),
        error_code=item.error_code,
        error_message=item.error_message,
        last_synced_at=item.last_synced_at,
        last_sync_error_at=item.last_sync_error_at,
        disconnected_at=item.disconnected_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
        accounts=[
            PlaidLinkedAccountOut(
                account_id=account.id,
                external_account_id=link.external_account_id,
                plaid_name=link.plaid_name,
                official_name=link.official_name,
                plaid_type=link.plaid_type,
                plaid_subtype=link.plaid_subtype,
                account_name=account.name,
                account_status=cast(AccountStatus, account.status),
            )
            for link, account in _linked_accounts(session, item)
        ],
    )


def get_status(session: Session, settings: Settings) -> PlaidStatusOut:
    by_status: dict[str, int] = {
        status: int(count)
        for status, count in session.execute(
            select(PlaidItem.status, func.count(PlaidItem.id)).group_by(PlaidItem.status)
        ).all()
    }
    redirect_uri = settings.plaid_redirect_uri
    return PlaidStatusOut(
        configured=is_configured(settings),
        environment_url=settings.plaid_base_url,
        redirect_uri_configured=bool(redirect_uri and redirect_uri.strip()),
        item_count=sum(by_status.values()),
        active_item_count=by_status.get("active", 0),
        login_required_count=by_status.get("login_required", 0),
        error_count=by_status.get("error", 0),
        disconnected_count=by_status.get("disconnected", 0),
    )


def create_link_token(
    session: Session, settings: Settings, payload: PlaidLinkTokenCreateIn
) -> PlaidLinkTokenOut:
    body: dict[str, Any] = {
        "client_name": settings.plaid_client_name,
        "country_codes": settings.plaid_country_code_list(),
        "language": settings.plaid_language,
        "user": {"client_user_id": settings.plaid_client_user_id},
    }
    redirect_uri = payload.redirect_uri or clip(settings.plaid_redirect_uri, 2048)
    if redirect_uri:
        body["redirect_uri"] = redirect_uri

    if payload.item_id is not None:
        item = _load_item(session, payload.item_id)
        _require_connected(item)
        credentials = load_credentials(settings)
        body["access_token"] = decrypt_access_token(settings, _ciphertext(item))
        if payload.account_selection_enabled:
            body["update"] = {"account_selection_enabled": True}
    else:
        credentials = load_credentials(settings)
        body["products"] = payload.products
        if payload.optional_products:
            body["optional_products"] = payload.optional_products
        if "transactions" in (*(payload.products or ()), *(payload.optional_products or ())):
            # Plaid defaults to 90 days, and it cannot be raised once Transactions is on an item.
            body["transactions"] = {"days_requested": TRANSACTIONS_DAYS_REQUESTED}

    path = "/link/token/create"
    with PlaidClient(settings, credentials) as client:
        reader = response_reader(path, client.post(path, body))
        link_token = reader.req_str("link_token")
        expiration = reader.opt_str("expiration")
        request_id = reader.opt_str("request_id")
    return PlaidLinkTokenOut(
        link_token=link_token,
        expiration=expiration,
        request_id=request_id,
        mode="update" if payload.item_id is not None else "create",
        item_id=payload.item_id,
    )


def _ciphertext(item: PlaidItem) -> str:
    if item.access_token_encrypted is None:
        raise ConflictError(f"Plaid item {item.id} has no access token")
    return item.access_token_encrypted


def _institution_name(client: PlaidClient, settings: Settings, institution_id: str) -> str | None:
    path = "/institutions/get_by_id"
    try:
        response = client.post(
            path,
            {"institution_id": institution_id, "country_codes": settings.plaid_country_code_list()},
        )
        institution = response_reader(path, response).reader("institution")
        return clip(institution.opt_str("name"), 120) if institution else None
    except PlaidApiError:
        return None


def _fill_item_details(
    session: Session,
    settings: Settings,
    client: PlaidClient,
    item: PlaidItem,
    access_token: str,
    *,
    reason: str,
) -> None:
    """Best effort: save the products and institution details Plaid has for a new item."""
    try:
        meta = parse_item_meta(
            "/item/get", client.post("/item/get", {"access_token": access_token})
        )
    except PlaidApiError:
        meta = None
    details: dict[str, str] = {}
    if meta is not None:
        details["products_json"] = json.dumps(meta.products)
        details["available_products_json"] = json.dumps(meta.available_products)
    institution_id = item.institution_id or clip(meta.institution_id if meta else None, 128)
    if institution_id:
        details["institution_id"] = institution_id
        institution_name = item.institution_name or _institution_name(
            client, settings, institution_id
        )
        if institution_name:
            details["institution_name"] = institution_name
    if all(getattr(item, name) == value for name, value in details.items()):
        return
    try:
        with item_commit(
            session,
            item,
            actor="user",
            reason=reason,
            metadata={"entity": "plaid_item", "plaid_item_id": item.id},
        ):
            for name, value in details.items():
                setattr(item, name, value)
            item.updated_at = utc_now_iso()
    except ItemDisconnectedError:
        return


def exchange_public_token(
    session: Session, settings: Settings, payload: PlaidExchangePublicTokenIn
) -> PlaidExchangeOut:
    credentials = load_credentials(settings)
    with PlaidClient(settings, credentials) as client:
        path = "/item/public_token/exchange"
        reader = response_reader(path, client.post(path, {"public_token": payload.public_token}))
        access_token = reader.req_str("access_token")
        external_item_id = reader.req_str("item_id")
        if session.scalar(
            select(PlaidItem.id).where(PlaidItem.external_item_id == external_item_id)
        ):
            raise ConflictError(f"Plaid item {external_item_id!r} is already connected")

        # The public token works only once, so save the access token before anything else can fail.
        encrypted = encrypt_access_token(settings, access_token)
        now = utc_now_iso()
        try:
            with ledger_commit(
                session,
                actor="user",
                reason=payload.reason,
                metadata={"entity": "plaid_item", "external_item_id": external_item_id},
            ):
                item = PlaidItem(
                    external_item_id=external_item_id,
                    access_token_encrypted=encrypted,
                    institution_id=payload.institution_id,
                    institution_name=payload.institution_name,
                    status="active",
                    products_json="[]",
                    available_products_json="[]",
                    created_at=now,
                    updated_at=now,
                )
                session.add(item)
                session.flush()
        except IntegrityError as exc:
            if _UNIQUE_EXTERNAL_ITEM_ERR in str(exc.orig):
                raise ConflictError(
                    f"Plaid item {external_item_id!r} is already connected"
                ) from exc
            raise

        _fill_item_details(session, settings, client, item, access_token, reason=payload.reason)
        sync = None
        if payload.initial_sync:
            sync = run_item_sync(
                session, settings, client, item, refresh_balances=False, reason=payload.reason
            )
    session.refresh(item)
    return PlaidExchangeOut(item=_item_out(session, item), sync=sync)


def list_items(session: Session, *, include_disconnected: bool = False) -> list[PlaidItemOut]:
    stmt = select(PlaidItem).order_by(PlaidItem.created_at.asc(), PlaidItem.id.asc())
    if not include_disconnected:
        stmt = stmt.where(PlaidItem.status != "disconnected")
    return [_item_out(session, item) for item in session.scalars(stmt).all()]


def get_item(session: Session, item_id: int) -> PlaidItemOut:
    return _item_out(session, _load_item(session, item_id))


def complete_update(
    session: Session, settings: Settings, item_id: int, payload: PlaidCompleteUpdateIn
) -> PlaidCompleteUpdateOut:
    item = _load_item(session, item_id)
    _require_connected(item)
    credentials = None
    if payload.sync:
        credentials = load_credentials(settings)
        decrypt_access_token(settings, _ciphertext(item))

    if item.status != "active" or item.error_code is not None or item.error_message is not None:
        with item_commit(
            session,
            item,
            actor="user",
            reason=payload.reason,
            metadata={"entity": "plaid_item", "plaid_item_id": item.id},
        ):
            item.status = "active"
            item.error_code = None
            item.error_message = None
            item.updated_at = utc_now_iso()

    sync = None
    if credentials is not None:
        with PlaidClient(settings, credentials) as client:
            sync = run_item_sync(
                session,
                settings,
                client,
                item,
                refresh_balances=payload.refresh_balances,
                reason=payload.reason,
            )
    return PlaidCompleteUpdateOut(item=_item_out(session, item), sync=sync)


def sync_item(
    session: Session, settings: Settings, item_id: int, payload: PlaidSyncIn
) -> PlaidSyncItemResultOut:
    item = _load_item(session, item_id)
    _require_connected(item)
    credentials = load_credentials(settings)
    with PlaidClient(settings, credentials) as client:
        result = run_item_sync(
            session,
            settings,
            client,
            item,
            refresh_balances=payload.refresh_balances,
            reason=payload.reason,
        )
    if result.status == "skipped":
        raise ItemDisconnectedError(item)
    if result.status != "ok":
        raise UpstreamProviderError(
            f"Plaid sync failed ({result.error_code}): {result.error_message}"
        )
    return result


def _sync_batch_item(
    session: Session,
    settings: Settings,
    client: PlaidClient,
    item: PlaidItem,
    payload: PlaidBatchSyncIn,
) -> PlaidSyncItemResultOut:
    """Sync one item of a batch, turning whatever goes wrong into that item's result."""
    try:
        return run_item_sync(
            session,
            settings,
            client,
            item,
            refresh_balances=payload.refresh_balances,
            reason=payload.reason,
        )
    except ServiceUnavailableError as exc:
        return sync_result(item, "error", error=("TOKEN_UNREADABLE", str(exc)))
    except Exception:
        session.rollback()
        logger.exception("Sync of Plaid item %s failed", item.id)
        return sync_result(
            item, "error", error=("SYNC_FAILED", "The sync failed and nothing was saved")
        )


def sync_all_items(
    session: Session, settings: Settings, payload: PlaidBatchSyncIn
) -> PlaidBatchSyncOut:
    credentials = load_credentials(settings)
    item_ids = session.scalars(
        select(PlaidItem.id).where(PlaidItem.status != "disconnected").order_by(PlaidItem.id.asc())
    ).all()
    results: list[PlaidSyncItemResultOut] = []
    synced = failed = skipped = 0
    with PlaidClient(settings, credentials) as client:
        for item_id in item_ids:
            item = session.get_one(PlaidItem, item_id, populate_existing=True)
            if item.status == "login_required":
                results.append(sync_result(item, "skipped"))
                skipped += 1
                continue
            result = _sync_batch_item(session, settings, client, item, payload)
            if result.status == "skipped":  # disconnected since the batch started
                continue
            results.append(result)
            if result.status == "ok":
                synced += 1
            else:
                failed += 1
    return PlaidBatchSyncOut(
        synced_count=synced, failed_count=failed, skipped_count=skipped, results=results
    )


def _revoke_upstream(settings: Settings, item: PlaidItem, *, force: bool) -> None:
    """Call Plaid /item/remove; with force, local disconnect proceeds despite any failure."""
    try:
        credentials = load_credentials(settings)
        access_token = decrypt_access_token(settings, _ciphertext(item))
    except ServiceUnavailableError:
        if force:
            return
        raise
    try:
        with PlaidClient(settings, credentials) as client:
            client.post("/item/remove", {"access_token": access_token})
    except PlaidApiError:
        if not force:
            raise


def disconnect_item(
    session: Session, settings: Settings, item_id: int, payload: PlaidDisconnectIn
) -> PlaidItemOut:
    item = _load_item(session, item_id)
    to_archive: list[Account] = []
    if payload.archive_accounts:
        to_archive = [
            account for _, account in _linked_accounts(session, item) if account.status == "active"
        ]
        for account in to_archive:
            require_no_allocations(session, account.id)

    already_disconnected = item.status == "disconnected"
    if already_disconnected and not to_archive:
        return _item_out(session, item)
    if not already_disconnected:
        _revoke_upstream(settings, item, force=payload.force)

    with ledger_commit(
        session,
        actor="user",
        reason=payload.reason,
        metadata={"entity": "plaid_item", "plaid_item_id": item.id},
    ):
        # A sync may have written to the item and its accounts, or the user may have added an
        # allocation rule, while Plaid was being called.
        session.expire_all()
        now = utc_now_iso()
        was_connected = item.status != "disconnected"
        if was_connected:
            item.access_token_encrypted = None
            item.status = "disconnected"
            item.disconnected_at = now
            item.error_code = None
            item.error_message = None
            item.updated_at = now
        not_archived: ConflictError | None = None
        if payload.archive_accounts:
            active = [a for _, a in _linked_accounts(session, item) if a.status == "active"]
            try:
                for account in active:
                    require_no_allocations(session, account.id)
            except ConflictError as exc:
                if not was_connected:
                    raise
                # Plaid has already ended the connection, so that part must still be saved.
                not_archived = exc
            else:
                for account in active:
                    account.status = "archived"
                    account.archived_at = now
                    account.updated_at = now
    if not_archived is not None:
        raise ConflictError(
            f"Plaid item {item.id} was disconnected, but none of its accounts were archived. "
            f"{not_archived}, then disconnect with archive_accounts again."
        ) from not_archived
    return _item_out(session, item)
