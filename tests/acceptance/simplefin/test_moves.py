"""Money that leaves one account and arrives in another is one transaction, not two."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from .bank import (
    BROKERAGE,
    CARD,
    CHECKING,
    EARNED,
    SAVINGS,
    SPENT,
    Bank,
    account,
    in_order,
    moved,
    seen,
)


def test_in_one_sync(bank: Bank) -> None:
    """Five days is the longest it can take. The same amount may also go the other way."""
    day = bank.day
    bank.reports(
        account(
            "Checking",
            "500.00",
            moved("1", day(-20), "-200.00", "Card autopay"),
            moved("2", day(-8), "75.00", "From savings"),
            moved("3", day(-2), "-3.00", "Kiosk"),
        ),
        account("Card", "-10.00", moved("1", day(-15), "200.00", "Thank you")),
        account("Savings", "900.00", moved("1", day(-9), "-75.00", "To checking")),
    )

    answer = bank.start("Checking", "Card", "Savings")

    [first, second, kiosk] = bank.listed()
    assert first.changes == {CHECKING: Decimal(-200), CARD: Decimal(200)}
    assert second.changes == {SAVINGS: Decimal(-75), CHECKING: Decimal(75)}
    assert first.mark == second.mark == "!"
    assert kiosk == seen(day(-2), "Kiosk", "-3", CHECKING, SPENT)
    assert (answer["added"], answer["moves"]) == (1, 2)  # what moved isn't new as well
    assert day(-20) <= first.date <= day(-15) and day(-9) <= second.date <= day(-8)
    for name, held in ((CHECKING, 500), (CARD, -10), (SAVINGS, 900)):
        assert bank.books.balance(name) == {"USD": Decimal(held)}


def test_in_two_syncs(bank: Bank) -> None:
    """It becomes a move once the other side is there, also with an investment account."""
    day = bank.day
    paid = moved("1", day(-4), "-200.00", "Card autopay")
    invested = moved("2", day(-3), "-500.00", "To Summit")
    bank.reports(
        account("Checking", "300.00", paid, invested),
        account("Card", "-210.00"),
        account("Brokerage", "1000.00", bank="Summit Investments"),
    )
    bank.start("Checking", "Card", "Brokerage")
    assert bank.listed() == [
        seen(day(-4), "Card autopay", "-200", CHECKING, SPENT),
        seen(day(-3), "To Summit", "-500", CHECKING, SPENT),
    ]

    tea = moved("3", day(-1), "-1.00", "Tea")
    arrived = moved("9", day(-2), "500.00", "Deposit")
    bank.reports(
        account("Checking", "299.00", paid, invested, tea),
        account("Card", "-10.00", moved("9", day(-2), "200.00", "Thank you")),
        account("Brokerage", "1500.00", arrived, bank="Summit Investments"),
    )
    answer = bank.sync()

    assert (answer["added"], answer["moves"]) == (1, 2)
    message = bank.app.changes()[0]["message"]
    assert message.startswith("Sync SimpleFIN: 1 new transaction, 2 moves")
    [first, second, third] = bank.listed()
    assert third == seen(day(-1), "Tea", "-1", CHECKING, SPENT)
    assert first.changes == {CHECKING: Decimal(-200), CARD: Decimal(200)}
    assert second.changes == {CHECKING: Decimal(-500), BROKERAGE: Decimal(500)}
    assert first.mark == second.mark == "!"
    balances = bank.books.balances()
    assert balances[CHECKING] == {"USD": Decimal(299)}
    assert balances[CARD] == {"USD": Decimal(-10)}
    assert balances[BROKERAGE] == {"USD": Decimal(1500)}
    assert balances[SPENT] == {"USD": Decimal(1)}
    assert EARNED not in balances
    again = bank.sync()
    assert (again["added"], again["moves"]) == (0, 0)


@pytest.mark.parametrize("together", [True, False])
def test_across_an_update(bank: Bank, together: bool) -> None:
    """Savings is updated after the money left checking and before it arrives."""
    day = bank.day
    bank.reports(account("Checking", "500.00"), account("Savings", "80.00"))
    bank.start("Checking", "Savings")
    bank.app.update(SAVINGS, asset="USD", quantity="100", date=day(-2))
    checking = account("Checking", "450.00", moved("1", day(-3), "-50.00", "Transfer"))
    if not together:
        bank.reports(checking, account("Savings", "100.00"))
        assert bank.sync()["added"] == 1

    arrived = moved("1", day(-1), "50.00", "Deposit")
    bank.reports(checking, account("Savings", "150.00", arrived))
    answer = bank.sync()

    assert (answer["added"], answer["moves"]) == (0, 1)
    [move] = bank.listed()
    assert move.changes == {CHECKING: Decimal(-50), SAVINGS: Decimal(50)}
    assert bank.books.balance(CHECKING) == {"USD": Decimal(450)}
    assert bank.books.balance(SAVINGS) == {"USD": Decimal(150)}
    for account_id in (CHECKING, SAVINGS):
        assert not bank.app.account(account_id)["bank_says"]["differs"]


def transfer(bank: Bank, *there: str, out: int, into: int) -> None:
    """50 leaves checking and arrives in savings, on these days. The bank has these halves."""
    left = moved("1", bank.day(out), "-50.00", "Transfer")
    arrived = moved("1", bank.day(into), "50.00", "Deposit")
    bank.reports(
        account("Checking", "450.00", *([left] if "out" in there else [])),
        account("Savings", "130.00", *([arrived] if "in" in there else [])),
    )


@pytest.mark.parametrize(
    ("known", "out", "updated", "on", "into", "holds"),
    [
        pytest.param([], -3, SAVINGS, -3, -3, 1050, id="one sync, same day"),
        pytest.param([], -3, SAVINGS, -2, -2, 1050, id="one sync, different days"),
        pytest.param(["out"], -3, SAVINGS, -3, -3, 1050, id="two syncs, same day"),
        pytest.param(["in"], -3, CHECKING, -3, -2, 950, id="two syncs, different days"),
        pytest.param(["out"], -3, CHECKING, -3, -3, 1000, id="its half is in it"),
    ],
)
def test_on_the_day_of_an_update(
    bank: Bank,
    known: list[str],
    out: int,
    updated: str,
    on: int,
    into: int,
    holds: int,
) -> None:
    """Within a day, what's in the books when a balance is entered counts as part of it.

    What a later sync brings comes on top, and that both are one transaction changes nothing.
    """
    bank.reports(account("Checking", "500.00"), account("Savings", "80.00"))
    bank.start("Checking", "Savings")
    if known:
        transfer(bank, *known, out=out, into=into)
        assert bank.sync()["added"] == 1
    others = set(bank.books.ids())
    bank.app.update(updated, asset="USD", quantity="1000", date=bank.day(on))
    [update] = set(bank.books.ids()) - others

    transfer(bank, "out", "in", out=out, into=into)
    assert bank.sync()["moves"] == 1

    usual = {CHECKING: Decimal(450), SAVINGS: Decimal(130)}
    for name, quantity in (usual | {updated: Decimal(holds)}).items():
        assert bank.books.balance(name) == {"USD": quantity}, name
    [move] = bank.listed()
    assert move.changes == {CHECKING: Decimal(-50), SAVINGS: Decimal(50)}

    # Without the update, it counts in full in both.
    bank.app.delete(update, expected=bank.app.text(update))
    assert bank.listed() == [move]
    for name, quantity in usual.items():
        assert bank.books.balance(name) == {"USD": quantity}, name


def test_between_updates_of_both(bank: Bank) -> None:
    """One is part of the balance and the other isn't, so no place is right for both."""
    bank.reports(account("Checking", "500.00"), account("Savings", "80.00"))
    bank.start("Checking", "Savings")
    transfer(bank, "out", out=-3, into=-1)
    bank.sync()
    bank.app.update(CHECKING, asset="USD", quantity="1000", date=bank.day(-3))
    bank.app.update(SAVINGS, asset="USD", quantity="1000", date=bank.day(-2))

    transfer(bank, "out", "in", out=-3, into=-1)
    answer = bank.sync()

    assert (answer["added"], answer["moves"]) == (1, 0)
    assert bank.listed() == [
        seen(bank.day(-3), "Transfer", "-50", CHECKING, SPENT),
        seen(bank.day(-1), "Deposit", "50", SAVINGS, EARNED),
    ]
    assert bank.books.balance(CHECKING) == {"USD": Decimal(1000)}
    assert bank.books.balance(SAVINGS) == {"USD": Decimal(1050)}


