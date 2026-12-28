"""Bank book helpers and bringing new accounts in, with the real hledger in tmp_path."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from app.books import Books, Draft
from app.schemas import AccountCreateIn, BankAccountIn, Kind
from app.services.bank_answers import BankAccount, BankTransaction
from app.services.bank_books import (
    OPENING,
    Choice,
    Counts,
    Source,
    bring_in,
    last_categories,
)
from app.services.bank_journal import BankJournal

CASH = "Assets:Cash"
MORTGAGE = "Liabilities:Ally:Mortgage"
DINING = "Expenses:Dining"
FEES = "Expenses:Fees"

BANK = "Ally"
SINCE = date(2026, 3, 1)
DAY = date(2026, 3, 10)
OPENING_DAY = SINCE - timedelta(days=1)
SOURCE = Source(prefix="bank/", title="Bank", changes_ids=False)


def remembered(*transactions: list[str]) -> dict[str, str]:
    """What's remembered from these, each with its accounts besides the everyday ones."""
    rows = [
        f'"{number}","2026-12-0{number}","","Cafe | lunch","{account}","1.00 USD","1.00 USD"'
        for number, accounts in enumerate(transactions, start=1)
        for account in accounts
    ]
    header = '"txnidx","date","code","description","account","amount","total"'
    return last_categories("\n".join([header, *rows, ""]), {})


@pytest.mark.parametrize(
    ("accounts", "category"),
    [
        ([DINING], DINING),
        # Paid with cash, which isn't an everyday account.
        ([CASH, DINING], DINING),
        ([DINING, CASH, MORTGAGE], DINING),
        (["Income:Salary", CASH], "Income:Salary"),
        ([DINING, DINING], DINING),
        # Without any expense or income, the only other account counts.
        ([MORTGAGE], MORTGAGE),
    ],
)
def test_remembers_the_only_category(accounts: list[str], category: str) -> None:
    assert remembered(accounts) == {"cafe": category}


@pytest.mark.parametrize(
    "accounts", [[DINING, FEES], [DINING, FEES, CASH], [CASH, MORTGAGE]]
)
def test_remembers_nothing_if_there_are_several(accounts: list[str]) -> None:
    assert remembered(accounts) == {}


def test_the_latest_one_counts() -> None:
    assert remembered([FEES], [CASH, DINING], [FEES, DINING]) == {"cafe": DINING}


@pytest.fixture
def books(tmp_path: Path, hledger: str) -> Books:
    return Books.create(tmp_path / "books", hledger=hledger)


def sync_new(books: Books, accounts: dict[str, BankAccount]) -> tuple[Counts, str]:
    by_ref = {f"{SOURCE.prefix}{key}": at for key, at in accounts.items()}
    starts = dict.fromkeys(by_ref, SINCE)
    choices = [
        Choice(
            asked=BankAccountIn(
                id=key,
                new=AccountCreateIn(name=key, bank=at.bank, kind=at.kind or Kind.CHECKING),
            ),
            reference=f"{SOURCE.prefix}{key}",
            name=key,
            balance=at.balance,
            is_signed=False,
        )
        for key, at in accounts.items()
    ]
    message = ""

    def work(draft: Draft) -> Counts:
        nonlocal message
        counts = bring_in(draft, SOURCE, by_ref, starts, SINCE, choices, is_incomplete=False)
        message = draft.message
        return counts

    counts = books.prepare_and_write("Sync Bank", work)
    return counts, message


def balance(books: Books, account: str, *args: str) -> str:
    return books.lines("balance", account, "-E", *args)[-1].strip()


def opening_entries(books: Books) -> list[str]:
    return [text for text in books.texts().values() if "Opening balance" in text]


def test_new_zero_everyday_account_skips_opening_balance(books: Books) -> None:
    account = f"Assets:{BANK}:Checking"
    reference = f"{SOURCE.prefix}Checking"
    checking = BankAccount("Checking", BANK, "USD", Decimal("0.00"), DAY, heard=DAY)

    counts, message = sync_new(books, {"Checking": checking})

    assert opening_entries(books) == []
    assert counts.balances == set()
    assert "balance" not in message.lower()
    assert OPENING not in books.accounts()
    assert balance(books, account) == "0"
    assert books.accounts()[account]["synced"] == reference
    progress = BankJournal(books.read("bank.journal")).progress(reference)
    assert progress is not None
    assert progress.since == SINCE
    assert progress.synced == DAY


