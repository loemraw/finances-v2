"""The HTTP API. Each route hands over to app.services."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response, status

from ..schemas import (
    AccountCreateIn,
    AccountOut,
    AccountsOut,
    AccountUpdateIn,
    AlertsOut,
    BankAccountsIn,
    BookOut,
    BudgetOut,
    CategoriesOut,
    ChangesOut,
    ConnectionOut,
    ConnectionsOut,
    Day,
    DaysOut,
    DisconnectedOut,
    EntryDeleteIn,
    EntryOut,
    EntryReadIn,
    EntryUpdateIn,
    FlowOut,
    HalvesOut,
    HealthOut,
    HistoryOut,
    HoldingUpdateIn,
    HoldingUpdateOut,
    JoinIn,
    LaterOut,
    LinkIn,
    LinkOut,
    LinksFinishedOut,
    MainAssetIn,
    OwedIn,
    PayeesOut,
    ReadingOut,
    RegisterOut,
    ReviewAllIn,
    SyncOut,
    TargetIn,
    TokenIn,
    TransactionCreateIn,
    TransactionOut,
    TransactionsOut,
    TransactionUpdateIn,
)
from ..services import (
    accounts,
    bank_moves,
    budget,
    changes,
    flow,
    history,
    joining,
    later,
    overview,
    register,
    transaction_edits,
    transactions,
)
from .deps import AppSettings, OpenBooks, OurBanks

router = APIRouter(prefix="/api")

# An account's full name. It goes in the query because one written by hand may contain a slash.
AccountId = Annotated[str, Query(alias="id")]
Since = Annotated[Day, Query(alias="from")]
Until = Annotated[Day, Query(alias="to")]
OfAccount = Annotated[str | None, Query(description="The net worth if left out")]
Counted = Annotated[
    bool, Query(description="Go by the day of each part, as a figure does, and say what it counts")
]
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
def list_accounts(books: OpenBooks, banks: OurBanks) -> AccountsOut:
    return overview.read_overview(books, banks.said()).accounts


@router.post("/accounts", status_code=status.HTTP_201_CREATED, tags=["accounts"])
def create_account(books: OpenBooks, banks: OurBanks, body: AccountCreateIn) -> AccountOut:
    return accounts.create_account(books, body, banks.said())


@router.get("/account", tags=["accounts"])
def get_account(books: OpenBooks, banks: OurBanks, account_id: AccountId) -> AccountOut:
    return overview.read_overview(books, banks.said()).account(account_id)


@router.patch("/account", tags=["accounts"])
def change_account(
    books: OpenBooks, banks: OurBanks, account_id: AccountId, body: AccountUpdateIn
) -> AccountOut:
    return accounts.change_account(books, account_id, body, banks.said())


@router.post("/account/updates", status_code=status.HTTP_201_CREATED, tags=["accounts"])
def record_update(
    books: OpenBooks, banks: OurBanks, account_id: AccountId, body: HoldingUpdateIn
) -> HoldingUpdateOut:
    return accounts.record_update(books, account_id, body, banks.said())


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
    counted: Counted = False,
) -> TransactionsOut:
    return transactions.read_transactions(books, q, before=before, limit=limit, counted=counted)


@router.post("/transactions", status_code=status.HTTP_201_CREATED, tags=["transactions"])
def add_transaction(books: OpenBooks, body: TransactionCreateIn) -> TransactionOut:
    return transaction_edits.add_transaction(books, body)


@router.post("/transactions/review", status_code=status.HTTP_204_NO_CONTENT, tags=["transactions"])
def review_all(books: OpenBooks, body: ReviewAllIn, counted: Counted = False) -> Response:
    transaction_edits.review_all(books, q=body.q, version=body.version, counted=counted)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/transactions/{entry_id}", tags=["transactions"])
def change_transaction(
    books: OpenBooks, entry_id: str, body: TransactionUpdateIn
) -> TransactionOut:
    return transaction_edits.change_transaction(books, entry_id, body)


@router.post(
    "/transactions/{entry_id}/apart",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["transactions"],
)
def take_apart(books: OpenBooks, entry_id: str) -> Response:
    bank_moves.take_apart(books, entry_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/transactions/{entry_id}/halves", tags=["transactions"])
def list_halves(books: OpenBooks, entry_id: str) -> HalvesOut:
    """What could be its other half, if it's half of a move."""
    return joining.read_halves(books, entry_id)


