"""Accounts that belong together: moves between connections, and one that got another id."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from tests.acceptance.simplefin.bank import SAVINGS as AT_SIMPLEFIN
from tests.acceptance.simplefin.bank import account, moved

from .banks import (
    BROKERAGE,
    CHECKING,
    MORTGAGE,
    OTHER_CHECKING,
    PLATYPUS,
    QUIET,
    SPENT,
    TARTAN,
    Banks,
    in_order,
    new,
    seen,
)


def test_between_two_banks_at_plaid(banks: Banks) -> None:
    assert banks.bring_in(PLATYPUS, new("Checking"))["moves"] == 0
    answer = banks.bring_in(TARTAN, new("Travel"))

    assert (answer["added"], answer["moves"]) == (1, 1)
    [move] = [entry for entry in banks.listed() if OTHER_CHECKING in entry.changes][:1]
    assert (move.date, move.changes) == (
        banks.day(-5),
        {CHECKING: Decimal(-75), OTHER_CHECKING: Decimal(75)},
    )
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}
    assert banks.books.balance(OTHER_CHECKING) == {"USD": Decimal(400)}
    for bank in (PLATYPUS, TARTAN):
        answer = banks.sync_at(bank)
        assert (answer["added"], answer["moves"]) == (0, 0)


def test_between_simplefin_and_plaid(banks: Banks) -> None:
    banks.bring_in(PLATYPUS, new("Checking"))
    arrived = moved("1", banks.day(-3), "33.00", "From my bank")
    banks.reports(account("Savings", "133.00", arrived))
    answer = banks.start("Savings")

    assert (answer["added"], answer["moves"]) == (0, 1)
    [move] = [entry for entry in banks.listed() if AT_SIMPLEFIN in entry.changes]
    assert (move.date, move.changes) == (
        banks.day(-4),
        {CHECKING: Decimal(-33), AT_SIMPLEFIN: Decimal(33)},
    )
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}
    assert banks.books.balance(AT_SIMPLEFIN) == {"USD": Decimal(133)}


@pytest.mark.parametrize("name", ["Mortgage", "Brokerage"])
def test_a_payment_into_another_account(banks: Banks, name: str) -> None:
    """The bank only lists it where it left. The second one goes where the first was put."""
    into = {"Mortgage": MORTGAGE, "Brokerage": BROKERAGE}[name]
    day = banks.day
    ids = banks.plaid.ids(day(-30), day(0), 0)
    again = {"name": "Home Lender", "merchant_name": None}
    again |= {"original_description": "Home Lender"}
    banks.plaid.tell("transactions", leave_out=[ids["Late Kiosk"]])
    banks.bring_in(PLATYPUS, new("Checking", name))
    held = banks.books.balance(into)
    lines = f"{day(-7)} * Home Lender\n    {CHECKING}  -1200 USD\n    {into}"
    banks.rewrite("Home Lender", lines)

    banks.plaid.tell("transactions", change={ids["Late Kiosk"]: again})
    assert banks.sync_at(PLATYPUS)["added"] == 1

    payment = seen(day(-3), "Home Lender", "-9.99", CHECKING, into)
    assert payment in banks.listed()
    assert banks.books.balance(into) == held  # which is still what the bank says


@pytest.mark.parametrize("banks", [{QUIET: "3"}], indirect=True, ids=[""])
def test_an_account_with_another_id(banks: Banks) -> None:
    """Plaid couldn't match it after a login. It continues, with nothing twice.

    To the app, it's one that came later, so it waits until nothing new has come for a while.
    """
    day = banks.day
    ids = banks.plaid.ids(day(-30), day(0), 0)
    banks.plaid.tell("transactions", leave_out=[ids["Late Kiosk"]])
    banks.bring_in(PLATYPUS, new("Checking", "Savings"))
    shop = banks.entry("Green Basket")
    banks.app.delete(shop["id"], expected=shop["text"])
    lines = (
        f"{day(-20)} * Pay, with a bonus\n    {CHECKING}  2350 USD\n    Income:Unknown"
    )
    banks.rewrite("Birch & Co", lines)
    before = banks.listed()

    [old] = [a["id"] for a in banks.at(PLATYPUS)["accounts"] if a["name"] == "Checking"]
    banks.plaid.tell("ids", **{old: "AnotherIdForTheSameAccount"})
    answer = banks.sync_at(PLATYPUS)
    assert (answer["added"], answer["connection"]["problem"]) == (0, None)
    two = {
        a["account"]: a
        for a in answer["connection"]["accounts"]
        if a["name"] == "Checking"
    }
    assert two.keys() == {CHECKING, None}
    assert "list" in two[CHECKING]["problem"]["message"]
    assert two[None]["problem"] is None

    path = f"/api/connections/{answer['connection']['id']}/accounts"
    choice = {"id": two[None]["id"], "account": CHECKING}
    body = {"since": day(-30), "accounts": [choice]}
    banks.plaid.tell("transactions")
    banks.plaid.tell("behind", heard=datetime.now(UTC).isoformat())
    answer = banks.app.send("POST", path, body)

    assert (answer["added"], answer["moves"]) == (1, 0)
    kiosk = seen(day(-3), "Late Kiosk", "-9.99", CHECKING, SPENT)
    listed = banks.listed()
    assert [entry for entry in listed if entry != kiosk] == before
    assert kiosk in listed
    checking = [a for a in banks.at(PLATYPUS)["accounts"] if a["account"] == CHECKING]
    assert [(a["id"], a["problem"]) for a in checking] == [(two[None]["id"], None)]
    assert banks.sync_at(PLATYPUS)["added"] == 0


def posted_together(banks: Banks) -> list[dict[str, Any]]:
    """From now on, four of the purchases posted three days ago. SimpleFIN says only that."""
    day = banks.day
    happened = {"Tea Stall": -4, "To travel": -5, "To the other app": -6}
    sent = banks.plaid.transactions(day(-30), day(0), 0)
    change = {
        t["transaction_id"]: {
            "date": day(-3),
            "authorized_date": day(happened[t["name"]]),
        }
        for t in sent
        if t["name"] in happened
    }
    assert len(change) == 4
    banks.plaid.tell("transactions", change=change)
    return [
        moved(t["transaction_id"][-8:], day(-3), str(-t["amount"]), t["name"])
        | {"transacted_at": None}
        for t in sent
        if t["transaction_id"] in change
    ]


def test_from_simplefin_to_plaid(banks: Banks) -> None:
    """Nothing comes in twice, not even on the latest day, and what was deleted stays away."""
    has = posted_together(banks)
    banks.reports(account("Checking", "500.00", *has))
    banks.start("Checking")
    gone = banks.entry("To the other app")
    banks.app.delete(gone["id"], expected=gone["text"])
    before = banks.listed()
    assert [entry.date for entry in before] == [banks.day(-3)] * 3
    path = f"/api/connections/{banks.connection()['id']}"
    banks.app.without_content("DELETE", path, {})

    here = "Assets:River Bank:Checking"
    assert banks.bring_in(PLATYPUS, {"Checking": here})["added"] == 1

    kiosk = seen(banks.day(-3), "Late Kiosk", "-9.99", here, SPENT)
    assert banks.listed() == in_order([*before, kiosk])
    assert banks.sync_at(PLATYPUS)["added"] == 0


def test_redo_after_going_to_plaid(banks: Banks) -> None:
    """What was undone came in through Plaid meanwhile, so it can't come a second time."""
    has = posted_together(banks)
    first = moved("first", banks.day(-9), "-1.00", "First")
    banks.reports(account("Checking", "500.00", first))
    banks.start("Checking")
    banks.reports(account("Checking", "400.00", first, *has))
    assert banks.sync()["added"] == 4
    banks.app.undo(banks.app.changes()[0]["id"])
    undone = banks.app.changes()[0]["id"]
    path = f"/api/connections/{banks.connection()['id']}"
    banks.app.without_content("DELETE", path, {})

    here = "Assets:River Bank:Checking"
    banks.bring_in(PLATYPUS, {"Checking": here})
    before = banks.listed()
    amounts = [entry.changes[here] for entry in before]
    assert amounts.count(Decimal("-5.50")) == 2
    banks.app.refused("POST", f"/api/history/{undone}/undo", {}, status=409)
    assert banks.listed() == before