Side = tuple[str, int, str]  # account, day, amount


@pytest.mark.parametrize(
    "sides",
    [
        pytest.param(
            [("Checking", -5, "-200"), ("Card", -4, "200"), ("Savings", -4, "200")],
            id="two places it could have gone",
        ),
        pytest.param(
            [("Checking", -5, "-200"), ("Checking", -4, "-200"), ("Card", -4, "200")],
            id="two that could have paid it",
        ),
        pytest.param([("Checking", -9, "-200"), ("Card", -3, "200")], id="six days"),
        pytest.param([("Checking", -5, "-200"), ("Card", -4, "200.01")], id="a cent"),
        pytest.param([("Checking", -5, "-200"), ("Card", -4, "-200")], id="both out"),
        pytest.param([("Card", -5, "-200"), ("Card", -4, "200")], id="one account"),
    ],
)
def test_what_is_left_alone(bank: Bank, sides: list[Side]) -> None:
    accounts: dict[str, list[dict[str, Any]]] = {
        name: [] for name in ("Checking", "Card", "Savings")
    }
    for name, when, amount in sides:
        found = accounts[name]
        text = f"{name} {when}"
        found.append(moved(str(len(found)), bank.day(when), amount, text))
    bank.reports(*(account(name, "-50.00", *has) for name, has in accounts.items()))

    answer = bank.start(*accounts)

    names = {"Checking": CHECKING, "Card": CARD, "Savings": SAVINGS}
    expected = [
        seen(
            bank.day(when),
            f"{name} {when}",
            amount,
            names[name],
            SPENT if amount.startswith("-") else EARNED,
        )
        for name, when, amount in sides
    ]
    assert bank.listed() == in_order(expected)
    assert answer["moves"] == 0


