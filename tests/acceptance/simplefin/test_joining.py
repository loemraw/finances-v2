"""Two transactions from the banks that a person joins into a move, because a sync wasn't sure."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest

from .bank import CARD, CHECKING, SPENT, Bank, Seen, account, moved, seen

FEES, GIFTS, WALLET = "Expenses:Fees", "Income:Gifts", "Assets:Wallet"
LEFT, ARRIVED = "Card autopay", "Thank you | PAYMENT 77"
# What a person wrote: about the whole of one, and at a part of the other.
ON_LEFT, ON_ARRIVED = "ask about the fee", "from the old card"


def reports(bank: Bank, *new: dict[str, Any]) -> None:
    """Seven days apart is more than a sync joins by itself. `new` came out of checking."""
    day = bank.day
    left = moved("1", day(-9), "-200.00", LEFT)
    arrived = moved("1", day(-2), "200.00", "Thank you", description="PAYMENT 77")
    spent = sum((Decimal(one["amount"]) for one in new), Decimal(500))
    bank.reports(
        account("Checking", f"{spent}", left, *new), account("Card", "-10.00", arrived)
    )


@pytest.fixture
def two(bank: Bank) -> list[Seen]:
    reports(bank)
    assert bank.start("Checking", "Card")["moves"] == 0
    for text, change in (
        (LEFT, lambda text: text.replace("\n", f"\n    ; {ON_LEFT}\n", 1)),
        (ARRIVED, lambda text: text.replace(" USD", f" USD  ; {ON_ARRIVED}", 1)),
    ):
        entry = bank.entry(text)
        body = {"expected": entry["text"], "text": change(entry["text"])}
        bank.app.send("PUT", f"/api/entries/{entry['id']}", body)
    return bank.listed()


def join(bank: Bank, one: str, other: str) -> dict[str, Any]:
    first, second = bank.entry(one), bank.entry(other)
    halves = bank.app.get(f"/api/transactions/{first['id']}/halves")["transactions"]
    assert [half["id"] for half in halves] == [second["id"]]
    body = {
        "expected": first["text"],
        "other": second["id"],
        "other_expected": second["text"],
    }
    path = f"/api/transactions/{first['id']}/join"
    move: dict[str, Any] = bank.app.send("POST", path, body)
    return move


def became(bank: Bank) -> set[tuple[str, str]]:
    """Which transaction in the books each of the two is, as the app has it from the banks."""
    lines = bank.books.text("bank.journal").splitlines()
    sent = [json.loads(line[1:]) for line in lines if line.startswith("; {")]
    return {
        (line["payee"], line["entry"])
        for line in sent
        if line.get("payee") in (LEFT, "Thank you")
    }


def assert_as_the_banks_say(bank: Bank) -> None:
    for name in (CHECKING, CARD):
        assert not bank.app.account(name)["bank_says"]["differs"], name


@pytest.mark.parametrize(
    "names", [(LEFT, ARRIVED), (ARRIVED, LEFT)], ids=("left", "arrived")
)
def test_joined_and_taken_apart(
    bank: Bank, two: list[Seen], names: tuple[str, str]
) -> None:
    day = bank.day
    # Someone has reviewed one of them, with a category of their own.
    bank.write(accounts=f"account {FEES}")
    entry = bank.entry(LEFT)
    text = entry["text"].replace(" ! ", " * ").replace(SPENT, FEES)
    body = {"expected": entry["text"], "text": text}
    bank.app.send("PUT", f"/api/entries/{entry['id']}", body)
    assert bank.listed() != two
    before = bank.app.changes()

    joined = join(bank, *names)

    [move] = bank.listed()
    assert move.changes == {CHECKING: Decimal(-200), CARD: Decimal(200)}
    assert day(-9) <= move.date <= day(-2)
    # What a person wrote. The bank's own description goes, and is back once they're apart.
    for kept in (ON_LEFT, ON_ARRIVED):
        assert kept in joined["text"]
    assert bank.app.get(f"/api/entries/{joined['id']}")["recognized_move"] is True
    assert became(bank) == {(LEFT, joined["id"]), ("Thank you", joined["id"])}
    assert bank.app.gained(before) == 1
    assert_as_the_banks_say(bank)

    # Both banks report them again, next to something new.
    tea = moved("3", day(-1), "-1.00", "Tea")
    reports(bank, tea)
    answer = bank.sync()
    assert (answer["added"], answer["moves"]) == (1, 0)
    new = seen(day(-1), "Tea", "-1", CHECKING, SPENT)
    assert bank.listed() == [move, new]
    assert_as_the_banks_say(bank)

    path = f"/api/transactions/{joined['id']}/apart"
    bank.app.without_content("POST", path, {})
    # Both as they came in: to review, and with no category that anyone chose.
    assert bank.listed() == [*two, new]
    apart = [bank.entry(name) for name in (LEFT, ARRIVED)]
    assert became(bank) == {(LEFT, apart[0]["id"]), ("Thank you", apart[1]["id"])}
    left, arrived = (entry["text"] for entry in apart)
    assert ON_LEFT in left + arrived
    assert ON_ARRIVED in arrived and ON_ARRIVED not in left

    answer = bank.sync()
    assert (answer["added"], answer["moves"]) == (0, 0)
    assert bank.listed() == [*two, new]
    assert_as_the_banks_say(bank)


def test_joining_undone(bank: Bank, two: list[Seen]) -> None:
    files = bank.books.files()
    join(bank, LEFT, ARRIVED)
    bank.app.undo(bank.app.changes()[0]["id"])

    assert bank.books.files() == files
    answer = bank.sync()
    assert (answer["added"], answer["moves"]) == (0, 0)
    assert bank.listed() == two
    join(bank, LEFT, ARRIVED)


def test_joined_with_one_entered_by_hand(bank: Bank) -> None:
    day = bank.day
    bank.reports(account("Checking", "500.00", moved("1", day(-9), "-200.00", LEFT)))
    bank.start("Checking")
    bank.write(
        accounts=f"account {WALLET}\naccount {GIFTS}",
        entries=f"{day(-2)} Cash\n    {WALLET}  200 USD\n    {GIFTS}",
    )
    bank.app.get("/api/history", limit=1)  # gives it an id
    two, files = bank.listed(), bank.books.files()

    joined = join(bank, "Cash", LEFT)

    [move] = bank.listed()
    assert move.changes == {CHECKING: Decimal(-200), WALLET: Decimal(200)}
    assert became(bank) == {(LEFT, joined["id"])}
    path = f"/api/transactions/{joined['id']}"
    assert bank.app.get(f"/api/entries/{joined['id']}")["recognized_move"] is False
    bank.app.refused("POST", f"{path}/apart", {})
    bank.app.undo(bank.app.changes()[0]["id"])
    assert (bank.listed(), bank.books.files()) == (two, files)

    join(bank, LEFT, "Cash")
    answer = bank.sync()
    assert (answer["added"], answer["moves"]) == (0, 0)
    assert bank.listed() == [move]
    assert not bank.app.account(CHECKING)["bank_says"]["differs"]


def test_joined_across_an_update(bank: Bank, two: list[Seen]) -> None:
    """The card was updated by hand while the money was on its way."""
    bank.app.update(CARD, asset="USD", quantity="-215", date=bank.day(-5))
    held = bank.books.balances("type:AL")

    joined = join(bank, LEFT, ARRIVED)

    assert bank.books.balances("type:AL") == held
    path = f"/api/transactions/{joined['id']}/apart"
    bank.app.without_content("POST", path, {})
    assert bank.listed() == two
    assert bank.books.balances("type:AL") == held