@router.post("/transactions/{entry_id}/join", tags=["transactions"])
def join_halves(books: OpenBooks, entry_id: str, body: JoinIn) -> TransactionOut:
    return joining.join(books, entry_id, body)


@router.get("/categories", tags=["transactions"])
def list_categories(books: OpenBooks) -> CategoriesOut:
    return transactions.read_categories(books)


@router.get("/payees", tags=["transactions"])
def list_payees(books: OpenBooks) -> PayeesOut:
    return transactions.read_payees(books)


@router.post("/entries/read", tags=["entries"])
def read_unsaved_entry(books: OpenBooks, body: EntryReadIn) -> ReadingOut:
    """How hledger reads a text that isn't saved. This changes nothing."""
    return transactions.read_unsaved(books, body.text, body.id)


@router.get("/budget", tags=["budget"])
def get_budget(
    books: OpenBooks,
    month: Annotated[
        str | None, Query(description="Such as 2026-12. This month if left out")
    ] = None,
) -> BudgetOut:
    return budget.read_budget(books, month)


@router.put("/budget/target", status_code=status.HTTP_204_NO_CONTENT, tags=["budget"])
def put_target(books: OpenBooks, body: TargetIn, spending: bool = False) -> Response:
    budget.set_target(books, body, spending=spending)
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
    return transaction_edits.replace_entry(
        books,
        entry_id,
        expected=body.expected,
        text=body.text,
        new_categories=body.new_categories or [],
    )


@router.delete("/entries/{entry_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["entries"])
def delete_entry(books: OpenBooks, entry_id: str, body: EntryDeleteIn) -> Response:
    register.delete_entry(books, entry_id, expected=body.expected)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/connections", tags=["connections"])
def list_connections(books: OpenBooks, banks: OurBanks) -> ConnectionsOut:
    return banks.overview(books)


@router.get("/alerts", tags=["connections"])
def list_alerts(books: OpenBooks, banks: OurBanks) -> AlertsOut:
    return banks.alerts(books)


@router.post("/connections/simplefin", status_code=status.HTTP_201_CREATED, tags=["connections"])
def connect_simplefin(books: OpenBooks, banks: OurBanks, body: TokenIn) -> ConnectionOut:
    return banks.connect(books, body.token)


@router.post("/connections/plaid/links", status_code=status.HTTP_201_CREATED, tags=["connections"])
def start_plaid_link(banks: OurBanks, body: LinkIn) -> LinkOut:
    return banks.start_link(body.connection)


@router.post("/connections/plaid/links/finish", tags=["connections"])
def finish_plaid_links(books: OpenBooks, banks: OurBanks) -> LinksFinishedOut:
    return banks.finish_links(books)


@router.post("/connections/{connection_id}/accounts", tags=["connections"])
def bring_in_accounts(
    books: OpenBooks, banks: OurBanks, connection_id: str, body: BankAccountsIn
) -> SyncOut:
    return banks.bring_in(books, connection_id, body)


@router.put("/connections/{connection_id}/accounts/{account_id}", tags=["connections"])
def say_owed(
    books: OpenBooks, banks: OurBanks, connection_id: str, account_id: str, body: OwedIn
) -> ConnectionOut:
    return banks.say_owed(books, connection_id, account_id, body.owed)


@router.post("/connections/{connection_id}/sync", tags=["connections"])
def sync_connection(books: OpenBooks, banks: OurBanks, connection_id: str) -> SyncOut:
    return banks.sync(books, connection_id)


@router.put("/connections/{connection_id}/token", tags=["connections"])
def use_new_token(
    books: OpenBooks, banks: OurBanks, connection_id: str, body: TokenIn
) -> ConnectionOut:
    return banks.use_new_token(books, connection_id, body.token)


@router.delete(
    "/connections/{connection_id}",
    response_model=DisconnectedOut,
    responses={status.HTTP_204_NO_CONTENT: {"description": "There's nothing else to know"}},
    tags=["connections"],
)
def disconnect(banks: OurBanks, connection_id: str) -> DisconnectedOut | Response:
    if note := banks.disconnect(connection_id):
        return DisconnectedOut(note=note)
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