def test_zero_bank_balance_with_nonzero_transactions_writes_opening_offset(
    books: Books,
) -> None:
    account = f"Assets:{BANK}:Checking"
    checking = BankAccount(
        "Checking",
        BANK,
        "USD",
        Decimal("0.00"),
        DAY,
        heard=DAY,
        transactions={
            "t1": BankTransaction(
                id="t1",
                day=date(2026, 3, 5),
                is_day_known=True,
                posted=date(2026, 3, 5),
                amount=Decimal("125.00"),
                payee="Payroll",
                description="Payroll",
                memo="",
            ),
            "t2": BankTransaction(
                id="t2",
                day=date(2026, 3, 6),
                is_day_known=True,
                posted=date(2026, 3, 6),
                amount=Decimal("-25.00"),
                payee="Cafe",
                description="Cafe",
                memo="",
            ),
        },
    )

    counts, _ = sync_new(books, {"Checking": checking})

    [entry] = opening_entries(books)
    assert entry.startswith(f"{OPENING_DAY} Opening balance")
    assert account in entry
    assert OPENING in entry
    assert balance(books, account, "-e", str(SINCE)) == "-100.00 USD"
    assert OPENING in books.accounts()
    assert counts.balances == {account}
    assert balance(books, account) == "0"


def test_new_nonzero_everyday_account_writes_opening_balance(books: Books) -> None:
    account = f"Assets:{BANK}:Checking"
    checking = BankAccount("Checking", BANK, "USD", Decimal("50.00"), DAY, heard=DAY)

    counts, _ = sync_new(books, {"Checking": checking})

    [entry] = opening_entries(books)
    assert entry.startswith(f"{OPENING_DAY} Opening balance")
    assert account in entry
    assert OPENING in entry
    assert balance(books, account, "-e", str(SINCE)) == "50.00 USD"
    assert OPENING in books.accounts()
    assert counts.balances == {account}
    assert balance(books, account) == "50.00 USD"


def test_mixed_sync_writes_opening_balance_only_for_nonzero_account(
    books: Books,
) -> None:
    zero_account = f"Assets:{BANK}:Zero"
    nonzero_account = f"Assets:{BANK}:Checking"
    zero_ref = f"{SOURCE.prefix}Zero"
    nonzero_ref = f"{SOURCE.prefix}Checking"

    counts, message = sync_new(
        books,
        {
            "Zero": BankAccount(
                "Zero",
                BANK,
                "USD",
                Decimal("0.00"),
                DAY,
                heard=DAY,
                kind=Kind.SAVINGS,
            ),
            "Checking": BankAccount(
                "Checking",
                BANK,
                "USD",
                Decimal("50.00"),
                DAY,
                heard=DAY,
                kind=Kind.CHECKING,
            ),
        },
    )

    [entry] = opening_entries(books)
    assert entry.startswith(f"{OPENING_DAY} Opening balance")
    assert nonzero_account in entry
    assert zero_account not in entry
    assert OPENING in entry
    assert counts.balances == {nonzero_account}
    assert "1 balance" in message
    assert balance(books, zero_account) == "0"
    assert balance(books, nonzero_account) == "50.00 USD"
    assert books.accounts()[zero_account]["synced"] == zero_ref
    assert books.accounts()[nonzero_account]["synced"] == nonzero_ref
    journal = BankJournal(books.read("bank.journal"))
    zero_progress = journal.progress(zero_ref)
    nonzero_progress = journal.progress(nonzero_ref)
    assert zero_progress is not None
    assert (zero_progress.since, zero_progress.synced) == (SINCE, DAY)
    assert nonzero_progress is not None
    assert (nonzero_progress.since, nonzero_progress.synced) == (SINCE, DAY)
