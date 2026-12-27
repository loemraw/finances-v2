"""Parts with a date of their own: they count on that day, wherever their transaction is.

So the list behind a figure has a transaction from another month if its part is in this one, and
leaves out one from this month whose part isn't.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from decimal import Decimal
from typing import Any

import pytest

from .budgets import counted
from .budgets import read as read_budget
from .changes import NOTHING, Journal, day_after, explained, read_files
from .driver import App, Folder, number
from .test_budget import (
    ACCOUNTS,
    CARD,
    CHECKING,
    GROCERIES,
    INTEREST,
    LOAN,
    MORTGAGE,
    RESTAURANTS,
    SALARY,
    SHOPPING,
)
from .test_flow import EVERYDAY

BOOKS = f"""\
2024-10-29 All of it a month later  ; id:dinner
    {RESTAURANTS}  20 USD  ; date:2024-11-04
    {CARD}  -20 USD  ; date:2024-11-04

2024-10-30 Only the groceries a month later  ; id:slip
    {GROCERIES}  12 USD  ; date:2024-11-02
    {CARD}

2024-10-31 For November  ; id:pay
    {SALARY}  -100 USD  ; date:2024-11-01
    {CHECKING}

2024-11-10 Half now and half later  ; id:halves
    {GROCERIES}  5 USD
    {GROCERIES}  7 USD  ; date:2024-12-02
    {CARD}

2024-11-15 A part of the mortgage later  ; id:mortgage
    {INTEREST}  900 USD
    {LOAN}  600 USD  ; date:2024-12-01
    {CHECKING}  -1,500 USD

2024-11-20 Nothing special  ; id:plain
    {GROCERIES}  3 USD
    {CARD}

2024-11-21 Only the card later  ; id:card
    {GROCERIES}  4 USD
    {CARD}  -4 USD  ; date:2024-12-05

2024-11-28 Only the shoes later  ; id:shoes
    {SHOPPING}  30 USD  ; date:2024-12-03
    {CARD}

2024-11-29 All of it later  ; id:brunch
    {RESTAURANTS}  25 USD  ; date:2024-12-01
    {CARD}  -25 USD  ; date:2024-12-01
"""

Behind = dict[str, Decimal]  # what counts of each transaction


def behind(
    journal: Journal, accounts: Collection[str], month: tuple[str, str]
) -> dict[str, Behind]:
    """For each place, what counts of which transactions, by the days of the parts."""
    found: defaultdict[str, Behind] = defaultdict(lambda: defaultdict(Decimal))
    for part in journal.others(accounts, day_after(month[0], -1), month[1]):
        found[part.account][part.entry] -= journal.spent(part)
    return {place: dict(parts) for place, parts in found.items()}


def check(app: App, query: str, expected: Behind) -> None:
    page = app.transactions(q=query, counted=True, limit=1000)
    listed = {found["id"]: number(found["counted"]) for found in page["transactions"]}
    assert listed == expected, query
    assert page["counted_count"] == len(expected), query
    assert counted(app, query, limit=2) == sum(expected.values(), NOTHING), query


def together(found: dict[str, Behind], places: Collection[str]) -> Behind:
    added: Behind = defaultdict(Decimal)
    for place in places:
        for entry_id, amount in found.get(place, {}).items():
            added[entry_id] += amount
    return dict(added)


@pytest.fixture
def dated(app: App, books: Folder) -> Journal:
    accounts = ACCOUNTS.replace("kind:loan", f"kind:loan, budget:{MORTGAGE}")
    books.fill(accounts=accounts, entries=BOOKS)
    app.changes()
    return read_files(app)


OCTOBER = ("2024-10-01", "2024-10-31")
NOVEMBER = ("2024-11-01", "2024-11-30")
DECEMBER = ("2024-12-01", "2024-12-31")


@pytest.mark.parametrize("days", [OCTOBER, NOVEMBER, DECEMBER], ids=lambda d: d[0][:7])
def test_on_budgets_and_in_the_cash_flow(
    app: App, dated: Journal, days: tuple[str, str]
) -> None:
    found = behind(dated, EVERYDAY, days)
    by_hand = {
        OCTOBER: {},
        NOVEMBER: {"slip": -12, "halves": -5, "plain": -3, "card": -4},
        DECEMBER: {"halves": -7},
    }
    assert found.get(GROCERIES, {}) == by_hand[days]

    lines = read_budget(app, days[0][:7])["lines"]
    shown = set()
    for line in lines:
        places = [part["id"] for part in line["parts"]] or [line["id"]]
        shown |= set(places)
        check(app, line["query"], together(found, places))
    assert shown >= found.keys()

    places_of = {
        "Salary": [SALARY],
        "Food": [GROCERIES, RESTAURANTS],
        "Groceries": [GROCERIES],
        "Restaurants": [RESTAURANTS],
        "Shopping": [SHOPPING],
        "Home": [INTEREST, LOAN],
        "Mortgage": [INTEREST, LOAN],
    }
    flow = app.get("/api/flow", **{"from": days[0], "to": days[1]})
    nodes = {node["label"]: node for node in flow["nodes"] if node["query"]}
    assert nodes.keys() == {
        label for label, places in places_of.items() if together(found, places)
    }
    for label, node in nodes.items():
        expected = together(found, places_of[label])
        assert number(node["value"]) == abs(sum(expected.values(), NOTHING)), label
        check(app, node["query"], expected)


@pytest.mark.parametrize("account", [None, CHECKING, CARD])
def test_in_a_change(app: App, dated: Journal, account: str | None) -> None:
    accounts = [account] if account else dated.accounts
    for days in (OCTOBER, NOVEMBER, DECEMBER):
        before = day_after(days[0], -1)
        # The two sides of some are in different months, so it says what doesn't add up.
        change = explained(app, before, days[1], account, balanced=False)
        found = behind(dated, accounts, days)
        reasons: dict[str, Any] = {r["account"]: r for r in change["money"]["reasons"]}
        assert reasons.keys() == found.keys(), days
        for place, reason in reasons.items():
            assert number(reason["effect"]) == sum(found[place].values(), NOTHING)
            assert reason["count"] == len(found[place]), reason
            check(app, reason["query"], found[place])
