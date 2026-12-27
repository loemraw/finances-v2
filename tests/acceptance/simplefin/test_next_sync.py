"""Syncing again: only what's new comes in, and what a person did stays."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any

from ..driver import number
from .bank import (
    BROKERAGE,
    CARD,
    CHECKING,
    EARNED,
    SPENT,
    UNEXPLAINED,
    Bank,
    Seen,
    account,
    in_order,
    midnight,
    moved,
    seen,
    shares,
)


def test_only_what_is_new(bank: Bank) -> None:
    """Also with the same id in two accounts, and right after a first sync."""
    day = bank.day
    # What the opening balances have already. The next sync asks for these days again.
    old = [moved("0", day(-7), "-99.00", "Too old"), moved("00", day(-6), "7", "Old")]
    first = moved("1", day(-5), "-10.00", "Kiosk")
    bus = moved("7", day(-3), "-3.00", "Bus")
    other = moved("1", day(-4), "-20.00", "Cinema")
    bank.reports(
        account("Checking", "100.00", *old, first, bus),
        account("Card", "-20.00", other),
    )
    bank.start("Checking", "Card", since=-5)
    came_first = [
        seen(day(-5), "Kiosk", "-10", CHECKING, SPENT),
        seen(day(-4), "Cinema", "-20", CARD, SPENT),
        seen(day(-3), "Bus", "-3", CHECKING, SPENT),
    ]
    assert bank.listed() == came_first

    # Nothing new: nothing is written.
    before = bank.books.files(), bank.books.head()
    answer = bank.sync()
    assert (answer["added"], answer["moves"], answer["balances"]) == (0, 0, 0)
    assert (bank.books.files(), bank.books.head()) == before

    # One is late, but not too old. Another has the id of one the other account had before.
    late = moved("2", day(-5), "-1.00", "Late")
    bank.reports(
        account(
            "Checking",
            "104.00",
            *old,
            first,
            bus,
            late,
            moved("3", day(-1), "5", "Gift"),
        ),
        account("Card", "-22.00", other, moved("7", day(-1), "-2.00", "Tea")),
    )
    changes = bank.app.changes()
    answer = bank.sync()

    assert (answer["added"], answer["moves"]) == (3, 0)
    assert bank.listed() == in_order(
        [
            *came_first,
            seen(day(-5), "Late", "-1", CHECKING, SPENT),
            seen(day(-1), "Gift", "5", CHECKING, EARNED),
            seen(day(-1), "Tea", "-2", CARD, SPENT),
        ]
    )
    assert bank.books.balance(CHECKING) == {"USD": Decimal(104)}
    assert bank.books.balance(CARD) == {"USD": Decimal(-22)}
    assert bank.app.gained(changes) == 1
    message = bank.app.changes()[0]["message"]
    assert message.startswith("Sync SimpleFIN: 3 new transactions")


def test_what_a_person_did_stays(bank: Bank) -> None:
    day = bank.day
    names = ("Edited", "Moved", "Sorted", "Deleted", "Untouched")
    everything = [
        moved(f"t-{name}", day(-n), f"-{n}.00", name)
        for n, name in enumerate(names, start=2)
    ]
    bank.reports(account("Checking", "500.00", *everything))
    bank.start("Checking")

    bank.write(accounts="account Expenses:Food\n")
    bank.rewrite("Edited", f"{day(-2)} * My words\n    {CHECKING}  -7 USD\n    {SPENT}")
    entry = bank.entry("Moved")
    bank.books.edit(
        entry["file"], entry["text"], entry["text"].replace(day(-3), day(-40))
    )
    entry = bank.entry("Sorted")
    bank.books.edit(
        entry["file"],
        entry["text"],
        entry["text"].replace(SPENT, "Expenses:Food") + "\n    ; for the party",
    )
    entry = bank.entry("Deleted")
    bank.app.delete(entry["id"], expected=entry["text"])
    left = bank.listed()
    assert len(left) == 4
    kept = {path: text for path, text in bank.books.files().items() if "/" in path}

    # The bank has them all again, and has changed its mind about some.
    for transaction in everything:
        transaction["description"] = "BANK SAYS " + transaction["description"]
        transaction["amount"] = "-77.00"
        transaction["posted"] += 24 * 60 * 60
    new = moved("new", day(-1), "-1.00", "New")
    bank.reports(account("Checking", "499.00", *everything, new))
    assert bank.sync()["added"] == 1

    assert bank.listed() == in_order(
        [*left, seen(day(-1), "New", "-1", CHECKING, SPENT)]
    )
    now = bank.books.files()
    for path, text in kept.items():  # not a character of the others is different
        assert all(block in now[path] for block in text.split("\n\n"))
    assert bank.sync()["added"] == 0


def test_categories_come_from_the_payee(bank: Bank) -> None:
    day = bank.day
    names = "Expenses:Food", "Expenses:Dining", "Expenses:Fun", "Income:Salary"
    declared = "".join(f"account {name}\n" for name in ("Assets:Cash", *names))

    def cash(when: int, mark: str, text: str, category: str) -> str:
        return f"{day(when)} {mark}{text}\n    Assets:Cash  -1 USD\n    {category}\n\n"

    bank.write(
        accounts="commodity 1,000.00 USD\n" + declared,
        entries=cash(-60, "* ", "Green Basket", "Expenses:Food")
        + cash(-50, "* ", "Green Basket | till 4", "Expenses:Dining")
        # Later, but nobody has looked at it yet.
        + cash(-40, "! ", "Green Basket", "Expenses:Fun")
        + cash(-40, "! ", "Lantern", "Expenses:Fun")
        + cash(-40, "* ", "Birch & Co", "Income:Salary"),
    )
    before = bank.listed()
    bank.reports(
        account(
            "Checking",
            "10.00",
            moved("1", day(-5), "-9.00", "Green Basket", description="GREEN #212"),
            moved("2", day(-4), "2.00", "Green Basket", description="REFUND"),
            moved("3", day(-3), "-4.00", "Lantern"),
            moved("4", day(-2), "900.00", "Birch & Co"),
            moved("5", day(-1), "-3.00", "Green"),
        )
    )

    bank.start("Checking")

    assert [entry for entry in bank.listed() if entry not in before] == [
        seen(day(-5), "Green Basket | GREEN #212", "-9", CHECKING, "Expenses:Dining"),
        seen(day(-4), "Green Basket | REFUND", "2", CHECKING, "Expenses:Dining"),
        seen(day(-3), "Lantern", "-4", CHECKING, SPENT),
        seen(day(-2), "Birch & Co", "900", CHECKING, "Income:Salary"),
        seen(day(-1), "Green", "-3", CHECKING, SPENT),
    ]


def test_what_a_brokerage_account_holds_changes(bank: Bank) -> None:
    def brokerage(balance: str, *holdings: dict[str, Any]) -> dict[str, Any]:
        inside = moved("in", bank.day(-2), "-9.00", "Inside")
        name = "Summit Investments"
        return account("Brokerage", balance, inside, bank=name, holdings=holdings)

    bank.reports(
        brokerage("4100.00", shares("VTI", "10", "3000"), shares("BND", "10", "1000"))
    )
    bank.start("Brokerage")

    # Some of one was bought and all of the other sold, and the price is another.
    bank.reports(brokerage("4250.00", shares("VTI", "12", "3720.00")))
    answer = bank.sync()

    amounts = {"USD": Decimal(530), "VTI": Decimal(12)}
    assert bank.books.balance(BROKERAGE) == amounts
    assert bank.books.balance(UNEXPLAINED) == {
        "USD": Decimal(-430),
        "VTI": Decimal(-2),
        "BND": Decimal(10),
    }
    value = bank.books.total(BROKERAGE, value_in="USD")
    assert value == {"USD": Decimal(4250)}
    assert (answer["added"], answer["moves"], answer["balances"]) == (0, 0, 1)
    assert bank.listed() == []

    before = bank.books.files()
    assert bank.sync()["balances"] == 0
    assert bank.books.files() == before


def test_a_balance_that_differs(bank: Bank) -> None:
    day = bank.day
    first = moved("1", day(-6), "-10.00", "Kiosk")
    bank.reports(account("Checking", "90.00", first))
    bank.start("Checking")
    assert bank.app.account(CHECKING)["bank_says"]["differs"] is False

    bank.reports(account("Checking", "1300.00", first))
    assert bank.sync()["balances"] == 0  # nothing is adjusted by itself
    found = bank.app.account(CHECKING)
    says = found["bank_says"]
    assert says["balance"]["asset"] == "USD"
    assert number(says["balance"]["quantity"]) == 1300
    assert says["date"] == day(0)
    assert says["differs"] is True
    assert found["bank_says"] == bank.app.accounts()[CHECKING]["bank_says"]
    assert bank.books.balance(CHECKING) == {"USD": Decimal(90)}

    # "Record it" is the usual update.
    bank.app.update(CHECKING, asset="USD", quantity="1300.00", date=says["date"])
    assert bank.app.account(CHECKING)["bank_says"]["differs"] is False

    # What explains it arrives late, and doesn't count a second time.
    late = moved("2", day(-1), "1210.00", "Birch & Co")
    bank.reports(account("Checking", "1300.00", first, late))
    assert bank.sync()["added"] == 1
    assert bank.books.balance(CHECKING) == {"USD": Decimal(1300)}
    assert bank.app.account(CHECKING)["bank_says"]["differs"] is False


def test_undoing_a_sync(bank: Bank) -> None:
    """Also the first, and one that brought in more than the two weeks a sync looks back."""
    day = bank.day
    checking = [moved("1", day(-60), "-10.00", "Kiosk")]
    card = [moved("1", day(-55), "-20.00", "Cinema"), moved("2", day(-2), "-5", "Tea")]
    # The card is behind at first, so everything it has comes with the second sync.
    behind = {"balance-date": midnight(day(-58))}
    bank.reports(
        account("Checking", "100.00", *checking), account("Card", "0.00", **behind)
    )
    bank.connect()
    choices = bank.choices("Checking", "Card")
    bank.add(choices, since=-90)
    assert bank.listed() == [seen(day(-60), "Kiosk", "-10", CHECKING, SPENT)]

    bank.reports(
        account("Checking", "100.00", *checking), account("Card", "-25", *card)
    )
    bank.sync()
    [second, first, *_] = bank.app.changes()
    everything, balances = bank.listed(), bank.books.balances()
    assert len(everything) == 3

    # The second, twice in a row.
    for _ in range(2):
        bank.app.undo(second["id"])
        assert len(bank.listed()) == 1
        assert CARD not in bank.books.balances()
        assert bank.sync()["added"] == 2
        assert (bank.listed(), bank.books.balances()) == (everything, balances)
        second = bank.app.changes()[0]

    # Then both. The first takes the accounts with it.
    bank.app.undo(second["id"])
    bank.app.undo(first["id"])
    assert bank.books.balances() == {}
    assert bank.app.accounts() == {}
    assert {a["account"] for a in bank.connection()["accounts"]} == {None}
    bank.add(choices, since=-90)
    assert (bank.listed(), bank.books.balances()) == (everything, balances)


def test_an_older_sync_waits_for_the_newer_ones(bank: Bank) -> None:
    """All on one day. The first has the accounts and their opening balances."""
    day = bank.day
    tea, cinema = moved("1", day(-3), "-1", "Tea"), moved("1", day(-2), "-20", "Cinema")
    bank.reports(account("Checking", "100"), account("Card", "0"))
    bank.start("Checking", "Card")
    bank.reports(account("Checking", "99", tea), account("Card", "0"))
    assert bank.sync()["added"] == 1
    bank.reports(account("Checking", "99", tea), account("Card", "-20", cinema))
    assert bank.sync()["added"] == 1
    [third, second, first, *_] = bank.app.changes()
    everything, balances = bank.listed(), bank.books.balances()
    assert balances[CHECKING] == {"USD": Decimal(99)}
    before = bank.books.files()

    # Also when the newer one was about another account.
    for change in (first, second):
        path = f"/api/history/{change['id']}/undo"
        reason = bank.app.refused("POST", path, {}, status=409)
        assert re.search(r"undo .*(later|newer|after)", reason, re.IGNORECASE), reason
    assert bank.books.files() == before

    undone = []
    for change in (third, second, first):
        bank.app.undo(change["id"])
        undone.append(bank.app.changes()[0]["id"])
    assert (bank.listed(), bank.books.balances()) == ([], {})
    assert bank.app.accounts() == {}

    for change_id in reversed(undone):
        bank.app.undo(change_id)
    assert (bank.listed(), bank.books.balances()) == (everything, balances)
    assert bank.sync()["added"] == 0
    assert bank.books.balances() == balances


def test_nothing_is_done_again_that_came_in_again(bank: Bank) -> None:
    """Undo a sync, sync, and undo the undo. A card with a problem still brings something new."""
    day = bank.day
    has = [moved("1", day(-3), "-7.00", "Snack")]
    problem = {"code": "act.old", "msg": "This may be old", "account_id": "ACT-Card"}
    bank.reports(account("Card", "-7", *has))
    bank.start("Card")
    has.append(moved("2", day(-2), "-20.00", "Cinema"))
    bank.reports(
        account("Card", "-27", *has), errors=[problem | {"conn_id": "CON-river"}]
    )
    assert bank.sync()["added"] == 1
    everything = bank.listed()
    bank.app.undo(bank.app.changes()[0]["id"])
    assert len(bank.listed()) == 1
    undo = bank.app.changes()[0]["id"]
    assert bank.sync()["added"] == 1

    bank.app.refused("POST", f"/api/history/{undo}/undo", {}, status=409)

    assert bank.listed() == everything
    assert bank.books.balance(CARD) == {"USD": Decimal(-27)}


def test_what_the_bank_sent_is_kept(bank: Bank) -> None:
    """In bank.journal, which books from before this file get when it's needed."""
    day = bank.day
    bank.books.fill(accounts="account Expenses:Food\n")
    assert "bank.journal" not in bank.books.text("main.journal")
    kiosk = moved("T-1", day(-3), "-10.00", "Kiosk", memo="two\nlines; and more")
    inside = moved("T-2", day(-2), "3.00", "Dividend")
    bank.reports(
        account("Checking", "10.00", kiosk),
        account("Brokerage", "9.00", inside, bank="Summit Investments"),
    )
    bank.start("Checking", "Brokerage")

    assert "include bank.journal" in bank.books.text("main.journal")
    lines = bank.books.text("bank.journal").splitlines()
    assert all(not line or line[0] in ";#*" for line in lines)
    [first] = [line for line in lines if '"T-1"' in line]
    [second] = [line for line in lines if '"T-2"' in line]
    sent = json.loads(first[first.index("{") :])
    assert sent["entry"] == bank.entry("Kiosk")["id"]
    assert json.dumps("two\nlines; and more") in first
    assert not json.loads(second[second.index("{") :]).get("entry")


