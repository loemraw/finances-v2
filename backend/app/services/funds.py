"""Allocation graph editing and lifecycle constraints."""

from collections.abc import Iterable
from graphlib import CycleError, TopologicalSorter

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import schemas as s
from ..ledger import ledger_commit
from ..models import Account, AllocationEdge, AllocationPool, Fund, FundExcludedAccount
from ..validation import in_int64_range, utc_now_iso
from .accounts import load_asset, require_no_allocations
from .errors import ConflictError, DomainValidationError, NotFoundError


def load_node[T: (Account, Fund, AllocationPool)](
    db: Session,
    model: type[T],
    key: int,
    *,
    active: bool = False,
    refresh: bool = False,
) -> T:
    node = db.get(model, key, populate_existing=refresh) if in_int64_range(key) else None
    if node is None:
        raise NotFoundError(f"{model.__name__} {key} not found")
    if active and node.status != "active":
        raise ConflictError(f"{model.__name__} {key} is archived")
    return node


def _require_rule_source(
    db: Session,
    *,
    account_id: int | None,
    pool_id: int | None,
    refresh: bool = False,
) -> None:
    if account_id is not None:
        load_node(db, Account, account_id, active=True, refresh=refresh)
        if db.get(FundExcludedAccount, account_id, populate_existing=refresh) is not None:
            raise ConflictError("Account excluded from Funds")
    else:
        assert pool_id is not None
        load_node(db, AllocationPool, pool_id, active=True, refresh=refresh)


def list_nodes[T: (Fund, AllocationPool)](
    db: Session, model: type[T], include_archived: bool = False
) -> list[T]:
    stmt = select(model).order_by(model.sort_order, model.name, model.id)
    if not include_archived:
        stmt = stmt.where(model.status == "active")
    return list(db.scalars(stmt))


def save_node[T: (Fund, AllocationPool)](
    db: Session,
    model: type[T],
    body: s.AllocationNodeCreateIn | s.AllocationNodeUpdateIn,
    key: int | None = None,
) -> T:
    if isinstance(body, s.AllocationNodeUpdateIn):
        assert key is not None
        node = load_node(db, model, key)
        next_name = body.name if body.name is not None else node.name
        next_notes = body.notes if "notes" in body.model_fields_set else node.notes
        next_sort_order = body.sort_order if body.sort_order is not None else node.sort_order
        next_status = body.status if body.status is not None else node.status
        if (
            next_name == node.name
            and next_notes == node.notes
            and next_sort_order == node.sort_order
            and next_status == node.status
        ):
            return node
    with ledger_commit(
        db, actor="user", reason=body.reason, metadata={"entity": model.__tablename__, "id": key}
    ):
        now = utc_now_iso()
        if isinstance(body, s.AllocationNodeCreateIn):
            node = model(
                name=body.name,
                notes=body.notes,
                sort_order=body.sort_order,
                created_at=now,
                updated_at=now,
            )
        else:
            assert key is not None
            node = load_node(db, model, key, refresh=True)
        if body.name is not None:
            # SQLite lower() only folds ASCII. The ledger transaction serializes writers.
            names = select(model.name)
            if key is not None:
                names = names.where(model.id != key)
            folded = body.name.casefold()
            if any(name.casefold() == folded for name in db.scalars(names)):
                raise ConflictError(f"{model.__name__} name already exists")
        if isinstance(body, s.AllocationNodeCreateIn):
            db.add(node)
        else:
            if body.status == "archived":
                linked = (
                    AllocationEdge.target_fund_id == key
                    if model is Fund
                    else (AllocationEdge.source_pool_id == key)
                    | (AllocationEdge.target_pool_id == key)
                )
                if db.scalar(select(AllocationEdge.id).where(linked).limit(1)) is not None:
                    raise ConflictError("Remove allocation edges before archiving")
            if body.status is not None and node.status != body.status:
                node.status = body.status
                node.archived_at = now if body.status == "archived" else None
            if body.name is not None:
                node.name = body.name
            if "notes" in body.model_fields_set:
                node.notes = body.notes
            if body.sort_order is not None:
                node.sort_order = body.sort_order
            node.updated_at = now
    return node


def account_settings(db: Session) -> list[s.FundAccountSettingOut]:
    stmt = (
        select(Account.id, Account.name, FundExcludedAccount.account_id)
        .outerjoin(FundExcludedAccount)
        .where(Account.status == "active")
        .order_by(Account.name, Account.id)
    )
    return [
        s.FundAccountSettingOut(account_id=key, account_name=name, included=excluded is None)
        for key, name, excluded in db.execute(stmt)
    ]


