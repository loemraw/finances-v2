"""Later syncs: what's new comes in once, and what someone did stays."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from .banks import (
    BROKERAGE,
    CHECKING,
    EARNED,
    MORTGAGE,
    PLATYPUS,
    SPENT,
    Banks,
    in_order,
    new,
    seen,
)


def test_only_what_is_new(banks: Banks) -> None:
    day = banks.day
    ids = banks.plaid.ids(day(-30), day(0), 0)
    banks.plaid.tell("transactions", leave_out=[ids["Late Kiosk"]])
    banks.bring_in(PLATYPUS, new("Checking", "Card"))
    basket = f"{day(-12)} * Someone's basket  ; with Kim\n    {CHECKING}  -86.40 USD\n"
    banks.rewrite("Green Basket", f"{basket}    Expenses:Unknown  86.40 USD")
    shoes = banks.entry("Shoes")
    banks.app.delete(shoes["id"], expected=shoes["text"])
    before = banks.listed()
    assert "Shoes" not in {entry.text for entry in before}

    banks.plaid.works()
    assert banks.sync_at(PLATYPUS)["added"] == 1

    kiosk = seen(day(-3), "Late Kiosk", "-9.99", CHECKING, SPENT)
    assert banks.listed() == in_order([*before, kiosk])
    changes = banks.app.changes()
    assert banks.sync_at(PLATYPUS)["added"] == 0
    assert banks.app.gained(changes) == 0


@pytest.mark.parametrize(
    ("edited", "sent_again", "added"),
    [
        pytest.param(False, {}, 0, id="untouched"),
        pytest.param(True, {}, 0, id="edited"),
        pytest.param(True, {"date": -5, "authorized_date": -5}, 0, id="five days"),
        pytest.param(False, {"date": -4, "authorized_date": -4}, 1, id="six days"),
        pytest.param(False, {"amount": 86.41}, 1, id="another amount"),
    ],
)
def test_a_transaction_that_plaid_replaced(
    banks: Banks, edited: bool, sent_again: dict[str, float], added: int
) -> None:
    """It posted ten days ago. Plaid takes it back, and sends it with another id."""
    day = banks.day
    ids = banks.plaid.ids(day(-30), day(0), 0)
    banks.bring_in(PLATYPUS, new("Checking"))
    if edited:
        banks.rewrite(
            "Green Basket",
            f"{day(-12)} * Food\n    {CHECKING}  -86.40 USD\n    Expenses:Unknown",
        )
    before = banks.listed()

    again = {
        field: value if field == "amount" else day(int(value))
        for field, value in sent_again.items()
    }
    change = {ids["Green Basket"]: {"transaction_id": "another", **again}}
    banks.plaid.tell("transactions", change=change)
    assert banks.sync_at(PLATYPUS)["added"] == added
    listed = banks.listed()
    assert len(listed) == len(before) + added
    assert [entry for entry in listed if entry in before] == before
    assert banks.sync_at(PLATYPUS)["added"] == 0


def test_one_of_two_alike_is_replaced(banks: Banks) -> None:
    day = banks.day
    alike = [
        sent["transaction_id"]
        for sent in banks.plaid.transactions(day(-30), day(0), 0)
        if sent["name"] == "Tea Stall"
    ]
    assert len(alike) == 2
    banks.bring_in(PLATYPUS, new("Checking"))
    before = banks.listed()
    banks.plaid.tell("transactions", change={alike[0]: {"transaction_id": "another"}})
    assert banks.sync_at(PLATYPUS)["added"] == 0
    assert banks.listed() == before


def test_a_second_one_alike_isnt_a_replacement(banks: Banks) -> None:
    """The first is still there, so this is one more."""
    day = banks.day
    alike = [
        sent["transaction_id"]
        for sent in banks.plaid.transactions(day(-30), day(0), 0)
        if sent["name"] == "Tea Stall"
    ]
    banks.plaid.tell("transactions", leave_out=alike[1:])
    banks.bring_in(PLATYPUS, new("Checking"))
    banks.plaid.works()
    assert banks.sync_at(PLATYPUS)["added"] == 1
    teas = [e for e in banks.listed() if e.changes.get(CHECKING) == Decimal("-5.5")]
    assert len(teas) == 2


@pytest.mark.parametrize("heard", [-25, None])
def test_a_bank_that_is_weeks_behind(banks: Banks, heard: int | None) -> None:
    """Something else is new meanwhile. What the bank sends weeks later still comes in."""
    day = banks.day
    ids = banks.plaid.ids(day(-30), day(0), 0)
    late = [ids[text] for text in ("Birch & Co", "Green Basket", "Late Kiosk")]
    at = {a["name"]: a["id"] for a in banks.at(PLATYPUS)["accounts"]}
    behind = {at["Checking"]: -1253.51}  # 1000.10 - 2350 + 86.40 + 9.99
    # At this time of the day, so that it's that day in any time zone.
    ago = None if heard is None else datetime.now(UTC) + timedelta(days=heard)
    since = ago and ago.isoformat()
    banks.plaid.tell("transactions", leave_out=late)
    old = behind | {at["Brokerage"]: 4000.13}
    banks.plaid.tell("behind", heard=since, balances=old)
    banks.bring_in(PLATYPUS, new("Checking", "Brokerage", "Mortgage"))
    assert banks.books.balance(BROKERAGE)["USD"] == Decimal("1503.63")
    banks.plaid.tell("behind", heard=since, balances=behind)
    assert banks.sync_at(PLATYPUS)["balances"] == 1
    assert banks.books.balance(BROKERAGE)["USD"] == Decimal("2503.63")
    assert banks.books.balance(CHECKING) == {"USD": Decimal("-1253.51")}
    if heard is not None:
        accounts = banks.app.accounts()
        updated = [accounts[a]["updated"] for a in (CHECKING, MORTGAGE)]
        assert updated == [day(heard)] * 2  # the second has no transactions
    before = banks.listed()

    banks.plaid.works()
    assert banks.sync_at(PLATYPUS)["added"] == 3

    came = [
        seen(day(-20), "Birch & Co", "2350", CHECKING, EARNED),
        seen(day(-12), "Green Basket", "-86.40", CHECKING, SPENT),
        seen(day(-3), "Late Kiosk", "-9.99", CHECKING, SPENT),
    ]
    assert banks.listed() == in_order([*before, *came])
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}
    assert banks.sync_at(PLATYPUS)["added"] == 0
