"""HTTP endpoints for categories, tags, transactions, splits, transfers, and history."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Query, Response, status

from ..schemas import (
    BulkTransactionIn,
    BulkTransactionResultOut,
    CategoryCreateIn,
    CategoryGroupCreateIn,
    CategoryGroupOut,
    CategoryGroupUpdateIn,
    CategoryOut,
    CategoryUpdateIn,
    TagCreateIn,
    TagMatchMode,
    TagOut,
    TagUpdateIn,
    TransactionCreateIn,
    TransactionHistoryEntryOut,
    TransactionListOut,
    TransactionOut,
    TransactionRestoreIn,
    TransactionSort,
    TransactionSplitsReplaceIn,
    TransactionStatus,
    TransactionTagsAddIn,
    TransactionUnsplitIn,
    TransactionUpdateIn,
    TransactionView,
    TransferLinkIn,
    TransferStatusFilter,
)
from ..services import categories as categories_service
from ..services import transaction_history as history_service
from ..services import transactions as transactions_service
from ..services.errors import DomainError
from .deps import DbSession, raise_http_for_domain_error

router = APIRouter()


# ---------------------------------------------------------------------------
# Category Groups
# ---------------------------------------------------------------------------


@router.get(
    "/category-groups",
    response_model=list[CategoryGroupOut],
    tags=["categories"],
)
def list_category_groups(
    db: DbSession,
    include_archived: Annotated[bool, Query()] = False,
) -> list[CategoryGroupOut]:
    return categories_service.list_category_groups(db, include_archived=include_archived)


@router.post(
    "/category-groups",
    response_model=CategoryGroupOut,
    status_code=status.HTTP_201_CREATED,
    tags=["categories"],
)
def create_category_group(body: CategoryGroupCreateIn, db: DbSession) -> CategoryGroupOut:
    try:
        return categories_service.create_category_group(db, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.get(
    "/category-groups/{group_id}",
    response_model=CategoryGroupOut,
    tags=["categories"],
)
def get_category_group(group_id: int, db: DbSession) -> CategoryGroupOut:
    try:
        return categories_service.get_category_group(db, group_id)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.patch(
    "/category-groups/{group_id}",
    response_model=CategoryGroupOut,
    tags=["categories"],
)
def update_category_group(
    group_id: int, body: CategoryGroupUpdateIn, db: DbSession
) -> CategoryGroupOut:
    try:
        return categories_service.update_category_group(db, group_id, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------


@router.get(
    "/categories",
    response_model=list[CategoryOut],
    tags=["categories"],
)
def list_categories(
    db: DbSession,
    include_archived: Annotated[bool, Query()] = False,
    group_id: Annotated[int | None, Query()] = None,
) -> list[CategoryOut]:
    return categories_service.list_categories(
        db, include_archived=include_archived, group_id=group_id
    )


@router.post(
    "/categories",
    response_model=CategoryOut,
    status_code=status.HTTP_201_CREATED,
    tags=["categories"],
)
def create_category(body: CategoryCreateIn, db: DbSession) -> CategoryOut:
    try:
        return categories_service.create_category(db, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.get(
    "/categories/{category_id}",
    response_model=CategoryOut,
    tags=["categories"],
)
def get_category(category_id: int, db: DbSession) -> CategoryOut:
    try:
        return categories_service.get_category(db, category_id)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.patch(
    "/categories/{category_id}",
    response_model=CategoryOut,
    tags=["categories"],
)
def update_category(category_id: int, body: CategoryUpdateIn, db: DbSession) -> CategoryOut:
    try:
        return categories_service.update_category(db, category_id, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------


@router.get("/tags", response_model=list[TagOut], tags=["tags"])
def list_tags(
    db: DbSession,
    include_archived: Annotated[bool, Query()] = False,
) -> list[TagOut]:
    return categories_service.list_tags(db, include_archived=include_archived)


@router.post(
    "/tags",
    response_model=TagOut,
    status_code=status.HTTP_201_CREATED,
    tags=["tags"],
)
def create_tag(body: TagCreateIn, db: DbSession) -> TagOut:
    try:
        return categories_service.create_tag(db, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.get("/tags/{tag_id}", response_model=TagOut, tags=["tags"])
def get_tag(tag_id: int, db: DbSession) -> TagOut:
    try:
        return categories_service.get_tag(db, tag_id)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.patch("/tags/{tag_id}", response_model=TagOut, tags=["tags"])
def update_tag(tag_id: int, body: TagUpdateIn, db: DbSession) -> TagOut:
    try:
        return categories_service.update_tag(db, tag_id, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------


@router.get("/transactions", response_model=TransactionListOut, tags=["transactions"])
def list_transactions(
    db: DbSession,
    view: Annotated[TransactionView, Query()] = "leaf",
    account_id: Annotated[int | None, Query()] = None,
    category_id: Annotated[int | None, Query()] = None,
    category_group_id: Annotated[int | None, Query()] = None,
    uncategorized: Annotated[bool | None, Query()] = None,
    tag_id: Annotated[list[int] | None, Query()] = None,
    tag_match: Annotated[TagMatchMode, Query()] = "all",
    start_date: Annotated[str | None, Query()] = None,
    end_date: Annotated[str | None, Query()] = None,
    min_amount_cents: Annotated[int | None, Query()] = None,
    max_amount_cents: Annotated[int | None, Query()] = None,
    currency: Annotated[str | None, Query()] = None,
    status_filter: Annotated[TransactionStatus | None, Query(alias="status")] = None,
    reviewed: Annotated[bool | None, Query()] = None,
    is_split: Annotated[bool | None, Query()] = None,
    transfer_status: Annotated[TransferStatusFilter | None, Query()] = None,
    include_excluded: Annotated[bool, Query()] = True,
    include_deleted: Annotated[bool, Query()] = False,
    q: Annotated[str | None, Query()] = None,
    sort: Annotated[TransactionSort, Query()] = "date_desc",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TransactionListOut:
    try:
        return transactions_service.list_transactions(
            db,
            view=view,
            account_id=account_id,
            category_id=category_id,
            category_group_id=category_group_id,
            uncategorized=uncategorized,
            tag_id=tag_id,
            tag_match=tag_match,
            start_date=start_date,
            end_date=end_date,
            min_amount_cents=min_amount_cents,
            max_amount_cents=max_amount_cents,
            currency=currency,
            status=status_filter,
            reviewed=reviewed,
            is_split=is_split,
            transfer_status=transfer_status,
            include_excluded=include_excluded,
            include_deleted=include_deleted,
            q=q,
            sort=sort,
            limit=limit,
            offset=offset,
        )
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.post(
    "/transactions",
    response_model=TransactionOut,
    status_code=status.HTTP_201_CREATED,
    tags=["transactions"],
)
def create_transaction(body: TransactionCreateIn, db: DbSession) -> TransactionOut:
    try:
        return transactions_service.create_transaction(db, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.post(
    "/transactions/bulk",
    response_model=BulkTransactionResultOut,
    tags=["transactions"],
)
def bulk_mutate_transactions(body: BulkTransactionIn, db: DbSession) -> BulkTransactionResultOut:
    try:
        return transactions_service.bulk_mutate_transactions(db, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.get(
    "/transactions/{transaction_id}",
    response_model=TransactionOut,
    tags=["transactions"],
)
def get_transaction(transaction_id: int, db: DbSession) -> TransactionOut:
    try:
        return transactions_service.get_transaction(db, transaction_id)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.patch(
    "/transactions/{transaction_id}",
    response_model=TransactionOut,
    tags=["transactions"],
)
def update_transaction(
    transaction_id: int, body: TransactionUpdateIn, db: DbSession
) -> TransactionOut:
    try:
        return transactions_service.update_transaction(db, transaction_id, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.delete(
    "/transactions/{transaction_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    tags=["transactions"],
)
def delete_transaction(
    transaction_id: int,
    db: DbSession,
    reason: Annotated[str, Query()] = "Delete transaction",
) -> Response:
    try:
        transactions_service.soft_delete_transaction(db, transaction_id, reason=reason)
    except DomainError as exc:
        raise_http_for_domain_error(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/transactions/{transaction_id}/restore",
    response_model=TransactionOut,
    tags=["transactions"],
)
def restore_transaction(
    transaction_id: int,
    db: DbSession,
    body: Annotated[TransactionRestoreIn | None, Body()] = None,
) -> TransactionOut:
    try:
        return transactions_service.restore_transaction(db, transaction_id, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.post(
    "/transactions/{transaction_id}/tags",
    response_model=TransactionOut,
    tags=["transactions"],
)
def add_transaction_tags(
    transaction_id: int, body: TransactionTagsAddIn, db: DbSession
) -> TransactionOut:
    try:
        return transactions_service.add_transaction_tags(db, transaction_id, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.delete(
    "/transactions/{transaction_id}/tags/{tag_id}",
    response_model=TransactionOut,
    tags=["transactions"],
)
def remove_transaction_tag(
    transaction_id: int,
    tag_id: int,
    db: DbSession,
    reason: Annotated[str, Query()] = "Remove transaction tag",
) -> TransactionOut:
    try:
        return transactions_service.remove_transaction_tag(
            db, transaction_id, tag_id, reason=reason
        )
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.put(
    "/transactions/{transaction_id}/splits",
    response_model=TransactionOut,
    tags=["transactions"],
)
def replace_transaction_splits(
    transaction_id: int, body: TransactionSplitsReplaceIn, db: DbSession
) -> TransactionOut:
    try:
        return transactions_service.replace_transaction_splits(db, transaction_id, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.post(
    "/transactions/{transaction_id}/unsplit",
    response_model=TransactionOut,
    tags=["transactions"],
)
def unsplit_transaction(
    transaction_id: int,
    db: DbSession,
    body: Annotated[TransactionUnsplitIn | None, Body()] = None,
) -> TransactionOut:
    try:
        return transactions_service.unsplit_transaction(db, transaction_id, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.post(
    "/transactions/{transaction_id}/transfer-link",
    response_model=TransactionOut,
    tags=["transactions"],
)
def link_transfer(transaction_id: int, body: TransferLinkIn, db: DbSession) -> TransactionOut:
    try:
        return transactions_service.link_transfer(db, transaction_id, body)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.delete(
    "/transactions/{transaction_id}/transfer-link",
    response_model=TransactionOut,
    tags=["transactions"],
)
def unlink_transfer(
    transaction_id: int,
    db: DbSession,
    reason: Annotated[str, Query()] = "Unlink transfer",
) -> TransactionOut:
    try:
        return transactions_service.unlink_transfer(db, transaction_id, reason=reason)
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.get(
    "/transactions/{transaction_id}/history",
    response_model=list[TransactionHistoryEntryOut],
    tags=["history"],
)
def get_transaction_history(
    transaction_id: int,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[TransactionHistoryEntryOut]:
    try:
        return history_service.get_transaction_history(db, transaction_id, limit=limit)
    except DomainError as exc:
        raise_http_for_domain_error(exc)