def test_a_payment_into_a_loan_is_remembered(bank: Bank) -> None:
    """The bank only lists it where the money left. The next one goes there as well."""
    day = bank.day
    loan = "Liabilities:River Bank:Loan"
    first = moved("1", day(-9), "-700.00", "Home Lender")
    bank.reports(account("Checking", "300.00", first), account("Loan", "-9000.00"))
    bank.start("Checking", "Loan")
    lines = f"{day(-9)} * Home Lender\n    {CHECKING}  -700 USD\n    {loan}"
    bank.rewrite("Home Lender", lines)

    second = moved("2", day(-1), "-650.00", "Home Lender")
    bank.reports(
        account("Checking", "-350.00", first, second), account("Loan", "-8500.00")
    )
    assert bank.sync()["added"] == 1

    assert bank.listed()[-1] == seen(day(-1), "Home Lender", "-650", CHECKING, loan)
    assert bank.books.balance(CHECKING) == {"USD": Decimal(-350)}
    assert bank.books.balance(loan) == {"USD": Decimal(-8500)}


def test_a_bank_that_is_weeks_behind(bank: Bank) -> None:
    """Something else is new meanwhile. What the bank sends weeks later still comes in."""
    day = bank.day
    summit = "Summit Investments"
    behind = account("Checking", "100.00", **{"balance-date": midnight(day(-40))})
    bank.reports(behind, account("Brokerage", "500.00", bank=summit))
    bank.start("Checking", "Brokerage", since=-60)
    bank.reports(behind, account("Brokerage", "800.00", bank=summit))
    assert bank.sync()["balances"] == 1

    late = [
        moved("1", day(-38), "-1.00", "Long ago"),
        moved("2", day(-16), "-2.00", "A while ago"),
        moved("3", day(-1), "-3.00", "Yesterday"),
    ]
    bank.reports(
        account("Checking", "94.00", *late), account("Brokerage", "800", bank=summit)
    )
    assert bank.sync()["added"] == 3

    assert bank.listed() == [
        seen(day(-38), "Long ago", "-1", CHECKING, SPENT),
        seen(day(-16), "A while ago", "-2", CHECKING, SPENT),
        seen(day(-1), "Yesterday", "-3", CHECKING, SPENT),
    ]
    assert bank.books.balance(CHECKING) == {"USD": Decimal(94)}
    assert bank.sync()["added"] == 0


