"""An account that continues may have a purchase already that the bank posts only now."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from .bank import (
    CARD,
    CHECKING,
    EARNED,
    SPENT,
    Bank,
    account,
    in_order,
    midnight,
    moved,
    seen,
)

HAND = "Expenses:Taxi"


def dinner_of(bank: Bank, **more: Any) -> dict[str, Any]:
    """The bank posted it the day after."""
    more.setdefault("posted", midnight(bank.day(-5)))
    return moved("1", bank.day(-6), "-15.00", "Dinner") | more


def continue_after(bank: Bank, *by_hand: tuple[int, str]) -> None:
    """A card with a dinner six days ago, disconnected, and kept by hand since."""
    dinner = dinner_of(bank)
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
    bank.app.get("/api/history")  # which gives them ids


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
        pytest.param([(-4, "-99")], [-5], 1, id="a day after one like it"),
        pytest.param([(-6, "-15")], [-7], 0, id="a day off"),
        pytest.param([(-10, "-15")], [-7], 0, id="three days before"),
        pytest.param([(-4, "-15")], [-7], 0, id="three days after"),
        pytest.param([(-3, "-15")], [-7], 1, id="four days after"),
        pytest.param([(-12, "-15")], [-7], 1, id="five days before"),
        pytest.param([(-7, "-15.01")], [-7], 1, id="another amount"),
        pytest.param([(-7, "15")], [-7], 1, id="money back"),
        pytest.param([(-7, "-15")], [-7, -7], 1, id="one of two"),
        pytest.param([(-3, "-15")], [-2], 1, id="a day after the one entered"),
        pytest.param([(-3, "-15")], [-2, -3], 1, id="a day after, and that one"),
        pytest.param([(-7, "-15"), (-7, "-15")], [-7, -7], 0, id="both"),
    ],
)
def test_what_happened_before_and_posts_now(
    bank: Bank, by_hand: list[tuple[int, str]], at_the_bank: list[int], added: int
) -> None:
    continue_after(bank, *by_hand)
    before = bank.listed()
    dinner = dinner_of(bank)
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
    day = bank.day(at_the_bank[0])
    assert came == [seen(day, "Taxi", "-15", CARD, SPENT)] * added
    assert [entry for entry in bank.listed() if entry.text != "Taxi"] == before


def test_the_one_entered_by_hand_stays_as_it_is(bank: Bank) -> None:
    """Its category, its note and its mark. It never becomes half of a move either."""
    continue_after(bank, (-6, "-15"))
    cab = bank.entry("Cab")
    dinner = dinner_of(bank)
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


@pytest.mark.parametrize(
    ("by_hand", "amount", "says", "added"),
    [
        pytest.param(-3, "-15.00", "nothing", 0, id="two days before"),
        pytest.param(-6, "-15.00", "nothing", 0, id="five days before"),
        pytest.param(-6, "-15.00", "the same", 0, id="the same time for both"),
        pytest.param(-7, "-15.00", "nothing", 1, id="six days before"),
        pytest.param(-3, "-16.00", "the same", 1, id="another amount"),
    ],
)
def test_the_bank_only_says_when_it_posted(
    bank: Bank, by_hand: int, amount: str, says: str, added: int
) -> None:
    """Of when it happened, it says nothing or the same."""
    continue_after(bank, (by_hand, "-15"))
    before = bank.listed()
    taxi = moved("t", bank.day(-1), amount, "Taxi")
    if says == "nothing":
        del taxi["transacted_at"]
    bank.reports(account("Checking", "100"), account("Card", "-45", taxi))

    assert bring_in(bank, "Card") == added
    assert bank.sync()["added"] == 0

    came = [seen(bank.day(-1), "Taxi", amount, CARD, SPENT)] * added
    assert bank.listed() == [*before, *came]


@pytest.mark.parametrize(
    ("posted", "added"),
    [
        pytest.param([-5], 0, id="the same"),
        pytest.param([-4], 1, id="posted on another day"),
        pytest.param([-5, -5], 1, id="and one just like it"),
    ],
)
def test_the_bank_has_new_ids(bank: Bank, posted: list[int], added: int) -> None:
    """What an earlier connection brought is the same if the amount and both days are."""
    continue_after(bank)
    before = bank.listed()
    again = [
        dinner_of(bank, id=f"new-{number}", posted=midnight(bank.day(day)))
        for number, day in enumerate(posted)
    ]
    bank.reports(account("Checking", "100"), account("Card", "-15", *again))

    assert bring_in(bank, "Card") == added
    assert bank.sync()["added"] == 0
    assert bank.listed() == before * (1 + added)


@pytest.mark.parametrize(
    ("left", "came"),
    [
        pytest.param((-3, -2), (-4, -1), id="a day before"),
        # That's when both accounts continue already.
        pytest.param((-3, -3), (-2, -1), id="a day after"),
    ],
)
def test_a_transfer_entered_by_hand(
    bank: Bank, left: tuple[int, int], came: tuple[int, int]
) -> None:
    """Both banks have it, one of them on another day, and it's there already for both."""
    continue_after(bank)
    day = bank.day
    bank.write(entries=f"{day(-3)} * Paid\n    {CHECKING}  -10 USD\n    {CARD}\n")
    before = bank.listed()
    sent = moved("1", day(left[0]), "-10", "To card", posted=midnight(day(left[1])))
    arrived = moved("2", day(came[0]), "10", "Thanks", posted=midnight(day(came[1])))
    bank.reports(
        account("Checking", "90.00", sent),
        account("Card", "-5.00", dinner_of(bank), arrived),
    )

    assert bring_in(bank, "Checking", "Card") == 0
    again = bank.sync()

    assert (again["added"], again["moves"]) == (0, 0)
    assert bank.listed() == before
    assert bank.books.balance(CHECKING) == {"USD": Decimal(90)}
    assert bank.books.balance(CARD) == {"USD": Decimal(-5)}
    assert not bank.app.account(CHECKING)["bank_says"]["differs"]
    assert not bank.app.account(CARD)["bank_says"]["differs"]


