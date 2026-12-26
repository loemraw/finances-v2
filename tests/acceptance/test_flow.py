"""Cash flow: the budget's tally for any days, as a diagram whose parts all add up."""

from __future__ import annotations

import os
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

from .budgets import counted, months, usd, value
from .budgets import read as read_budget
from .changes import NOTHING, OPENING, Journal, day_after, read_files
from .conftest import BACKEND_DIR, hledger_program, run_live_stack, server_time_zone
from .driver import App, Folder, number
from .test_budget import (
    ACCOUNTS,
    BROKERAGE,
    CARD,
    CHECKING,
    FOOD,
    FOOD_COURT,
    GIFTS,
    GROCERIES,
    INTEREST,
    LOAN,
    MORTGAGE,
    NOVEMBER,
    OLD_CARD,
    PRICES,
    RESTAURANTS,
    SALARY,
    SAVINGS,
    SHOPPING,
    TRAVEL,
    WALLET,
)

LEFT_OVER, WAS_THERE = "Left over", "What was there"
MONEY_IN, MONEY_OUT = "Money in", "Money out"
Places = Mapping[str, Decimal]


def read(app: App, start: str, end: str, places: Places) -> dict[str, Any]:
    """A flow, after checking that it adds up everywhere, and that it shows these places."""
    flow: dict[str, Any] = app.get("/api/flow", **{"from": start, "to": end})
    assert (flow["from"], flow["to"]) == (start, end)
    nodes = {node["id"]: node for node in flow["nodes"]}
    assert len(nodes) == len(flow["nodes"])
    assert {node["column"] for node in nodes.values()} <= {0, 1, 2, 3}

    # As much goes into each as comes out of it, from left to right.
    coming: defaultdict[str, Decimal] = defaultdict(Decimal)
    going: defaultdict[str, Decimal] = defaultdict(Decimal)
    pairs = [(link["source"], link["target"]) for link in flow["links"]]
    assert len(set(pairs)) == len(pairs), "two links between the same"
    for link in flow["links"]:
        amount = number(link["value"])
        assert amount > 0, link
        going[link["source"]] += amount
        coming[link["target"]] += amount
        assert nodes[link["source"]]["column"] < nodes[link["target"]]["column"], link
    for name, node in nodes.items():
        amount = number(node["value"])
        assert name in coming or name in going, f"nothing goes through {node}"
        assert coming.get(name, amount) == going.get(name, amount) == amount, node

    # The sources and the ends are the places, each by itself, and what makes up for the rest.
    def of(ends: Mapping[str, Decimal], label: str) -> tuple[Counter[Decimal], Decimal]:
        shown = [node for name, node in nodes.items() if name not in ends]
        rest = [number(node["value"]) for node in shown if node["label"] == label]
        assert len(rest) <= 1
        amounts = [node["value"] for node in shown if node["label"] != label]
        return Counter(map(number, amounts)), sum(rest, NOTHING)

    ins = Counter(amount for amount in places.values() if amount > 0)
    outs = Counter(-amount for amount in places.values() if amount < 0)
    sources, was_there = of(coming, WAS_THERE)
    ends, left_over = of(going, LEFT_OVER)
    assert (sources, ends) == (ins, outs)
    money_in, money_out = sum(ins.elements(), NOTHING), -sum(outs.elements(), NOTHING)
    left = money_in + money_out
    assert (left_over, was_there) == (max(left, NOTHING), max(-left, NOTHING))
    assert value(flow["in"]) == (money_in, [])
    assert value(flow["out"]) == (money_out, [])
    assert value(flow["left"]) == (left, [])
    if places:
        [through] = [node for node in nodes.values() if node["column"] == 1]
        assert through["label"] == (MONEY_OUT if left < 0 else MONEY_IN)
        assert number(through["value"]) == max(money_in, -money_out)
    return flow


def budget_places(budget: dict[str, Any]) -> dict[str, Decimal]:
    """What each place came to on Budgets, also those that a line sums up."""
    single = [part for line in budget["lines"] for part in line["parts"] or [line]]
    found = {place["id"]: number(place["actual"]["value"]) for place in single}
    return {place: amount for place, amount in found.items() if amount}


