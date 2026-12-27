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
    SAVINGS,
    SPENT,
    Bank,
    account,
    midnight,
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
    then = {"balance-date": midnight(day(-40))}
    bank.reports(account("Checking", "100.00", **then), account("Card", "0.00", **then))
    bank.start("Checking", "Card", since=-60)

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


def held_on(bank: Bank, account_id: str, offset: int) -> Decimal:
    """At the end of that day, as hledger adds it up."""
    until = bank.day(offset + 1)
    text = bank.books.hledger("balance", "-N", "-e", until, f"^{account_id}$")
    return Decimal(text.split()[0].replace(",", "")) if text.strip() else Decimal(0)


# What can be wrong with the card while it's brought in.
WRONG = ["missing", "with an error", "a figure", "a part is missing", "hledger refuses"]


@pytest.mark.parametrize("here", [False, True], ids=["new", "already here"])
@pytest.mark.parametrize("wrong", WRONG)
def test_an_account_comes_in_whole_or_not_at_all(
    bank: Bank, wrong: str, here: bool
) -> None:
    """One of three has a problem. The others are in, and it can be brought in later."""
    day = bank.day
    if here:
        bank.write(
            accounts=f"commodity 1,000.00 USD\naccount {CARD}  "
            "; kind:credit_card, everyday:\naccount Equity:Start\n",
            entries=f"{day(-90)} Start\n    {CARD}  -100 USD\n    Equity:Start",
        )
    if wrong == "hledger refuses":  # someone made sure of what they owe there
        owed = -100 if here else 0
        check = (
            f"{day(1)} Check\n    Liabilities  0 USD =* {owed} USD\n    Equity:Check"
        )
        bank.write(
            accounts=("" if here else "commodity 1,000.00 USD\n")
            + "account Liabilities\naccount Equity:Check\n",
            entries=check,
        )
    kiosk = moved("1", day(-65), "-10.00", "Kiosk")
    has = [
        moved("1", day(-64), "-20.00", "Cinema"),
        moved("2", day(-2), "-5.00", "Bar"),
    ]
    others = account("Checking", "90.00", kiosk), account("Savings", "7.00")
    card = account("Card", "-125.00", *has)
    bank.reports(*others, card)
    bank.connect()
    choices = bank.choices("Checking", "Savings", "Card")
    if here:
        choices[2] = {"id": choices[2]["id"], "account": CARD}
    before = bank.books.balances(CARD)
    declared = [
        a for a in bank.books.text("accounts.journal").splitlines() if CARD in a
    ]

    error = {"code": "act.failed", "msg": "Try later", "account_id": "ACT-Card"}
    if wrong == "missing":
        bank.reports(*others)
    elif wrong == "with an error":
        bank.reports(*others, card | {"transactions": []}, errors=[error])
    elif wrong == "a figure":
        bank.reports(*others, card | {"balance": "N/A"})
    elif wrong == "a part is missing":  # a long time takes several requests
        bank.tell("set-state", gaps=["ACT-Card"])

    def is_out() -> None:
        assert bank.listed() == [seen(day(-65), "Kiosk", "-10", CHECKING, SPENT)]
        assert bank.books.balance(CHECKING) == {"USD": Decimal(90)}
        assert bank.books.balance(SAVINGS) == {"USD": Decimal(7)}
        problems = bank.problems()
        problem = problems.pop("Card")
        assert problem is not None and problem["message"]
        assert set(problems.values()) == {None}
        assert listed_at_the_bank(bank, "Card")["account"] is None
        assert bank.books.balances(CARD) == before
        now = [a for a in bank.books.text("accounts.journal").splitlines() if CARD in a]
        assert now == declared
        written = "\n".join([*bank.books.files().values(), bank.books.saved_changes()])
        assert not [t for t in ("ACT-Card", "Cinema", "Bar") if t in written]
        assert here or CARD not in written

    assert bank.add(choices, since=-80)["added"] == 1
    is_out()
    assert bank.sync()["added"] == 0
    assert CARD not in {a["account"] for a in bank.connection()["accounts"]}

    if wrong != "missing":  # nothing changes while it isn't better
        assert bank.add([choices[2]], since=-80)["added"] == 0
        is_out()

    bank.tell("set-state", gaps=[])
    bank.reports(*others, card)
    if wrong == "hledger refuses":
        bank.books.edit(f"transactions/{day(1)[:4]}.journal", f"=* {owed} USD", "")
    if wrong == "missing":
        assert bank.sync()["added"] == 0  # which finds it
    assert bank.add([choices[2]], since=-80)["added"] == 2
    assert bank.listed() == [
        seen(day(-65), "Kiosk", "-10", CHECKING, SPENT),
        seen(day(-64), "Cinema", "-20", CARD, SPENT),
        seen(day(-2), "Bar", "-5", CARD, SPENT),
    ]
    days = {-81: -100, -65: -100, -64: -120, -3: -120, -2: -125, 0: -125}
    assert {offset: held_on(bank, CARD, offset) for offset in days} == days
    assert set(bank.problems().values()) == {None}
    assert not bank.app.account(CARD)["bank_says"]["differs"]
    assert bank.sync()["added"] == 0


@pytest.mark.parametrize("wrong", ["with each of them", "with the connection"])
def test_nothing_is_written_if_all_have_a_problem(bank: Bank, wrong: str) -> None:
    tea = moved("1", bank.day(-3), "-1.00", "Tea")
    accounts = [account(name, "10.00", tea) for name in ("Checking", "Savings")]
    accounts.append(account("Card", "-10.00", tea))
    bank.reports(*accounts)
    bank.connect()
    choices = bank.choices("Checking", "Savings", "Card")
    bank.app.get("/api/history", limit=1)
    before = bank.books.files(), bank.books.head()

    if wrong == "with each of them":
        bank.reports(*(a | {"balance": "N/A"} for a in accounts))
    else:
        bank.tell("fail", mode="402")
    answer = bank.add(choices, since=-30)

    assert (answer["added"], answer["moves"], answer["balances"]) == (0, 0, 0)
    assert (bank.books.files(), bank.books.head()) == before
    connection = bank.connection()
    assert [a["account"] for a in connection["accounts"]] == [None] * 3
    if wrong == "with each of them":
        assert None not in bank.problems().values()
    else:
        assert connection["problem"]["message"]

    bank.tell("fail", mode=None)
    bank.reports(*accounts)
    assert bank.add(choices, since=-30)["added"] == 3
    assert bank.books.balance(CHECKING) == {"USD": Decimal(10)}
    assert bank.books.balance(CARD) == {"USD": Decimal(-10)}
    assert bank.connection()["problem"] is None
    assert set(bank.problems().values()) == {None}
