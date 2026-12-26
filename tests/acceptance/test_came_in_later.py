"""What the books said at the end of a day, when something from before came in since then.

The history gets its dates from git. So these books come with commits from days ago, as someone
would have who kept them by hand, and what comes in later is entered in the app today.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest

from .budgets import usd, value
from .changes import ask, commit
from .conftest import hledger_program, run_live_stack, server_time_zone
from .driver import ASSETS, App, Folder, number

CHECKING = "Assets:Ally Bank:Checking"
SAVINGS = "Assets:Ally Bank:Savings"
BROKERAGE = "Assets:Vanguard:Brokerage"
FOOD = "Expenses:Food"
FUN = "Expenses:Fun"
OPENING = "Equity:Opening balances"
ACCOUNTS = f"""\
{ASSETS}
account {CHECKING}  ; kind:checking, bank:Ally Bank, everyday:
account {SAVINGS}  ; kind:savings, bank:Ally Bank, everyday:
account {BROKERAGE}  ; kind:investments, bank:Vanguard
account {FOOD}
account {FUN}
account {OPENING}
"""


@pytest.fixture(scope="module")
def kept(tmp_path_factory: pytest.TempPathFactory) -> Iterator[App]:
    """An app on books that are ten days old. In the last five, nothing was entered."""
    workdir = tmp_path_factory.mktemp("kept")
    books = Folder(workdir / "books", hledger_program(), server_time_zone())
    day = books.day
    start = f"""\
{day(-20)} Opening balances  ; id:opening
    {CHECKING}  1,000 USD
    {BROKERAGE}  10 VTI
    {OPENING}

{day(-12)} Dinner  ; id:dinner
    {FOOD}  30 USD
    {CHECKING}
"""
    late = f"\n{day(-7)} Lunch  ; id:lunch\n    {FOOD}  8 USD\n    {CHECKING}\n"
    prices = f"P {day(-20)} VTI 300 USD\n"
    books.fill(accounts=ACCOUNTS, prices=prices, entries=start)
    # Half an hour from midnight, where the server is. In UTC, one of the two is another day.
    commit(books, day(-10), "23:30")
    books.fill(accounts=ACCOUNTS, prices=prices, entries=start + late)
    commit(books, day(-6), "00:30")

    with (
        run_live_stack(
            workdir, books=books.path, log_filename="acceptance-later.log"
        ) as stack,
        stack.client() as client,
    ):
        yield App(client, stack.books)


def later(app: App, day: str) -> dict[str, Any] | None:
    """What came in later, after checking that it's what the other answers say."""
    found: dict[str, Any] | None = app.get("/api/changes/later", day=day)
    now = ask(app, app.books.day(-30), day)["end"]
    if found:
        assert number(found["says"]) == number(now["value"])
        assert number(found["said"]) != number(found["says"])
        parts = [number(found[part]) for part in ("said", "effect", "others")]
        assert sum(parts) == number(found["says"])
    return found


def ids(found: dict[str, Any] | None) -> list[str]:
    assert found is not None
    return [transaction["id"] for transaction in found["transactions"]]


def test_what_the_books_said_on_a_day_comes_from_the_history(kept: App) -> None:
    day = kept.books.day

    # Lunch was on the seventh day before today, and came in half an hour after it ended.
    found = later(kept, day(-7))
    assert ids(found) == ["lunch"]
    assert found and number(found["said"]) == 3970  # 1000 - 30 + 10 * 300
    assert number(found["says"]) == 3962
    assert number(found["others"]) == 0
    assert later(kept, day(-6)) is None

    # The days before lunch are as they were, also the first one, which had half an hour left.
    for since in (-8, -9, -10):
        assert later(kept, day(since)) is None, since
    # What the books said before they were kept isn't known. Dinner was one of those days.
    for since in (-11, -12, -25):
        assert later(kept, day(since)) is None, since
    assert later(kept, day()) is None

    for wrong in ("2024-11-31", "yesterday", ""):
        response = kept.client.get("/api/changes/later", params={"day": wrong})
        assert response.status_code == 422, wrong


