"""Domain services for transactions, splits, transfers, tag links, listing, and bulk mutations."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    Select,
    SQLColumnExpression,
    and_,
    case,
    delete,
    exists,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, joinedload

from ..ledger import ledger_commit
from ..models import Account, Asset, Category, Tag, Transaction, TransactionTag
from ..money import (
    MAX_DECIMAL_TOTAL_DIGITS,
    amount_abs_sort_key,
    amount_sign,
    amount_to_scaled_int,
    canonicalize_amount,
    negate_amount,
    scaled_int_to_canonical_str,
)
from ..schemas import (
    AssetOut,
    AssetTotalsOut,
    BulkTransactionIn,
    BulkTransactionResultOut,
    CategoryOut,
    TagMatchMode,
    TagOut,
    TransactionCreateIn,
    TransactionListOut,
    TransactionOut,
    TransactionRestoreIn,
    TransactionSort,
    TransactionSplitOut,
    TransactionSplitsReplaceIn,
    TransactionStatus,
    TransactionTagsAddIn,
    TransactionUnsplitIn,
    TransactionUpdateIn,
    TransactionView,
    TransferCounterpartOut,
    TransferLinkIn,
    TransferStatusFilter,
)
from ..validation import (
    in_int64_range,
    normalize_iso_date,
    normalize_reason,
    utc_now_iso,
    validate_int64,
)
from .accounts import load_asset, to_asset_out
from .categories import to_category_out, to_tag_out
from .errors import ConflictError, DomainValidationError, NotFoundError
from .system import get_base_asset_id


def _load_account_or_404(session: Session, account_id: int) -> Account:
    if not in_int64_range(account_id):
        raise NotFoundError(f"Account {account_id} not found")
    account = session.get(Account, account_id)
    if account is None:
        raise NotFoundError(f"Account {account_id} not found")
    return account


def _require_active_account(account: Account) -> None:
    if account.status != "active":
        raise ConflictError(f"Account {account.id} is archived and cannot be modified")


def _load_tx_or_404(session: Session, transaction_id: int) -> Transaction:
    if not in_int64_range(transaction_id):
        raise NotFoundError(f"Transaction {transaction_id} not found")
    tx = session.get(Transaction, transaction_id)
    if tx is None:
        raise NotFoundError(f"Transaction {transaction_id} not found")
    return tx


def _load_category_with_group_or_404(session: Session, category_id: int) -> Category:
    if not in_int64_range(category_id):
        raise NotFoundError(f"Category {category_id} not found")
    cat = (
        session.scalars(
            select(Category)
            .where(Category.id == category_id)
            .options(joinedload(Category.group))
            .execution_options(populate_existing=True)
        )
        .unique()
        .one_or_none()
    )
    if cat is None:
        raise NotFoundError(f"Category {category_id} not found")
    return cat


def _require_active_category(category: Category) -> None:
    if category.status != "active":
        raise ConflictError(f"Category {category.id} is archived")
    if category.group.status != "active":
        raise ConflictError(f"Category group {category.group_id} is archived")


def _load_tags_map_or_404(session: Session, tag_ids: set[int]) -> dict[int, Tag]:
    if not tag_ids:
        return {}
    for tid in tag_ids:
        if not in_int64_range(tid):
            raise NotFoundError(f"Tag {tid} not found")
    rows = session.scalars(select(Tag).where(Tag.id.in_(tag_ids))).all()
    found = {tag.id: tag for tag in rows}
    for tid in sorted(tag_ids):
        if tid not in found:
            raise NotFoundError(f"Tag {tid} not found")
    return found


def _load_tx_tag_ids(session: Session, tx_ids: set[int]) -> dict[int, set[int]]:
    result: dict[int, set[int]] = {tid: set() for tid in tx_ids}
    if not tx_ids:
        return result
    rows = session.execute(
        select(TransactionTag.transaction_id, TransactionTag.tag_id).where(
            TransactionTag.transaction_id.in_(tx_ids)
        )
    ).all()
    for tx_id, tag_id in rows:
        result[int(tx_id)].add(int(tag_id))
    return result


def _is_unique_violation(exc: IntegrityError, fragment: str = "UNIQUE constraint failed") -> bool:
    return fragment in str(exc.orig)


def _load_categories_map_or_404(session: Session, category_ids: set[int]) -> dict[int, Category]:
    if not category_ids:
        return {}
    for cid in category_ids:
        if not in_int64_range(cid):
            raise NotFoundError(f"Category {cid} not found")
    rows = (
        session.scalars(
            select(Category)
            .where(Category.id.in_(category_ids))
            .options(joinedload(Category.group))
            .execution_options(populate_existing=True)
        )
        .unique()
        .all()
    )
    found = {cat.id: cat for cat in rows}
    for cid in sorted(category_ids):
        if cid not in found:
            raise NotFoundError(f"Category {cid} not found")
    return found


def _load_active_children_by_parent(
    session: Session, parent_ids: list[int]
) -> dict[int, list[Transaction]]:
    grouped: dict[int, list[Transaction]] = {pid: [] for pid in parent_ids}
    if not parent_ids:
        return grouped
    rows = session.scalars(
        select(Transaction)
        .where(
            Transaction.parent_transaction_id.in_(parent_ids),
            Transaction.deleted_at.is_(None),
        )
        .order_by(Transaction.id.asc())
    ).all()
    for child in rows:
        if child.parent_transaction_id is not None:
            grouped[child.parent_transaction_id].append(child)
    return grouped


def _batch_check_counterparts_active(
    session: Session, txs: list[Transaction]
) -> dict[int, Transaction]:
    cp_ids = {tx.transfer_transaction_id for tx in txs if tx.transfer_transaction_id is not None}
    if not cp_ids:
        return {}
    cp_rows = session.scalars(select(Transaction).where(Transaction.id.in_(cp_ids))).all()
    cp_by_id = {cp.id: cp for cp in cp_rows}
    acct_ids = {cp.account_id for cp in cp_rows}
    accts_by_id = (
        {
            acct.id: acct
            for acct in session.scalars(select(Account).where(Account.id.in_(acct_ids))).all()
        }
        if acct_ids
        else {}
    )
    result: dict[int, Transaction] = {}
    for tx in txs:
        if tx.transfer_transaction_id is None:
            continue
        cp = cp_by_id.get(tx.transfer_transaction_id)
        if cp is None:
            continue
        cp_acct = accts_by_id.get(cp.account_id)
        if cp_acct is not None and cp_acct.status != "active":
            raise ConflictError(
                f"Transfer counterpart account {cp_acct.id} is archived and cannot be modified"
            )
        result[tx.id] = cp
    return result


def _load_active_children(session: Session, parent_id: int) -> list[Transaction]:
    return _load_active_children_by_parent(session, [parent_id])[parent_id]


def _check_counterpart_account_active(session: Session, tx: Transaction) -> Transaction | None:
    return _batch_check_counterparts_active(session, [tx]).get(tx.id)


def _hydrate_transactions(
    session: Session, transactions: list[Transaction]
) -> list[TransactionOut]:
    if not transactions:
        return []

    active_parent_ids = [
        tx.id for tx in transactions if tx.is_split_parent and tx.deleted_at is None
    ]
    deleted_parent_ids = [
        tx.id for tx in transactions if tx.is_split_parent and tx.deleted_at is not None
    ]

    children_by_parent: dict[int, list[Transaction]] = defaultdict(list)
    if active_parent_ids:
        active_children = session.scalars(
            select(Transaction)
            .where(
                Transaction.parent_transaction_id.in_(active_parent_ids),
                Transaction.deleted_at.is_(None),
            )
            .order_by(Transaction.id.asc())
        ).all()
        for child in active_children:
            if child.parent_transaction_id is not None:
                children_by_parent[child.parent_transaction_id].append(child)

    if deleted_parent_ids:
        deleted_children = session.scalars(
            select(Transaction)
            .where(
                Transaction.parent_transaction_id.in_(deleted_parent_ids),
                Transaction.deleted_with_parent.is_(True),
            )
            .order_by(Transaction.id.asc())
        ).all()
        for child in deleted_children:
            if child.parent_transaction_id is not None:
                children_by_parent[child.parent_transaction_id].append(child)

    all_rows: list[Transaction] = list(transactions)
    for child_list in children_by_parent.values():
        all_rows.extend(child_list)

    all_row_ids = {row.id for row in all_rows}
    account_ids = {row.account_id for row in all_rows}
    asset_ids = {row.asset_id for row in all_rows}
    category_ids = {row.category_id for row in all_rows if row.category_id is not None}
    counterpart_ids = {
        row.transfer_transaction_id for row in all_rows if row.transfer_transaction_id is not None
    }

    counterparts_by_id: dict[int, Transaction] = {}
    if counterpart_ids:
        cp_rows = session.scalars(
            select(Transaction).where(Transaction.id.in_(counterpart_ids))
        ).all()
        for cp in cp_rows:
            counterparts_by_id[cp.id] = cp
            account_ids.add(cp.account_id)
            asset_ids.add(cp.asset_id)

    accounts_by_id: dict[int, Account] = {}
    if account_ids:
        acct_rows = session.scalars(select(Account).where(Account.id.in_(account_ids))).all()
        accounts_by_id = {acct.id: acct for acct in acct_rows}

    assets_by_id: dict[int, AssetOut] = {}
    if asset_ids:
        asset_rows = session.scalars(select(Asset).where(Asset.id.in_(asset_ids))).all()
        assets_by_id = {asset.id: to_asset_out(asset) for asset in asset_rows}

    categories_by_id: dict[int, CategoryOut] = {}
    if category_ids:
        cat_rows = (
            session.scalars(
                select(Category)
                .where(Category.id.in_(category_ids))
                .options(joinedload(Category.group))
            )
            .unique()
            .all()
        )
        categories_by_id = {cat.id: to_category_out(cat) for cat in cat_rows}

    tags_by_tx_id: dict[int, list[TagOut]] = defaultdict(list)
    if all_row_ids:
        tag_rows = session.execute(
            select(TransactionTag.transaction_id, Tag)
            .join(Tag, TransactionTag.tag_id == Tag.id)
            .where(TransactionTag.transaction_id.in_(all_row_ids))
            .order_by(func.lower(Tag.name).asc(), Tag.id.asc())
        ).all()
        for tx_id, tag in tag_rows:
            tags_by_tx_id[int(tx_id)].append(to_tag_out(tag))

    def _build_counterpart(cp_id: int | None) -> TransferCounterpartOut | None:
        if cp_id is None:
            return None
        cp = counterparts_by_id.get(cp_id)
        if cp is None:
            return None
        cp_acct = accounts_by_id[cp.account_id]
        return TransferCounterpartOut(
            transaction_id=cp.id,
            account_id=cp.account_id,
            account_name=cp_acct.name,
            asset_id=cp.asset_id,
            asset=assets_by_id[cp.asset_id],
            amount=cp.amount,
            date=cp.date,
        )

    def _build_split_out(row: Transaction) -> TransactionSplitOut:
        acct = accounts_by_id[row.account_id]
        cat_out = categories_by_id.get(row.category_id) if row.category_id is not None else None
        return TransactionSplitOut(
            id=row.id,
            account_id=row.account_id,
            account_name=acct.name,
            parent_transaction_id=row.parent_transaction_id,
            is_split_parent=row.is_split_parent,
            date=row.date,
            asset_id=row.asset_id,
            asset=assets_by_id[row.asset_id],
            amount=row.amount,
            payee=row.payee,
            note=row.note,
            category_id=row.category_id,
            category=cat_out,
            status=cast(TransactionStatus, row.status),
            reviewed=row.reviewed,
            is_transfer=row.is_transfer,
            transfer_transaction_id=row.transfer_transaction_id,
            transfer_counterpart=_build_counterpart(row.transfer_transaction_id),
            source=row.source,
            deleted_at=row.deleted_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
            tags=list(tags_by_tx_id.get(row.id, [])),
        )

    results: list[TransactionOut] = []
    for row in transactions:
        base = _build_split_out(row)
        split_items = (
            [_build_split_out(child) for child in children_by_parent.get(row.id, [])]
            if row.is_split_parent
            else []
        )
        results.append(TransactionOut(**base.model_dump(), splits=split_items))
    return results


def _build_transaction_out(session: Session, transaction_id: int) -> TransactionOut:
    tx = _load_tx_or_404(session, transaction_id)
    return _hydrate_transactions(session, [tx])[0]


def _validate_transfer_amounts(
    *,
    primary_asset_id: int,
    primary_amount: str,
    counterpart_asset_id: int,
    counterpart_amount: str | None,
) -> str:
    """Validate paired transfer amount rules and return canonical counterpart amount."""
    primary_sign = amount_sign(primary_amount)
    if primary_sign == 0:
        raise DomainValidationError("Transfer amounts must be non-zero")
    if counterpart_asset_id != primary_asset_id and counterpart_amount is None:
        raise DomainValidationError("counterpart_amount is required for cross-asset transfers")
    resolved_cp_amount = (
        counterpart_amount if counterpart_amount is not None else negate_amount(primary_amount)
    )
    cp_sign = amount_sign(resolved_cp_amount)
    if cp_sign == 0:
        raise DomainValidationError("Transfer amounts must be non-zero")
    if primary_sign * cp_sign >= 0:
        raise DomainValidationError("Transfer amounts must have strictly opposite signs")
    if counterpart_asset_id == primary_asset_id and resolved_cp_amount != negate_amount(
        primary_amount
    ):
        raise DomainValidationError("Same-asset paired transfer amounts must be exact opposites")
    return resolved_cp_amount


def create_transaction(
    session: Session, payload: TransactionCreateIn, *, actor: str = "user"
) -> TransactionOut:
    account = _load_account_or_404(session, payload.account_id)
    _require_active_account(account)

    if payload.transfer_account_id is not None:
        transfer_account = _load_account_or_404(session, payload.transfer_account_id)
        _require_active_account(transfer_account)

    if payload.asset_id is not None:
        primary_asset_id = load_asset(session, payload.asset_id).id
    else:
        primary_asset_id = get_base_asset_id(session, explicit_field="asset_id")
        load_asset(session, primary_asset_id)

    cp_asset_id: int | None = None
    cp_amount: str | None = None
    if payload.transfer_account_id is not None:
        if payload.counterpart_asset_id is not None:
            cp_asset_id = load_asset(session, payload.counterpart_asset_id).id
        else:
            cp_asset_id = primary_asset_id
        cp_amount = _validate_transfer_amounts(
            primary_asset_id=primary_asset_id,
            primary_amount=payload.amount,
            counterpart_asset_id=cp_asset_id,
            counterpart_amount=payload.counterpart_amount,
        )

    if payload.category_id is not None:
        category = _load_category_with_group_or_404(session, payload.category_id)
        _require_active_category(category)

    if payload.tag_ids:
        tags_map = _load_tags_map_or_404(session, set(payload.tag_ids))
        for tid in sorted(tags_map):
            if tags_map[tid].status != "active":
                raise ConflictError(f"Tag {tid} is archived")

    effective_is_transfer = bool(payload.is_transfer or payload.transfer_account_id is not None)
    now = utc_now_iso()

    with ledger_commit(
        session,
        actor=actor,
        reason=payload.reason,
        metadata={"entity": "transaction"},
    ):
        tx = Transaction(
            account_id=payload.account_id,
            parent_transaction_id=None,
            is_split_parent=False,
            date=payload.date,
            asset_id=primary_asset_id,
            amount=payload.amount,
            payee=payload.payee,
            note=payload.note,
            category_id=None if effective_is_transfer else payload.category_id,
            status=payload.status,
            reviewed=payload.reviewed,
            is_transfer=effective_is_transfer,
            transfer_transaction_id=None,
            source="manual",
            deleted_at=None,
            deleted_with_parent=False,
            created_at=now,
            updated_at=now,
        )
        session.add(tx)
        session.flush()

        if payload.transfer_account_id is not None:
            assert cp_asset_id is not None
            assert cp_amount is not None
            counterpart = Transaction(
                account_id=payload.transfer_account_id,
                parent_transaction_id=None,
                is_split_parent=False,
                date=payload.date,
                asset_id=cp_asset_id,
                amount=cp_amount,
                payee=payload.payee,
                note=payload.note,
                category_id=None,
                status=payload.status,
                reviewed=payload.reviewed,
                is_transfer=True,
                transfer_transaction_id=tx.id,
                source="manual",
                deleted_at=None,
                deleted_with_parent=False,
                created_at=now,
                updated_at=now,
            )
            session.add(counterpart)
            session.flush()
            tx.transfer_transaction_id = counterpart.id

        for tid in sorted(payload.tag_ids):
            session.add(TransactionTag(transaction_id=tx.id, tag_id=tid))

    return _build_transaction_out(session, tx.id)


def get_transaction(session: Session, transaction_id: int) -> TransactionOut:
    return _build_transaction_out(session, transaction_id)


def update_transaction(
    session: Session,
    transaction_id: int,
    payload: TransactionUpdateIn,
    *,
    actor: str = "user",
) -> TransactionOut:
    tx = _load_tx_or_404(session, transaction_id)
    if tx.deleted_at is not None:
        raise ConflictError(f"Transaction {transaction_id} is deleted and cannot be updated")

    current_account = _load_account_or_404(session, tx.account_id)
    _require_active_account(current_account)

    fields_set = payload.model_fields_set

    if tx.is_split_parent:
        if "tag_ids" in fields_set:
            raise DomainValidationError("Split parent transactions cannot have tags")
        if "category_id" in fields_set and payload.category_id is not None:
            raise DomainValidationError("Split parent transactions cannot have a category_id")
        if "is_transfer" in fields_set and payload.is_transfer is True:
            raise DomainValidationError("Split parent transactions cannot be transfers")
        if "amount" in fields_set and payload.amount != tx.amount:
            raise DomainValidationError(
                "Cannot change amount directly on a split parent; update splits instead"
            )

    next_account_id = (
        payload.account_id
        if "account_id" in fields_set and payload.account_id is not None
        else tx.account_id
    )
    next_date = payload.date if "date" in fields_set and payload.date is not None else tx.date
    next_asset_id = (
        payload.asset_id
        if "asset_id" in fields_set and payload.asset_id is not None
        else tx.asset_id
    )
    next_amount = (
        payload.amount if "amount" in fields_set and payload.amount is not None else tx.amount
    )
    next_payee = payload.payee if "payee" in fields_set else tx.payee
    next_note = payload.note if "note" in fields_set else tx.note
    next_status = (
        payload.status if "status" in fields_set and payload.status is not None else tx.status
    )
    next_reviewed = (
        payload.reviewed
        if "reviewed" in fields_set and payload.reviewed is not None
        else tx.reviewed
    )
    next_is_transfer = (
        payload.is_transfer
        if "is_transfer" in fields_set and payload.is_transfer is not None
        else tx.is_transfer
    )

    if tx.parent_transaction_id is not None and (
        next_account_id != tx.account_id
        or next_asset_id != tx.asset_id
        or next_date != tx.date
        or next_amount != tx.amount
        or next_status != tx.status
    ):
        raise DomainValidationError(
            "Cannot change account_id, asset_id, date, amount, or status on a split child"
        )

    if next_account_id != tx.account_id:
        target_account = _load_account_or_404(session, next_account_id)
        _require_active_account(target_account)

    if next_asset_id != tx.asset_id:
        load_asset(session, next_asset_id)

    if "category_id" in fields_set:
        if payload.category_id is not None and next_is_transfer:
            raise DomainValidationError("Transfers cannot have a category_id")
        next_category_id = payload.category_id
    elif next_is_transfer and not tx.is_transfer:
        next_category_id = None
    else:
        next_category_id = tx.category_id

    if next_category_id is not None and next_category_id != tx.category_id:
        category = _load_category_with_group_or_404(session, next_category_id)
        _require_active_category(category)

    if tx.transfer_transaction_id is not None:
        cp = session.get(Transaction, tx.transfer_transaction_id)
        if not next_is_transfer:
            raise ConflictError("Cannot clear is_transfer on a paired transfer; unlink first")
        if next_amount != tx.amount:
            raise ConflictError("Cannot change amount on a paired transfer; unlink first")
        if next_asset_id != tx.asset_id:
            raise ConflictError("Cannot change asset_id on a paired transfer; unlink first")
        if cp is not None and next_account_id == cp.account_id:
            raise ConflictError("Cannot move a paired transfer to its counterpart's account")

    active_children: list[Transaction] = []
    if tx.is_split_parent:
        active_children = _load_active_children(session, tx.id)
        if next_asset_id != tx.asset_id or next_account_id != tx.account_id:
            paired_cp_ids = {
                child.transfer_transaction_id
                for child in active_children
                if child.transfer_transaction_id is not None
            }
            if paired_cp_ids and next_asset_id != tx.asset_id:
                raise ConflictError(
                    "Cannot change asset_id of a split parent with a paired transfer child"
                )
            if paired_cp_ids and next_account_id != tx.account_id:
                cp_acct_ids = set(
                    session.scalars(
                        select(Transaction.account_id).where(Transaction.id.in_(paired_cp_ids))
                    ).all()
                )
                if next_account_id in cp_acct_ids:
                    raise ConflictError(
                        "Cannot move split parent to a paired child's counterpart account"
                    )

    added_tag_ids: set[int] = set()
    removed_tag_ids: set[int] = set()
    if "tag_ids" in fields_set and payload.tag_ids is not None:
        existing_tag_ids = _load_tx_tag_ids(session, {tx.id})[tx.id]
        requested_tag_ids = set(payload.tag_ids)
        added_tag_ids = requested_tag_ids - existing_tag_ids
        removed_tag_ids = existing_tag_ids - requested_tag_ids
        if added_tag_ids:
            added_tags = _load_tags_map_or_404(session, added_tag_ids)
            for tid in sorted(added_tags):
                if added_tags[tid].status != "active":
                    raise ConflictError(f"Tag {tid} is archived")

    tx_columns_changed = (
        next_account_id != tx.account_id
        or next_date != tx.date
        or next_asset_id != tx.asset_id
        or next_amount != tx.amount
        or next_payee != tx.payee
        or next_note != tx.note
        or next_category_id != tx.category_id
        or next_status != tx.status
        or next_reviewed != tx.reviewed
        or next_is_transfer != tx.is_transfer
    )
    tags_changed = bool(added_tag_ids or removed_tag_ids)
    if not tx_columns_changed and not tags_changed:
        return _build_transaction_out(session, tx.id)

    propagate_to_children = tx.is_split_parent and (
        next_account_id != tx.account_id
        or next_asset_id != tx.asset_id
        or next_date != tx.date
        or next_status != tx.status
    )

    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "transaction", "transaction_id": tx.id},
        ):
            now = utc_now_iso()
            if tx_columns_changed:
                tx.account_id = next_account_id
                tx.date = next_date
                tx.asset_id = next_asset_id
                tx.amount = next_amount
                tx.payee = next_payee
                tx.note = next_note
                tx.category_id = next_category_id
                tx.status = next_status
                tx.reviewed = next_reviewed
                tx.is_transfer = next_is_transfer
                tx.updated_at = now

            if propagate_to_children:
                for child in active_children:
                    child.account_id = next_account_id
                    child.asset_id = next_asset_id
                    child.date = next_date
                    child.status = next_status
                    child.updated_at = now

            if removed_tag_ids:
                session.execute(
                    delete(TransactionTag).where(
                        TransactionTag.transaction_id == tx.id,
                        TransactionTag.tag_id.in_(removed_tag_ids),
                    )
                )
            for tid in sorted(added_tag_ids):
                session.add(TransactionTag(transaction_id=tx.id, tag_id=tid))
    except IntegrityError as exc:
        if _is_unique_violation(exc, "transaction_tag"):
            raise ConflictError("Transaction tags were modified concurrently") from exc
        raise

    return _build_transaction_out(session, tx.id)


def soft_delete_transaction(
    session: Session,
    transaction_id: int,
    *,
    reason: str = "Delete transaction",
    actor: str = "user",
) -> None:
    try:
        clean_reason = normalize_reason(reason)
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc

    tx = _load_tx_or_404(session, transaction_id)
    if tx.parent_transaction_id is not None:
        raise ConflictError("Cannot directly delete a split child; update splits on parent")

    account = _load_account_or_404(session, tx.account_id)
    _require_active_account(account)

    if tx.deleted_at is not None:
        return

    active_children = _load_active_children(session, tx.id) if tx.is_split_parent else []
    counterparts = _batch_check_counterparts_active(session, [tx, *active_children])
    tx_counterpart = counterparts.get(tx.id)
    child_counterparts = counterparts

    with ledger_commit(
        session,
        actor=actor,
        reason=clean_reason,
        metadata={"entity": "transaction", "transaction_id": tx.id},
    ):
        now = utc_now_iso()
        if tx_counterpart is not None:
            tx.transfer_transaction_id = None
            tx_counterpart.transfer_transaction_id = None
            tx_counterpart.updated_at = now
        tx.deleted_at = now
        tx.updated_at = now

        for child in active_children:
            child_cp = child_counterparts.get(child.id)
            if child_cp is not None:
                child.transfer_transaction_id = None
                child_cp.transfer_transaction_id = None
                child_cp.updated_at = now
            child.deleted_at = now
            child.deleted_with_parent = True
            child.updated_at = now


def restore_transaction(
    session: Session,
    transaction_id: int,
    payload: TransactionRestoreIn | None = None,
    *,
    actor: str = "user",
) -> TransactionOut:
    body = payload if payload is not None else TransactionRestoreIn()
    tx = _load_tx_or_404(session, transaction_id)
    if tx.parent_transaction_id is not None:
        raise ConflictError("Cannot directly restore a split child; restore parent instead")

    account = _load_account_or_404(session, tx.account_id)
    _require_active_account(account)

    if tx.deleted_at is None:
        return _build_transaction_out(session, tx.id)

    children_to_restore: list[Transaction] = []
    if tx.is_split_parent:
        children_to_restore = list(
            session.scalars(
                select(Transaction)
                .where(
                    Transaction.parent_transaction_id == tx.id,
                    Transaction.deleted_with_parent.is_(True),
                )
                .order_by(Transaction.id.asc())
            ).all()
        )

    with ledger_commit(
        session,
        actor=actor,
        reason=body.reason,
        metadata={"entity": "transaction", "transaction_id": tx.id},
    ):
        now = utc_now_iso()
        tx.deleted_at = None
        tx.updated_at = now
        for child in children_to_restore:
            child.deleted_at = None
            child.deleted_with_parent = False
            child.updated_at = now

    return _build_transaction_out(session, tx.id)


def add_transaction_tags(
    session: Session,
    transaction_id: int,
    payload: TransactionTagsAddIn,
    *,
    actor: str = "user",
) -> TransactionOut:
    tx = _load_tx_or_404(session, transaction_id)
    if tx.is_split_parent:
        raise DomainValidationError("Split parent transactions cannot have tags")
    if tx.deleted_at is not None:
        raise ConflictError(f"Transaction {transaction_id} is deleted")
    account = _load_account_or_404(session, tx.account_id)
    _require_active_account(account)

    tags_map = _load_tags_map_or_404(session, set(payload.tag_ids))
    existing_tag_ids = _load_tx_tag_ids(session, {tx.id})[tx.id]
    to_add = [tid for tid in sorted(set(payload.tag_ids)) if tid not in existing_tag_ids]

    for tid in to_add:
        if tags_map[tid].status != "active":
            raise ConflictError(f"Tag {tid} is archived")

    if not to_add:
        return _build_transaction_out(session, tx.id)

    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "transaction_tag", "transaction_id": tx.id},
        ):
            for tid in to_add:
                session.add(TransactionTag(transaction_id=tx.id, tag_id=tid))
    except IntegrityError as exc:
        if _is_unique_violation(exc, "transaction_tag"):
            raise ConflictError("Transaction tags were modified concurrently") from exc
        raise

    return _build_transaction_out(session, tx.id)


def remove_transaction_tag(
    session: Session,
    transaction_id: int,
    tag_id: int,
    *,
    reason: str = "Remove transaction tag",
    actor: str = "user",
) -> TransactionOut:
    try:
        clean_reason = normalize_reason(reason)
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc

    tx = _load_tx_or_404(session, transaction_id)
    _load_tags_map_or_404(session, {tag_id})

    if tx.is_split_parent:
        raise DomainValidationError("Split parent transactions cannot have tags")
    if tx.deleted_at is not None:
        raise ConflictError(f"Transaction {transaction_id} is deleted")
    account = _load_account_or_404(session, tx.account_id)
    _require_active_account(account)

    existing_link = session.get(TransactionTag, (tx.id, tag_id))
    if existing_link is None:
        return _build_transaction_out(session, tx.id)

    with ledger_commit(
        session,
        actor=actor,
        reason=clean_reason,
        metadata={"entity": "transaction_tag", "transaction_id": tx.id, "tag_id": tag_id},
    ):
        session.delete(existing_link)

    return _build_transaction_out(session, tx.id)


@dataclass(frozen=True)
class _ResolvedSplitLine:
    id: int | None
    amount: str
    category_id: int | None
    payee: str | None
    note: str | None
    reviewed: bool
    is_transfer: bool
    tag_ids: set[int]


def replace_transaction_splits(
    session: Session,
    transaction_id: int,
    payload: TransactionSplitsReplaceIn,
    *,
    actor: str = "user",
) -> TransactionOut:
    parent = _load_tx_or_404(session, transaction_id)
    if parent.parent_transaction_id is not None:
        raise DomainValidationError("Cannot split a split child transaction")
    if parent.deleted_at is not None:
        raise ConflictError(f"Transaction {transaction_id} is deleted")

    account = _load_account_or_404(session, parent.account_id)
    _require_active_account(account)

    if parent.transfer_transaction_id is not None:
        raise ConflictError("Cannot split a paired transfer; unlink transfer first")

    total_split_scaled = sum(amount_to_scaled_int(line.amount) for line in payload.splits)
    if total_split_scaled != amount_to_scaled_int(parent.amount):
        total_split_str = scaled_int_to_canonical_str(total_split_scaled)
        raise DomainValidationError(
            f"Split amounts ({total_split_str}) must equal parent amount ({parent.amount})"
        )

    existing_children = _load_active_children(session, parent.id)
    existing_by_id = {child.id: child for child in existing_children}
    existing_tags_by_tx = _load_tx_tag_ids(session, {parent.id, *existing_by_id.keys()})
    parent_existing_tags = existing_tags_by_tx[parent.id]

    all_cat_ids = {line.category_id for line in payload.splits if line.category_id is not None}
    categories_by_id = _load_categories_map_or_404(session, all_cat_ids)

    all_tag_ids: set[int] = set()
    for line in payload.splits:
        all_tag_ids.update(line.tag_ids)
    tags_by_id = _load_tags_map_or_404(session, all_tag_ids)

    resolved_lines: list[_ResolvedSplitLine] = []
    kept_ids: set[int] = set()

    for line in payload.splits:
        if line.id is not None:
            if line.id not in existing_by_id:
                raise NotFoundError(
                    f"Active split child {line.id} not found for transaction {parent.id}"
                )
            kept_ids.add(line.id)
            existing = existing_by_id[line.id]
            if existing.transfer_transaction_id is not None:
                if line.amount != existing.amount:
                    raise ConflictError(
                        f"Cannot change amount on paired transfer split child {existing.id}"
                    )
                if not line.is_transfer:
                    raise ConflictError(
                        f"Cannot clear is_transfer on paired transfer split child {existing.id}"
                    )

            if line.category_id is not None and line.category_id != existing.category_id:
                _require_active_category(categories_by_id[line.category_id])

            existing_line_tags = existing_tags_by_tx[existing.id]
            for tid in sorted(set(line.tag_ids) - existing_line_tags):
                if tags_by_id[tid].status != "active":
                    raise ConflictError(f"Tag {tid} is archived")

            resolved_payee = line.payee if "payee" in line.model_fields_set else existing.payee
            resolved_reviewed = (
                line.reviewed
                if "reviewed" in line.model_fields_set and line.reviewed is not None
                else existing.reviewed
            )
            resolved_lines.append(
                _ResolvedSplitLine(
                    id=existing.id,
                    amount=line.amount,
                    category_id=line.category_id,
                    payee=resolved_payee,
                    note=line.note,
                    reviewed=resolved_reviewed,
                    is_transfer=line.is_transfer,
                    tag_ids=set(line.tag_ids),
                )
            )
        else:
            if line.category_id is not None:
                _require_active_category(categories_by_id[line.category_id])
            for tid in sorted(set(line.tag_ids)):
                if tags_by_id[tid].status != "active":
                    raise ConflictError(f"Tag {tid} is archived")

            resolved_payee = line.payee if "payee" in line.model_fields_set else parent.payee
            resolved_reviewed = (
                line.reviewed
                if "reviewed" in line.model_fields_set and line.reviewed is not None
                else parent.reviewed
            )
            resolved_lines.append(
                _ResolvedSplitLine(
                    id=None,
                    amount=line.amount,
                    category_id=line.category_id,
                    payee=resolved_payee,
                    note=line.note,
                    reviewed=resolved_reviewed,
                    is_transfer=line.is_transfer,
                    tag_ids=set(line.tag_ids),
                )
            )

    omitted_children = [c for c in existing_children if c.id not in kept_ids]
    omitted_counterparts = _batch_check_counterparts_active(session, omitted_children)

    parent_needs_update = (
        not parent.is_split_parent
        or parent.category_id is not None
        or parent.is_transfer
        or bool(parent_existing_tags)
    )
    any_child_change = bool(omitted_children) or any(rl.id is None for rl in resolved_lines)
    if not any_child_change:
        for rl in resolved_lines:
            assert rl.id is not None
            ex = existing_by_id[rl.id]
            if (
                ex.amount != rl.amount
                or ex.category_id != rl.category_id
                or ex.payee != rl.payee
                or ex.note != rl.note
                or ex.reviewed != rl.reviewed
                or ex.is_transfer != rl.is_transfer
                or existing_tags_by_tx[ex.id] != rl.tag_ids
            ):
                any_child_change = True
                break

    if not parent_needs_update and not any_child_change:
        return _build_transaction_out(session, parent.id)

    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "transaction", "transaction_id": parent.id},
        ):
            now = utc_now_iso()
            if parent_existing_tags:
                session.execute(
                    delete(TransactionTag).where(TransactionTag.transaction_id == parent.id)
                )
            if not parent.is_split_parent or parent.category_id is not None or parent.is_transfer:
                parent.is_split_parent = True
                parent.category_id = None
                parent.is_transfer = False
                parent.updated_at = now

            for child in omitted_children:
                cp = omitted_counterparts.get(child.id)
                if cp is not None:
                    child.transfer_transaction_id = None
                    cp.transfer_transaction_id = None
                    cp.updated_at = now
                child.deleted_at = now
                child.deleted_with_parent = False
                child.updated_at = now

            for rl in resolved_lines:
                if rl.id is not None:
                    child = existing_by_id[rl.id]
                    child_cols_changed = (
                        child.amount != rl.amount
                        or child.category_id != rl.category_id
                        or child.payee != rl.payee
                        or child.note != rl.note
                        or child.reviewed != rl.reviewed
                        or child.is_transfer != rl.is_transfer
                    )
                    if child_cols_changed:
                        child.amount = rl.amount
                        child.category_id = rl.category_id
                        child.payee = rl.payee
                        child.note = rl.note
                        child.reviewed = rl.reviewed
                        child.is_transfer = rl.is_transfer
                        child.updated_at = now

                    prev_tags = existing_tags_by_tx[child.id]
                    to_remove = prev_tags - rl.tag_ids
                    to_add = rl.tag_ids - prev_tags
                    if to_remove:
                        session.execute(
                            delete(TransactionTag).where(
                                TransactionTag.transaction_id == child.id,
                                TransactionTag.tag_id.in_(to_remove),
                            )
                        )
                    for tid in sorted(to_add):
                        session.add(TransactionTag(transaction_id=child.id, tag_id=tid))
                else:
                    new_child = Transaction(
                        account_id=parent.account_id,
                        parent_transaction_id=parent.id,
                        is_split_parent=False,
                        date=parent.date,
                        asset_id=parent.asset_id,
                        amount=rl.amount,
                        payee=rl.payee,
                        note=rl.note,
                        category_id=rl.category_id,
                        status=parent.status,
                        reviewed=rl.reviewed,
                        is_transfer=rl.is_transfer,
                        transfer_transaction_id=None,
                        source="manual",
                        deleted_at=None,
                        deleted_with_parent=False,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(new_child)
                    session.flush()
                    for tid in sorted(rl.tag_ids):
                        session.add(TransactionTag(transaction_id=new_child.id, tag_id=tid))
    except IntegrityError as exc:
        if _is_unique_violation(exc, "transaction_tag"):
            raise ConflictError("Transaction tags were modified concurrently") from exc
        raise

    return _build_transaction_out(session, parent.id)


def unsplit_transaction(
    session: Session,
    transaction_id: int,
    payload: TransactionUnsplitIn | None = None,
    *,
    actor: str = "user",
) -> TransactionOut:
    body = payload if payload is not None else TransactionUnsplitIn()
    parent = _load_tx_or_404(session, transaction_id)
    if not parent.is_split_parent:
        raise DomainValidationError(f"Transaction {transaction_id} is not a split parent")
    if parent.deleted_at is not None:
        raise ConflictError(f"Transaction {transaction_id} is deleted")

    account = _load_account_or_404(session, parent.account_id)
    _require_active_account(account)

    if body.category_id is not None:
        category = _load_category_with_group_or_404(session, body.category_id)
        _require_active_category(category)

    if body.tag_ids is not None and body.tag_ids:
        tags_map = _load_tags_map_or_404(session, set(body.tag_ids))
        for tid in sorted(tags_map):
            if tags_map[tid].status != "active":
                raise ConflictError(f"Tag {tid} is archived")

    active_children = _load_active_children(session, parent.id)
    child_counterparts = _batch_check_counterparts_active(session, active_children)

    with ledger_commit(
        session,
        actor=actor,
        reason=body.reason,
        metadata={"entity": "transaction", "transaction_id": parent.id},
    ):
        now = utc_now_iso()
        for child in active_children:
            cp = child_counterparts.get(child.id)
            if cp is not None:
                child.transfer_transaction_id = None
                cp.transfer_transaction_id = None
                cp.updated_at = now
            child.deleted_at = now
            child.deleted_with_parent = False
            child.updated_at = now

        parent.is_split_parent = False
        parent.category_id = body.category_id
        if "note" in body.model_fields_set:
            parent.note = body.note
        parent.updated_at = now

        if body.tag_ids is not None:
            for tid in sorted(body.tag_ids):
                session.add(TransactionTag(transaction_id=parent.id, tag_id=tid))

    return _build_transaction_out(session, parent.id)


def link_transfer(
    session: Session,
    transaction_id: int,
    payload: TransferLinkIn,
    *,
    actor: str = "user",
) -> TransactionOut:
    tx = _load_tx_or_404(session, transaction_id)
    cp = _load_tx_or_404(session, payload.counterpart_transaction_id)

    if tx.id == cp.id:
        raise DomainValidationError("Cannot link a transaction to itself")
    if tx.account_id == cp.account_id:
        raise DomainValidationError("Transfer counterpart must belong to a different account")
    if tx.is_split_parent or cp.is_split_parent:
        raise DomainValidationError("Split parent transactions cannot be linked as transfers")
    _validate_transfer_amounts(
        primary_asset_id=tx.asset_id,
        primary_amount=tx.amount,
        counterpart_asset_id=cp.asset_id,
        counterpart_amount=cp.amount,
    )

    if tx.deleted_at is not None or cp.deleted_at is not None:
        raise ConflictError("Cannot link a soft-deleted transaction")

    tx_account = _load_account_or_404(session, tx.account_id)
    cp_account = _load_account_or_404(session, cp.account_id)
    _require_active_account(tx_account)
    _require_active_account(cp_account)

    if tx.transfer_transaction_id == cp.id and cp.transfer_transaction_id == tx.id:
        return _build_transaction_out(session, tx.id)

    if tx.transfer_transaction_id is not None or cp.transfer_transaction_id is not None:
        raise ConflictError("One or both transactions are already paired to another transfer")

    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={
                "entity": "transaction",
                "transaction_id": tx.id,
                "counterpart_transaction_id": cp.id,
            },
        ):
            now = utc_now_iso()
            tx.is_transfer = True
            tx.category_id = None
            tx.transfer_transaction_id = cp.id
            tx.updated_at = now

            cp.is_transfer = True
            cp.category_id = None
            cp.transfer_transaction_id = tx.id
            cp.updated_at = now
    except IntegrityError as exc:
        if _is_unique_violation(exc, "transfer_transaction_id"):
            raise ConflictError(
                "One or both transactions are already paired to another transfer"
            ) from exc
        raise

    return _build_transaction_out(session, tx.id)


def unlink_transfer(
    session: Session,
    transaction_id: int,
    *,
    reason: str = "Unlink transfer",
    actor: str = "user",
) -> TransactionOut:
    try:
        clean_reason = normalize_reason(reason)
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc

    tx = _load_tx_or_404(session, transaction_id)
    if tx.is_split_parent:
        raise DomainValidationError("Split parent transactions cannot be transfers")
    if tx.deleted_at is not None:
        raise ConflictError(f"Transaction {transaction_id} is deleted")

    account = _load_account_or_404(session, tx.account_id)
    _require_active_account(account)

    if tx.transfer_transaction_id is None:
        return _build_transaction_out(session, tx.id)

    cp = _check_counterpart_account_active(session, tx)

    with ledger_commit(
        session,
        actor=actor,
        reason=clean_reason,
        metadata={"entity": "transaction", "transaction_id": tx.id},
    ):
        now = utc_now_iso()
        tx.transfer_transaction_id = None
        tx.updated_at = now
        if cp is not None:
            cp.transfer_transaction_id = None
            cp.updated_at = now

    return _build_transaction_out(session, tx.id)


def _matches_q(tx_cls: Any, q_needle: str) -> ColumnElement[bool]:
    return or_(
        func.lower(func.coalesce(tx_cls.payee, "")).contains(q_needle, autoescape=True),
        func.lower(func.coalesce(tx_cls.note, "")).contains(q_needle, autoescape=True),
    )


def _build_leaf_filter_clauses(
    tx_cls: Any,
    *,
    category_id: int | None,
    category_group_id: int | None,
    uncategorized: bool | None,
    valid_tag_ids: list[int],
    tag_match: TagMatchMode,
    transfer_status: TransferStatusFilter | None,
    include_excluded: bool,
) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = []
    if category_id is not None:
        clauses.append(tx_cls.category_id == category_id)
    if category_group_id is not None:
        cat_group_alias = aliased(Category)
        clauses.append(
            exists(
                select(1)
                .where(
                    cat_group_alias.id == tx_cls.category_id,
                    cat_group_alias.group_id == category_group_id,
                )
                .correlate(tx_cls)
            )
        )
    if uncategorized is True:
        clauses.append(
            and_(
                tx_cls.category_id.is_(None),
                tx_cls.is_transfer.is_(False),
                tx_cls.is_split_parent.is_(False),
            )
        )
    elif uncategorized is False:
        clauses.append(or_(tx_cls.category_id.is_not(None), tx_cls.is_transfer.is_(True)))

    if valid_tag_ids:
        if tag_match == "any":
            tt_alias = aliased(TransactionTag)
            clauses.append(
                exists(
                    select(1)
                    .where(
                        tt_alias.transaction_id == tx_cls.id,
                        tt_alias.tag_id.in_(valid_tag_ids),
                    )
                    .correlate(tx_cls)
                )
            )
        else:
            for tid in valid_tag_ids:
                tt_alias = aliased(TransactionTag)
                clauses.append(
                    exists(
                        select(1)
                        .where(
                            tt_alias.transaction_id == tx_cls.id,
                            tt_alias.tag_id == tid,
                        )
                        .correlate(tx_cls)
                    )
                )

    if transfer_status == "none":
        clauses.append(tx_cls.is_transfer.is_(False))
    elif transfer_status == "unlinked":
        clauses.append(and_(tx_cls.is_transfer.is_(True), tx_cls.transfer_transaction_id.is_(None)))
    elif transfer_status == "paired":
        clauses.append(
            and_(tx_cls.is_transfer.is_(True), tx_cls.transfer_transaction_id.is_not(None))
        )
    elif transfer_status == "any_transfer":
        clauses.append(tx_cls.is_transfer.is_(True))

    if not include_excluded:
        cat_excl_alias = aliased(Category)
        clauses.append(
            and_(
                tx_cls.is_transfer.is_(False),
                or_(
                    tx_cls.category_id.is_(None),
                    ~exists(
                        select(1)
                        .where(
                            cat_excl_alias.id == tx_cls.category_id,
                            cat_excl_alias.exclude_from_totals.is_(True),
                        )
                        .correlate(tx_cls)
                    ),
                ),
            )
        )

    return clauses


_ZERO_PAD_38 = "0" * MAX_DECIMAL_TOTAL_DIGITS


def _pos_abs_key_expr(col: SQLColumnExpression[str]) -> ColumnElement[str]:
    """Exact lexicographical sort/compare key for a non-negative canonical decimal column."""
    dot = func.instr(col, ".")
    zero_pad = literal(_ZERO_PAD_38)
    return case(
        (dot == 0, func.substr(zero_pad.concat(col), -MAX_DECIMAL_TOTAL_DIGITS).concat(".")),
        else_=func.substr(
            zero_pad.concat(func.substr(col, 1, dot - 1)), -MAX_DECIMAL_TOTAL_DIGITS
        ).concat(func.substr(col, dot)),
    )


def _neg_abs_key_expr(col: SQLColumnExpression[str]) -> ColumnElement[str]:
    """Exact lexicographical sort/compare key for |col| when col is a negative canonical decimal."""
    dot = func.instr(col, ".")
    zero_pad = literal(_ZERO_PAD_38)
    return case(
        (
            dot == 0,
            func.substr(zero_pad.concat(func.substr(col, 2)), -MAX_DECIMAL_TOTAL_DIGITS).concat(
                "."
            ),
        ),
        else_=func.substr(
            zero_pad.concat(func.substr(col, 2, dot - 2)), -MAX_DECIMAL_TOTAL_DIGITS
        ).concat(func.substr(col, dot)),
    )


def _amount_sign_expr(col: SQLColumnExpression[str]) -> ColumnElement[int]:
    return case(
        (func.substr(col, 1, 1) == "-", -1),
        (col == "0", 0),
        else_=1,
    )


def _amount_gte_clause(col: SQLColumnExpression[str], min_canonical: str) -> ColumnElement[bool]:
    sign = amount_sign(min_canonical)
    if sign == 0:
        return func.substr(col, 1, 1) != "-"
    min_key = amount_abs_sort_key(min_canonical)
    if sign > 0:
        return and_(func.substr(col, 1, 1) != "-", col != "0", _pos_abs_key_expr(col) >= min_key)
    return or_(func.substr(col, 1, 1) != "-", _neg_abs_key_expr(col) <= min_key)


def _amount_lte_clause(col: SQLColumnExpression[str], max_canonical: str) -> ColumnElement[bool]:
    sign = amount_sign(max_canonical)
    if sign == 0:
        return or_(func.substr(col, 1, 1) == "-", col == "0")
    max_key = amount_abs_sort_key(max_canonical)
    if sign > 0:
        return or_(func.substr(col, 1, 1) == "-", col == "0", _pos_abs_key_expr(col) <= max_key)
    return and_(func.substr(col, 1, 1) == "-", _neg_abs_key_expr(col) >= max_key)


def _order_by_for_sort(sort: TransactionSort) -> tuple[ColumnElement[Any], ...]:
    if sort == "date_asc":
        return (Transaction.date.asc(), Transaction.id.asc())
    if sort == "amount_desc":
        sign_expr = _amount_sign_expr(Transaction.amount)
        pos_key = case(
            (
                and_(func.substr(Transaction.amount, 1, 1) != "-", Transaction.amount != "0"),
                _pos_abs_key_expr(Transaction.amount),
            ),
            else_=None,
        )
        neg_key = case(
            (func.substr(Transaction.amount, 1, 1) == "-", _neg_abs_key_expr(Transaction.amount)),
            else_=None,
        )
        return (sign_expr.desc(), pos_key.desc(), neg_key.asc(), Transaction.id.desc())
    if sort == "amount_asc":
        sign_expr = _amount_sign_expr(Transaction.amount)
        neg_key = case(
            (func.substr(Transaction.amount, 1, 1) == "-", _neg_abs_key_expr(Transaction.amount)),
            else_=None,
        )
        pos_key = case(
            (
                and_(func.substr(Transaction.amount, 1, 1) != "-", Transaction.amount != "0"),
                _pos_abs_key_expr(Transaction.amount),
            ),
            else_=None,
        )
        return (sign_expr.asc(), neg_key.desc(), pos_key.asc(), Transaction.id.asc())
    return (Transaction.date.desc(), Transaction.id.desc())


def _compute_totals_by_asset(
    session: Session, stmt: Select[int, str, bool]
) -> list[AssetTotalsOut]:
    buckets: dict[int, list[int]] = {}
    for asset_id_raw, amount_raw, is_excluded in session.execute(stmt):
        asset_id = int(asset_id_raw)
        scaled = amount_to_scaled_int(str(amount_raw))
        bucket = buckets.get(asset_id)
        if bucket is None:
            bucket = [0, 0, 0, 0]
            buckets[asset_id] = bucket
        if is_excluded:
            bucket[3] += scaled
        else:
            bucket[0] += scaled
            if scaled > 0:
                bucket[1] += scaled
            elif scaled < 0:
                bucket[2] += scaled

    if not buckets:
        return []

    asset_ids = list(buckets)
    assets: list[Asset] = []
    for idx in range(0, len(asset_ids), 500):
        chunk = asset_ids[idx : idx + 500]
        assets.extend(session.scalars(select(Asset).where(Asset.id.in_(chunk))).all())
    assets.sort(key=lambda a: (a.name, a.id))

    return [
        AssetTotalsOut(
            asset_id=asset.id,
            asset=to_asset_out(asset),
            net=scaled_int_to_canonical_str(buckets[asset.id][0]),
            inflow=scaled_int_to_canonical_str(buckets[asset.id][1]),
            outflow=scaled_int_to_canonical_str(buckets[asset.id][2]),
            excluded_net=scaled_int_to_canonical_str(buckets[asset.id][3]),
        )
        for asset in assets
    ]


def list_transactions(
    session: Session,
    *,
    view: TransactionView = "leaf",
    account_id: int | None = None,
    category_id: int | None = None,
    category_group_id: int | None = None,
    uncategorized: bool | None = None,
    tag_id: list[int] | None = None,
    tag_match: TagMatchMode = "all",
    start_date: str | None = None,
    end_date: str | None = None,
    min_amount: str | None = None,
    max_amount: str | None = None,
    asset_id: int | None = None,
    status: TransactionStatus | None = None,
    reviewed: bool | None = None,
    is_split: bool | None = None,
    transfer_status: TransferStatusFilter | None = None,
    include_excluded: bool = True,
    include_deleted: bool = False,
    q: str | None = None,
    sort: TransactionSort = "date_desc",
    limit: int = 50,
    offset: int = 0,
) -> TransactionListOut:
    if limit < 1 or limit > 200:
        raise DomainValidationError("limit must be between 1 and 200")
    try:
        clean_offset = validate_int64(offset, field="offset")
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc
    if clean_offset < 0:
        raise DomainValidationError("offset must be >= 0")

    if uncategorized is True and (category_id is not None or category_group_id is not None):
        raise DomainValidationError(
            "uncategorized=true cannot be combined with category_id or category_group_id"
        )

    try:
        clean_start = (
            normalize_iso_date(start_date, field="start_date") if start_date is not None else None
        )
        clean_end = normalize_iso_date(end_date, field="end_date") if end_date is not None else None
        clean_min = (
            canonicalize_amount(min_amount, field="min_amount") if min_amount is not None else None
        )
        clean_max = (
            canonicalize_amount(max_amount, field="max_amount") if max_amount is not None else None
        )
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc

    if clean_start is not None and clean_end is not None and clean_start > clean_end:
        raise DomainValidationError("start_date must be less than or equal to end_date")
    if (
        clean_min is not None
        and clean_max is not None
        and amount_to_scaled_int(clean_min) > amount_to_scaled_int(clean_max)
    ):
        raise DomainValidationError("min_amount must be less than or equal to max_amount")

    empty_out = TransactionListOut(
        items=[],
        total_count=0,
        limit=limit,
        offset=clean_offset,
        totals_by_asset=[],
    )

    if account_id is not None and not in_int64_range(account_id):
        return empty_out
    if asset_id is not None and not in_int64_range(asset_id):
        return empty_out
    if category_id is not None and not in_int64_range(category_id):
        return empty_out
    if category_group_id is not None and not in_int64_range(category_group_id):
        return empty_out

    valid_tag_ids: list[int] = []
    if tag_id:
        deduped = list(dict.fromkeys(tag_id))
        if tag_match == "all":
            if any(not in_int64_range(tid) for tid in deduped):
                return empty_out
            valid_tag_ids = deduped
        else:
            valid_tag_ids = [tid for tid in deduped if in_int64_range(tid)]
            if not valid_tag_ids:
                return empty_out

    q_needle = q.strip().lower() if q is not None and q.strip() else None

    clauses: list[ColumnElement[bool]] = []
    if not include_deleted:
        clauses.append(Transaction.deleted_at.is_(None))
    if account_id is not None:
        clauses.append(Transaction.account_id == account_id)
    if clean_start is not None:
        clauses.append(Transaction.date >= clean_start)
    if clean_end is not None:
        clauses.append(Transaction.date <= clean_end)
    if clean_min is not None:
        clauses.append(_amount_gte_clause(Transaction.amount, clean_min))
    if clean_max is not None:
        clauses.append(_amount_lte_clause(Transaction.amount, clean_max))
    if asset_id is not None:
        clauses.append(Transaction.asset_id == asset_id)
    if status is not None:
        clauses.append(Transaction.status == status)
    if reviewed is not None:
        clauses.append(Transaction.reviewed.is_(reviewed))

    if view == "leaf":
        clauses.append(Transaction.is_split_parent.is_(False))
        if is_split is True:
            clauses.append(Transaction.parent_transaction_id.is_not(None))
        elif is_split is False:
            clauses.append(Transaction.parent_transaction_id.is_(None))

        clauses.extend(
            _build_leaf_filter_clauses(
                Transaction,
                category_id=category_id,
                category_group_id=category_group_id,
                uncategorized=uncategorized,
                valid_tag_ids=valid_tag_ids,
                tag_match=tag_match,
                transfer_status=transfer_status,
                include_excluded=include_excluded,
            )
        )
        if q_needle is not None:
            clauses.append(_matches_q(Transaction, q_needle))
    else:
        clauses.append(Transaction.parent_transaction_id.is_(None))
        if is_split is True:
            clauses.append(Transaction.is_split_parent.is_(True))
        elif is_split is False:
            clauses.append(Transaction.is_split_parent.is_(False))

        direct_leaf_clauses = _build_leaf_filter_clauses(
            Transaction,
            category_id=category_id,
            category_group_id=category_group_id,
            uncategorized=uncategorized,
            valid_tag_ids=valid_tag_ids,
            tag_match=tag_match,
            transfer_status=transfer_status,
            include_excluded=include_excluded,
        )
        if q_needle is not None:
            direct_leaf_clauses.append(_matches_q(Transaction, q_needle))

        if direct_leaf_clauses:
            child_alias = aliased(Transaction)
            relevant_child_cond = and_(
                child_alias.parent_transaction_id == Transaction.id,
                or_(
                    and_(Transaction.deleted_at.is_(None), child_alias.deleted_at.is_(None)),
                    and_(
                        Transaction.deleted_at.is_not(None),
                        child_alias.deleted_with_parent.is_(True),
                    ),
                ),
            )
            child_leaf_clauses = _build_leaf_filter_clauses(
                child_alias,
                category_id=category_id,
                category_group_id=category_group_id,
                uncategorized=uncategorized,
                valid_tag_ids=valid_tag_ids,
                tag_match=tag_match,
                transfer_status=transfer_status,
                include_excluded=include_excluded,
            )
            if q_needle is not None:
                child_leaf_clauses.append(
                    or_(_matches_q(Transaction, q_needle), _matches_q(child_alias, q_needle))
                )
            clauses.append(
                or_(
                    and_(Transaction.is_split_parent.is_(False), *direct_leaf_clauses),
                    and_(
                        Transaction.is_split_parent.is_(True),
                        exists(
                            select(1)
                            .where(relevant_child_cond, *child_leaf_clauses)
                            .correlate(Transaction)
                        ),
                    ),
                )
            )

    total_count = int(session.scalar(select(func.count(Transaction.id)).where(*clauses)) or 0)
    if total_count == 0:
        return empty_out

    if view == "leaf":
        leaf_cat = aliased(Category)
        is_excluded_expr = or_(
            Transaction.is_transfer.is_(True),
            func.coalesce(leaf_cat.exclude_from_totals, False).is_(True),
        )
        leaf_totals_stmt = (
            select(Transaction.asset_id, Transaction.amount, is_excluded_expr)
            .outerjoin(leaf_cat, Transaction.category_id == leaf_cat.id)
            .where(*clauses)
        )
        totals_by_asset = _compute_totals_by_asset(session, leaf_totals_stmt)
    else:
        regular_branch = select(
            Transaction.asset_id.label("asset_id"),
            Transaction.amount.label("amount"),
            Transaction.is_transfer.label("is_transfer"),
            Transaction.category_id.label("category_id"),
        ).where(*clauses, Transaction.is_split_parent.is_(False))

        matched_parents_sq = (
            select(
                Transaction.id.label("parent_id"),
                Transaction.deleted_at.label("parent_deleted_at"),
            )
            .where(*clauses, Transaction.is_split_parent.is_(True))
            .subquery("matched_parents")
        )
        child_tx = aliased(Transaction)
        child_branch = (
            select(
                child_tx.asset_id.label("asset_id"),
                child_tx.amount.label("amount"),
                child_tx.is_transfer.label("is_transfer"),
                child_tx.category_id.label("category_id"),
            )
            .select_from(matched_parents_sq)
            .join(child_tx, child_tx.parent_transaction_id == matched_parents_sq.c.parent_id)
            .where(
                or_(
                    and_(
                        matched_parents_sq.c.parent_deleted_at.is_(None),
                        child_tx.deleted_at.is_(None),
                    ),
                    and_(
                        matched_parents_sq.c.parent_deleted_at.is_not(None),
                        child_tx.deleted_with_parent.is_(True),
                    ),
                )
            )
        )

        top_leaves_sq = union_all(regular_branch, child_branch).subquery("top_leaves")
        leaf_cat = aliased(Category)
        is_excluded_expr = or_(
            top_leaves_sq.c.is_transfer.is_(True),
            func.coalesce(leaf_cat.exclude_from_totals, False).is_(True),
        )
        top_totals_stmt = (
            select(top_leaves_sq.c.asset_id, top_leaves_sq.c.amount, is_excluded_expr)
            .select_from(top_leaves_sq)
            .outerjoin(leaf_cat, top_leaves_sq.c.category_id == leaf_cat.id)
        )
        if not include_excluded:
            top_totals_stmt = top_totals_stmt.where(~is_excluded_expr)
        totals_by_asset = _compute_totals_by_asset(session, top_totals_stmt)

    if clean_offset >= total_count:
        items: list[TransactionOut] = []
    else:
        page_rows = list(
            session.scalars(
                select(Transaction)
                .where(*clauses)
                .order_by(*_order_by_for_sort(sort))
                .offset(clean_offset)
                .limit(limit)
            ).all()
        )
        items = _hydrate_transactions(session, page_rows)

    return TransactionListOut(
        items=items,
        total_count=total_count,
        limit=limit,
        offset=clean_offset,
        totals_by_asset=totals_by_asset,
    )


def bulk_mutate_transactions(
    session: Session,
    payload: BulkTransactionIn,
    *,
    actor: str = "user",
) -> BulkTransactionResultOut:
    for tid in payload.transaction_ids:
        if not in_int64_range(tid):
            raise NotFoundError(f"Transaction {tid} not found")

    rows = session.scalars(
        select(Transaction).where(Transaction.id.in_(payload.transaction_ids))
    ).all()
    tx_by_id = {tx.id: tx for tx in rows}
    for tid in payload.transaction_ids:
        if tid not in tx_by_id:
            raise NotFoundError(f"Transaction {tid} not found")

    ordered_targets = [tx_by_id[tid] for tid in payload.transaction_ids]

    target_category: Category | None = None
    tags_map: dict[int, Tag] = {}
    if payload.action == "set_category" and payload.category_id is not None:
        target_category = _load_category_with_group_or_404(session, payload.category_id)
    elif payload.action in ("add_tags", "remove_tags"):
        assert payload.tag_ids is not None
        tags_map = _load_tags_map_or_404(session, set(payload.tag_ids))

    account_ids = {tx.account_id for tx in ordered_targets}
    accounts_by_id = {
        acct.id: acct
        for acct in session.scalars(select(Account).where(Account.id.in_(account_ids))).all()
    }

    for tx in ordered_targets:
        acct = accounts_by_id[tx.account_id]
        _require_active_account(acct)

        if payload.action == "soft_delete":
            if tx.parent_transaction_id is not None:
                raise ConflictError(f"Cannot directly soft-delete split child transaction {tx.id}")
        else:
            if tx.deleted_at is not None:
                raise ConflictError(f"Transaction {tx.id} is deleted and cannot be modified")
            if payload.action == "set_category":
                if tx.is_split_parent or tx.is_transfer:
                    raise DomainValidationError(
                        f"Cannot set category on transfer or split parent transaction {tx.id}"
                    )
            elif payload.action in ("add_tags", "remove_tags"):
                if tx.is_split_parent:
                    raise DomainValidationError(
                        f"Cannot modify tags on split parent transaction {tx.id}"
                    )
            elif payload.action == "set_status" and tx.parent_transaction_id is not None:
                raise DomainValidationError(
                    f"Cannot directly set status on split child transaction {tx.id}"
                )

    children_by_parent: dict[int, list[Transaction]] = {}
    counterparts_to_unlink: dict[int, Transaction] = {}
    if payload.action == "set_status":
        split_parent_ids = [tx.id for tx in ordered_targets if tx.is_split_parent]
        children_by_parent = _load_active_children_by_parent(session, split_parent_ids)
    elif payload.action == "soft_delete":
        active_targets = [tx for tx in ordered_targets if tx.deleted_at is None]
        split_parent_ids = [tx.id for tx in active_targets if tx.is_split_parent]
        children_by_parent = _load_active_children_by_parent(session, split_parent_ids)
        txs_to_check: list[Transaction] = list(active_targets)
        for child_list in children_by_parent.values():
            txs_to_check.extend(child_list)
        counterparts_to_unlink = _batch_check_counterparts_active(session, txs_to_check)

    existing_tags_by_tx: dict[int, set[int]] = {}
    if payload.action in ("add_tags", "remove_tags"):
        existing_tags_by_tx = _load_tx_tag_ids(session, set(payload.transaction_ids))

    affected_targets: list[Transaction] = []
    tags_delta: dict[int, list[int]] = {}

    for tx in ordered_targets:
        if payload.action == "set_category":
            if tx.category_id != payload.category_id:
                affected_targets.append(tx)
        elif payload.action == "add_tags":
            assert payload.tag_ids is not None
            to_add = [
                tid for tid in sorted(set(payload.tag_ids)) if tid not in existing_tags_by_tx[tx.id]
            ]
            if to_add:
                affected_targets.append(tx)
                tags_delta[tx.id] = to_add
        elif payload.action == "remove_tags":
            assert payload.tag_ids is not None
            to_remove = [
                tid for tid in sorted(set(payload.tag_ids)) if tid in existing_tags_by_tx[tx.id]
            ]
            if to_remove:
                affected_targets.append(tx)
                tags_delta[tx.id] = to_remove
        elif payload.action == "set_reviewed":
            assert payload.reviewed is not None
            if tx.reviewed != payload.reviewed:
                affected_targets.append(tx)
        elif payload.action == "set_status":
            assert payload.status is not None
            if tx.status != payload.status:
                affected_targets.append(tx)
        elif payload.action == "soft_delete" and tx.deleted_at is None:
            affected_targets.append(tx)

    if not affected_targets:
        return BulkTransactionResultOut(commit_id=None, affected_count=0, transaction_ids=[])

    if payload.action == "set_category" and target_category is not None:
        _require_active_category(target_category)
    elif payload.action == "add_tags":
        newly_added_tag_ids = {tid for tids in tags_delta.values() for tid in tids}
        for tag_id in sorted(newly_added_tag_ids):
            if tags_map[tag_id].status != "active":
                raise ConflictError(f"Tag {tag_id} is archived")

    affected_ids = [tx.id for tx in affected_targets]
    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={
                "entity": "transaction",
                "bulk_action": payload.action,
                "count": len(affected_ids),
            },
        ) as commit_id:
            now = utc_now_iso()
            for tx in affected_targets:
                if payload.action == "set_category":
                    tx.category_id = payload.category_id
                    tx.updated_at = now
                elif payload.action == "add_tags":
                    for tid in tags_delta[tx.id]:
                        session.add(TransactionTag(transaction_id=tx.id, tag_id=tid))
                elif payload.action == "remove_tags":
                    session.execute(
                        delete(TransactionTag).where(
                            TransactionTag.transaction_id == tx.id,
                            TransactionTag.tag_id.in_(tags_delta[tx.id]),
                        )
                    )
                elif payload.action == "set_reviewed":
                    assert payload.reviewed is not None
                    tx.reviewed = payload.reviewed
                    tx.updated_at = now
                elif payload.action == "set_status":
                    assert payload.status is not None
                    tx.status = payload.status
                    tx.updated_at = now
                    if tx.is_split_parent:
                        for child in children_by_parent.get(tx.id, []):
                            child.status = payload.status
                            child.updated_at = now
                elif payload.action == "soft_delete":
                    if tx.transfer_transaction_id is not None:
                        cp = counterparts_to_unlink.get(tx.id)
                        tx.transfer_transaction_id = None
                        if cp is not None:
                            cp.transfer_transaction_id = None
                            cp.updated_at = now
                    tx.deleted_at = now
                    tx.updated_at = now
                    if tx.is_split_parent:
                        for child in children_by_parent.get(tx.id, []):
                            if child.transfer_transaction_id is not None:
                                child_cp = counterparts_to_unlink.get(child.id)
                                child.transfer_transaction_id = None
                                if child_cp is not None:
                                    child_cp.transfer_transaction_id = None
                                    child_cp.updated_at = now
                            child.deleted_at = now
                            child.deleted_with_parent = True
                            child.updated_at = now
    except IntegrityError as exc:
        if _is_unique_violation(exc, "transaction_tag"):
            raise ConflictError("Transaction tags were modified concurrently") from exc
        raise

    return BulkTransactionResultOut(
        commit_id=commit_id,
        affected_count=len(affected_ids),
        transaction_ids=affected_ids,
    )