def same_as_budget(app: App, month: str) -> dict[str, Any]:
    budget = read_budget(app, month)
    last = day_after(f"{months(month, 2)[1]}-01", -1)
    flow = read(app, f"{month}-01", last, budget_places(budget))
    for total in ("in", "out", "left"):
        assert flow[total] == budget[total], f"{total} of {month}"
    return flow


EVERYDAY = [CHECKING, SAVINGS, WALLET, CARD, OLD_CARD]


def tally(journal: Journal, start: str, end: str) -> dict[str, Decimal]:
    """What crossed the line around the everyday accounts, from the files themselves."""
    opened = {part.entry for part in journal.parts if part.account == OPENING}
    found: defaultdict[str, Decimal] = defaultdict(Decimal)
    for part in journal.others(EVERYDAY, day_after(start, -1), end):
        if part.entry not in opened and not part.account.startswith("Equity:"):
            found[part.account] -= journal.spent(part)
    return {place: amount for place, amount in found.items() if amount}


def by_label(flow: dict[str, Any], column: int) -> dict[str, Decimal]:
    shown = [node for node in flow["nodes"] if node["column"] == column]
    return {node["label"]: number(node["value"]) for node in shown}


def test_a_month_is_what_budgets_says(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS, entries=NOVEMBER, prices=PRICES)

    flow = same_as_budget(app, "2024-11")
    for month in ("2024-09", "2024-10", "2024-12"):
        same_as_budget(app, month)

    assert set(by_label(flow, 0)) == {"Salary", "Interest"}
    assert by_label(flow, 1) == {MONEY_IN: Decimal("5004.35")}
    groups = by_label(flow, 2)
    assert groups["Food"] == Decimal("224.70")  # without the food court
    categories = by_label(flow, 3)
    assert categories["Groceries"] == Decimal("164.70")
    assert categories["Restaurants"] == 60
    # A group that's only one place ends there.
    [shopping] = [node for node in flow["nodes"] if node["label"] == "Shopping"]
    assert shopping["column"] == 2
    assert shopping["id"] not in {link["source"] for link in flow["links"]}

    # Each figure links to what's behind it, and the parts that counted add up to it.
    for node in flow["nodes"]:
        if node["label"] in (LEFT_OVER, WAS_THERE, MONEY_IN):
            continue
        assert abs(counted(app, node["query"])) == number(node["value"]), node

    # With the loan shown under its category and a target, which change no figure.
    books.fill(
        accounts=ACCOUNTS.replace("kind:loan", f"kind:loan, budget:{MORTGAGE}"),
        entries=NOVEMBER,
        prices=PRICES,
        budget=f"~ monthly from 2024-09\n    ({FOOD})  200 USD\n",
    )
    joined = same_as_budget(app, "2024-11")
    assert by_label(joined, 2)["Home"] == 1500
    for total in ("in", "out", "left"):
        assert joined[total] == flow[total]


def test_any_days_add_up(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS, entries=NOVEMBER, prices=PRICES)
    app.changes()
    journal = read_files(app)

    for start, end in (
        ("2024-11-02", "2024-11-02"),
        ("2024-11-07", "2024-11-20"),
        ("2024-10-01", "2024-12-31"),
        ("2024-01-01", "2024-12-31"),
    ):
        read(app, start, end, tally(journal, start, end))

    # What's left over adds up, and also the other two as long as nothing was returned.
    single = [same_as_budget(app, month) for month in ("2024-10", "2024-11", "2024-12")]
    quarter = app.get("/api/flow", **{"from": "2024-10-01", "to": "2024-12-31"})
    left = [number(flow["left"]["value"]) for flow in single]
    assert number(quarter["left"]["value"]) == sum(left)

    for start, end in (("2024-11-02", "2024-11-01"), ("2024-11-31", "2024-12-01")):
        params = {"from": start, "to": end}
        assert app.client.get("/api/flow", params=params).status_code == 422


