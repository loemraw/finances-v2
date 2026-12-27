"""A move that a sync recognizes, next to updates by hand of its accounts, with the real hledger.

An update (`= 500 USD`) says what an account has at that point, and within a day the order in the
file counts. So each account has to end with what it would have with two transactions.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from app.books import Books
from app.schemas import AccountCreateIn, BankAccountIn, HoldingUpdateIn, Kind
from app.services.accounts import record_update
from app.services.bank_answers import BankAccount, BankTransaction
from app.services.bank_books import Choice, Source, bring_in

ROOT = Path(__file__).resolve().parent.parent.parent
BANK = "Made-up Bank"
SINCE = date(2026, 3, 1)
SOURCE = Source(prefix="bank/", title="Bank", changes_ids=False)


class Home:
    """Checking and Savings with 1000 each, and what their bank says about them."""

    def __init__(
        self, folder: Path, hledger: str, savings: Kind = Kind.CHECKING
    ) -> None:
        self.books = Books.create(folder, hledger=hledger)
        self.has = {
            name: BankAccount(name, BANK, "USD", Decimal(1000), SINCE, heard=SINCE)
            for name in ("Checking", "Savings")
        }
        kinds = {"Checking": Kind.CHECKING, "Savings": savings}
        self.sync(
            [
                Choice(
                    asked=BankAccountIn(
                        id=name, new=AccountCreateIn(name=name, bank=BANK, kind=kind)
                    ),
                    reference=f"{SOURCE.prefix}{name}",
                    name=name,
                    balance=Decimal(1000),
                    is_signed=False,
                )
                for name, kind in kinds.items()
            ]
        )

    def sync(self, choices: Sequence[Choice] = ()) -> None:
        accounts = {f"{SOURCE.prefix}{name}": at for name, at in self.has.items()}
        self.books.prepare_and_write(
            "Sync",
            lambda draft: bring_in(
                draft,
                SOURCE,
                accounts,
                dict.fromkeys(accounts, SINCE),
                SINCE,
                choices,
                is_incomplete=False,
            ),
        )

    def send(self, name: str, amount: int, *days: int) -> None:
        """The bank lists something of a day in March, posted on that day or a later one."""
        day, posted = date(2026, 3, days[0]), date(2026, 3, days[-1])
        at = self.has[name]
        at.transactions[name] = BankTransaction(
            id=name,
            day=day,
            is_day_known=True,
            posted=posted,
            amount=Decimal(amount),
            payee=name,
            description="",
            memo="",
        )
        at.day = at.heard = posted
        at.balance += amount

    def update(self, name: str, day: int) -> None:
        body = HoldingUpdateIn.model_validate(
            {"asset": "USD", "quantity": "500", "date": f"2026-03-{day:02}"}
        )
        record_update(self.books, f"Assets:{BANK}:{name}", body, {})

    def balances(self, *until: str) -> dict[str, str]:
        return {
            name: " ".join(
                self.books.lines(
                    "balance",
                    f"Assets:{BANK}:{name}",
                    "-N",
                    "--format",
                    "%(total)",
                    *until,
                )
            )
            for name in self.has
        }

    @property
    def moves(self) -> int:
        return sum("→" in text for text in self.books.texts().values())


@pytest.fixture()
def hledger() -> str:
    program = shutil.which(os.environ.get("HLEDGER_BIN") or "") or shutil.which(
        ROOT / ".local" / "bin" / "hledger"
    )
    assert program, "Run scripts/install-hledger, or set HLEDGER_BIN."
    return program


@pytest.fixture()
def home(tmp_path: Path, hledger: str) -> Home:
    return Home(tmp_path / "books", hledger)


def test_what_arrives_after_an_update_of_that_day_counts(home: Home) -> None:
    home.send("Checking", -100, 10)
    home.sync()
    home.update("Savings", 10)
    home.send("Savings", 100, 10)
    home.sync()
    assert home.moves == 1
    assert home.balances() == {"Checking": "900.00 USD", "Savings": "600.00 USD"}


def test_what_leaves_after_an_update_of_that_day_counts(home: Home) -> None:
    home.send("Savings", 100, 10)
    home.sync()
    home.update("Checking", 10)
    home.send("Checking", -100, 10)
    home.sync()
    assert home.moves == 1
    assert home.balances() == {"Checking": "400.00 USD", "Savings": "1,100.00 USD"}


def test_an_update_on_the_day_it_arrives_does_not_swallow_it(home: Home) -> None:
    home.update("Savings", 11)
    home.send("Checking", -100, 10)
    home.send("Savings", 100, 11)
    home.sync()
    assert home.moves == 1
    assert home.balances() == {"Checking": "900.00 USD", "Savings": "600.00 USD"}


def test_an_update_that_knew_of_the_first_half_stays_right(home: Home) -> None:
    home.send("Checking", -100, 10, 11)
    home.sync()
    home.update("Checking", 10)
    home.send("Savings", 100, 11)
    home.sync()
    assert home.moves == 1
    assert home.balances() == {"Checking": "500.00 USD", "Savings": "1,100.00 USD"}


def test_without_a_place_that_is_right_for_both_they_stay_two(home: Home) -> None:
    home.send("Checking", -100, 10)
    home.sync()
    home.update("Checking", 11)
    home.update("Savings", 11)
    home.send("Savings", 100, 12)
    home.sync()
    assert home.moves == 0
    assert home.balances() == {"Checking": "500.00 USD", "Savings": "600.00 USD"}


@pytest.mark.parametrize("first", ["Checking", "Savings"])
def test_an_account_without_a_list_ends_at_what_the_bank_says(
    tmp_path: Path, hledger: str, first: str
) -> None:
    home = Home(tmp_path / "books", hledger, savings=Kind.INVESTMENTS)
    sent = {"Checking": -100, "Savings": 100}
    home.send(first, sent.pop(first), 10)
    home.sync()
    home.update("Savings", 10)
    [(second, amount)] = sent.items()
    home.send(second, amount, 10)
    home.sync()
    assert home.moves == 1
    assert home.balances() == {"Checking": "900.00 USD", "Savings": "1,100.00 USD"}


def test_an_account_whose_bank_is_behind_ends_at_what_it_says(
    tmp_path: Path, hledger: str
) -> None:
    home = Home(tmp_path / "books", hledger, savings=Kind.INVESTMENTS)
    home.update("Checking", 10)
    home.send("Checking", -100, 9, 12)
    home.send("Savings", 100, 10)
    home.sync()
    assert home.balances()["Savings"] == "1,100.00 USD"


def test_a_balance_from_before_both_halves_leaves_them_two(
    tmp_path: Path, hledger: str
) -> None:
    home = Home(tmp_path / "books", hledger, savings=Kind.INVESTMENTS)
    home.send("Checking", -100, 10)
    home.send("Savings", 100, 10)
    home.has["Savings"].day = date(2026, 3, 9)
    home.sync()
    assert home.moves == 0
    assert home.balances() == {"Checking": "900.00 USD", "Savings": "1,100.00 USD"}


def test_an_update_of_a_past_day_stays_right_too(home: Home) -> None:
    home.send("Checking", -100, 6, 10)
    home.sync()
    home.update("Checking", 6)
    home.update("Checking", 12)
    home.update("Savings", 8)
    home.send("Savings", 100, 9)
    home.sync()
    assert home.moves == 0
    assert home.balances("-e", "2026-03-12") == {
        "Checking": "500.00 USD",
        "Savings": "600.00 USD",
    }
