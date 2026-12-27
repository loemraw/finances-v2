"""Which category a bank's next transaction gets. None of this needs hledger."""

from __future__ import annotations

import pytest
from app.services.bank_books import last_categories

CASH = "Assets:Cash"
MORTGAGE = "Liabilities:Ally:Mortgage"
DINING = "Expenses:Dining"
FEES = "Expenses:Fees"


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
