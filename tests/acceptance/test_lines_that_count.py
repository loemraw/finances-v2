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
    PETS,
    START,
    WALLET,
    read,
    rows,
    rows_in_the_books,
    save,
)

PET_FOOD = "Expenses:Pet food"  # not in the books, and neither is PETS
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


def refused(app: App, new: str, **more: Any) -> dict[str, Any]:
    """The problem with a text. Saving it is refused for the same reason, and changes nothing."""
    problem: dict[str, Any] | None = read(app, new, "shop")["problem"]
    assert problem is not None, f"nothing is wrong with this:\n{new}"
    body = {"expected": app.text("shop"), "text": new, **more}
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

    assert problem == {"message": part_of("the note"), "line": 1}


@BEHIND
@pytest.mark.parametrize(
    ("new", "line"),
    [
        (text(*OTHERS, first="Shop  ; for Sam<card>"), 1),  # the app keeps the id
        (text(*OTHERS, first="Shop  ;<card>"), 1),
        (text("; for Sam<card>", *OTHERS), 2),
        (text(f"{FOOD}  15 USD  ; for Sam<card>", FUN), 2),
        (text(f"{FOOD}  15 USD  ;<card>", FUN), 2),
        (text(f"{FOOD}  15 USD", f"{FUN}  ; for Sam<card>"), 3),
        (text(f"{FOOD}  15 USD", f"{FUN}  5 USD  ; for Sam<card>", WALLET), 3),
    ],
    ids=[
        *("first line", "first in the first line's comment", "own line"),
        *("after an amount", "first after an amount", "after the rest", "of four"),
    ],
)
def test_an_account_in_a_comment(shop: App, new: str, line: int, card: str) -> None:
    problem = refused(shop, new.replace("<card>", card))

    assert problem == {"message": part_of("a comment"), "line": line}


@pytest.mark.parametrize("space", ["    ", ""], ids=["behind", "no space"])
@pytest.mark.parametrize("category", [PETS, PET_FOOD])
@pytest.mark.parametrize(
    ("new", "what", "line"),
    [
        (text(f"{FOOD}  15 USD  ; for Sam<new>", CARD), "a comment", 2),
        (text(f"{FOOD}  15 USD", CARD, first="Shop  ; for Sam<new>"), "a comment", 1),
        (text(f"{FOOD}  15 USD", CARD, first="Shop<new>  ; id:shop"), "the payee", 1),
        (text(f"{FOOD}  15 USD", CARD, first="Shop | Sam<new>"), "the note", 1),
    ],
    ids=["after an amount", "first line", "payee", "note"],
)
def test_a_category_that_is_not_in_the_books_yet(
    shop: App, new: str, what: str, line: int, category: str, space: str
) -> None:
    new = new.replace("<new>", f"{space}{category}  5 USD")
    problem = refused(shop, new)

    assert problem == {"message": part_of(what, category), "line": line}
    # It's what the page sends if it was taken as a new one before the line break was deleted.
    assert refused(shop, new, new_categories=[category]) == problem


@pytest.mark.parametrize("account", [f"({WALLET})", f"[{WALLET}]"])
@pytest.mark.parametrize(
    ("new", "line"),
    [
        (text(f"{FOOD}  20 USD  ; for Sam    <virtual>", CARD), 2),
        (text(f"{FOOD}  20 USD", CARD, first="Shop  ; for Sam    <virtual>"), 1),
    ],
    ids=["after an amount", "first line"],
)
def test_a_virtual_account_in_a_comment(
    shop: App, new: str, line: int, account: str
) -> None:
    problem = refused(shop, new.replace("<virtual>", f"{account}  5 USD"))

    assert problem == {"message": part_of("a comment", WALLET), "line": line}


# --- Only one account ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "lines", [[FOOD], [f"{FOOD}  0 USD"]], ids=["no amount", "zero"]
)
def test_only_one_account(shop: App, lines: list[str]) -> None:
    assert refused(shop, text(*lines))["message"] == ONLY_ONE


@pytest.mark.parametrize(
    "lines",
    [[FOOD, f"; {CARD}  -20 USD"], [f"{FOOD}  ; paid with {CARD}"]],
    ids=["taken out", "mentioned"],
)
def test_the_other_one_only_in_a_comment(shop: App, lines: list[str]) -> None:
    """Such a comment is fine by itself, but nothing else is left. Either message says so."""
    assert refused(shop, text(*lines))["message"] in (ONLY_ONE, part_of("a comment"))


@pytest.mark.parametrize(
    ("new", "what"),
    [
        (text(FOOD, first=f"Shop    {CARD}  -20 USD  ; id:shop"), "the payee"),
        (text(FOOD, first=f"Shop | Sam    {CARD}  -20 USD  ; id:shop"), "the note"),
        (text(f"{FOOD}  ; lunch    {CARD}  -20 USD"), "a comment"),
    ],
    ids=["payee", "note", "comment"],
)
def test_the_other_of_two_accounts(shop: App, new: str, what: str) -> None:
    """There's only one account left here as well, but this says where the other one is."""
    assert refused(shop, new)["message"] == part_of(what)


