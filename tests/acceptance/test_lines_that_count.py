"""An account's line never silently stops counting, such as when its line break is deleted.

hledger accepts every text here. What's on such a line is part of the payee or of a comment then,
and the money goes somewhere else or nowhere.
"""

from __future__ import annotations

from typing import Any

import pytest

from .driver import App, Folder
from .test_composer import (
    ACCOUNTS,
    CARD,
    CHECKING,
    FOOD,
    FUN,
    GROCERIES,
    START,
    WALLET,
    read,
    rows,
    rows_in_the_books,
    save,
)

ONLY_ONE = "This has only one account, so no money moves. Add the other one."


def text(*lines: str, first: str = "Shop  ; id:shop") -> str:
    return "\n    ".join([f"2024-05-02 {first}", *lines])


OLD = text(f"{FOOD}  15 USD", f"{FUN}  5 USD", f"{CARD}  -20 USD")
CASH = f"2024-05-01 Cash  ; id:cash\n    {WALLET}  100 USD\n    {START}"
# Without the card, the second one takes the rest.
OTHERS = (f"{FOOD}  15 USD", FUN)
BEHIND = pytest.mark.parametrize(
    "card", [f"    {CARD}  -20 USD", f"{CARD}  -20 USD"], ids=["behind", "no space"]
)


def part_of(what: str, account: str = CARD) -> str:
    return (
        f"{account} is part of {what} now, so its amount doesn't count. "
        "Put it on a line of its own."
    )


@pytest.fixture
def shop(app: App, books: Folder) -> App:
    """The app with a purchase in two categories, and 100 USD in the wallet."""
    books.fill(accounts=ACCOUNTS, entries=f"{CASH}\n\n{OLD}")
    app.changes()
    return app


def refused(app: App, new: str) -> dict[str, Any]:
    """The problem with a text. Saving it is refused for the same reason, and changes nothing."""
    problem: dict[str, Any] | None = read(app, new, "shop")["problem"]
    assert problem is not None, f"nothing is wrong with this:\n{new}"
    body = {"expected": app.text("shop"), "text": new}
    said = app.refused("PUT", "/api/entries/shop", body, status=422)
    assert said == problem["message"]
    return problem


def saved_as_read(app: App, new: str) -> None:
    reading = read(app, new, "shop")
    assert reading["problem"] is None, f"{reading['problem']}\n{new}"
    save(app, "shop", new)
    assert rows_in_the_books(app, "shop") == rows(reading)


# --- What isn't a line of its own any more ---------------------------------------------------


@pytest.mark.parametrize(
    ("first", "account"),
    [
        (f"Shop    {CARD}  -20 USD", CARD),
        (f"Shop{CARD}  -20 USD", CARD),
        (f"Shop    {CARD}", CARD),  # its amount was left out
        (f"Shop    {GROCERIES}  5 USD", GROCERIES),  # and not Expenses:Food
    ],
    ids=["behind", "no space", "no amount", "whole name"],
)
def test_an_account_in_the_payee(shop: App, first: str, account: str) -> None:
    problem = refused(shop, text(*OTHERS, first=f"{first}  ; id:shop"))

    assert problem == {"message": part_of("the payee", account), "line": 1}


@BEHIND
def test_an_account_in_the_note(shop: App, card: str) -> None:
    problem = refused(shop, text(*OTHERS, first=f"Shop | for Sam{card}  ; id:shop"))

    # The spec has one message for both. "Note" would be right as well.
    assert problem["message"] in (part_of("the payee"), part_of("the note"))
    assert problem["line"] == 1


@BEHIND
@pytest.mark.parametrize(
    ("new", "line"),
    [
        (text(*OTHERS, first="Shop  ; for Sam<card>"), 1),  # the app keeps the id
        (text("; for Sam<card>", *OTHERS), 2),
        (text(f"{FOOD}  15 USD  ; for Sam<card>", FUN), 2),
        (text(f"{FOOD}  15 USD", f"{FUN}  ; for Sam<card>"), 3),
        (text(f"{FOOD}  15 USD", f"{FUN}  5 USD  ; for Sam<card>", WALLET), 3),
    ],
    ids=["first line", "own line", "after an amount", "after the rest", "of four"],
)
def test_an_account_in_a_comment(shop: App, new: str, line: int, card: str) -> None:
    problem = refused(shop, new.replace("<card>", card))

    assert problem == {"message": part_of("a comment"), "line": line}


