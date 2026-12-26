"""An account that continues may have a purchase already that the bank posts only now."""

from __future__ import annotations

from decimal import Decimal

import pytest

from .bank import CARD, CHECKING, EARNED, SPENT, Bank, account, midnight, moved, seen

HAND = "Expenses:Taxi"


def continue_after(bank: Bank, *by_hand: tuple[int, str]) -> None:
    """A card with a dinner six days ago, disconnected, and kept by hand since."""
    dinner = moved("1", bank.day(-6), "-15.00", "Dinner")
    bank.reports(account("Checking", "100.00"), account("Card", "-15.00", dinner))
    bank.start("Checking", "Card")
    connection = bank.connection()["id"]
    bank.app.without_content("DELETE", f"/api/connections/{connection}", {})
    bank.write(
        accounts=f"account {HAND}\n",
        entries="\n\n".join(
            f"{bank.day(on)} * Cab\n    ; with Kim\n"
            f"    {CARD}  {amount} USD\n    {HAND}"
            for on, amount in by_hand
        ),
    )


def bring_in(bank: Bank, *names: str) -> int:
    bank.connect()
    account_of = {"Checking": CHECKING, "Card": CARD}
    choices = [
        {"id": choice["id"], "account": account_of[choice["new"]["name"]]}
        for choice in bank.choices(*names)
    ]
    added: int = bank.add(choices, since=-30)["added"]
    return added


@pytest.mark.parametrize(
    ("by_hand", "at_the_bank", "added"),
    [
        # The dinner costs the same, but it's another one of the bank's.
        pytest.param([], [-7], 1, id="nobody entered it"),
        pytest.param([(-6, "-15")], [-7], 0, id="a day off"),
        pytest.param([(-10, "-15")], [-7], 0, id="three days before"),
        pytest.param([(-4, "-15")], [-7], 0, id="three days after"),
        pytest.param([(-3, "-15")], [-7], 1, id="four days after"),
        pytest.param([(-12, "-15")], [-7], 1, id="five days before"),
        pytest.param([(-7, "-15.01")], [-7], 1, id="another amount"),
        pytest.param([(-7, "15")], [-7], 1, id="money back"),
        pytest.param([(-7, "-15")], [-7, -7], 1, id="one of two"),
        pytest.param([(-7, "-15"), (-7, "-15")], [-7, -7], 0, id="both"),
    ],
)
def test_what_happened_before_and_posts_now(
    bank: Bank, by_hand: list[tuple[int, str]], at_the_bank: list[int], added: int
) -> None:
    continue_after(bank, *by_hand)
    before = bank.listed()
    dinner = moved("1", bank.day(-6), "-15.00", "Dinner")
    posted = midnight(bank.day(-1))
    taxis = [
        moved(f"t{number}", bank.day(on), "-15.00", "Taxi", posted=posted)
        for number, on in enumerate(at_the_bank)
    ]
    bank.reports(account("Checking", "100"), account("Card", "-45", dinner, *taxis))

    assert bring_in(bank, "Card") == added
    # Later syncs look at the same days again.
    assert bank.sync()["added"] == 0

    came = [entry for entry in bank.listed() if entry.text == "Taxi"]
    assert came == [seen(bank.day(-7), "Taxi", "-15", CARD, SPENT)] * added
    assert [entry for entry in bank.listed() if entry.text != "Taxi"] == before


def test_the_one_entered_by_hand_stays_as_it_is(bank: Bank) -> None:
    """Its category, its note and its mark. It never becomes half of a move either."""
    continue_after(bank, (-6, "-15"))
    cab = bank.entry("Cab")
    dinner = moved("1", bank.day(-6), "-15.00", "Dinner")
    posted = midnight(bank.day(-1))
    taxi = moved("t", bank.day(-7), "-15.00", "Taxi", posted=posted)
    card = account("Card", "-30.00", dinner, taxi)
    bank.reports(account("Checking", "100.00"), card)
    assert bring_in(bank, "Checking", "Card") == 0
    assert bank.entry("Cab") == cab
    # The dinner is changed, so that it isn't another one that could be half of a move.
    changed = bank.entry("Dinner")
    body = {"expected": changed["text"], "category": HAND}
    bank.app.send("PATCH", f"/api/transactions/{changed['id']}", body)

    gift = moved("1", bank.day(-5), "15.00", "Gift")
    bank.reports(account("Checking", "115.00", gift), card)
    answer = bank.sync()

    assert (answer["added"], answer["moves"]) == (1, 0)
    assert bank.entry("Cab")["text"] == cab["text"]
    assert seen(bank.day(-5), "Gift", "15", CHECKING, EARNED) in bank.listed()
    assert len(bank.listed()) == 3
    assert bank.books.balance(CARD) == {"USD": Decimal(-30)}
