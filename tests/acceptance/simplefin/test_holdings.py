"""Funds and shares whose symbols and names have characters that mean something elsewhere."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from ..driver import holding, number
from .bank import (
    BROKERAGE,
    CARD,
    CHECKING,
    SPENT,
    Bank,
    account,
    moved,
    seen,
    shares,
)

Holdings = dict[str, tuple[str, str]]  # how many, and what they're worth together

# Fidelity's cash, two funds that only have a name, and symbols that a careless search mixes up.
ODD: Holdings = {
    "SPAXX**": ("2345.67", "2345.67"),
    "Fund (Class K": ("10.5", "1050.00"),
    "Fund [A": ("3", "21.75"),
    "A+B": ("0.123456789", "12345.6789"),
    "BRK.B": ("4", "1960.50"),
    "BRKXB": ("7", "70.07"),
}
# Later there's more of some, less of others, and none of one. A price is another.
ODD_LATER: Holdings = ODD | {
    "SPAXX**": ("2400.123456", "2400.123456"),
    "Fund (Class K": ("8.25", "825.00"),
    "Fund [A": ("0", "0"),
    "BRK.B": ("4", "2000.50"),
}


CASH = Decimal("12.34")


def brokerage(holdings: Holdings) -> dict[str, Any]:
    reported = [
        shares("", count, value, description=name)
        if name.startswith("Fund ")
        else shares(name, count, value)
        for name, (count, value) in holdings.items()
        if Decimal(count)
    ]
    balance = CASH + sum(Decimal(value) for _, value in holdings.values())
    bank = "Summit Investments"
    return account("Brokerage", str(balance), bank=bank, holdings=reported)


def assert_held(bank: Bank, holdings: Holdings) -> None:
    """Both hledger and the app say what the bank does, to the last digit."""
    held = {asset: Decimal(n) for asset, (n, _) in holdings.items() if Decimal(n)}
    assert bank.books.balance(BROKERAGE) == held | {"USD": CASH}
    value = CASH + sum(Decimal(value) for _, value in holdings.values())
    assert bank.books.total(BROKERAGE, value_in="USD") == {"USD": value}

    found = bank.app.account(BROKERAGE)
    for asset, quantity in held.items():
        shown = holding(found, asset)
        assert number(shown["quantity"]) == quantity
        assert number(shown["value"]) == Decimal(holdings[asset][1])
        newest = bank.app.register(BROKERAGE, asset)["entries"][0]
        assert number(newest["balance"]) == quantity


@pytest.mark.parametrize("when", ["in the first sync", "later"])
def test_odd_symbols_and_names(bank: Bank, when: str) -> None:
    day = bank.day
    bank.books.fill(accounts="commodity 1,000.00 USD  ; main:\n")
    plain: Holdings = {"VTI": ("10", "3000.00")}
    first = plain if when == "later" else plain | ODD
    bank.reports(account("Checking", "90"), account("Card", "0"), brokerage(first))

    bank.start("Checking", "Card", "Brokerage")

    assert bank.books.balance(CHECKING) == {"USD": Decimal(90)}
    assert_held(bank, first)

    # Two more syncs, each with something new in every account.
    teas = [moved(f"{n}", day(n), "-1.00", f"Tea {n}") for n in (-3, -2)]
    dinners = [moved(f"{n}", day(n), "-20.00", f"Dinner {n}") for n in (-3, -2)]
    for count, holdings in ((1, plain | ODD), (2, plain | ODD_LATER)):
        bank.reports(
            account("Checking", str(90 - count), *teas[:count]),
            account("Card", str(-20 * count), *dinners[:count]),
            brokerage(holdings),
        )
        assert bank.sync()["added"] == 2
        assert_held(bank, holdings)

    assert bank.listed() == [
        seen(day(-3), "Dinner -3", "-20", CARD, SPENT),
        seen(day(-3), "Tea -3", "-1", CHECKING, SPENT),
        seen(day(-2), "Dinner -2", "-20", CARD, SPENT),
        seen(day(-2), "Tea -2", "-1", CHECKING, SPENT),
    ]
    assert set(bank.problems().values()) == {None}
    files = bank.books.files()
    assert bank.sync()["balances"] == 0  # nothing is new
    assert bank.books.files() == files
