"""Accounts that the bank shares later or again, whose history comes only bit by bit.

Whatever happens meanwhile, no transaction may be missing for good. The balance alone doesn't show it,
because an opening balance would make up for it.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from .banks import (
    CARD,
    CHECKING,
    PLATYPUS,
    QUIET,
    SAVINGS,
    STILL_COMING,
    WAIT,
    Banks,
    account,
    is_out,
    left,
    new,
    opening,
)

LONG_AGO = -60
WEEKS_AGO = timedelta(days=25)  # longer than what every sync asks for again


def of_savings(banks: Banks) -> list[Decimal]:
    return sorted(e.changes[SAVINGS] for e in banks.listed() if SAVINGS in e.changes)


def share_savings_later(banks: Banks) -> dict[str, str]:
    """Someone chooses it at the bank just now, which lists it at once, without its history.

    Nothing can be chosen in the sandbox without a browser, so it's hidden at first. It comes with an
    id that the app hasn't seen, or else it would be one that was shared before. The answer has the
    ids of its transactions by their text.
    """
    connection = banks.at(PLATYPUS)
    [savings] = [a["id"] for a in connection["accounts"] if a["name"] == "Savings"]
    banks.plaid.tell("hide", accounts=[savings])
    banks.bring_in(PLATYPUS, new("Checking"))
    names = {a["name"] for a in banks.sync_at(PLATYPUS)["connection"]["accounts"]}
    assert "Checking" in names and "Savings" not in names

    sent = banks.plaid.transactions(banks.day(LONG_AGO), banks.day(0), 0)
    ids = {t["name"]: t["transaction_id"] for t in sent if t["account_id"] == savings}
    assert set(ids) == {"Old gift", "From checking", "Thanks"}

    banks.open_page(connection["id"])
    banks.plaid.tell("transactions", leave_out=list(ids.values()))
    banks.plaid.tell("hide", accounts=[])
    banks.plaid.tell("ids", **{savings: "NeverSeenBefore"})
    # Plaid's page says that it worked, and asks for a phone number. Many close it there.
    banks.plaid.person("finish", until="connected")
    answer = banks.finish()
    assert [c["id"] for c in answer["connections"]] == [connection["id"]]
    assert (answer["gave_up"], answer["waiting"]) == (False, False)
    assert len(banks.connections()) == 2
    return ids


def has_heard(banks: Banks, *, but_not: Sequence[str] = ()) -> None:
    """Plaid got something from the bank just now, and lacks these."""
    banks.plaid.tell("transactions", leave_out=but_not)
    banks.plaid.tell("behind", heard=datetime.now(UTC).isoformat())


def try_savings(banks: Banks) -> dict[str, Any] | None:
    """Brings it in, and answers with its problem."""
    answer = banks.bring_in(PLATYPUS, new("Savings"), since=LONG_AGO)
    accounts = {a["name"]: a for a in answer["connection"]["accounts"]}
    problem: dict[str, Any] | None = accounts["Savings"]["problem"]
    return problem


def savings_is_whole(banks: Banks, first: str, *, without: str = "") -> None:
    """With each of what Plaid has, and nothing twice after another sync."""
    assert banks.sync_at(PLATYPUS)["added"] == 0
    listed = [entry.changes for entry in banks.listed()]
    its = sorted(changes[SAVINGS] for changes in listed if SAVINGS in changes)
    sent = banks.expected({"Savings": SAVINGS}, 0, since=LONG_AGO)
    assert its == sorted(e.changes[SAVINGS] for e in sent if e.text != without)
    assert banks.books.balance(SAVINGS) == {"USD": Decimal("5000.01")}
    assert banks.says(SAVINGS) == (Decimal("5000.01"), False)
    assert opening(banks, SAVINGS) == (banks.day(LONG_AGO - 1), Decimal(first))
    # The other half of one of them came in long before.
    [moved] = [changes for changes in listed if {SAVINGS, CHECKING} <= set(changes)]
    assert moved == {SAVINGS: Decimal(200), CHECKING: Decimal(-200)}
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}


@pytest.mark.parametrize("banks", [{WAIT: "1"}], indirect=True, ids=[""])
def test_an_account_that_is_shared_later(banks: Banks) -> None:
    """Plaid has nothing of it at first, then the last 30 days, and says neither time."""
    ids = share_savings_later(banks)
    before = banks.books.files()

    def stays_out() -> None:
        problem = try_savings(banks)
        assert problem and problem["message"] == STILL_COMING
        is_out(banks, "Savings")
        assert banks.books.files() == before

    stays_out()
    has_heard(banks, but_not=[ids["Old gift"]])
    stays_out()
    has_heard(banks)
    assert try_savings(banks) is None
    assert banks.at(PLATYPUS)["problem"] is None
    savings_is_whole(banks, "4699.00")


@pytest.mark.parametrize("banks", [{WAIT: "1", QUIET: "20"}], indirect=True, ids=[""])
def test_an_account_with_only_recent_transactions(banks: Banks) -> None:
    """There's never anything older, so it's enough that nothing new has come for a while."""
    ids = share_savings_later(banks)
    has_heard(banks, but_not=[ids["Old gift"]])
    started = time.monotonic()
    problem = try_savings(banks)
    assert problem and problem["message"] == STILL_COMING
    is_out(banks, "Savings")
    banks.stack.restart()
    # The time goes on meanwhile. Neither that nor another try starts it again.
    while try_savings(banks):
        assert time.monotonic() - started < 60
        time.sleep(1)
    assert time.monotonic() - started > 19
    savings_is_whole(banks, "4799.00", without="Old gift")


@pytest.mark.parametrize("banks", [{WAIT: "1"}], indirect=True, ids=[""])
def test_an_account_from_today_on(banks: Banks) -> None:
    """It needs no history, so it isn't waited for. What comes of it later is in the balance."""
    share_savings_later(banks)
    answer = banks.bring_in(PLATYPUS, new("Savings"), since=0)
    assert all(a["problem"] is None for a in answer["connection"]["accounts"])
    has_heard(banks)
    assert banks.sync_at(PLATYPUS)["added"] == 0
    assert not [e for e in banks.listed() if SAVINGS in e.changes]
    assert banks.books.balance(SAVINGS) == {"USD": Decimal("5000.01")}
    assert opening(banks, SAVINGS) == (banks.day(-1), Decimal("5000.01"))