def undo_last(app: App, count: int) -> None:
    for change in app.changes()[:count]:
        app.undo(change["id"])


def buy(app: App, day: str, amount: str) -> str:
    body = {
        "date": day,
        "payee": "Groceries",
        "amount": amount,
        "account": CHECKING,
        "category": FOOD,
    }
    bought: str = app.send("POST", "/api/transactions", body)["id"]
    return bought


def test_what_was_entered_changed_or_deleted_since(kept: App) -> None:
    three_days_ago = kept.books.day(-3)
    before = value(ask(kept, kept.books.day(-30), three_days_ago)["end"])
    assert before == usd("3962")

    def check(expected: list[str], says: str) -> dict[str, Any]:
        found = later(kept, three_days_ago)
        assert found
        assert sorted(ids(found)) == sorted(expected)
        assert number(found["said"]) == 3962
        assert number(found["says"]) == Decimal(says)
        assert number(found["others"]) == 0
        return found

    def undo(count: int = 1) -> None:
        undo_last(kept, count)
        assert later(kept, three_days_ago) is None

    # On the day itself, on one before the history, and on the day after, which doesn't count.
    assert later(kept, three_days_ago) is None
    first = buy(kept, three_days_ago, "-12.50")
    check([first], "3949.50")
    second = buy(kept, kept.books.day(-15), "-1.005")
    buy(kept, kept.books.day(-2), "-100")
    check([first, second], "3948.495")
    assert later(kept, kept.books.day()) is None  # today isn't over
    undo(3)

    # Changed: it's listed once, as it is now.
    text = kept.text("dinner")
    body = {"expected": text, "text": text.replace("30", "42")}
    kept.send("PUT", "/api/entries/dinner", body)
    [dinner] = check(["dinner"], "3950")["transactions"]
    assert dinner["text"] == kept.text("dinner")
    undo()

    # Deleted: as it was.
    kept.delete("dinner", expected=text)
    [dinner] = check(["dinner"], "3992")["transactions"]
    assert (dinner["payee"], dinner["text"]) == ("Dinner", text)
    undo()

    # Moved to a day that hadn't come yet.
    moved = text.replace(kept.books.day(-12), kept.books.day(-1))
    kept.send("PUT", "/api/entries/dinner", {"expected": text, "text": moved})
    check(["dinner"], "3992")
    undo()


def test_a_price_that_came_later_and_what_makes_no_difference(kept: App) -> None:
    day = kept.books.day

    kept.update(BROKERAGE, asset="VTI", price="305", date=day(-5))
    found = later(kept, day(-3))
    assert ids(found) == []
    assert found and number(found["said"]) == 3962
    assert number(found["says"]) == 4012
    assert number(found["others"]) == 50

    # Together with a purchase, each has its part.
    bought = buy(kept, day(-4), "-12.50")
    found = later(kept, day(-3))
    assert ids(found) == [bought]
    assert found and number(found["says"]) == Decimal("3999.50")
    assert number(found["others"]) == 50
    undo_last(kept, 2)

    # The total is the same after a move between own accounts, and with another category.
    move = {
        "date": day(-4),
        "payee": "To savings",
        "amount": "100",
        "account": CHECKING,
        "to_account": SAVINGS,
    }
    kept.send("POST", "/api/transactions", move)
    assert later(kept, day(-3)) is None
    text = kept.text("dinner")
    body = {"expected": text, "text": text.replace(FOOD, FUN)}
    kept.send("PUT", "/api/entries/dinner", body)
    assert later(kept, day(-3)) is None

    # So the one with another category isn't listed next to one that did make a difference.
    bought = buy(kept, day(-4), "-12.50")
    found = later(kept, day(-3))
    assert found and bought in ids(found)
    assert "dinner" not in ids(found)
    assert (number(found["effect"]), number(found["others"])) == (Decimal("-12.50"), 0)
    undo_last(kept, 3)
