"""What the budget tests use to read a month and check it with hledger."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

from app.books import query_terms

from .driver import Amounts, App, Folder, number, optional

EVERYDAY = "tag:^everyday$"
# Whole transactions, so that what was opened together with a checking account is left out.
NOT_OPENING = 'not:any:"acct:^Equity:Opening balances(:|$)"'
# At cost, and otherwise with the price of the day, in the main asset of these tests.
AT_COST = ("-B", "--infer-costs", "--value=then,USD")

Line = dict[str, Any]
Value = tuple[Decimal | None, list[str]]


def months(month: str, count: int, *, before: int = 0) -> list[str]:
    """This one and the ones after it, or from some months before it."""
    start = int(month[:4]) * 12 + int(month[5:]) - 1 - before
    return [f"{n // 12}-{n % 12 + 1:02}" for n in range(start, start + count)]


def value(total: Mapping[str, Any]) -> Value:
    """A Total: what it's worth, and what that leaves out."""
    return optional(total["value"]), sorted(total["missing"])


def usd(amount: str) -> Value:
    return Decimal(amount), []


def read(app: App, month: str) -> dict[str, Any]:
    """A month, after checking everything in it that has to add up."""
    budget: dict[str, Any] = app.get("/api/budget", month=month)
    assert budget["month"] == month
    lines = budget["lines"]

    # No place is there twice, neither as a line nor as a part of one.
    places = [line["id"] for line in lines]
    for line in lines:
        inside = [part["id"] for part in line["parts"]]
        if line["id"] in inside:  # what's booked on the category itself
            inside.remove(line["id"])
        places += inside
    assert len(set(places)) == len(places), places

    for line in lines:
        assert line["direction"] in ("in", "out")
        if line["parts"]:
            added = _add(part["actual"] for part in line["parts"])
            assert added == _add([line["actual"]]), line
        if line["target"]:
            check_left(line)

    # Every place counts by itself, also when a line sums up several.
    single = [p["actual"] for ln in lines for p in ln["parts"] or [ln]]
    came_in = [actual for actual in single if number(actual["value"] or "0") > 0]
    went_out = [actual for actual in single if actual not in came_in]
    assert _add([budget["in"]]) == _add(came_in)
    assert _add([budget["out"]]) == _add(went_out)
    assert _add([budget["left"]]) == _add([budget["in"], budget["out"]])

    # The promise: this is what the everyday accounts changed by.
    shown = [budget["in"], budget["out"], budget["unexplained"]]
    if budget["not_shown"] is not None:
        assert value(budget["not_shown"]) != usd("0")
        shown.append(budget["not_shown"])
    known, missing = _add(shown)
    changed = everyday_change(app.books, month)
    assert (known, missing) == (changed.pop("USD", Decimal(0)), sorted(changed))
    return budget


def check_left(line: Line) -> None:
    """What's left of a target is the target without what happened."""
    target, missing = value(line["target"]["value"])
    actual, also_missing = value(line["actual"])
    left = None if target is None or actual is None else target - actual
    expected = left, sorted({*missing, *also_missing})
    assert value(line["target"]["left"]) == expected, line


def _add(totals: Iterable[Mapping[str, Any]]) -> tuple[Decimal, list[str]]:
    values = [value(total) for total in totals]
    known = sum((amount or Decimal(0) for amount, _ in values), Decimal(0))
    return known, sorted({asset for _, missing in values for asset in missing})


def everyday_change(books: Folder, month: str) -> Amounts:
    """What hledger says the everyday accounts changed by, up to today."""
    first, end = f"{month}-01", f"{months(month, 2)[1]}-01"
    end = min(end, books.day(1))
    if end <= first:
        return {}
    # By name, because the tag would also find a comment such as `; everyday: lunch`. And not
    # by month, because hledger would then count the whole of this one.
    everyday = [f"acct:^{_literal(name)}$" for name in books.declared(EVERYDAY)]
    if not everyday:
        return {}
    return books.added_up("-b", first, "-e", end, *AT_COST, *everyday, NOT_OPENING)


def _literal(name: str) -> str:
    return re.sub(r"([][\\^$.|?*+(){}])", r"\\\1", name)


def lines_of(budget: Mapping[str, Any]) -> dict[str, Line]:
    return {line["id"]: line for line in budget["lines"]}


def actuals(budget: Mapping[str, Any]) -> dict[str, Value]:
    return {i: value(line["actual"]) for i, line in lines_of(budget).items()}


def parts(line: Line) -> dict[str, Value]:
    return {part["id"]: value(part["actual"]) for part in line["parts"]}


def goals(books: Folder, first: str, count: int) -> list[dict[str, Decimal]]:
    """The targets of some months as hledger counts them, except for those of 0, signed as
    in the app."""
    end = months(first, count + 1)[-1]
    report = books.hledger(
        *("balance", "--budget", "-E", "-M", "-b", first, "-e", end, *AT_COST),
        *(f"any:{EVERYDAY}", f"not:{EVERYDAY}", NOT_OPENING, "-O", "json"),
    )
    found: list[dict[str, Decimal]] = [{} for _ in range(count)]
    for row in json.loads(report)["prRows"]:
        for month, (_, goal) in zip(found, row["prrAmounts"], strict=True):
            for amount in goal or []:
                assert amount["acommodity"] in ("USD", "")
                exact = Decimal(amount["aquantity"]["decimalMantissa"])
                if exact:
                    places = amount["aquantity"]["decimalPlaces"]
                    month[row["prrName"]] = -exact.scaleb(-places)
    # hledger also adds up those inside a category that has none itself.
    return [
        {place: goal for place, goal in month.items() if not _is_above(place, month)}
        for month in found
    ]


def _is_above(place: str, others: Iterable[str]) -> bool:
    return any(other.startswith(f"{place}:") for other in others)


def counted(app: App, query: str, *, limit: int = 3) -> Decimal:
    """What counted toward the figure with this link, after going through all its pages."""
    parts: list[Decimal] = []
    totals: set[Decimal] = set()
    page = app.transactions(q=query, counted=True, limit=limit)
    while True:
        parts += [number(found["counted"]) for found in page["transactions"]]
        totals.add(number(page["counted_total"]))
        if page["next"] is None:
            break
        page = app.transactions(q=query, counted=True, limit=limit, before=page["next"])
    [total] = totals  # the same on every page
    assert sum(parts, Decimal(0)) == total, f"{query}: {parts}"
    return total


def found_by(books: Folder, query: str) -> list[str]:
    """The descriptions of what the Transactions search finds, asking hledger as it does.

    A term with a prefix goes to hledger as it is. It must find the same everywhere: in these
    two time zones it's never the same day.
    """
    terms = query_terms(query)
    for term in terms:
        # A plain word would also find a payee of that name.
        assert re.match("[a-z]+:", term), f"{term} in {query}"
    west, east = (
        json.loads(books.hledger("print", "-O", "json", *terms, time_zone=zone))
        for zone in ("Etc/GMT+12", "Etc/GMT-14")
    )
    assert west == east, f"{query} depends on the time zone"
    return sorted(entry["tdescription"] for entry in west)