def test_a_move_from_before(bank: Bank) -> None:
    """It has the day the money left, so the card continues before its half arrived."""
    day = bank.day

    def report(ids: tuple[str, str]) -> None:
        sent = moved(ids[0], day(-3), "-10", "To card")
        came = moved(ids[1], day(-2), "10", "Thanks", posted=midnight(day(-1)))
        bank.reports(account("Checking", "90", sent), account("Card", "-5", came))

    report(("1", "2"))
    assert bank.start("Checking", "Card")["moves"] == 1
    before = bank.listed()
    path = f"/api/connections/{bank.connection()['id']}"
    bank.app.without_content("DELETE", path, {})

    report(("3", "4"))
    assert bring_in(bank, "Checking", "Card") == 0
    again = bank.sync()

    assert (again["added"], again["moves"]) == (0, 0)
    assert bank.listed() == before
    assert bank.books.balance(CHECKING) == {"USD": Decimal(90)}
    assert bank.books.balance(CARD) == {"USD": Decimal(-5)}


@pytest.mark.parametrize("continued", [False, True])
def test_an_update_before_it_posts(bank: Bank, continued: bool) -> None:
    """The bank's balance didn't include it yet when someone recorded that."""
    day = bank.day
    yesterday = midnight(day(-1))
    bank.reports(account("Card", "0.00"))
    bank.start("Card")
    bank.reports(account("Card", "-6.00", **{"balance-date": yesterday}))
    bank.sync()
    # "Record it"
    says = bank.app.account(CARD)["bank_says"]
    assert (says["date"], says["differs"]) == (day(-1), True)
    amount = {key: says["balance"][key] for key in ("asset", "quantity")}
    bank.app.update(CARD, **amount, date=says["date"])
    assert not bank.app.account(CARD)["bank_says"]["differs"]

    shoes = moved("1", day(-2), "-7.00", "Shoes", posted=midnight(day(0)))
    bank.reports(account("Card", "-13.00", shoes))
    if continued:
        path = f"/api/connections/{bank.connection()['id']}"
        bank.app.without_content("DELETE", path, {})
        assert bring_in(bank, "Card") == 1
    else:
        assert bank.sync()["added"] == 1

    assert bank.listed() == [seen(day(0), "Shoes", "-7", CARD, SPENT)]
    assert bank.books.balance(CARD) == {"USD": Decimal(-13)}
    assert not bank.app.account(CARD)["bank_says"]["differs"]
    assert bank.sync()["added"] == 0


@pytest.mark.parametrize(
    ("latest", "at_the_bank", "added"),
    [
        pytest.param("Cab", [(-3, "-15.00")], 1, id="another purchase"),
        pytest.param("Cab", [(-3, "-7.00")], 0, id="the same purchase"),
        pytest.param("Cab", [(-3, "-7.00"), (-3, "-7.00")], 1, id="two of them"),
        pytest.param("update", [(-3, "-15.00")], 0, id="an update has that day"),
        pytest.param("update", [(-2, "-15.00")], 1, id="the day after an update"),
    ],
)
def test_the_day_of_the_latest(
    bank: Bank, latest: str, at_the_bank: list[tuple[int, str]], added: int
) -> None:
    """The bank lists more on that very day than what was there."""
    continue_after(bank, *([(-3, "-7")] if latest == "Cab" else []))
    if latest == "update":
        bank.app.update(CARD, asset="USD", quantity="-22.00", date=bank.day(-3))
    before = bank.listed()
    taxis = [
        moved(f"t{number}", bank.day(day), amount, "Taxi")
        for number, (day, amount) in enumerate(at_the_bank)
    ]
    dinner = dinner_of(bank)
    bank.reports(account("Checking", "100"), account("Card", "-37", dinner, *taxis))

    assert bring_in(bank, "Card") == added
    assert bank.sync()["added"] == 0

    came = [entry for entry in bank.listed() if entry.text == "Taxi"]
    assert len(came) == added
    assert [entry for entry in bank.listed() if entry.text != "Taxi"] == before