@pytest.mark.parametrize("banks", [{WAIT: "1"}], indirect=True, ids=[""])
def test_first_from_today_on_and_then_with_its_history(banks: Banks) -> None:
    ids = share_savings_later(banks)
    answer = banks.bring_in(PLATYPUS, new("Savings"), since=0)
    assert all(a["problem"] is None for a in answer["connection"]["accounts"])
    banks.app.undo(banks.app.changes()[0]["id"])
    assert SAVINGS not in banks.app.accounts()

    for but_not in (list(ids.values()), [ids["Old gift"]]):
        problem = try_savings(banks)
        assert problem and problem["message"] == STILL_COMING
        assert SAVINGS not in banks.app.accounts()
        has_heard(banks, but_not=but_not)
    has_heard(banks)
    assert try_savings(banks) is None
    savings_is_whole(banks, "4699.00")


@pytest.mark.parametrize("banks", [{WAIT: "1", QUIET: "30"}], indirect=True, ids=[""])
@pytest.mark.parametrize("is_finished", [False, True])
def test_taken_back_and_shared_again(banks: Banks, is_finished: bool) -> None:
    """What happened in between comes in, and so does what was missing when a sync saw it first.

    Either that sync runs before they're done at Plaid, or after it, when there's one transaction from
    long before. The books have that one already, so it says nothing about the time in between.
    """
    connection = banks.at(PLATYPUS)["id"]
    [savings] = [
        a["id"] for a in banks.at(PLATYPUS)["accounts"] if a["name"] == "Savings"
    ]
    sent = banks.plaid.transactions(banks.day(LONG_AGO), banks.day(0), 0)
    ids = {t["name"]: t["transaction_id"] for t in sent if t["account_id"] == savings}
    in_between = [ids["Thanks"], ids["From checking"]]
    day = banks.day(-20)
    change = {ids["Thanks"]: {"date": day, "authorized_date": day}}

    def bank_sends(but_not: list[str]) -> None:
        banks.plaid.tell("transactions", leave_out=but_not, change=change)

    bank_sends(in_between)
    heard = (datetime.now(UTC) - WEEKS_AGO).isoformat()
    banks.plaid.tell("behind", heard=heard, balances={savings: 4799.00})
    assert try_savings(banks) is None
    assert of_savings(banks) == [Decimal(100)]
    assert banks.books.balance(SAVINGS) == {"USD": Decimal(4799)}

    banks.open_page(connection)
    banks.plaid.tell("hide", accounts=[savings])
    banks.plaid.person("finish")
    assert not banks.finish()["waiting"]
    banks.plaid.tell("behind", heard=datetime.now(UTC).isoformat())
    banks.sync_at(PLATYPUS)

    banks.open_page(connection)
    banks.plaid.tell("hide", accounts=[])
    if is_finished:
        bank_sends(in_between)
        banks.plaid.person("finish", oauth=True)
        assert not banks.finish()["waiting"]
        banks.sync_at(PLATYPUS)
    else:
        bank_sends(list(ids.values()))
        banks.sync_at(PLATYPUS)
        banks.plaid.person("finish")
        assert not banks.finish()["waiting"]
    # Plaid gets it in two parts. The time starts again with the second.
    for but_not in ([ids["Thanks"]], []):
        bank_sends(but_not)
        banks.plaid.tell("behind", heard=datetime.now(UTC).isoformat())
        banks.sync_at(PLATYPUS)

    whole = [Decimal("1.01"), Decimal(100), Decimal(200)]
    deadline = time.monotonic() + 60
    while of_savings(banks) != whole:
        assert time.monotonic() < deadline, of_savings(banks)
        time.sleep(1)
        banks.sync_at(PLATYPUS)
    assert banks.books.balance(SAVINGS) == {"USD": Decimal("5000.01")}
    assert banks.says(SAVINGS) == (Decimal("5000.01"), False)
    assert banks.sync_at(PLATYPUS)["added"] == 0


