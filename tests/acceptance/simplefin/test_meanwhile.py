"""What someone saves while a sync is working stays, and so does what the sync brings."""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal

import httpx

from .bank import (
    CARD,
    CHECKING,
    EARNED,
    SAVINGS,
    SPENT,
    UNEXPLAINED,
    Bank,
    Seen,
    account,
    in_order,
    moved,
    seen,
)

RENT, FUN = "Expenses:Rent", "Expenses:Fun"


def start(bank: Bank) -> list[Seen]:
    """Books with two transactions, and a bank with more. Returns what the next sync brings.

    One of them arrives on the card just as "Autopay" left the checking account.
    """
    day = bank.day
    old = [
        moved("1", day(-6), "-200.00", "Autopay"),
        moved("2", day(-5), "-10.00", "Kiosk"),
    ]
    bank.reports(
        account("Checking", "300.00", *old),
        account("Card", "-210.00"),
        account("Savings", "50.00"),
    )
    bank.start("Checking", "Card", "Savings")
    bank.write(accounts=f"account {RENT}\naccount {FUN}\n")
    bank.app.get("/api/history")  # which records that

    new = [moved(f"n{n}", day(-1), "-1.00", f"Tea {n:02}") for n in range(40)]
    bank.reports(
        account("Checking", "260.00", *old, *new),
        account("Card", "-10.00", moved("1", day(-3), "200.00", "Thank you")),
        account("Savings", "50.00"),
    )
    return [
        seen(day(-3), "Thank you", "200", CARD, EARNED),
        *(seen(day(-1), f"Tea {n:02}", "-1", CHECKING, SPENT) for n in range(40)),
    ]


@contextmanager
def syncing(bank: Bank) -> Iterator[Future[httpx.Response]]:
    """While the block runs, a sync waits for the bank. The bank answers when it's told to."""
    path = f"/api/connections/{bank.connection()['id']}/sync"
    asked = len(bank.asked())
    bank.tell("set-state", delay=60)
    with ThreadPoolExecutor() as pool:
        try:
            sync = pool.submit(bank.app.client.post, path, json={})
            deadline = time.monotonic() + 20
            while len(bank.asked()) == asked and time.monotonic() < deadline:
                time.sleep(0.05)
            yield sync
        finally:
            bank.tell("set-state", delay=0)
        sync.result()
    assert len(bank.asked()) == asked + 1


def assert_brought(sync: Future[httpx.Response]) -> None:
    answer = sync.result()
    assert answer.status_code == 200, answer.text
    # Autopay isn't a move any more, because someone has changed it.
    assert (answer.json()["added"], answer.json()["moves"]) == (41, 0)


def test_saving_in_the_app(bank: Bank) -> None:
    brought = start(bank)
    app, day, before = bank.app, bank.day, bank.app.changes()
    autopay, kiosk = (bank.entry(text)["id"] for text in ("Autopay", "Kiosk"))

    def categorize(entry_id: str, category: str) -> None:
        body = {"expected": app.text(entry_id), "category": category}
        app.send("PATCH", f"/api/transactions/{entry_id}", body)

    with syncing(bank) as sync:
        categorize(autopay, RENT)
        app.update(SAVINGS, asset="USD", quantity="75.00")
        assert not sync.done()  # neither of them waited for it

        # Someone goes on while the bank's answer is worked into the books.
        bank.tell("set-state", delay=0)
        saves = 2
        while not sync.done():
            categorize(kiosk, (FUN, RENT)[saves % 2])
            saves += 1

    assert_brought(sync)
    assert bank.listed() == in_order(
        [
            seen(day(-6), "Autopay", "-200", CHECKING, RENT),
            seen(day(-5), "Kiosk", "-10", CHECKING, (RENT, FUN)[saves % 2]),
            *brought,
        ]
    )
    assert bank.books.balance(CHECKING) == {"USD": Decimal(260)}
    assert bank.books.balance(SAVINGS) == {"USD": Decimal(75)}
    assert bank.books.balance(UNEXPLAINED) == {"USD": Decimal(-25)}
    assert app.gained(before) == saves + 1
    assert bank.sync()["added"] == 0


def test_editing_a_file_by_hand(bank: Bank) -> None:
    brought = start(bank)
    day, before = bank.day, bank.app.changes()
    entry = bank.entry("Autopay")

    with syncing(bank) as sync:
        changed = entry["text"].replace(SPENT, RENT)
        bank.books.edit(entry["file"], entry["text"], changed)
        bank.write(entries=f"{day(-2)} * Market\n    {FUN}  7 USD\n    {SAVINGS}\n")

    assert_brought(sync)
    assert bank.listed() == in_order(
        [
            seen(day(-6), "Autopay", "-200", CHECKING, RENT),
            seen(day(-5), "Kiosk", "-10", CHECKING, SPENT),
            Seen(day(-2), "*", "Market", {FUN: Decimal(7), SAVINGS: Decimal(-7)}),
            *brought,
        ]
    )
    # What was written by hand is a change of its own, so undoing the sync leaves it.
    assert bank.app.gained(before) == 2
    bank.app.undo(bank.app.changes()[0]["id"])
    assert [entry.text for entry in bank.listed()] == ["Autopay", "Kiosk", "Market"]
    assert bank.books.balance(RENT) == {"USD": Decimal(200)}


def test_undoing_the_sync_before(bank: Bank) -> None:
    """The bank was asked for less than what's missing after that. Nothing gets lost."""
    day = bank.day
    has = [moved("1", day(-55), "-20", "Cinema"), moved("2", day(-2), "-5", "Tea")]
    # The card has a problem at first, so all of it comes with the second sync.
    problem = {"code": "act.failed", "msg": "Try later", "account_id": "ACT-Card"}
    bank.reports(account("Card", "-25"), errors=[problem | {"conn_id": "CON-river"}])
    bank.start("Card", since=-60)
    bank.reports(account("Card", "-25", *has))
    assert bank.sync()["added"] == 2
    everything = bank.listed()
    bank.reports(account("Card", "-28", *has, moved("3", day(-1), "-3", "Bar")))

    with syncing(bank):
        bank.app.undo(bank.app.changes()[0]["id"])
    bank.sync()

    bar = seen(day(-1), "Bar", "-3", CARD, SPENT)
    assert bank.listed() == [*everything, bar]
    assert bank.books.balance(CARD) == {"USD": Decimal(-28)}
