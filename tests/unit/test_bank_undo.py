"""Undoing syncs that happened on one day, with the real hledger and git in tmp_path."""

from __future__ import annotations

import os
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from app.books import Books
from app.schemas import AccountCreateIn, BankAccountIn, Kind
from app.services.bank_answers import BankAccount, BankTransaction
from app.services.bank_books import Choice, Source, bring_in
from app.services.errors import ConflictError
from app.services.history import read_history, undo_change

ROOT = Path(__file__).resolve().parent.parent.parent
# Every sync here is of this day, whenever the test runs.
DAY = date(2026, 3, 10)
SINCE = date(2026, 3, 1)


class Bank:
    """A connection with these accounts, and what each sync finds there."""

    def __init__(self, books: Books, name: str, *accounts: str) -> None:
        self.books = books
        self.source = Source(prefix=f"{name}/", title=name, changes_ids=False)
        self.has = {
            account: BankAccount(account, name, "USD", Decimal(100), DAY, heard=DAY)
            for account in accounts
        }

    def sync(self, choices: list[Choice]) -> str:
        accounts = {f"{self.source.prefix}{key}": at for key, at in self.has.items()}
        starts = dict.fromkeys(accounts, SINCE)
        self.books.prepare_and_write(
            f"Sync {self.source.title}",
            lambda draft: bring_in(
                draft,
                self.source,
                accounts,
                starts,
                SINCE,
                choices,
                is_incomplete=False,
            ),
        )
        return self.books.history(limit=1)[0].id

    def bring_in(self) -> str:
        return self.sync(
            [
                Choice(
                    asked=BankAccountIn(
                        id=key,
                        new=AccountCreateIn(name=key, bank=at.bank, kind=Kind.CHECKING),
                    ),
                    reference=f"{self.source.prefix}{key}",
                    name=key,
                    balance=at.balance,
                    is_signed=False,
                )
                for key, at in self.has.items()
            ]
        )

    def take_over(self, account: str, entry: str) -> str:
        """Keep an account that's in the books already."""
        asked = BankAccountIn(id=account, account=entry)
        return self.sync(
            [
                Choice(
                    asked,
                    f"{self.source.prefix}{account}",
                    account,
                    Decimal(0),
                    is_signed=False,
                )
            ]
        )

    def buy(self, account: str, amount: int) -> str:
        at = self.has[account]
        number = f"{account} {len(at.transactions)}"
        at.transactions[number] = BankTransaction(
            id=number,
            day=DAY,
            is_day_known=False,
            posted=DAY,
            amount=Decimal(-amount),
            payee=number,
            description=number,
            memo="",
        )
        at.balance -= amount
        return self.sync([])


@pytest.fixture()
def books(tmp_path: Path) -> Books:
    program = shutil.which(os.environ.get("HLEDGER_BIN") or "") or shutil.which(
        ROOT / ".local" / "bin" / "hledger"
    )
    assert program, "Run scripts/install-hledger, or set HLEDGER_BIN."
    return Books.create(tmp_path / "books", hledger=program)


def balance(books: Books, account: str) -> str:
    return " ".join(books.lines("balance", account, "-N", "--format", "%(total)"))


def test_an_older_sync_is_undone_only_after_the_newer_ones(books: Books) -> None:
    bank = Bank(books, "Ally", "Checking", "Savings")
    syncs = [bank.bring_in(), bank.buy("Checking", 1), bank.buy("Checking", 20)]
    for older in syncs[:-1]:
        with pytest.raises(ConflictError):
            undo_change(books, older)
    assert balance(books, "Assets:Ally:Checking") == "79.00 USD"

    for sync in reversed(syncs):
        undo_change(books, sync)
    assert "Assets:Ally:Checking" not in books.accounts()


def test_a_sync_of_another_account_there_is_a_newer_one_too(books: Books) -> None:
    bank = Bank(books, "Ally", "Checking", "Savings")
    older = bank.bring_in()
    bank.buy("Savings", 5)
    with pytest.raises(ConflictError):
        undo_change(books, older)


def test_redo_also_goes_in_order(books: Books) -> None:
    bank = Bank(books, "Ally", "Checking")
    bank.bring_in()
    first, second = bank.buy("Checking", 1), bank.buy("Checking", 20)
    undo_change(books, second)
    second_back = books.history(limit=1)[0].id
    undo_change(books, first)
    first_back = books.history(limit=1)[0].id
    with pytest.raises(ConflictError):
        undo_change(books, second_back)

    undo_change(books, first_back)
    undo_change(books, second_back)
    assert balance(books, "Assets:Ally:Checking") == "79.00 USD"


def test_another_connection_does_not_stand_in_the_way(books: Books) -> None:
    ally, chase = Bank(books, "Ally", "Checking"), Bank(books, "Chase", "Card")
    ally.bring_in()
    chase.bring_in()
    older = ally.buy("Checking", 1)
    chase.buy("Card", 7)
    undo_change(books, older)
    assert balance(books, "Assets:Ally:Checking") == "100.00 USD"
    assert balance(books, "Assets:Chase:Card") == "93.00 USD"


def test_a_sync_from_before_connecting_again_is_an_older_one_too(books: Books) -> None:
    before = Bank(books, "Ally", "Checking")
    before.bring_in()
    older = before.buy("Checking", 1)
    after = Bank(books, "Ally again", "Checking")
    after.has["Checking"] = before.has["Checking"]
    newer = after.take_over("Checking", "Assets:Ally:Checking")
    with pytest.raises(ConflictError):
        undo_change(books, older)

    undo_change(books, newer)
    undo_change(books, older)
    assert balance(books, "Assets:Ally:Checking") == "100.00 USD"


def test_a_sync_without_news_writes_nothing(books: Books) -> None:
    bank = Bank(books, "Ally", "Checking")
    bank.bring_in()
    latest = bank.buy("Checking", 1)
    assert bank.sync([]) == latest
    assert read_history(books, before=None, limit=1).changes[0].can_undo