# --- Only one account ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "lines",
    [
        [FOOD],
        [f"{FOOD}  0 USD"],
        [FOOD, f"; {CARD}  -20 USD"],  # on purpose, but nothing else is left
        [f"{FOOD}  ; paid with {CARD}"],
    ],
    ids=["no amount", "zero", "the other taken out", "the other mentioned"],
)
def test_only_one_account(shop: App, lines: list[str]) -> None:
    assert refused(shop, text(*lines))["message"] == ONLY_ONE


@pytest.mark.parametrize(
    ("new", "what"),
    [
        (text(FOOD, first=f"Shop    {CARD}  -20 USD  ; id:shop"), "the payee"),
        (text(f"{FOOD}  ; lunch    {CARD}  -20 USD"), "a comment"),
    ],
    ids=["payee", "comment"],
)
def test_the_other_of_two_accounts(shop: App, new: str, what: str) -> None:
    """Both messages are true here."""
    assert refused(shop, new)["message"] in (part_of(what), ONLY_ONE)


# --- What's fine -----------------------------------------------------------------------------

PAID = (f"{FOOD}  20 USD", CARD)


@pytest.mark.parametrize(
    "new",
    [
        text(*PAID, first=f"Shop  ; paid back from {WALLET}, id:shop"),
        text(f"; half of it is in {WALLET}", *PAID),
        text(f"{FOOD}  20 USD  ; not {FUN}", CARD),
        text(f"{FOOD}  20 USD", f"{CARD}  ; from:{WALLET}"),
        text(f"{FOOD}  20 USD", f"; {FUN}  5 USD", CARD),
        text(*PAID, f";{FUN}  5 USD"),
        text(f"{WALLET}  = 80 USD", START),
        text(f"{WALLET}  = 100 USD", START),
    ],
    ids=[
        *("mentioned on the first line", "mentioned on its own line"),
        *("mentioned after an amount", "tag", "taken out", "taken out at the end"),
        *("update", "update that changes nothing"),
    ],
)
def test_what_is_allowed(shop: App, new: str) -> None:
    saved_as_read(shop, new)

    assert shop.text("shop") == new


# --- What's in the books already -------------------------------------------------------------

IN_THE_BOOKS = pytest.mark.parametrize(
    "said",
    [f"Transfer to {WALLET}", f"{WALLET}  -5 USD", f"Sam | from {CHECKING}, in May"],
    ids=["payee", "payee with an amount", "note"],
)


@IN_THE_BOOKS
def test_what_the_books_have_stays_editable(app: App, books: Folder, said: str) -> None:
    old = text(*PAID, first=f"! {said}  ; id:shop")
    books.fill(accounts=ACCOUNTS, entries=old)
    app.changes()

    saved_as_read(app, old)
    saved_as_read(app, old.replace(FOOD, FUN).replace("20 USD", "21 USD"))
    noted = f"{said}, for Sam" if "|" in said else f"{said} | for Sam"
    saved_as_read(app, app.text("shop").replace(said, noted))
    body = {"expected": app.text("shop"), "category": GROCERIES, "review": "reviewed"}
    app.send("PATCH", "/api/transactions/shop", body)

    assert app.text("shop") == text(
        f"{GROCERIES}  21 USD", CARD, first=f"* {noted}  ; id:shop"
    )


@IN_THE_BOOKS
def test_another_account_in_such_a_payee(app: App, books: Folder, said: str) -> None:
    books.fill(accounts=ACCOUNTS, entries=text(*PAID, first=f"{said}  ; id:shop"))
    app.changes()

    problem = refused(app, text(*OTHERS, first=f"{said}    {CARD}  -20 USD  ; id:shop"))

    assert problem["message"] in (part_of("the payee"), part_of("the note"))
