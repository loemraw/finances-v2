"""An account that can't be brought in has a problem of its own, and never stops the others."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from ..driver import number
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

NO_BALANCE = {"balance": "N/A"}
NO_DATE = {"balance-date": None}


def listed_at_the_bank(bank: Bank, name: str) -> dict[str, Any]:
    [found] = [a for a in bank.connection()["accounts"] if a["name"] == name]
    result: dict[str, Any] = found
    return result


@pytest.mark.parametrize(
    ("name", "wrong"),
    [
        pytest.param("Card", NO_BALANCE, id="balance"),
        pytest.param("Card", NO_DATE, id="date"),
        pytest.param(
            "Brokerage", {"holdings": [shares("VTI", "N/A", "300.00")]}, id="shares"
        ),
        pytest.param("Brokerage", {"holdings": [shares("VTI", "2", "")]}, id="value"),
    ],
)
def test_what_cant_be_read(bank: Bank, name: str, wrong: dict[str, Any]) -> None:
    day = bank.day
    summit = "Summit Investments"
    bank.reports(
        account("Checking", "100.00"),
        account("Card", "-10.00"),
        account("Brokerage", "500.00", bank=summit),
    )
    bank.start("Checking", "Card", "Brokerage")
    old = {CHECKING: Decimal(100), CARD: Decimal(-10), BROKERAGE: Decimal(500)}
    said = listed_at_the_bank(bank, "Card")

    def reported(**now: dict[str, Any]) -> list[dict[str, Any]]:
        kiosk = moved("1", day(-3), "-10.00", "Kiosk")
        cinema = moved("1", day(-2), "-20.00", "Cinema")
        held = [shares("VTI", "2", "300.00")]
        found = [
            account("Checking", "90.00", kiosk),
            account("Card", "-30.00", cinema),
            account("Brokerage", "800.00", bank=summit, holdings=held),
        ]
        return [a | now.get(a["name"], {}) for a in found]

    bank.reports(*reported(**{name: wrong}))
    answer = bank.sync()

    problems = bank.problems()
    assert problems.pop(name) is not None
    assert set(problems.values()) == {None}
    new = {CHECKING: Decimal(90), CARD: Decimal(-30), BROKERAGE: Decimal(800)}
    stuck = {"Card": CARD, "Brokerage": BROKERAGE}[name]
    held = {a: bank.books.total(a, value_in="USD")["USD"] for a in new}
    assert held == new | {stuck: old[stuck]}
    kiosk = seen(day(-3), "Kiosk", "-10", CHECKING, SPENT)
    cinema = seen(day(-2), "Cinema", "-20", CARD, SPENT)
    assert bank.listed() == ([kiosk] if name == "Card" else [kiosk, cinema])
    assert answer["added"] == len(bank.listed())
    if name == "Card":  # it shows the last that could be read
        now = listed_at_the_bank(bank, "Card")
        assert (now["balance"], now["balance_date"]) == (
            said["balance"],
            said["balance_date"],
        )

    bank.reports(*reported())
    bank.sync()

    assert set(bank.problems().values()) == {None}
    held = {a: bank.books.total(a, value_in="USD")["USD"] for a in new}
    assert held == new
    assert bank.books.balance(BROKERAGE)["VTI"] == 2
    assert bank.listed() == [kiosk, cinema]


@pytest.mark.parametrize("wrong", [NO_BALANCE, NO_DATE], ids=["balance", "date"])
def test_connecting_with_an_account_that_cant_be_read(
    bank: Bank, wrong: dict[str, Any]
) -> None:
    day = bank.day
    cinema = moved("1", day(-20), "-20.00", "Cinema")
    checking, card = account("Checking", "100.00"), account("Card", "-30.00", cinema)
    bank.reports(checking, card | wrong)

    connection = bank.connect()

    assert connection["problem"] is None
    found = {a["name"]: a for a in connection["accounts"]}
    assert (found["Card"]["balance"], found["Card"]["balance_date"]) == (None, None)
    reason = found["Card"]["problem"]["message"]
    assert found["Checking"]["problem"] is None
    assert number(found["Checking"]["balance"]["quantity"]) == 100

    path = f"/api/connections/{connection['id']}/accounts"
    body = {"since": day(-30), "accounts": bank.choices("Checking", "Card")}
    assert reason in bank.app.refused("POST", path, body, status=422)
    bank.add(bank.choices("Checking"), since=-30)
    assert bank.books.balances("^Assets|^Liabilities") == {
        CHECKING: {"USD": Decimal(100)}
    }

    # Once it can be read, it can come in.
    bank.reports(checking, card)
    bank.sync()
    now = listed_at_the_bank(bank, "Card")
    assert (number(now["balance"]["quantity"]), now["problem"]) == (-30, None)
    assert now["balance_date"] == day(0)
    bank.add(bank.choices("Card"), since=-30)
    assert bank.listed() == [seen(day(-20), "Cinema", "-20", CARD, SPENT)]
    assert bank.books.balance(CARD) == {"USD": Decimal(-30)}


def test_a_speck_of_something(bank: Bank) -> None:
    """Too little to have a price. It may come in or not, but it's never wrong."""
    speck = "0.0000000000000000000001"
    summit = "Summit Investments"
    bank.reports(account("Checking", "10"), account("Brokerage", "1000", bank=summit))
    bank.start("Checking", "Brokerage")
    before = bank.books.balances(BROKERAGE)

    tea = moved("1", bank.day(-1), "-1.00", "Tea")
    held = [shares("DUST", speck, "5.00")]
    bank.reports(
        account("Checking", "9", tea),
        account("Brokerage", "1000", bank=summit, holdings=held),
    )
    assert bank.sync()["added"] == 1

    assert bank.listed() == [seen(bank.day(-1), "Tea", "-1", CHECKING, SPENT)]
    assert bank.books.balance(CHECKING) == {"USD": Decimal(9)}
    if bank.problems()["Brokerage"] is not None:
        assert bank.books.balances(BROKERAGE) == before
        return
    value = bank.books.total(BROKERAGE, value_in="USD")["USD"]
    assert abs(value - 1000) < Decimal("0.01")
    # hledger's JSON stops at 10 decimals.
    exactly = ("-c", f"1.{'0' * 30} DUST")
    amount = bank.books.hledger("balance", "-N", BROKERAGE, "cur:DUST", *exactly)
    assert Decimal(amount.split()[0]) == Decimal(speck)


def test_an_account_without_an_id(bank: Bank) -> None:
    """Nobody can say which one it is, so the whole answer can't be used."""
    bank.reports(account("Checking", "100.00"))
    bank.start("Checking")
    tea = moved("1", bank.day(-1), "-1.00", "Tea")
    nameless = account("Card", "-30.00")
    del nameless["id"]
    bank.reports(account("Checking", "99.00", tea), nameless)

    bank.sync_fails()

    bank.reports(account("Checking", "99.00", tea))
    assert bank.sync()["added"] == 1