def set_inclusion(db: Session, key: int, body: s.FundAccountSettingIn) -> s.FundAccountSettingOut:
    account = load_node(db, Account, key, active=True)
    exclusion = db.get(FundExcludedAccount, key)
    if (exclusion is None) == body.included:
        return s.FundAccountSettingOut(
            account_id=key, account_name=account.name, included=body.included
        )
    with ledger_commit(
        db,
        actor="user",
        reason=body.reason,
        metadata={"entity": "fund_excluded_account", "account_id": key},
    ):
        account = load_node(db, Account, key, active=True, refresh=True)
        exclusion = db.get(FundExcludedAccount, key, populate_existing=True)
        if not body.included:
            require_no_allocations(db, key)
            if exclusion is None:
                db.add(FundExcludedAccount(account_id=key, created_at=utc_now_iso()))
        elif exclusion is not None:
            db.delete(exclusion)
    return s.FundAccountSettingOut(
        account_id=key, account_name=account.name, included=body.included
    )


def list_edges(db: Session, **filters: int | None) -> list[s.AllocationEdgeOut]:
    criteria = {k: v for k, v in filters.items() if v is not None}
    if not all(in_int64_range(v) for v in criteria.values()):
        return []
    stmt = select(AllocationEdge).filter_by(**criteria).order_by(AllocationEdge.id)
    return [s.AllocationEdgeOut.model_validate(edge) for edge in db.scalars(stmt)]


def pool_order(pool_ids: Iterable[int], edges: Iterable[AllocationEdge]) -> list[int]:
    graph: TopologicalSorter[int] = TopologicalSorter()
    for key in pool_ids:
        graph.add(key)
    for edge in edges:
        if edge.source_pool_id is not None and edge.target_pool_id is not None:
            graph.add(edge.target_pool_id, edge.source_pool_id)
    try:
        return list(graph.static_order())
    except CycleError as exc:
        raise DomainValidationError("Allocation rules must be acyclic") from exc


def replace_rules(
    db: Session,
    body: s.AllocationRulesIn,
    *,
    account_id: int | None = None,
    pool_id: int | None = None,
) -> list[s.AllocationEdgeOut]:
    source = {"source_account_id": account_id, "source_pool_id": pool_id}
    if not body.rules:
        _require_rule_source(db, account_id=account_id, pool_id=pool_id)
        if db.scalar(select(AllocationEdge.id).filter_by(**source).limit(1)) is None:
            return []
    with ledger_commit(
        db, actor="user", reason=body.reason, metadata={"entity": "allocation_edge", **source}
    ):
        _require_rule_source(db, account_id=account_id, pool_id=pool_id, refresh=True)
        now = utc_now_iso()
        edges = []
        priority = 0
        for rule in body.rules:
            if rule.asset_id is not None:
                load_asset(
                    db,
                    rule.asset_id,
                    allow_unknown=False,
                    unknown_error=(
                        "Allocation rules cannot target the system unknown placeholder asset"
                    ),
                )
            if rule.target_pool_id is not None:
                load_node(db, AllocationPool, rule.target_pool_id, active=True)
            if rule.target_fund_id is not None:
                load_node(db, Fund, rule.target_fund_id, active=True)
            if rule.rule_kind == "fixed":
                priority += 1
            edges.append(
                AllocationEdge(
                    **source,
                    **rule.model_dump(),
                    priority=priority if rule.rule_kind == "fixed" else None,
                    created_at=now,
                    updated_at=now,
                )
            )
        db.execute(delete(AllocationEdge).filter_by(**source))
        if pool_id is not None:
            pool_order(
                [],
                [
                    *db.scalars(
                        select(AllocationEdge).where(AllocationEdge.source_pool_id.is_not(None))
                    ),
                    *edges,
                ],
            )
        db.add_all(edges)
    return [s.AllocationEdgeOut.model_validate(edge) for edge in edges]


def list_funds(db: Session, include_archived: bool) -> list[s.FundOut]:
    return [s.FundOut.model_validate(n) for n in list_nodes(db, Fund, include_archived)]


def get_fund(db: Session, key: int) -> s.FundOut:
    return s.FundOut.model_validate(load_node(db, Fund, key))


def save_fund(
    db: Session, body: s.AllocationNodeCreateIn | s.AllocationNodeUpdateIn, key: int | None = None
) -> s.FundOut:
    return s.FundOut.model_validate(save_node(db, Fund, body, key))


def list_pools(db: Session, include_archived: bool) -> list[s.AllocationPoolOut]:
    return [
        s.AllocationPoolOut.model_validate(n)
        for n in list_nodes(db, AllocationPool, include_archived)
    ]


def get_pool(db: Session, key: int) -> s.AllocationPoolOut:
    return s.AllocationPoolOut.model_validate(load_node(db, AllocationPool, key))


def save_pool(
    db: Session, body: s.AllocationNodeCreateIn | s.AllocationNodeUpdateIn, key: int | None = None
) -> s.AllocationPoolOut:
    return s.AllocationPoolOut.model_validate(save_node(db, AllocationPool, body, key))
