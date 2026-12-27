"""Lines that stop counting because the line break in front of them is gone."""

from __future__ import annotations

import pytest
from app.books.lost import find_lost

ACCOUNTS = ["Assets:Wallet", "Expenses:Food", "Liabilities:Card"]
SHOP = "2026-12-01 * Shop"
CARD = "    Liabilities:Card  -20 USD"
FOOD = "    Expenses:Food"
BEFORE = f"{SHOP}\n{CARD}\n{FOOD}"


def lost(text: str, before: str | None = BEFORE) -> str | None:
    found = find_lost(text, before, ACCOUNTS)
    return found[0] if found else None


def part_of(place: str, account: str) -> str:
    return (
        f"{account} is part of {place} now, so its amount doesn't count. "
        "Put it on a line of its own."
    )


@pytest.mark.parametrize(
    "account",
    [
        "Expenses:Pets",
        "Expenses:Pet food",
        "Expenses:Food court",
        "Expenses:Food:Pets",
        "Equity:Gifts:Aunt",
    ],
)
@pytest.mark.parametrize(
    ("first", "place"),
    [
        (f"{SHOP}", "the payee"),
        (f"{SHOP} | lunch", "the note"),
        (f"{SHOP}  ; lunch", "a comment"),
    ],
)
@pytest.mark.parametrize("indent", ["    ", ""])
def test_an_account_that_the_books_do_not_have_yet(
    account: str, first: str, place: str, indent: str
) -> None:
    text = f"{first}{indent}{account}  5 USD\n{CARD}\n{FOOD}"
    assert lost(text) == part_of(place, account)
    assert lost(text, text) is None, "it was like that before"


def test_a_new_account_behind_an_amount() -> None:
    text = f"{SHOP}\n{CARD}  ; lunch    Expenses:Pets  5 USD\n{FOOD}"
    assert find_lost(text, BEFORE, ACCOUNTS) == (
        part_of("a comment", "Expenses:Pets"),
        2,
    )


def test_a_new_account_right_behind_a_word() -> None:
    text = f"{SHOP}  ; for SamExpenses:Pet food  5 USD\n{CARD}\n{FOOD}"
    assert lost(text) == part_of("a comment", "Expenses:Pet food")


def test_two_new_accounts_are_told_apart() -> None:
    text = f"{SHOP}  ; not Expenses:Pets but Expenses:Vet  5 USD\n{CARD}\n{FOOD}"
    assert lost(text) == part_of("a comment", "Expenses:Vet")


@pytest.mark.parametrize(
    "first",
    [
        f"{SHOP} Expenses:Pets",
        f"{SHOP} | Expenses:Pets, 2 of 3",
        f"{SHOP}  ; not Expenses:Pets",
        f"{SHOP}  ; Expenses: 5 USD",
        f"{SHOP}  ; at 12:30  5 USD",
        f"{SHOP}\n    ; Expenses:Pets  5 USD",
    ],
)
def test_a_new_name_is_a_mention_without_an_amount_or_taken_out(first: str) -> None:
    assert lost(f"{first}\n{CARD}\n{FOOD}") is None


@pytest.mark.parametrize("account", ["Assets:Wallet", "Assets:Piggy bank"])
@pytest.mark.parametrize("brackets", ["()", "[]"])
@pytest.mark.parametrize("space", ["    ", " ", ""])
def test_a_virtual_account_in_a_comment(
    account: str, brackets: str, space: str
) -> None:
    virtual = f"{brackets[0]}{account}{brackets[1]}"
    text = f"{SHOP}  ; x{space}{virtual}  5 USD\n{CARD}\n{FOOD}"
    assert lost(text) == part_of("a comment", account)
    assert lost(f"{SHOP}  ; x {virtual}\n{CARD}\n{FOOD}") is None, "only a mention"
    assert lost(f"{SHOP}\n    ; {virtual}  5 USD\n{CARD}\n{FOOD}") is None, "taken out"


def test_brackets_that_belong_to_a_name() -> None:
    text = f"{SHOP}  ; x    Expenses:Food (home)  5 USD\n{CARD}\n{FOOD}"
    assert lost(text) == part_of("a comment", "Expenses:Food (home)")


@pytest.mark.parametrize("gap", [" ", "  ", "    "])
def test_a_note_that_starts_with_a_number(gap: str) -> None:
    payee = "2026-12-01 * Transfer to Assets:Wallet"
    before = f"{payee}\n{CARD}\n{FOOD}"
    assert lost(f"{payee}{gap}| 2 of 3\n{CARD}\n{FOOD}", before) is None
    joined = f"{payee}{gap}| 2 of 3    Assets:Wallet  5 USD\n{CARD}\n{FOOD}"
    assert lost(joined, before) == part_of("the note", "Assets:Wallet")
