"""Joining and taking apart next to an update by hand: what each account has today stays the same.

An update says what an account had, so what comes before it changes nothing after it. That goes by
the day, and within a day by the order in the file. So each test puts an update at another place
next to the two halves.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import permutations
from pathlib import Path
from typing import Any

import httpx
import pytest
from _pytest.mark.structures import ParameterSet

from ..conftest import run_live_stack
from ..driver import App
from .bank import CARD, CHECKING, UNEXPLAINED, Bank, account, moved
from .test_joining import join

LEFT, ARRIVED = "Card autopay", "Thank you"
AMOUNT = {CHECKING: -200, CARD: 200}
HALF_OF = {CHECKING: "left", CARD: "arrived"}
UPDATED_TO = {CHECKING: 490, CARD: -215}

# When the money left and when it arrived, in days from today. A sync makes a move of what's at
# most five days apart.
FAR = {"later": (-9, -2), "earlier": (-2, -9), "same day": (-4, -4)}
NEAR = {"later": (-6, -3), "earlier": (-3, -6), "same day": (-4, -4)}


@dataclass(frozen=True)
class Update:
    account: str
    day: int


# What's in the books, in the order of the file: "left", "arrived", or "move", and updates.
Placed = Sequence[str | Update]
Place = tuple[int, int]  # the day, and where in the order of the file


def held(bank: Bank) -> dict[str, Decimal]:
    """What the two accounts have today, according to hledger."""
    found = bank.books.balances("type:AL")
    return {name: found[name]["USD"] for name in (CHECKING, CARD)}


@dataclass(frozen=True)
class Kept:
    """Books with the two halves in them, or with one move, to start each test from."""

    bank: Bank
    days: dict[str, int]
    files: dict[str, str]
    texts: dict[str, str]  # of the halves or of the move

    def place(self, placed: Placed) -> None:
        """Start again, with these in this order."""
        files = dict(self.files)
        for gone in self.texts.values():
            [name] = [name for name, text in files.items() if gone in text]
            files[name] = files[name].replace(gone, "")
        for index, one in enumerate(placed):
            if isinstance(one, Update):
                day = self.bank.day(one.day)
                text = (
                    f"{day} * Update  ; id:update{index}\n"
                    f"    {one.account}  = {UPDATED_TO[one.account]} USD\n    {UNEXPLAINED}"
                )
            else:
                text = self.texts[one]
            files[f"transactions/{text[:4]}.journal"] += f"\n{text}\n"
        for name, text in files.items():
            (self.bank.books.path / name).write_text(text, encoding="utf-8")
        self.bank.app.get("/api/history", limit=1)

    def reports(self, balances: dict[str, Decimal]) -> None:
        """The banks say the same as ever, and that this is what the accounts have."""
        left, arrived = (self.bank.day(self.days[half]) for half in ("left", "arrived"))
        self.bank.reports(
            account(
                "Checking", f"{balances[CHECKING]}", moved("1", left, "-200", LEFT)
            ),
            account("Card", f"{balances[CARD]}", moved("1", arrived, "200", ARRIVED)),
        )

    def sync_agrees(self, balances: dict[str, Decimal]) -> None:
        """A sync adds nothing and corrects nothing, if the banks say these."""
        self.reports(balances)
        answer = self.bank.sync()
        assert (answer["added"], answer["moves"]) == (0, 0)
        assert held(self.bank) == balances
        for name in (CHECKING, CARD):
            assert not self.bank.app.account(name)["bank_says"]["differs"], name

    def only(self) -> dict[str, Any]:
        [move] = self.bank.listed()
        return self.bank.entry(move.text)

    def take_apart(self) -> None:
        path = f"/api/transactions/{self.only()['id']}/apart"
        self.bank.app.without_content("POST", path, {})


def keep(
    folder: Path, name: str, days: tuple[int, int], *, joined: bool
) -> Iterator[Kept]:
    log = f"simplefin/updates-{re.sub(r'\W', '-', name)}-{joined}.log"
    with (
        run_live_stack(folder, books=folder / "books", log_filename=log) as stack,
        stack.client() as client,
        httpx.Client(base_url=stack.simplefin_url, timeout=30.0) as control,
    ):
        bank = Bank(control, App(client, stack.books), stack.books)
        kept = Kept(bank, dict(zip(("left", "arrived"), days, strict=True)), {}, {})
        kept.reports({CHECKING: Decimal(500), CARD: Decimal(-10)})
        is_near = abs(days[0] - days[1]) <= 5
        assert bank.start("Checking", "Card")["moves"] == is_near
        if joined:
            kept.texts["move"] = kept.only()["text"]
        else:
            if is_near:
                kept.take_apart()
            for half, text in (("left", LEFT), ("arrived", ARRIVED)):
                kept.texts[half] = bank.entry(text)["text"]
        kept.files.update(bank.books.files())
        yield kept


@pytest.fixture(scope="module")
def halves(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Kept]:
    folder = tmp_path_factory.mktemp("halves")
    yield from keep(folder, request.param, FAR[request.param], joined=False)


@pytest.fixture(scope="module")
def recognized(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Kept]:
    folder = tmp_path_factory.mktemp("recognized")
    yield from keep(folder, request.param, NEAR[request.param], joined=True)


# --- Where updates can be --------------------------------------------------------------------


def place_of(placed: Placed, days: dict[str, int], one: str | Update) -> Place:
    """When it counts: by its day, and on the same day by the order in the file."""
    day = one.day if isinstance(one, Update) else days[one]
    return day, list(placed).index(one)


def scenarios(
    pairs: dict[str, tuple[int, int]], names: Sequence[str]
) -> list[ParameterSet]:
    """One update of either account, on each day from the first half to the last, in each order
    that makes a difference."""
    found = []
    for pair, (left, arrived) in pairs.items():
        first, last = sorted((left, arrived))
        days = {"left": left, "arrived": arrived, "move": first}
        for name in (CHECKING, CARD):
            seen_orders = set()
            for day in sorted({first, (first + last) // 2, last}):
                for placed in permutations((*names, Update(name, day))):
                    by_place = sorted(
                        placed, key=lambda one: place_of(placed, days, one)
                    )
                    order = "-".join(
                        "update" if isinstance(one, Update) else one for one in by_place
                    )
                    if (day, order) in seen_orders:
                        continue
                    seen_orders.add((day, order))
                    label = (
                        f"{pair}, {name.rpartition(':')[2]}, {-day} days ago, {order}"
                    )
                    found.append(pytest.param(pair, placed, id=label))
    return found


# --- Joining and taking apart ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("halves", "placed"), scenarios(FAR, ("left", "arrived")), indirect=["halves"]
)
def test_joined_taken_apart_and_undone(halves: Kept, placed: Placed) -> None:
    bank = halves.bank
    halves.place(placed)
    two, balances = bank.listed(), held(bank)

    # There's always a day and a place for it: those of the half in the updated account.
    join(bank, LEFT, ARRIVED)
    joining, [move] = bank.app.changes()[0]["id"], bank.listed()
    assert move.changes == AMOUNT
    assert held(bank) == balances
    halves.sync_agrees(balances)

    halves.take_apart()
    taking_apart = bank.app.changes()[0]["id"]
    assert held(bank) == balances
    assert bank.listed() == two
    halves.sync_agrees(balances)

    bank.app.undo(taking_apart)
    assert (bank.listed(), held(bank)) == ([move], balances)
    bank.app.undo(joining)
    assert (bank.listed(), held(bank)) == (two, balances)
    halves.sync_agrees(balances)


@pytest.mark.parametrize(
    ("halves", "placed", "has_a_place"),
    [
        # It has to be before the first half's update and after the other one's.
        ("same day", ("left", CHECKING, CARD, "arrived"), False),
        ("same day", ("left", CARD, CHECKING, "arrived"), True),
        ("same day", ("arrived", CHECKING, CARD, "left"), True),
        ("same day", ("arrived", CARD, CHECKING, "left"), False),
        # Neither on the day it left nor on the day it arrived.
        ("later", ("left", CHECKING, CARD, "arrived"), False),
        ("earlier", ("arrived", CARD, CHECKING, "left"), False),
    ],
    indirect=["halves"],
    ids=lambda value: (
        "-".join(one.rpartition(":")[2] for one in value)
        if isinstance(value, tuple)
        else None
    ),
)
def test_joining_with_an_update_of_each(
    halves: Kept, placed: Sequence[str], has_a_place: bool
) -> None:
    bank = halves.bank
    day = sum(halves.days.values()) // 2
    halves.place([Update(one, day) if one in AMOUNT else one for one in placed])
    two, balances, files = bank.listed(), held(bank), bank.books.files()

    if has_a_place:
        join(bank, LEFT, ARRIVED)
        assert held(bank) == balances
        halves.take_apart()
    else:
        left, arrived = bank.entry(LEFT), bank.entry(ARRIVED)
        path = f"/api/transactions/{left['id']}/join"
        body = {
            "expected": left["text"],
            "other": arrived["id"],
            "other_expected": arrived["text"],
        }
        said = bank.app.refused("POST", path, body)
        assert "Checking" in said or "Card" in said, said
        assert str(int(bank.day(day)[-2:])) in said, "it doesn't name the day"
        assert bank.books.files() == files
    assert (bank.listed(), held(bank)) == (two, balances)


@pytest.mark.parametrize(
    ("recognized", "placed"), scenarios(NEAR, ("move",)), indirect=["recognized"]
)
def test_one_that_a_sync_recognized(recognized: Kept, placed: Placed) -> None:
    bank, days = recognized.bank, recognized.days
    recognized.place(placed)
    [move], balances = bank.listed(), held(bank)
    [update] = [one for one in placed if isinstance(one, Update)]
    half, (first, last) = days[HALF_OF[update.account]], sorted(days.values())

    recognized.take_apart()

    after = held(bank)
    real = balances | {
        update.account: Decimal(
            UPDATED_TO[update.account]
            + (AMOUNT[update.account] if half > update.day else 0)
        )
    }
    if first < update.day < last:
        assert after == real
    elif first == update.day < half:
        # The spec can be read both ways: the update is on the day of the other half.
        assert after in (balances, real)
    else:
        assert after == balances
    recognized.sync_agrees(after)

    bank.app.undo(bank.app.changes()[0]["id"])
    assert (bank.listed(), held(bank)) == ([move], balances)
    recognized.sync_agrees(balances)
