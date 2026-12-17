"""Per-transaction audit history built from SQLite trigger-recorded ledger patches."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Literal, cast

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload

from ..ledger import LedgerCommit, LedgerPatch, compute_patch_diff
from ..models import Account, Asset, Category, CategoryGroup, Tag, Transaction
from ..schemas import (
    HistoryFieldChangeOut,
    TransactionFieldHistoryChangeOut,
    TransactionHistoryChangeOut,
    TransactionHistoryEntryOut,
    TransactionTagHistoryChangeOut,
)
from ..validation import in_int64_range
from .errors import DomainValidationError, NotFoundError

_OMITTED_TRANSACTION_FIELDS: frozenset[str] = frozenset(
    {"created_at", "updated_at", "deleted_with_parent"}
)
_BOOLEAN_TRANSACTION_FIELDS: frozenset[str] = frozenset(
    {"is_split_parent", "reviewed", "is_transfer"}
)


@dataclass(frozen=True)
class _ParsedTxChange:
    patch_id: int
    commit_id: int
    target_transaction_id: int
    is_split_child: bool
    op: Literal["insert", "update", "delete"]
    raw_fields: dict[str, dict[str, Any]]


@dataclass(frozen=True)
class _ParsedTagChange:
    patch_id: int
    commit_id: int
    target_transaction_id: int
    is_split_child: bool
    op: Literal["added", "removed"]
    tag_id: int


def _normalize_field_value(key: str, val: Any) -> Any:
    if key in _BOOLEAN_TRANSACTION_FIELDS and val is not None:
        return bool(val)
    return val


def _latest_patch_snapshots(
    session: Session, table_name: str, ids: set[int]
) -> dict[int, dict[str, Any]]:
    if not ids:
        return {}
    pks = [str(item_id) for item_id in ids]
    patches = session.scalars(
        select(LedgerPatch)
        .where(LedgerPatch.table_name == table_name, LedgerPatch.row_pk.in_(pks))
        .order_by(LedgerPatch.id.desc())
    ).all()
    snapshots: dict[int, dict[str, Any]] = {}
    for patch in patches:
        try:
            row_id = int(patch.row_pk)
        except ValueError:
            continue
        if row_id in snapshots:
            continue
        raw_json = patch.after_json or patch.before_json
        if raw_json:
            snapshots[row_id] = json.loads(raw_json)
    return snapshots


def _resolve_asset_names(session: Session, asset_ids: set[int]) -> dict[int, str]:
    if not asset_ids:
        return {}
    names: dict[int, str] = {}
    rows = session.execute(select(Asset.id, Asset.name).where(Asset.id.in_(asset_ids))).all()
    for asset_id, name in rows:
        names[int(asset_id)] = str(name)
    missing = asset_ids - set(names)
    if missing:
        snaps = _latest_patch_snapshots(session, "asset", missing)
        for asset_id, snap in snaps.items():
            raw_name = snap.get("name")
            if isinstance(raw_name, str):
                names[asset_id] = raw_name
    return names


def _resolve_account_names(session: Session, account_ids: set[int]) -> dict[int, str]:
    if not account_ids:
        return {}
    names: dict[int, str] = {}
    rows = session.execute(
        select(Account.id, Account.name).where(Account.id.in_(account_ids))
    ).all()
    for acct_id, name in rows:
        names[int(acct_id)] = str(name)
    missing = account_ids - set(names)
    if missing:
        snaps = _latest_patch_snapshots(session, "account", missing)
        for acct_id, snap in snaps.items():
            raw_name = snap.get("name")
            if isinstance(raw_name, str):
                names[acct_id] = raw_name
    return names


def _resolve_category_labels(session: Session, category_ids: set[int]) -> dict[int, str]:
    if not category_ids:
        return {}
    labels: dict[int, str] = {}
    rows = (
        session.scalars(
            select(Category)
            .where(Category.id.in_(category_ids))
            .options(joinedload(Category.group))
        )
        .unique()
        .all()
    )
    for cat in rows:
        labels[cat.id] = f"{cat.group.name} / {cat.name}"

    missing = category_ids - set(labels)
    if missing:
        cat_snaps = _latest_patch_snapshots(session, "category", missing)
        group_ids: set[int] = set()
        for snap in cat_snaps.values():
            gid = snap.get("group_id")
            if isinstance(gid, int):
                group_ids.add(gid)

        group_names: dict[int, str] = {}
        if group_ids:
            group_rows = session.execute(
                select(CategoryGroup.id, CategoryGroup.name).where(CategoryGroup.id.in_(group_ids))
            ).all()
            for gid, gname in group_rows:
                group_names[int(gid)] = str(gname)
            missing_groups = group_ids - set(group_names)
            if missing_groups:
                group_snaps = _latest_patch_snapshots(session, "category_group", missing_groups)
                for gid, gsnap in group_snaps.items():
                    gname_raw = gsnap.get("name")
                    if isinstance(gname_raw, str):
                        group_names[gid] = gname_raw

        for cat_id, snap in cat_snaps.items():
            cat_name = snap.get("name")
            gid = snap.get("group_id")
            if isinstance(cat_name, str) and isinstance(gid, int):
                gname = group_names.get(gid, f"Group #{gid}")
                labels[cat_id] = f"{gname} / {cat_name}"

    return labels


def _resolve_tag_names(session: Session, tag_ids: set[int]) -> dict[int, str]:
    if not tag_ids:
        return {}
    names: dict[int, str] = {}
    rows = session.execute(select(Tag.id, Tag.name).where(Tag.id.in_(tag_ids))).all()
    for tid, name in rows:
        names[int(tid)] = str(name)
    missing = tag_ids - set(names)
    if missing:
        snaps = _latest_patch_snapshots(session, "tag", missing)
        for tid, snap in snaps.items():
            raw_name = snap.get("name")
            if isinstance(raw_name, str):
                names[tid] = raw_name
    return names


def _resolve_transfer_account_ids(session: Session, transfer_tx_ids: set[int]) -> dict[int, int]:
    if not transfer_tx_ids:
        return {}
    acct_by_tx: dict[int, int] = {}
    rows = session.execute(
        select(Transaction.id, Transaction.account_id).where(Transaction.id.in_(transfer_tx_ids))
    ).all()
    for tx_id, acct_id in rows:
        acct_by_tx[int(tx_id)] = int(acct_id)
    missing = transfer_tx_ids - set(acct_by_tx)
    if missing:
        snaps = _latest_patch_snapshots(session, "transaction", missing)
        for tx_id, snap in snaps.items():
            raw_acct = snap.get("account_id")
            if isinstance(raw_acct, int):
                acct_by_tx[tx_id] = raw_acct
    return acct_by_tx


def get_transaction_history(
    session: Session,
    transaction_id: int,
    *,
    limit: int = 50,
) -> list[TransactionHistoryEntryOut]:
    if limit < 1 or limit > 200:
        raise DomainValidationError("limit must be between 1 and 200")
    if not in_int64_range(transaction_id):
        raise NotFoundError(f"Transaction {transaction_id} not found")

    tx_pk = str(transaction_id)
    tx_row = session.get(Transaction, transaction_id)
    root_patches = list(
        session.scalars(
            select(LedgerPatch)
            .where(LedgerPatch.table_name == "transaction", LedgerPatch.row_pk == tx_pk)
            .order_by(LedgerPatch.id.asc())
        ).all()
    )
    if tx_row is None and not root_patches:
        raise NotFoundError(f"Transaction {transaction_id} not found")

    current_child_ids = set(
        session.scalars(
            select(Transaction.id).where(Transaction.parent_transaction_id == transaction_id)
        ).all()
    )

    ever_was_split_parent = (tx_row is not None and tx_row.is_split_parent) or bool(
        current_child_ids
    )
    root_is_split_child = tx_row.parent_transaction_id is not None if tx_row is not None else False
    if not ever_was_split_parent or tx_row is None:
        for patch in reversed(root_patches):
            for raw_json in (patch.after_json, patch.before_json):
                if not raw_json:
                    continue
                snap = json.loads(raw_json)
                if snap.get("is_split_parent"):
                    ever_was_split_parent = True
                if tx_row is None and snap.get("parent_transaction_id") is not None:
                    root_is_split_child = True

    child_ids: set[int] = set(current_child_ids)
    if ever_was_split_parent:
        historical_child_pks = session.scalars(
            select(LedgerPatch.row_pk).where(
                LedgerPatch.table_name == "transaction",
                or_(
                    func.json_extract(LedgerPatch.before_json, "$.parent_transaction_id")
                    == transaction_id,
                    func.json_extract(LedgerPatch.after_json, "$.parent_transaction_id")
                    == transaction_id,
                ),
            )
        ).all()
        for pk in historical_child_pks:
            try:
                child_ids.add(int(pk))
            except ValueError:
                continue

    all_tx_ids: set[int] = {transaction_id} | child_ids
    sorted_tx_pks = sorted(str(tid) for tid in all_tx_ids)

    tx_patches: list[LedgerPatch] = list(root_patches)
    if child_ids:
        sorted_child_pks = sorted(str(cid) for cid in child_ids)
        for i in range(0, len(sorted_child_pks), 200):
            chunk = sorted_child_pks[i : i + 200]
            tx_patches.extend(
                session.scalars(
                    select(LedgerPatch).where(
                        LedgerPatch.table_name == "transaction",
                        LedgerPatch.row_pk.in_(chunk),
                    )
                ).all()
            )

    tag_patches: list[LedgerPatch] = []
    for i in range(0, len(sorted_tx_pks), 100):
        pk_chunk = sorted_tx_pks[i : i + 100]
        range_clause = or_(
            *(
                and_(LedgerPatch.row_pk >= f"{pk}:", LedgerPatch.row_pk < f"{pk};")
                for pk in pk_chunk
            )
        )
        tag_patches.extend(
            session.scalars(
                select(LedgerPatch).where(
                    LedgerPatch.table_name == "transaction_tag",
                    range_clause,
                )
            ).all()
        )

    parsed_by_commit: dict[int, list[_ParsedTxChange | _ParsedTagChange]] = defaultdict(list)

    for patch in tx_patches:
        target_tx_id = int(patch.row_pk)
        raw_diff = compute_patch_diff(patch.before_json, patch.after_json)
        filtered_diff = {k: v for k, v in raw_diff.items() if k not in _OMITTED_TRANSACTION_FIELDS}
        if not filtered_diff:
            continue
        is_child = (target_tx_id in child_ids) or (
            target_tx_id == transaction_id and root_is_split_child
        )
        parsed_by_commit[patch.commit_id].append(
            _ParsedTxChange(
                patch_id=patch.id,
                commit_id=patch.commit_id,
                target_transaction_id=target_tx_id,
                is_split_child=is_child,
                op=cast(Literal["insert", "update", "delete"], patch.op),
                raw_fields=filtered_diff,
            )
        )

    for patch in tag_patches:
        if patch.op == "insert":
            tag_op: Literal["added", "removed"] = "added"
        elif patch.op == "delete":
            tag_op = "removed"
        else:
            continue
        raw_json = patch.after_json or patch.before_json
        if not raw_json:
            continue
        snap = json.loads(raw_json)
        target_tx_id = int(snap["transaction_id"])
        if target_tx_id not in all_tx_ids:
            continue
        tag_id = int(snap["tag_id"])
        is_child = (target_tx_id in child_ids) or (
            target_tx_id == transaction_id and root_is_split_child
        )
        parsed_by_commit[patch.commit_id].append(
            _ParsedTagChange(
                patch_id=patch.id,
                commit_id=patch.commit_id,
                target_transaction_id=target_tx_id,
                is_split_child=is_child,
                op=tag_op,
                tag_id=tag_id,
            )
        )

    if not parsed_by_commit:
        return []

    selected_commit_ids = sorted(parsed_by_commit.keys(), reverse=True)[:limit]
    commits = session.scalars(
        select(LedgerCommit)
        .where(LedgerCommit.id.in_(selected_commit_ids))
        .order_by(LedgerCommit.id.desc())
    ).all()

    needed_account_ids: set[int] = set()
    needed_asset_ids: set[int] = set()
    needed_category_ids: set[int] = set()
    needed_transfer_tx_ids: set[int] = set()
    needed_tag_ids: set[int] = set()

    for cid in selected_commit_ids:
        for item in parsed_by_commit[cid]:
            if isinstance(item, _ParsedTagChange):
                needed_tag_ids.add(item.tag_id)
            else:
                for key, pair in item.raw_fields.items():
                    if key == "account_id":
                        for val in (pair["old"], pair["new"]):
                            if isinstance(val, int) and not isinstance(val, bool):
                                needed_account_ids.add(val)
                    elif key == "asset_id":
                        for val in (pair["old"], pair["new"]):
                            if isinstance(val, int) and not isinstance(val, bool):
                                needed_asset_ids.add(val)
                    elif key == "category_id":
                        for val in (pair["old"], pair["new"]):
                            if isinstance(val, int) and not isinstance(val, bool):
                                needed_category_ids.add(val)
                    elif key == "transfer_transaction_id":
                        for val in (pair["old"], pair["new"]):
                            if isinstance(val, int) and not isinstance(val, bool):
                                needed_transfer_tx_ids.add(val)

    transfer_acct_ids = _resolve_transfer_account_ids(session, needed_transfer_tx_ids)
    needed_account_ids.update(transfer_acct_ids.values())

    account_names = _resolve_account_names(session, needed_account_ids)
    asset_names = _resolve_asset_names(session, needed_asset_ids)
    category_labels = _resolve_category_labels(session, needed_category_ids)
    tag_names = _resolve_tag_names(session, needed_tag_ids)

    def _label_for(field_name: str, val: Any) -> str | None:
        if val is None or isinstance(val, bool) or not isinstance(val, int):
            return None
        if field_name == "account_id":
            return account_names.get(val, f"Account #{val}")
        if field_name == "asset_id":
            return asset_names.get(val, f"Asset #{val}")
        if field_name == "category_id":
            return category_labels.get(val, f"Category #{val}")
        if field_name == "transfer_transaction_id":
            acct_id = transfer_acct_ids.get(val)
            acct_name = (
                account_names.get(acct_id, f"Account #{acct_id}")
                if acct_id is not None
                else "Unknown Account"
            )
            return f"#{val} ({acct_name})"
        return None

    entries: list[TransactionHistoryEntryOut] = []
    for commit in commits:
        raw_items = sorted(parsed_by_commit[commit.id], key=lambda x: x.patch_id)
        changes: list[TransactionHistoryChangeOut] = []
        for item in raw_items:
            if isinstance(item, _ParsedTagChange):
                changes.append(
                    TransactionTagHistoryChangeOut(
                        kind="tag",
                        target_transaction_id=item.target_transaction_id,
                        is_split_child=item.is_split_child,
                        op=item.op,
                        tag_id=item.tag_id,
                        tag_name=tag_names.get(item.tag_id, f"Tag #{item.tag_id}"),
                    )
                )
            else:
                fields_out: dict[str, HistoryFieldChangeOut] = {}
                for key, pair in item.raw_fields.items():
                    old_val = _normalize_field_value(key, pair["old"])
                    new_val = _normalize_field_value(key, pair["new"])
                    fields_out[key] = HistoryFieldChangeOut(
                        old=old_val,
                        new=new_val,
                        old_label=_label_for(key, pair["old"]),
                        new_label=_label_for(key, pair["new"]),
                    )
                changes.append(
                    TransactionFieldHistoryChangeOut(
                        kind="transaction",
                        target_transaction_id=item.target_transaction_id,
                        is_split_child=item.is_split_child,
                        op=item.op,
                        fields=fields_out,
                    )
                )

        entries.append(
            TransactionHistoryEntryOut(
                commit_id=commit.id,
                parent_commit_id=commit.parent_id,
                created_at=commit.created_at,
                actor=commit.actor,
                reason=commit.reason,
                changes=changes,
            )
        )

    return entries