# --- What's fine -----------------------------------------------------------------------------

PAID = (f"{FOOD}  20 USD", CARD)


@pytest.mark.parametrize(
    "new",
    [
        text(*PAID, first=f"Shop  ; paid back from {WALLET}, id:shop"),
        text(f"; half of it is in {WALLET}", *PAID),
        text(f"{FOOD}  20 USD  ; not {FUN}", CARD),
        text(f"{FOOD}  20 USD  ; not {PET_FOOD}", CARD),
        text(*PAID, first=f"Shop  ; not {PETS}, id:shop"),
        text(f"{FOOD}  20 USD  ; at 12:30  5 USD", CARD),
        text(f"{FOOD}  20 USD", f"{CARD}  ; from:{WALLET}"),
        text(f"{FOOD}  20 USD", f"; {FUN}  5 USD", CARD),
        text(*PAID, f";{FUN}  5 USD"),
        text(f"{WALLET}  = 80 USD", START),
        text(f"{WALLET}  = 100 USD", START),
        text(f"{WALLET}  = 100 USD"),
        text(f"{WALLET}  0 USD = 100 USD"),
    ],
    ids=[
        *("mentioned on the first line", "mentioned on its own line"),
        *("mentioned after an amount", "a new one mentioned after an amount"),
        *("a new one mentioned on the first line", "a time and an amount"),
        *("tag", "taken out", "taken out at the end"),
        *("update", "update that changes nothing"),
        *("what one account has", "what one account has, with a zero"),
    ],
)
def test_what_is_allowed(shop: App, new: str) -> None:
    saved_as_read(shop, new)

    assert shop.text("shop") == new


# --- What's in the books already -------------------------------------------------------------


@pytest.mark.parametrize(
    "old",
    [
        text(*PAID, first=f"! Transfer to {WALLET}  ; id:shop"),
        text(*PAID, first=f"! {WALLET}  -5 USD  ; id:shop"),
        text(*PAID, first=f"! Sam | from {CHECKING}  ; id:shop"),
        text(*PAID, first=f"! Shop  ; id:shop, for Sam  {CARD}  -20 USD"),
        text(f"; for Sam  {CARD}  -20 USD", *PAID, first="! Shop  ; id:shop"),
        text(f"; for Sam  {PET_FOOD}  5 USD", *PAID, first="! Shop  ; id:shop"),
        text(
            f"{FOOD}  20 USD  ; for Sam  {WALLET}  -5 USD",
            CARD,
            first="! Shop  ; id:shop",
        ),
    ],
    ids=[
        *("payee", "payee with an amount", "note"),
        *("first line's comment", "comment", "comment with a new one"),
        "comment after an amount",
    ],
)
def test_what_the_books_have_stays_editable(app: App, books: Folder, old: str) -> None:
    books.fill(accounts=ACCOUNTS, entries=old)
    app.changes()

    saved_as_read(app, old)
    new = old.replace(f"{FOOD}  20 USD", f"{FUN}  21 USD")
    saved_as_read(app, new)
    new = new.replace("  ; ", ", in May  ; " if " | " in old else " | in May  ; ", 1)
    saved_as_read(app, new)
    body = {"expected": app.text("shop"), "category": GROCERIES, "review": "reviewed"}
    app.send("PATCH", "/api/transactions/shop", body)

    assert app.text("shop") == new.replace(FUN, GROCERIES).replace(" ! ", " * ")


def test_a_note_that_starts_with_a_number(app: App, books: Folder) -> None:
    """With the two spaces that the bank left there, it isn't an amount of the account either."""
    old = text(*PAID, first=f"Transfer to {WALLET}  | May  ; id:shop")
    books.fill(accounts=ACCOUNTS, entries=old)
    app.changes()

    saved_as_read(app, old.replace("May", "2 of 3"))

    assert app.transaction("shop")["note"] == "2 of 3"


@pytest.mark.parametrize(
    ("old", "what"),
    [
        (text(*PAID, first=f"Transfer to {WALLET}<card>  ; id:shop"), "the payee"),
        # The books say this one already, but now it's there twice.
        (text(*PAID, first=f"Paid {CARD}<card>  ; id:shop"), "the payee"),
        (text(*PAID, first=f"Sam | from {CARD}<card>  ; id:shop"), "the note"),
        (text(f"; for Sam  {WALLET}  -5 USD<card>", *PAID), "a comment"),
        (text(f"; for Sam  {CARD}  -5 USD<card>", *PAID), "a comment"),
    ],
    ids=[
        *("payee", "payee with the same", "note with the same"),
        *("comment", "comment with the same"),
    ],
)
def test_one_more_account_in_there(
    app: App, books: Folder, old: str, what: str
) -> None:
    books.fill(accounts=ACCOUNTS, entries=old.replace("<card>", ""))
    app.changes()

    new = old.replace("<card>", f"    {CARD}  -20 USD").replace(f"\n    {CARD}", "")
    problem = refused(app, new.replace(f"{FOOD}  20 USD", f"{FOOD}  15 USD\n    {FUN}"))

    assert problem["message"] == part_of(what)