@pytest.mark.parametrize("banks", [{WAIT: "1", QUIET: "5"}], indirect=True, ids=[""])
def test_already_here_while_it_waits(banks: Banks) -> None:
    """Plaid took it for another account when it was shared again, and has no history of it yet."""
    assert try_savings(banks) is None
    before = of_savings(banks)
    assert len(before) == 3
    connection = banks.at(PLATYPUS)
    [savings] = [a["id"] for a in connection["accounts"] if a["name"] == "Savings"]
    sent = banks.plaid.transactions(banks.day(LONG_AGO), banks.day(0), 0)
    its = [t["transaction_id"] for t in sent if t["account_id"] == savings]

    banks.open_page(connection["id"])
    banks.plaid.tell("ids", **{savings: "another"})
    banks.plaid.tell("transactions", leave_out=its)
    banks.plaid.person("finish")
    assert not banks.finish()["waiting"]
    banks.sync_at(PLATYPUS)
    path = f"/api/connections/{connection['id']}/accounts"
    here = {"id": "another", "account": SAVINGS}
    chosen = [here, *banks.chosen(PLATYPUS, new("Card"))]
    body = {"since": banks.day(-30), "accounts": chosen}
    answer = banks.app.send("POST", path, body)
    accounts = {a["id"]: a for a in answer["connection"]["accounts"]}
    assert accounts["another"]["account"] is None
    assert accounts["another"]["problem"]["message"] == STILL_COMING
    assert answer["connection"]["problem"] is None  # the card is in
    assert banks.books.balance(CARD) == {"USD": Decimal("-300.25")}
    assert of_savings(banks) == before

    has_heard(banks)
    deadline = time.monotonic() + 40
    while accounts["another"]["problem"]:
        assert time.monotonic() < deadline
        time.sleep(1)
        answer = banks.app.send("POST", path, body | {"accounts": [here]})
        accounts = {a["id"]: a for a in answer["connection"]["accounts"]}
    assert (accounts["another"]["account"], accounts["another"]["problem"]) == (
        SAVINGS,
        None,
    )
    assert banks.sync_at(PLATYPUS)["added"] == 0
    assert of_savings(banks) == before
    assert banks.books.balance(SAVINGS) == {"USD": Decimal("5000.01")}


def test_undoing_a_sync_from_before_connecting_again(new_app: Banks) -> None:
    """It waits for the newer ones as always, and what was undone comes back."""
    banks = new_app
    checking = account(
        *("Checking", "depository", 71.5),
        left(3, "Tea Stall", banks.day(-40)),
        left(-20, "Refund", banks.day(-20)),
    )
    [first] = banks.connect_at(PLATYPUS, checking)["accounts"]
    banks.plaid.wait_for_history()
    ids = banks.plaid.ids(banks.day(LONG_AGO), banks.day(0))
    banks.plaid.tell("transactions", leave_out=[ids["Refund"]])
    heard = (datetime.now(UTC) - WEEKS_AGO).isoformat()
    banks.plaid.tell("behind", heard=heard, balances={first["id"]: 51.5})
    banks.bring_in(PLATYPUS, new("Checking"), since=LONG_AGO)
    assert banks.books.balance(CHECKING) == {"USD": Decimal("51.5")}

    banks.plaid.works()
    assert banks.sync_at(PLATYPUS)["added"] == 1
    synced = banks.app.changes()[0]["id"]
    everything = banks.listed()
    assert banks.books.balance(CHECKING) == {"USD": Decimal("71.5")}

    banks.disconnect(PLATYPUS)
    banks.connect_at(PLATYPUS, checking)
    banks.plaid.wait_for_history()
    banks.bring_in(PLATYPUS, {"Checking": CHECKING})
    assert banks.sync_at(PLATYPUS)["added"] == 0
    assert banks.listed() == everything

    before = banks.books.files()
    path = f"/api/history/{synced}/undo"
    assert banks.app.refused("POST", path, {}, status=409)
    assert banks.books.files() == before
    banks.app.undo(banks.app.changes()[0]["id"])  # connecting again
    banks.app.undo(synced)
    assert len(banks.listed()) == len(everything) - 1
    assert banks.bring_in(PLATYPUS, {"Checking": CHECKING})["added"] == 1
    assert banks.listed() == everything
    assert banks.books.balance(CHECKING) == {"USD": Decimal("71.5")}
    assert banks.sync_at(PLATYPUS)["added"] == 0
