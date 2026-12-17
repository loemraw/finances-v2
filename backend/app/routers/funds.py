"""Funds and allocation rules."""

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter

from .. import schemas as s
from ..services import fund_evaluation, funds
from ..services.errors import DomainError
from .deps import DbSession, raise_http_for_domain_error

router = APIRouter(tags=["funds"])


@contextmanager
def _translate_errors() -> Iterator[None]:
    try:
        yield
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.get("/funds/evaluation")
def evaluate_funds(
    db: DbSession, as_of: str | None = None, quote_asset_id: int | None = None
) -> s.FundGraphEvaluationOut:
    with _translate_errors():
        return fund_evaluation.evaluate(db, as_of, quote_asset_id)


@router.get("/funds/settings/accounts")
def list_fund_accounts(db: DbSession) -> list[s.FundAccountSettingOut]:
    return funds.account_settings(db)


@router.put("/funds/settings/accounts/{account_id}")
def set_fund_account(
    account_id: int, body: s.FundAccountSettingIn, db: DbSession
) -> s.FundAccountSettingOut:
    with _translate_errors():
        return funds.set_inclusion(db, account_id, body)


@router.get("/allocation-edges")
def list_allocation_edges(
    db: DbSession,
    source_account_id: int | None = None,
    source_pool_id: int | None = None,
    target_pool_id: int | None = None,
    target_fund_id: int | None = None,
) -> list[s.AllocationEdgeOut]:
    return funds.list_edges(
        db,
        source_account_id=source_account_id,
        source_pool_id=source_pool_id,
        target_pool_id=target_pool_id,
        target_fund_id=target_fund_id,
    )


@router.put("/accounts/{account_id}/allocation-rules")
def replace_account_rules(
    account_id: int, body: s.AllocationRulesIn, db: DbSession
) -> list[s.AllocationEdgeOut]:
    with _translate_errors():
        return funds.replace_rules(db, body, account_id=account_id)


@router.put("/allocation-pools/{pool_id}/allocation-rules")
def replace_pool_rules(
    pool_id: int, body: s.AllocationRulesIn, db: DbSession
) -> list[s.AllocationEdgeOut]:
    with _translate_errors():
        return funds.replace_rules(db, body, pool_id=pool_id)


@router.get("/funds")
def list_funds(db: DbSession, include_archived: bool = False) -> list[s.FundOut]:
    return funds.list_funds(db, include_archived)


@router.post("/funds", status_code=201)
def create_fund(db: DbSession, body: s.AllocationNodeCreateIn) -> s.FundOut:
    with _translate_errors():
        return funds.save_fund(db, body)


@router.get("/funds/{fund_id}")
def get_fund(db: DbSession, fund_id: int) -> s.FundOut:
    with _translate_errors():
        return funds.get_fund(db, fund_id)


@router.patch("/funds/{fund_id}")
def update_fund(db: DbSession, fund_id: int, body: s.AllocationNodeUpdateIn) -> s.FundOut:
    with _translate_errors():
        return funds.save_fund(db, body, fund_id)


@router.get("/allocation-pools")
def list_pools(db: DbSession, include_archived: bool = False) -> list[s.AllocationPoolOut]:
    return funds.list_pools(db, include_archived)


@router.post("/allocation-pools", status_code=201)
def create_pool(db: DbSession, body: s.AllocationNodeCreateIn) -> s.AllocationPoolOut:
    with _translate_errors():
        return funds.save_pool(db, body)


@router.get("/allocation-pools/{pool_id}")
def get_pool(db: DbSession, pool_id: int) -> s.AllocationPoolOut:
    with _translate_errors():
        return funds.get_pool(db, pool_id)


@router.patch("/allocation-pools/{pool_id}")
def update_pool(db: DbSession, pool_id: int, body: s.AllocationNodeUpdateIn) -> s.AllocationPoolOut:
    with _translate_errors():
        return funds.save_pool(db, body, pool_id)