def test_one_that_someone_changed_is_left_alone(bank: Bank) -> None:
    day = bank.day
    rent = moved("1", day(-4), "-200.00", "Rent")
    noted = moved("2", day(-3), "-300.00", "Noted")
    gone = moved("3", day(-3), "-400.00", "Gone")
    bank.reports(account("Checking", "50", rent, noted, gone), account("Card", "0"))
    bank.start("Checking", "Card")
    # Still marked "to review", so only the text tells.
    bank.write(accounts="account Expenses:Rent\n")
    entry = bank.entry("Rent")
    changed = entry["text"].replace(SPENT, "Expenses:Rent")
    bank.books.edit(entry["file"], entry["text"], changed)
    entry = bank.entry("Noted")
    changed = entry["text"] + "\n    ; for the car"
    bank.books.edit(entry["file"], entry["text"], changed)
    entry = bank.entry("Gone")
    bank.app.delete(entry["id"], expected=entry["text"])
    before = bank.listed()

    arrived = [
        moved("1", day(-2), "200.00", "In A"),
        moved("2", day(-2), "300.00", "In B"),
        moved("3", day(-2), "400.00", "In C"),
    ]
    bank.reports(
        account("Checking", "50", rent, noted, gone), account("Card", "900", *arrived)
    )
    assert bank.sync()["moves"] == 0

    assert bank.listed() == [
        *before,
        seen(day(-2), "In A", "200", CARD, EARNED),
        seen(day(-2), "In B", "300", CARD, EARNED),
        seen(day(-2), "In C", "400", CARD, EARNED),
    ]


