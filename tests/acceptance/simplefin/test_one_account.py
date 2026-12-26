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
    OPENING,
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


@pytest.mark.parametrize("about", ["the account", "the bank", "SimpleFIN", "missing"])
def test_what_posts_while_there_is_a_problem_still_comes_in(
    bank: Bank, about: str
) -> None:
    """Also weeks later. Every sync that worked asks only two weeks further back."""
    day = bank.day
    bank.reports(account("Checking", "100.00"), account("Card", "0.00"))
    bank.start("Checking", "Card", since=-60)
    bank.synced_earlier(days=40)

    tea = moved("1", day(-1), "-1.00", "Tea")
    checking = account("Checking", "99.00", tea)
    error = {"code": "gen.x", "msg": "Something is wrong"}
    error |= {"conn_id": "CON-river"} if about in ("the account", "the bank") else {}
    error |= {"account_id": "ACT-Card"} if about == "the account" else {}
    if about == "missing":
        bank.reports(checking)
    else:
        bank.reports(checking, account("Card", "0.00"), errors=[error])
    assert bank.sync()["added"] == 1

    cinema = moved("1", day(-35), "-20.00", "Cinema")
    bank.reports(checking, account("Card", "-20.00", cinema))
    assert bank.sync()["added"] == 1
    assert bank.listed() == [
        seen(day(-35), "Cinema", "-20", CARD, SPENT),
        seen(day(-1), "Tea", "-1", CHECKING, SPENT),
    ]
    assert bank.books.balance(CARD) == {"USD": Decimal(-20)}


def test_missing_from_a_part_of_a_long_time(bank: Bank) -> None:
    """A long time takes several requests, and one of the answers lacks the card."""
    day = bank.day
    tea = moved("1", day(-70), "-1.00", "Tea")
    has = [
        moved("1", day(-69), "-20.00", "Cinema"),
        moved("2", day(-2), "-5.00", "Bar"),
    ]
    bank.reports(account("Checking", "99.00", tea), account("Card", "-25.00", *has))
    bank.tell("set-state", gaps=["ACT-Card"])
    bank.start("Checking", "Card", since=-80)

    first = seen(day(-70), "Tea", "-1", CHECKING, SPENT)
    assert bank.listed() == [first]
    assert bank.books.balances(CARD) == {}
    problems = bank.problems()
    assert problems["Card"] is not None and problems["Checking"] is None

    bank.tell("set-state", gaps=[])
    assert bank.sync()["added"] == 2
    assert bank.listed() == [
        first,
        seen(day(-69), "Cinema", "-20", CARD, SPENT),
        seen(day(-2), "Bar", "-5", CARD, SPENT),
    ]
    assert bank.books.balance(CARD) == {"USD": Decimal(-25)}
    assert bank.problems()["Card"] is None


def held_on(bank: Bank, account_id: str, offset: int) -> Decimal:
    """At the end of that day, as hledger adds it up."""
    until = bank.day(offset + 1)
    text = bank.books.hledger("balance", "-N", "-e", until, f"^{account_id}$")
    return Decimal(text.split()[0].replace(",", "")) if text.strip() else Decimal(0)


@pytest.mark.parametrize("failing", [1, 3])
@pytest.mark.parametrize("meanwhile", ["nothing", "an update", "older", "a purchase"])
def test_a_new_account_waits_for_its_opening_balance(
    bank: Bank, meanwhile: str, failing: int
) -> None:
    """Whatever someone enters until a sync works, it's right on every day after that."""
    day = bank.day
    cinema = moved("1", day(-20), "-20.00", "Cinema")
    bar = moved("2", day(-5), "-5.00", "Bar")
    card = account("Card", "-125.00", cinema, bar)
    bank.reports(account("Checking", "10.00"), card)
    bank.connect()
    error = {"code": "act.x", "msg": "Broken", "conn_id": "CON-river"}
    error |= {"account_id": "ACT-Card"}
    bank.reports(account("Checking", "10.00"), card, errors=[error])
    bank.add(bank.choices("Checking", "Card"), since=-30)
    assert bank.books.balances() == {
        CHECKING: {"USD": Decimal(10)},
        OPENING: {"USD": Decimal(-10)},
    }

    by_hand = []
    if meanwhile == "an update":
        bank.app.update(CARD, asset="USD", quantity="-125.00")
    elif meanwhile == "older":
        bank.app.update(CARD, asset="USD", quantity="-120.00", date=day(-10))
    elif meanwhile == "a purchase":  # which the bank doesn't list
        entry = f"{day(-3)} * Tip\n    {CARD}  -3 USD\n    {SPENT}"
        bank.write(accounts=f"account {SPENT}\n", entries=entry)
        by_hand = bank.listed()
        assert len(by_hand) == 1
    for _ in range(failing - 1):
        assert bank.sync()["added"] == 0
        assert bank.problems()["Card"] is not None

    bank.reports(account("Checking", "10.00"), card)
    assert bank.sync()["added"] == 2

    came = [
        seen(day(-20), "Cinema", "-20", CARD, SPENT),
        seen(day(-5), "Bar", "-5", CARD, SPENT),
    ]
    assert bank.listed() == [*came, *by_hand]
    # The day before "since" has what it takes to end at what the bank says.
    start = Decimal(-97 if by_hand else -100)
    days = {-32: 0, -31: start, -20: start - 20, -5: start - 25, 0: -125}
    assert {offset: held_on(bank, CARD, offset) for offset in days} == days
    assert not bank.app.account(CARD)["bank_says"]["differs"]
    assert bank.sync()["added"] == 0
    assert held_on(bank, CARD, -31) == start