def test_refunds_and_more_out_than_in(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS.replace("kind:loan", f"kind:loan, budget:{MORTGAGE}"),
        entries=f"""\
2024-11-03 Lamp
    {SHOPPING}  20 USD
    {CARD}

2024-11-04 Sent back, with one from before
    {CARD}  90 USD
    {SHOPPING}

2024-11-05 Market
    {GROCERIES}  50 USD
    {FOOD}  5 USD
    {CARD}

2024-11-06 Dinner, paid back by everyone
    {CARD}  12 USD
    {RESTAURANTS}

2024-11-07 Pizza
    {FOOD_COURT}  9 USD
    {CARD}

2024-11-08 Mortgage
    {INTEREST}  100 USD
    {LOAN}  200 USD
    {CHECKING}

2024-11-09 To the brokerage
    {BROKERAGE}  40 USD
    {CHECKING}
""",
    )

    flow = same_as_budget(app, "2024-11")
    # What came back is a source, also when the rest of its group is money out.
    sources = by_label(flow, 0)
    assert sources.pop(WAS_THERE) == 322
    assert sorted(sources.values()) == [12, 70]  # dinner and shopping
    assert by_label(flow, 2)["Food"] == 55
    assert by_label(flow, 3)["Groceries"] == 50
    assert by_label(flow, 3)["Food itself"] == 5
    assert value(flow["left"]) == usd("-322")


def test_with_nothing_to_show(app: App, books: Folder) -> None:
    def nothing(start: str, end: str) -> None:
        flow = read(app, start, end, {})
        assert flow["nodes"] == flow["links"] == []

    books.fill(accounts=ACCOUNTS, entries=NOVEMBER, prices=PRICES)
    nothing("2024-08-01", "2024-08-31")
    nothing("2024-11-10", "2024-11-10")  # only a trade inside the brokerage
    nothing(books.day(20), books.day(40))

    everyday = ACCOUNTS.replace(", everyday:", "").replace("  ; everyday:", "")
    books.fill(accounts=everyday, entries=NOVEMBER, prices=PRICES)
    nothing("2024-11-01", "2024-11-30")

    books.fill(accounts=ACCOUNTS.replace("  ; main:", ""), entries=NOVEMBER)
    params = {"from": "2024-11-01", "to": "2024-11-30"}
    assert app.client.get("/api/flow", params=params).status_code == 409


def test_what_has_no_price_is_named(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
2024-11-03 Train
    {TRAVEL}  1000 JPY
    {WALLET}

2024-11-04 Souvenir
    {GIFTS}  30 USD
    {CARD}

2024-11-06 Paycheck
    {CHECKING}  400 USD
    {SALARY}
""",
    )

    params = {"from": "2024-11-01", "to": "2024-11-30"}
    flow, budget = app.get("/api/flow", **params), read_budget(app, "2024-11")
    assert value(flow["out"]) == (Decimal(-30), ["JPY"])
    for total in ("in", "out", "left"):
        assert flow[total] == budget[total]


def test_only_what_happened_up_to_today_counts(app: App, books: Folder) -> None:
    today = books.day()
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
{today} Today
    {SHOPPING}  5 USD
    {CARD}

{books.day(1)} Tomorrow
    {SHOPPING}  70 USD
    {CARD}
""",
    )
    read(app, books.day(-3), books.day(30), {SHOPPING: Decimal(-5)})
    same_as_budget(app, today[:7])


def test_every_month_of_the_made_up_books(tmp_path: Path) -> None:
    books = Folder(tmp_path / "books", hledger_program(), server_time_zone())
    env = {
        **os.environ,
        "BOOKS_DIR": str(books.path),
        "HLEDGER_BIN": books.program,
        "TZ": books.time_zone,
    }
    subprocess.run(
        [sys.executable, "-m", "app.services.seed", "--today", books.day()],
        cwd=BACKEND_DIR,
        env=env,
        check=True,
    )

    with (
        run_live_stack(
            tmp_path, books=books.path, log_filename="acceptance-seed.log"
        ) as stack,
        stack.client() as client,
    ):
        app = App(client, stack.books)
        for month in months(books.day()[:7], 14, before=12):
            flow = same_as_budget(app, month)
            labels = [node["label"] for node in flow["nodes"]]
            assert len(labels) > 5 or month > books.day()[:7], month
