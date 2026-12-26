"""The HTTP API. Each route hands over to app.services."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response, status

from ..schemas import (
    AccountCreateIn,
    AccountOut,
    AccountsOut,
    AccountUpdateIn,
    BookOut,
    BudgetOut,
    CategoriesOut,
    ChangesOut,
    Day,
    DaysOut,
    EntryDeleteIn,
    EntryOut,
    EntryUpdateIn,
    FlowOut,
    HealthOut,
    HistoryOut,
    HoldingUpdateIn,
    HoldingUpdateOut,
    LaterOut,
    MainAssetIn,
    RegisterOut,
    ReviewAllIn,
    TargetIn,
    TransactionCreateIn,
    TransactionOut,
    TransactionsOut,
    TransactionUpdateIn,
)
from ..services import (
    accounts,
    budget,
    changes,
    flow,
    history,
    later,
    overview,
    register,
    transaction_edits,
    transactions,
)
from .deps import AppSettings, OpenBooks

router = APIRouter(prefix="/api")

# An account's full name. It goes in the query because one written by hand may contain a slash.
AccountId = Annotated[str, Query(alias="id")]
Since = Annotated[Day, Query(alias="from")]
Until = Annotated[Day, Query(alias="to")]
OfAccount = Annotated[str | None, Query(description="The net worth if left out")]
Before = Annotated[str | None, Query(description="The `next` of the page before")]


@router.get("/health", tags=["system"])
def get_health(books: OpenBooks, settings: AppSettings) -> HealthOut:
    return HealthOut(status="ok", version=settings.app_version, hledger=books.hledger_version)


@router.get("/book", tags=["book"])
def get_book(books: OpenBooks) -> BookOut:
    return overview.read_book(books)


@router.put("/book/main", tags=["book"])
def put_main_asset(books: OpenBooks, body: MainAssetIn) -> BookOut:
    return accounts.choose_main_asset(books, body)


@router.get("/accounts", tags=["accounts"])
def list_accounts(books: OpenBooks) -> AccountsOut:
    return overview.read_overview(books).accounts


@router.post("/accounts", status_code=status.HTTP_201_CREATED, tags=["accounts"])
def create_account(books: OpenBooks, body: AccountCreateIn) -> AccountOut:
    return accounts.create_account(books, body)


@router.get("/account", tags=["accounts"])
def get_account(books: OpenBooks, account_id: AccountId) -> AccountOut:
    return overview.read_overview(books).account(account_id)


@router.patch("/account", tags=["accounts"])
def change_account(books: OpenBooks, account_id: AccountId, body: AccountUpdateIn) -> AccountOut:
    return accounts.change_account(books, account_id, body)


@router.post("/account/updates", status_code=status.HTTP_201_CREATED, tags=["accounts"])
def record_update(
    books: OpenBooks, account_id: AccountId, body: HoldingUpdateIn
) -> HoldingUpdateOut:
    return accounts.record_update(books, account_id, body)


@router.get("/account/register", tags=["accounts"])
def get_register(
    books: OpenBooks,
    account_id: AccountId,
    asset: str,
    before: Before = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> RegisterOut:
    return register.read_register(books, account_id, asset, before=before, limit=limit)


@router.get("/transactions", tags=["transactions"])
def list_transactions(
    books: OpenBooks,
    q: Annotated[str, Query(description="Words, and hledger's own terms")] = "",
    before: Before = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    counted: Annotated[bool, Query(description="Say what a figure counts of each")] = False,
) -> TransactionsOut:
    return transactions.read_transactions(books, q, before=before, limit=limit, counted=counted)


@router.post("/transactions", status_code=status.HTTP_201_CREATED, tags=["transactions"])
def add_transaction(books: OpenBooks, body: TransactionCreateIn) -> TransactionOut:
    return transaction_edits.add_transaction(books, body)


@router.post("/transactions/review", status_code=status.HTTP_204_NO_CONTENT, tags=["transactions"])
def review_all(books: OpenBooks, body: ReviewAllIn) -> Response:
    transaction_edits.review_all(books, q=body.q, version=body.version)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/transactions/{entry_id}", tags=["transactions"])
def change_transaction(
    books: OpenBooks, entry_id: str, body: TransactionUpdateIn
) -> TransactionOut:
    return transaction_edits.change_transaction(books, entry_id, body)


@router.get("/categories", tags=["transactions"])
def list_categories(books: OpenBooks) -> CategoriesOut:
    return transactions.read_categories(books)


@router.get("/budget", tags=["budget"])
def get_budget(
    books: OpenBooks,
    month: Annotated[
        str | None, Query(description="Such as 2026-12. This month if left out")
    ] = None,
) -> BudgetOut:
    return budget.read_budget(books, month)


@router.put("/budget/target", status_code=status.HTTP_204_NO_CONTENT, tags=["budget"])
def put_target(books: OpenBooks, body: TargetIn) -> Response:
    budget.set_target(books, body)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/flow", tags=["budget"])
def get_flow(books: OpenBooks, since: Since, until: Until) -> FlowOut:
    return flow.read_flow(books, since, until)


@router.get("/changes", tags=["changes"])
def get_changes(
    books: OpenBooks, since: Since, until: Until, account: OfAccount = None
) -> ChangesOut:
    return changes.read_changes(books, since, until, account)


@router.get("/changes/days", tags=["changes"])
def list_days(
    books: OpenBooks,
    until: Until,
    days: Annotated[int, Query(ge=1, le=370)] = 30,
    account: OfAccount = None,
) -> DaysOut:
    return changes.read_days(books, until, days, account)


@router.get("/changes/later", tags=["changes"])
def get_later(books: OpenBooks, day: Day) -> LaterOut | None:
    return later.read_later(books, day)


@router.get("/entries/{entry_id}", tags=["entries"])
def get_entry(books: OpenBooks, entry_id: str) -> EntryOut:
    return register.read_entry(books, entry_id)


@router.put("/entries/{entry_id}", tags=["entries"])
def replace_entry(books: OpenBooks, entry_id: str, body: EntryUpdateIn) -> EntryOut:
    return transaction_edits.replace_entry(books, entry_id, expected=body.expected, text=body.text)


@router.delete("/entries/{entry_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["entries"])
def delete_entry(books: OpenBooks, entry_id: str, body: EntryDeleteIn) -> Response:
    register.delete_entry(books, entry_id, expected=body.expected)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/history", tags=["history"])
def get_history(
    books: OpenBooks, before: Before = None, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> HistoryOut:
    return history.read_history(books, before=before, limit=limit)


@router.post("/history/{change_id}/undo", status_code=status.HTTP_204_NO_CONTENT, tags=["history"])
def undo_change(books: OpenBooks, change_id: str) -> Response:
    history.undo_change(books, change_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