def test_taking_one_apart(bank: Bank) -> None:
    day = bank.day
    checking = [
        moved("1", day(-5), "-200.00", "Landlord", description="TRANSFER 88"),
        moved("2", day(-2), "-3.00", "Kiosk"),
    ]
    card = account("Card", "-10.00", moved("1", day(-3), "200.00", "Refund"))
    bank.reports(account("Checking", "500.00", *checking), card)
    bank.start("Checking", "Card")
    # A move that someone entered isn't one that was recognized.
    bank.write(entries=f"{day(-6)} * Mine\n    {CHECKING}  -50 USD\n    {CARD}\n")
    [mine, move, kiosk] = bank.listed()
    balances = bank.books.balance(CHECKING), bank.books.balance(CARD)
    before = bank.app.changes()

    found = bank.entry(move.text)
    assert found["recognized_move"] is True
    bank.app.without_content("POST", f"/api/transactions/{found['id']}/apart", {})

    apart = [
        mine,
        seen(day(-5), "Landlord | TRANSFER 88", "-200", CHECKING, SPENT),
        seen(day(-3), "Refund", "200", CARD, EARNED),
        kiosk,
    ]
    assert bank.listed() == apart
    assert (bank.books.balance(CHECKING), bank.books.balance(CARD)) == balances
    assert bank.app.gained(before) == 1

    # They stay two, also when a sync looks for moves again.
    tea = moved("3", day(-1), "-1.00", "Tea")
    bank.reports(account("Checking", "499.00", *checking, tea), card)
    answer = bank.sync()
    assert (answer["added"], answer["moves"]) == (1, 0)
    assert bank.listed() == [*apart, seen(day(-1), "Tea", "-1", CHECKING, SPENT)]
    for entry in apart:
        found = bank.entry(entry.text)
        assert found["recognized_move"] is False
        path = f"/api/transactions/{found['id']}/apart"
        bank.app.refused("POST", path, {}, status=409)


@pytest.mark.parametrize("amount", ["-200.00", "200.00"])
def test_what_was_taken_apart_stays_apart(bank: Bank, amount: str) -> None:
    """Also when something new could only be the other side of one of the two."""
    day = bank.day
    checking = account("Checking", "500", moved("1", day(-4), "-200.00", "Landlord"))
    card = account("Card", "-10", moved("1", day(-3), "200.00", "Refund"))
    bank.reports(checking, card, account("Savings", "0"))
    bank.start("Checking", "Card", "Savings")
    [move] = bank.listed()
    path = f"/api/transactions/{bank.entry(move.text)['id']}/apart"
    bank.app.without_content("POST", path, {})
    # One gets a category, so the other is the only one that nobody has changed since.
    changed = bank.entry("Landlord" if amount.startswith("-") else "Refund")
    body = {"expected": changed["text"], "new_category": "Expenses:Rent"}
    bank.app.send("PATCH", f"/api/transactions/{changed['id']}", body)
    apart = bank.listed()
    assert len(apart) == 2

    new = moved("1", day(-2), amount, "New")
    bank.reports(checking, card, account("Savings", amount, new))
    answer = bank.sync()

    other = SPENT if amount.startswith("-") else EARNED
    assert (answer["added"], answer["moves"]) == (1, 0)
    assert bank.listed() == [*apart, seen(day(-2), "New", amount, SAVINGS, other)]


def test_between_two_connections(bank: Bank) -> None:
    day = bank.day
    sent = moved("1", day(-3), "-50.00", "To savings")
    arrived = moved("1", day(-2), "50.00", "Deposit")
    bank.reports(
        account("Checking", "450.00", sent), account("Savings", "150.00", arrived)
    )
    answers = []
    for name in ("Checking", "Savings"):
        connection = bank.connect()
        [at] = [a for a in connection["accounts"] if a["name"] == name]
        new = {"name": name, "bank": at["bank"], "kind": name.lower()}
        body = {"since": day(-30), "accounts": [{"id": at["id"], "new": new}]}
        path = f"/api/connections/{connection['id']}"
        answers.append(bank.app.send("POST", f"{path}/accounts", body))
        assert bank.app.send("POST", f"{path}/sync", {})["added"] == 0

    assert [(a["added"], a["moves"]) for a in answers] == [(1, 0), (0, 1)]
    [move] = bank.listed()
    assert (move.date, move.changes) == (
        day(-3),
        {CHECKING: Decimal(-50), SAVINGS: Decimal(50)},
    )
    assert bank.books.balance(CHECKING) == {"USD": Decimal(450)}
    assert bank.books.balance(SAVINGS) == {"USD": Decimal(150)}