def test_a_payee_with_the_name_of_an_account(bank: Bank) -> None:
    """In someone's own text it would be a mistake. What a bank sends still comes in."""
    day = bank.day
    first = moved("1", day(-5), "-10.00", f"Transfer to {CARD}")
    noted = moved("2", day(-3), "-20.00", "Sam", description=f"{CARD}  -20 USD")
    bank.reports(account("Checking", "100.00", first), account("Card", "0"))
    bank.start("Checking", "Card")
    bank.reports(account("Checking", "80.00", first, noted), account("Card", "0"))
    assert bank.sync()["added"] == 1

    before = bank.listed()
    assert [one.text for one in before] == [
        f"Transfer to {CARD}",
        f"Sam | {CARD} -20 USD",
    ]
    for one in before:
        entry = bank.entry(one.text)
        path = f"/api/entries/{entry['id']}"
        new = entry["text"].replace(SPENT, "Expenses:Gifts").replace(" ! ", " * ")
        new = new.replace(one.text, f"{one.text}, for Sam")
        body = {"expected": entry["text"], "text": new}
        bank.app.send("PUT", path, body | {"new_categories": ["Expenses:Gifts"]})
    assert bank.sync()["added"] == 0

    assert bank.listed() == [
        Seen(one.date, "*", f"{one.text}, for Sam", {CHECKING: amount, gifts: -amount})
        for one in before
        for gifts, amount in [("Expenses:Gifts", one.changes[CHECKING])]
    ]