def test_deleted_ones_stay_away_under_new_ids(bank: Bank) -> None:
    """Although the account continues before the day of the one that was deleted."""
    day = bank.day
    dinner, tea = dinner_of(bank), moved("2", day(-3), "-4.00", "Tea")
    bank.reports(account("Card", "-19.00", dinner, tea))
    bank.start("Card")
    entry = bank.entry("Tea")
    bank.app.delete(entry["id"], expected=entry["text"])
    before = bank.listed()
    path = f"/api/connections/{bank.connection()['id']}"
    bank.app.without_content("DELETE", path, {})

    again = [dinner | {"id": "new-1"}, tea | {"id": "new-2"}]
    pie = moved("3", day(-1), "-5.00", "Pie")
    bank.reports(account("Card", "-24.00", *again, pie))
    assert bring_in(bank, "Card") == 1
    assert bank.listed() == [*before, seen(day(-1), "Pie", "-5", CARD, SPENT)]
    assert bank.sync()["added"] == 0


@pytest.mark.parametrize("ids", ["the same", "new"])
def test_nothing_is_done_again_under_another_name(bank: Bank, ids: str) -> None:
    """A sync was undone, and what it had came in through another connection."""
    day = bank.day
    dinner, tea = dinner_of(bank), moved("2", day(-3), "-4.00", "Tea")
    bank.reports(account("Card", "-15.00", dinner))
    bank.start("Card")
    bank.reports(account("Card", "-19.00", dinner, tea))
    assert bank.sync()["added"] == 1
    bank.app.undo(bank.app.changes()[0]["id"])
    undone = bank.app.changes()[0]["id"]
    path = f"/api/connections/{bank.connection()['id']}"
    bank.app.without_content("DELETE", path, {})
    if ids == "new":
        dinner, tea = dinner | {"id": "new-1"}, tea | {"id": "new-2"}
    bank.reports(account("Card", "-19.00", dinner, tea))
    assert bring_in(bank, "Card") == 1

    bank.app.refused("POST", f"/api/history/{undone}/undo", {}, status=409)
    assert bank.books.balance(CARD) == {"USD": Decimal(-19)}


def test_an_account_with_another_id(bank: Bank) -> None:
    """The bank gave it a new one. It continues, with nothing twice."""
    day = bank.day
    dinner, tea = dinner_of(bank), moved("2", day(-3), "-4.00", "Tea")
    old = account("Card", "-19.00", dinner, tea)
    bank.reports(account("Checking", "100.00"), old)
    bank.start("Checking", "Card")
    entry = bank.entry("Dinner")
    bank.app.delete(entry["id"], expected=entry["text"])

    pie = moved("3", day(-1), "-5.00", "Pie")
    again = account("Card", "-24.00", dinner, tea, pie, id="ACT-Another")
    bank.reports(account("Checking", "100.00"), again)
    assert bank.sync()["added"] == 0
    two = {
        a["account"]: a for a in bank.connection()["accounts"] if a["name"] == "Card"
    }
    assert two.keys() == {CARD, None}
    assert two[CARD]["problem"] is not None
    assert two[None]["problem"] is None

    assert bank.add([{"id": two[None]["id"], "account": CARD}], since=-30)["added"] == 1
    assert bank.listed() == [
        seen(day(-3), "Tea", "-4", CARD, SPENT),
        seen(day(-1), "Pie", "-5", CARD, SPENT),
    ]
    [now] = [a for a in bank.connection()["accounts"] if a["account"] == CARD]
    assert (now["id"], now["problem"]) == (two[None]["id"], None)
    assert bank.sync()["added"] == 0


def test_only_one_service_says_when_it_happened(bank: Bank) -> None:
    """The first gave only the day each posted, here all on the account's latest day."""
    day = bank.day
    posted = {"posted": midnight(day(-3))}
    bought = [
        moved("1", day(-5), "-15.00", "Dinner") | posted,
        moved("2", day(-4), "-4.00", "Tea") | posted,
        moved("3", day(-4), "-4.00", "Tea") | posted,
        moved("4", day(-3), "-9.00", "Lunch") | posted,
        moved("5", day(-6), "-7.00", "Ticket") | posted,
    ]
    first = [{**t, "transacted_at": None, "id": f"old-{t['id']}"} for t in bought]
    bank.reports(account("Card", "-39.00", *first))
    bank.start("Card")
    ticket = bank.entry("Ticket")
    assert ticket["text"].startswith(day(-3))
    bank.app.delete(ticket["id"], expected=ticket["text"])
    before = bank.listed()
    assert len(before) == 4
    path = f"/api/connections/{bank.connection()['id']}"
    bank.app.without_content("DELETE", path, {})

    cake = moved("6", day(-3), "-6.00", "Cake")
    bank.reports(account("Card", "-45.00", *bought, cake))
    assert bring_in(bank, "Card") == 1
    came = seen(day(-3), "Cake", "-6", CARD, SPENT)
    assert bank.listed() == in_order([*before, came])
    assert bank.sync()["added"] == 0
