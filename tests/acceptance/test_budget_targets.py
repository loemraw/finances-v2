"""Setting targets, those written by hand, and showing an account under a category."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from .budgets import (
    actuals,
    check_left,
    found_by,
    goals,
    lines_of,
    months,
    parts,
    read,
    usd,
    value,
)
from .driver import ASSETS, App, Folder, number

CHECKING = "Assets:Ally Bank:Checking"
SAVINGS = "Assets:Ally Bank:Savings"
BROKERAGE = "Assets:Vanguard:Brokerage"
# As someone may have called it by hand.
LOAN = r"Liabilities:Wells + Fargo (US):Home = 30 yr. [old] $\1"
SIMILAR = f"{LOAN}2"
SALARY = "Income:Salary"
FOOD = "Expenses:Food"
GROCERIES = "Expenses:Food:Groceries"
RESTAURANTS = "Expenses:Food:Restaurants"
FOOD_COURT = "Expenses:Food court"
FUN = "Expenses:Fun"
GIFTS = "Expenses:Gifts"
TRAVEL = "Expenses:Travel"
MORTGAGE = "Expenses:Home:Mortgage"
INTEREST = "Expenses:Home:Mortgage:Interest"
UNEXPLAINED = "Equity:Unexplained changes"

PLACES = [
    *(BROKERAGE, LOAN, SIMILAR, SALARY, FOOD, GROCERIES, RESTAURANTS, FOOD_COURT),
    *(FUN, GIFTS, TRAVEL, "Expenses:Home", MORTGAGE, INTEREST),
]
TAGS = {
    BROKERAGE: "  ; kind:investments, bank:Vanguard",
    LOAN: "  ; kind:loan, bank:Wells + Fargo (US)",
    SIMILAR: "  ; kind:loan, bank:Wells + Fargo (US)",
}
TAGS_OF_SAVINGS = "kind:savings, bank:Ally Bank"
ACCOUNTS = (
    f"{ASSETS}commodity 1,000.00 EUR\n"
    f"account {CHECKING}  ; kind:checking, bank:Ally Bank, everyday:\n"
    f"account {SAVINGS}  ; {TAGS_OF_SAVINGS}\n"
    + "".join(f"account {place}{TAGS.get(place, '')}\n" for place in PLACES)
    + f"account {UNEXPLAINED}\n"
)

MONTHS = months("2024-08", 9)  # to April 2025
# The asset, the amount, whether it's for that month only, and whether it was made by hand.
Target = tuple[str, Decimal, bool, bool]
# The first month, the last one, the amount, and whether it's for that month only.
Span = tuple[str, str, str, bool]


def put(
    app: App, place: str, month: str, amount: str | None, *, only: bool = False
) -> None:
    body = {"id": place, "month": month, "amount": amount, "only_month": only}
    assert app.send("PUT", "/api/budget/target", body) is None


def refused(
    app: App,
    place: str,
    month: str,
    amount: str | None,
    status: int | None,
    only: bool = False,
) -> str:
    body = {"id": place, "month": month, "amount": amount, "only_month": only}
    return app.refused("PUT", "/api/budget/target", body, status=status)


def targets(app: App) -> list[dict[str, Target]]:
    """The targets of each of the months, by place."""
    found: list[dict[str, Target]] = []
    for month in MONTHS:
        lines = lines_of(app.get("/api/budget", month=month))
        found.append({i: target(ln) for i, ln in lines.items() if ln["target"]})
    # They're what hledger counts.
    counted = goals(app.books, MONTHS[0], len(MONTHS))
    assert [
        {i: t[1] for i, t in of_month.items() if t[1]} for of_month in found
    ] == counted
    return found


def target(line: dict[str, Any]) -> Target:
    """A target in the main asset."""
    check_left(line)
    found = line["target"]
    amount = number(found["amount"]["quantity"])
    assert value(found["value"]) == (amount, [])
    return found["amount"]["asset"], amount, found["only_month"], found["by_hand"]


# Everything here but the rule for Food. The commented one only looks like another.
OTHERS = [
    "; What we agreed on with Sam: 600 is plenty\n",
    f"""\
; These are from the old spreadsheet
~ monthly from 2024-10 to 2025-03  ; half a year
    ({FUN})    100 USD   ; the  spaces stay
""",
    f"~ monthly from 2024-09\n\t({SALARY})\t\t-5,000.00 USD  ; a raise in May?\n",
    f"""\
comment
~ monthly from 2024-09
    ({FOOD})  1.00 USD
end comment
""",
    f"~ monthly from 2024-09\n    ({FOOD_COURT})  15 USD\n",
    f"~ monthly from 2024-12 to 2025-01\n    ({BROKERAGE})  1,000 USD\n",
]
BUDGET = "\n".join(
    [OTHERS[0], f"~ monthly from 2024-09\n    ({FOOD})  600.00 USD\n", *OTHERS[1:]]
)


def only_food_changed(text: str) -> None:
    """Every other rule and comment is there to the letter, and in the same order."""
    ends = []
    for other in OTHERS:
        assert text.count(other) == 1, f"{other}\nisn't as it was in\n{text}"
        ends.append(text.index(other))
        text = text.replace(other, "\n" * len(other))
    assert ends == sorted(ends)
    for line in text.splitlines():
        assert line.strip() == "" or line.startswith("~ ") or f"({FOOD})" in line, line


def plan(*spans: Span) -> list[Target | None]:
    found: list[Target | None] = [None] * len(MONTHS)
    for first, last, amount, only in spans:
        for position in range(MONTHS.index(first), MONTHS.index(last) + 1):
            found[position] = ("USD", Decimal(amount), only, False)
    return found


def test_changing_a_target_month_by_month(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS, budget=BUDGET)
    start = targets(app)

    def food_is(*spans: Span) -> None:
        now = targets(app)
        assert [month.get(FOOD) for month in now] == plan(*spans)
        # All the others are the same in every month.
        for before, after in zip(start, now, strict=True):
            assert after == {
                **{place: target for place, target in before.items() if place != FOOD},
                **({FOOD: after[FOOD]} if FOOD in after else {}),
            }
        only_food_changed(books.text("budget.journal"))

    def change(month: str, amount: str | None, *, only: bool = False) -> None:
        changes = app.changes()
        put(app, FOOD, month, amount, only=only)
        assert app.gained(changes) == 1

    food_is(("2024-09", "2025-04", "-600", False))

    # From a month on. The months before it keep what they had.
    change("2024-11", "-500")
    food_is(
        ("2024-09", "2024-10", "-600", False), ("2024-11", "2025-04", "-500", False)
    )

    # One month in the middle of others.
    change("2025-01", "-900", only=True)
    food_is(
        ("2024-09", "2024-10", "-600", False),
        ("2024-11", "2024-12", "-500", False),
        ("2025-01", "2025-01", "-900", True),
        ("2025-02", "2025-04", "-500", False),
    )

    # A new amount from an earlier month on keeps that one, and goes on after it.
    change("2024-11", "-550.25")
    food_is(
        ("2024-09", "2024-10", "-600", False),
        ("2024-11", "2024-12", "-550.25", False),
        ("2025-01", "2025-01", "-900", True),
        ("2025-02", "2025-04", "-550.25", False),
    )

    # A month without one, and then a target of nothing, which is something else.
    change("2025-01", None, only=True)
    food_is(
        ("2024-09", "2024-10", "-600", False),
        ("2024-11", "2024-12", "-550.25", False),
        ("2025-02", "2025-04", "-550.25", False),
    )
    change("2025-01", "0", only=True)
    food_is(
        ("2024-09", "2024-10", "-600", False),
        ("2024-11", "2024-12", "-550.25", False),
        ("2025-01", "2025-01", "0", True),
        ("2025-02", "2025-04", "-550.25", False),
    )

    # None from a month on, except for the one set by itself.
    change("2024-11", None)
    food_is(("2024-09", "2024-10", "-600", False), ("2025-01", "2025-01", "0", True))

    # Set again, it fills the months without one, also before the first rule.
    change("2024-08", "-450")
    food_is(
        ("2024-08", "2024-12", "-450", False),
        ("2025-01", "2025-01", "0", True),
        ("2025-02", "2025-04", "-450", False),
    )

    # From a month on that was set by itself. Here it's also the other way around.
    change("2025-01", "20")
    food_is(("2024-08", "2024-12", "-450", False), ("2025-01", "2025-04", "20", False))
    change("2024-08", None)
    food_is()


def test_a_month_left_over_was_not_set_by_itself(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS)

    def food_is(*spans: Span) -> None:
        assert [month.get(FOOD) for month in targets(app)] == plan(*spans)

    put(app, FOOD, "2025-01", "-600")
    put(app, FOOD, "2025-02", "-500")
    food_is(
        ("2025-01", "2025-01", "-600", False), ("2025-02", "2025-04", "-500", False)
    )
    put(app, FOOD, "2024-12", "-400")
    food_is(("2024-12", "2025-04", "-400", False))

    # December is left over between one that was set by itself and a longer one.
    put(app, FOOD, "2024-11", "-900", only=True)
    put(app, FOOD, "2025-01", "-300")
    food_is(
        ("2024-11", "2024-11", "-900", True),
        ("2024-12", "2024-12", "-400", False),
        ("2025-01", "2025-04", "-300", False),
    )
    put(app, FOOD, "2024-10", "-200")
    food_is(
        ("2024-10", "2024-10", "-200", False),
        ("2024-11", "2024-11", "-900", True),
        ("2024-12", "2025-04", "-200", False),
    )

    # The files say which one it is, also for someone who writes them by hand.
    rule = "~ monthly from 2024-11 to 2024-12  ; only-this-month:"
    assert "only-this-month:" in next(
        line
        for line in books.text("budget.journal").splitlines()
        if line.startswith("~ monthly from 2024-11 to 2024-12")
    )
    books.fill(accounts=ACCOUNTS, budget=f"{rule}\n    ({FOOD})  90 USD\n")
    put(app, FOOD, "2024-10", "-200")
    food_is(
        ("2024-10", "2024-10", "-200", False),
        ("2024-11", "2024-11", "-90", True),
        ("2024-12", "2025-04", "-200", False),
    )


def test_setting_what_is_there_already_is_no_change(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS, budget=BUDGET)
    before = app.changes(), books.files()

    put(app, FOOD, "2024-09", "-600")
    put(app, FOOD, "2024-12", "-600.00")
    put(app, FOOD, "2024-08", None, only=True)
    put(app, GIFTS, "2024-11", None)

    assert (app.changes(), books.files()) == before

    # Also when it takes more than one rule to say it.
    books.fill(
        accounts=ACCOUNTS,
        budget=f"""\
~ monthly from 2024-09 to 2024-11  ; until Sam moved in
    ({FOOD})  600 USD
~ monthly from 2024-11 to 2024-12  ; only-this-month:
    ({FOOD})  900 USD  ; the party
~ monthly from 2024-12
    ({FOOD})  600.00 USD  ; and still enough
""",
    )
    before = app.changes(), books.files()
    for month in ("2024-09", "2024-10", "2024-12", "2025-02"):
        put(app, FOOD, month, "-600")
        assert (app.changes(), books.files()) == before, month


def test_comments_on_a_changed_target_stay(app: App, books: Folder) -> None:
    header, below, amount = "; see the wiki", "    ; Sam agrees", "; was 500 once"
    for month, new, only in (
        ("2024-09", "-700", False),
        ("2024-08", "-700", False),
        ("2024-11", "-700", False),
        ("2024-11", "-700", True),
        ("2024-09", "-700", True),
        ("2024-11", None, False),
        ("2024-11", None, True),
    ):
        books.fill(
            accounts=ACCOUNTS,
            budget=f"~ monthly from 2024-09  {header}\n{below}\n"
            f"    ({FOOD})  600.00 USD  {amount}\n",
        )
        put(app, FOOD, month, new, only=only)

        lines = books.text("budget.journal").splitlines()
        what = "\n".join([f"{month} {new} {only}", *lines])
        assert any(ln[0] == "~" and ln.endswith(header) for ln in lines if ln), what
        assert below in lines, what
        assert any(f"({FOOD})" in ln and ln.endswith(amount) for ln in lines), what


HARMLESS = f"alias Expenses:Eating out={RESTAURANTS}\n"
FUN_RULE = f"\n~ monthly from 2024-09\n    ({FUN})  100 USD\n"


@pytest.mark.parametrize(
    ("budget", "amount"),
    [
        pytest.param(f"alias {FOOD}={FUN}\n{FUN_RULE}", "-600", id="alias"),
        pytest.param(
            f"alias {FOOD}={FUN}\n\n~ monthly from 2024-09\n    ({FOOD})  600 USD\n",
            None,
            id="alias-when-removing",
        ),
        # The two around each other add up in hledger, which makes this harder to notice.
        pytest.param(
            f"alias {FOOD}={GROCERIES}\n\n"
            f"~ monthly from 2024-09 to 2024-10\n    ({GROCERIES})  300 USD\n",
            "-600",
            id="alias-for-one-inside",
        ),
        pytest.param(f"{FUN_RULE}\napply account Ours\n", "-600", id="apply-account"),
        pytest.param(f"decimal-mark ,\n{FUN_RULE}", "-1234.567", id="decimal-mark"),
    ],
)
def test_a_target_that_hledger_would_read_as_something_else(
    app: App, books: Folder, budget: str, amount: str | None
) -> None:
    books.fill(accounts=ACCOUNTS, budget=budget)
    for only in (False, True):
        refused(app, FOOD, "2024-11", amount, None, only=only)


def test_an_alias_for_something_else_is_no_reason_to_refuse(
    app: App, books: Folder
) -> None:
    books.fill(accounts=ACCOUNTS, budget=f"{HARMLESS}{FUN_RULE}")
    put(app, FOOD, "2024-11", "-600", only=True)
    assert targets(app)[MONTHS.index("2024-11")] == {
        FUN: ("USD", Decimal(-100), False, False),
        FOOD: ("USD", Decimal(-600), True, False),
    }


def test_undoing_a_target(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS, budget=BUDGET)
    app.changes()  # so that what was filled in by hand is recorded
    files = books.files()

    # Undoing the latest change restores the file exactly.
    for month, amount, only in (
        ("2024-11", "-500", True),
        ("2024-11", "-500", False),
        ("2024-11", None, False),
        ("2024-09", "-500", False),
    ):
        put(app, FOOD, month, amount, only=only)
        assert books.files() != files
        app.undo(app.changes()[0]["id"])
        assert books.files() == files


# The place, the month, the amount, and whether it's for that month only.
Step = tuple[str, str, str | None, bool]
FOOD_BEFORE: Step = (FOOD, "2024-09", "-600", False)


def do(app: App, step: Step) -> str:
    """Set or remove a target, and tell which change it was."""
    place, month, amount, only = step
    put(app, place, month, amount, only=only)
    change: str = app.changes()[0]["id"]
    return change


@pytest.mark.parametrize(
    ("before", "step", "later"),
    [
        # Each of these would come to both amounts together.
        pytest.param(
            FOOD_BEFORE,
            (FOOD, "2024-11", None, False),
            (FOOD, "2024-12", "-500", False),
            id="from-a-later-month-on",
        ),
        pytest.param(
            FOOD_BEFORE,
            (FOOD, "2024-11", None, True),
            (FOOD, "2024-11", "-100", True),
            id="in-the-same-month",
        ),
        pytest.param(
            (GROCERIES, "2024-09", "-300", False),
            (GROCERIES, "2024-12", None, False),
            (FOOD, "2024-12", "-600", False),
            id="around-it",
        ),
    ],
)
def test_a_target_is_not_undone_into_a_later_one(
    app: App, books: Folder, before: Step, step: Step, later: Step
) -> None:
    books.fill(accounts=ACCOUNTS)
    do(app, before)
    files = books.files()
    change, later_change = do(app, step), do(app, later)

    app.refused("POST", f"/api/history/{change}/undo", {}, status=409)

    # After the later one it can be undone.
    app.undo(later_change)
    app.undo(change)
    assert books.files() == files


def test_a_target_is_not_undone_for_what_is_shown_elsewhere_now(
    app: App, books: Folder
) -> None:
    books.fill(accounts=ACCOUNTS, entries=PAYMENTS)
    do(app, (LOAN, "2024-11", "-600", False))
    files = books.files()
    change = do(app, (LOAN, "2024-11", None, False))
    app.send("PATCH", "/api/account", {"budget_under": MORTGAGE}, id=LOAN)
    shown = app.changes()[0]["id"]

    app.refused("POST", f"/api/history/{change}/undo", {}, status=409)

    app.undo(shown)
    app.undo(change)
    assert books.files() == files


@pytest.mark.parametrize(
    ("before", "step", "later"),
    [
        pytest.param(
            FOOD_BEFORE,
            (FOOD, "2024-11", "-500", True),
            (GIFTS, "2024-11", "-25", False),
            id="another-place",
        ),
        pytest.param(
            (GROCERIES, "2024-09", "-300", False),
            (GROCERIES, "2024-11", None, False),
            (RESTAURANTS, "2024-11", "-80", False),
            id="next-to-it",
        ),
        pytest.param(
            (GROCERIES, "2024-09", "-300", True),
            (GROCERIES, "2024-09", None, True),
            (FOOD, "2024-11", "-600", False),
            id="around-it-in-other-months",
        ),
        pytest.param(
            (FOOD, "2024-09", "-600", True),
            (FOOD, "2024-09", None, True),
            (FOOD, "2024-11", "-500", False),
            id="in-other-months",
        ),
    ],
)
def test_undoing_a_target_leaves_later_ones_alone(
    app: App, books: Folder, before: Step, step: Step, later: Step
) -> None:
    # As if it had never been made.
    books.fill(accounts=ACCOUNTS, budget=BUDGET.replace(FOOD, TRAVEL))
    do(app, before)
    do(app, later)
    expected = targets(app)

    books.fill(accounts=ACCOUNTS, budget=BUDGET.replace(FOOD, TRAVEL))
    do(app, before)
    change = do(app, step)
    do(app, later)
    assert targets(app) != expected
    app.undo(change)
    assert targets(app) == expected


def test_a_target_for_money_in_and_for_an_account(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries=f"2024-11-03 Pay\n    {CHECKING}  4,000 USD\n    {SALARY}",
        prices="P 2024-08-01 EUR 1.10 USD\n",
        budget=f"~ monthly from 2024-09\n    ({TRAVEL})  200.00 EUR\n",
    )

    put(app, SALARY, "2024-11", "5000.123456789012")
    put(app, BROKERAGE, "2024-11", "-1000")
    # In the asset that the target has already.
    put(app, TRAVEL, "2024-11", "-300")

    budget = read(app, "2024-11")
    lines = lines_of(budget)
    directions = {i: line["direction"] for i, line in lines.items()}
    assert directions == {SALARY: "in", BROKERAGE: "out", TRAVEL: "out"}
    exact = Decimal("5000.123456789012")
    assert target(lines[SALARY]) == ("USD", exact, False, False)
    assert target(lines[BROKERAGE]) == ("USD", Decimal(-1000), False, False)
    in_euros = lines[TRAVEL]["target"]
    assert in_euros["amount"]["asset"] == "EUR"
    assert number(in_euros["amount"]["quantity"]) == -300
    assert value(in_euros["value"]) == usd("-330")
    assert actuals(budget)[SALARY] == usd("4000")


def test_what_can_have_a_target(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS)

    targetable = app.get("/api/budget", month="2024-11")["targetable"]
    assert set(PLACES) <= set(targetable)
    assert not {CHECKING, UNEXPLAINED, "Equity"} & set(targetable)

    for wrong in (CHECKING, UNEXPLAINED, "Expenses:Nope", "Expenses:Foo", "Fun", ""):
        refused(app, wrong, "2024-11", "-5", 422)
    for amount in ("", "five", "1e3", "--5", "5 USD"):
        refused(app, FOOD, "2024-11", amount, 422)
    for month in ("2024-13", "2024", "2024-11-01", ""):
        refused(app, FOOD, month, "-5", 422)


def test_no_target_inside_or_around_another(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        budget=f"~ monthly from 2024-11 to 2025-01\n    ({GROCERIES})  300 USD\n",
    )

    # It says which one is in the way, also when only some months overlap.
    assert "Groceries" in refused(app, FOOD, "2024-11", "-600", 409)
    assert "Groceries" in refused(app, FOOD, "2024-09", "-600", 409)
    assert "Groceries" in refused(app, FOOD, "2024-12", "-600", 409, only=True)

    # Next to it, and in other months, there is no conflict.
    put(app, RESTAURANTS, "2024-11", "-80", only=True)
    put(app, FOOD_COURT, "2024-11", "-10")
    put(app, FOOD, "2024-10", "-600", only=True)
    put(app, FOOD, "2025-01", "-700")
    amounts = [{i: str(t[1]) for i, t in month.items()} for month in targets(app)]
    court = {FOOD_COURT: "-10"}
    assert amounts == [
        *({}, {}, {FOOD: "-600"}),
        {GROCERIES: "-300", RESTAURANTS: "-80", **court},
        {GROCERIES: "-300", **court},
        *([{FOOD: "-700", **court}] * 4),
    ]

    # The other way around.
    for month, only in (("2024-11", False), ("2024-10", True), ("2025-02", True)):
        detail = refused(app, GROCERIES, month, "-5", 409, only=only)
        assert "Food" in detail.replace("Food: Groceries", "")
    # Removing one is never in the way.
    put(app, GROCERIES, "2024-09", None)


BY_HAND = f"""\
; we shop on Mondays
~ weekly from 2024-11-04
    ({FOOD})  50.00 USD  ; each

~ monthly from 2024-09
    ({FUN})  100.00 USD
~ monthly from 2024-10
    ({FUN})  20.00 USD  ; and a bit more

; one rule for two
~ monthly from 2024-09
    ({TRAVEL})  70 USD
    ({FOOD_COURT})  15 USD
"""


def test_targets_written_by_hand_in_another_form(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        budget=f"{BY_HAND}\n~ monthly from 2024-09\n    ({GIFTS})  30 USD\n",
    )

    by_hand = {
        FOOD: "-200",  # four Mondays
        FUN: "-120",
        TRAVEL: "-70",
        FOOD_COURT: "-15",
    }
    november = targets(app)[MONTHS.index("2024-11")]
    assert {i: (t[1], t[3]) for i, t in november.items()} == {
        **{place: (Decimal(amount), True) for place, amount in by_hand.items()},
        GIFTS: (Decimal(-30), False),
    }

    for place in by_hand:
        for amount in ("-5", None):
            refused(app, place, "2024-11", amount, 409)
            refused(app, place, "2024-11", amount, 409, only=True)

    # Changing another one leaves them alone, to the letter.
    put(app, GIFTS, "2024-11", "-40")
    assert BY_HAND.strip() in books.text("budget.journal")
    now = targets(app)[MONTHS.index("2024-11")]
    assert now.pop(GIFTS)[1] == -40
    assert now == {place: november[place] for place in by_hand}


def test_a_target_by_hand_inside_another(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries=f"2024-11-03 Market\n    {GROCERIES}  250 USD\n    {CHECKING}\n",
        budget=f"~ monthly from 2024-09\n    ({FOOD})  600 USD\n"
        f"~ monthly from 2024-09\n    ({GROCERIES})  300 USD\n",
    )

    # hledger adds the one inside to the other, and the money is there once.
    [line] = read(app, "2024-11")["lines"]
    assert (line["id"], value(line["actual"])) == (FOOD, usd("-250"))
    assert target(line) == ("USD", Decimal(-900), False, True)
    for place in (FOOD, GROCERIES):
        refused(app, place, "2024-11", "-5", 409)

    # Removing the one inside leaves an ordinary target.
    put(app, GROCERIES, "2024-11", None)
    [line] = read(app, "2024-11")["lines"]
    assert target(line) == ("USD", Decimal(-600), False, False)


def test_a_target_with_a_decimal_comma(app: App, books: Folder) -> None:
    gifts = f"~ monthly from 2024-09\n    ({GIFTS})  1.200 EUR  ; not 1,20\n"
    books.fill(
        accounts=ACCOUNTS.replace("commodity 1,000.00 EUR", "commodity 1.000,00 EUR"),
        prices="P 2024-08-01 EUR 2 USD\n",
        budget=f"~ monthly from 2024-09\n    ({TRAVEL})  1.300,50 EUR\n\n{gifts}",
    )

    def euros() -> dict[str, tuple[str, Decimal, bool]]:
        lines = lines_of(read(app, "2024-11"))
        found = {}
        for place, line in lines.items():
            amount = line["target"]["amount"]
            quantity = number(amount["quantity"])
            assert value(line["target"]["value"]) == (quantity * 2, [])
            found[place] = (amount["asset"], quantity, line["target"]["by_hand"])
        return found

    assert euros() == {
        TRAVEL: ("EUR", Decimal("-1300.50"), False),
        GIFTS: ("EUR", Decimal(-1200), False),
    }
    put(app, TRAVEL, "2024-11", "-1400.25")
    assert euros() == {
        TRAVEL: ("EUR", Decimal("-1400.25"), False),
        GIFTS: ("EUR", Decimal(-1200), False),
    }
    assert gifts in books.text("budget.journal")


def test_removing_a_target_that_could_not_be_set_anymore(
    app: App, books: Folder
) -> None:
    gone = "Expenses:Gone"
    books.fill(
        accounts=ACCOUNTS,
        budget="".join(
            f"~ monthly from 2024-09\n    ({place})  100 USD\n\n"
            for place in (SAVINGS, gone, FUN)
        ),
    )
    app.send("PATCH", "/api/account", {"everyday": True}, id=SAVINGS)

    for place in (SAVINGS, gone):
        refused(app, place, "2024-11", "-5", 422)
        put(app, place, "2024-11", None)
        assert place in books.text("budget.journal")  # until October
        put(app, place, "2024-09", None)
        assert place not in books.text("budget.journal")
    fun = ("USD", Decimal(-100), False, False)
    assert targets(app) == [{}] + [{FUN: fun}] * (len(MONTHS) - 1)


PAYMENTS = f"""\
2024-11-02 Mortgage payment
    {INTEREST}  900.40 USD
    {MORTGAGE}  5 USD
    {LOAN}  599.60 USD
    {CHECKING}

2024-11-03 The other loan
    {SIMILAR}  70 USD
    {CHECKING}

2024-11-04 Added to the loan
    {INTEREST}  15 USD
    {LOAN}
"""


def test_one_line_for_a_mortgage(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS, entries=PAYMENTS)

    def show_under(category: str | None) -> None:
        changes, held = app.changes(), books.balances()
        body = {"budget_under": category}
        account = app.send("PATCH", "/api/account", body, id=LOAN)
        assert (account["id"], account["budget_under"]) == (LOAN, category)
        assert app.account(LOAN) == account
        assert app.gained(changes) == 1
        assert books.balances() == held  # only shown there

    before = read(app, "2024-11")
    apart = {
        INTEREST: usd("-900.40"),
        LOAN: usd("-599.60"),
        SIMILAR: usd("-70"),
        MORTGAGE: usd("-5"),
    }
    assert actuals(before) == apart
    assert app.account(LOAN)["budget_under"] is None

    show_under(MORTGAGE)
    assert books.declared(f"tag:^budget$=^{MORTGAGE}$") == [LOAN]
    together = {place: apart[place] for place in (MORTGAGE, INTEREST, LOAN)}
    budget = read(app, "2024-11")
    assert actuals(budget) == {MORTGAGE: usd("-1505"), SIMILAR: usd("-70")}
    line = lines_of(budget)[MORTGAGE]
    assert parts(line) == together
    assert line["target"] is None
    assert found_by(books, line["query"]) == ["Mortgage payment"]

    # The loan has no target of its own there.
    assert LOAN not in budget["targetable"] and SIMILAR in budget["targetable"]
    assert "Mortgage" in refused(app, LOAN, "2024-11", "-5", 409)

    put(app, MORTGAGE, "2024-11", "-1600")
    budget = read(app, "2024-11")
    line = lines_of(budget)[MORTGAGE]
    assert value(line["target"]["value"]) == usd("-1600")
    assert value(line["actual"]) == usd("-1505")
    assert parts(line) == together

    # On its own line again, it leaves the target where it is.
    show_under(None)
    budget = read(app, "2024-11")
    line = lines_of(budget)[MORTGAGE]
    assert value(line["target"]["value"]) == usd("-1600")
    assert parts(line) == {MORTGAGE: apart[MORTGAGE], INTEREST: apart[INTEREST]}
    assert actuals(budget)[LOAN] == apart[LOAN]
    for total in ("in", "out", "left"):
        assert budget[total] == before[total]


def test_an_account_with_a_target_is_not_shown_under_a_category(
    app: App, books: Folder
) -> None:
    this_month = books.day()[:7]
    last_month, _, next_month = months(this_month, 3, before=1)
    december = f"2024-12-02 Paid extra\n    {LOAN}  50 USD\n    {CHECKING}\n"
    books.fill(accounts=ACCOUNTS, entries=f"{PAYMENTS}\n{december}")
    under = {"budget_under": MORTGAGE}

    # Refused with a target this month or later, also one that began long ago.
    for month, only in ((this_month, True), (next_month, True), ("2024-11", False)):
        put(app, LOAN, month, "-600", only=only)
        app.refused("PATCH", "/api/account", under, status=409, id=LOAN)
        put(app, LOAN, month, None, only=only)

    # One that's over is no reason to refuse.
    put(app, LOAN, "2024-11", "-600", only=True)
    put(app, LOAN, last_month, "-600", only=True)
    app.send("PATCH", "/api/account", under, id=LOAN)

    # Its month still shows it on a line of its own. The others show it under the category.
    line = lines_of(read(app, "2024-11"))[LOAN]
    assert value(line["actual"]) == usd("-599.60")
    assert target(line) == ("USD", Decimal(-600), True, False)
    [line] = read(app, "2024-12")["lines"]
    assert (line["id"], parts(line)) == (MORTGAGE, {LOAN: usd("-50")})


def test_an_old_target_stays_apart_from_that_of_the_category(
    app: App, books: Folder
) -> None:
    rule = "~ monthly from 2024-11 to 2024-12\n"
    books.fill(
        accounts=ACCOUNTS,
        entries=PAYMENTS,
        budget=f"{rule}    ({LOAN})  600 USD\n{rule}    ({MORTGAGE})  1000 USD\n",
    )
    app.send("PATCH", "/api/account", {"budget_under": MORTGAGE}, id=LOAN)

    lines = lines_of(read(app, "2024-11"))
    assert {i: ln["target"] and target(ln)[1] for i, ln in lines.items()} == {
        LOAN: -600,
        MORTGAGE: -1000,
        SIMILAR: None,
    }
    assert value(lines[LOAN]["actual"]) == usd("-599.60")
    assert parts(lines[MORTGAGE]) == {INTEREST: usd("-900.40"), MORTGAGE: usd("-5")}


def test_a_target_below_the_account_shown_under_a_category(
    app: App, books: Folder
) -> None:
    escrow = f"{LOAN}:Escrow"
    this_month = books.day()[:7]
    books.fill(accounts=f"{ACCOUNTS}account {escrow}\n", entries=PAYMENTS)
    under = {"budget_under": MORTGAGE}

    put(app, escrow, this_month, "-50")
    app.refused("PATCH", "/api/account", under, status=409, id=LOAN)
    put(app, escrow, this_month, None)

    app.send("PATCH", "/api/account", under, id=LOAN)
    assert "Mortgage" in refused(app, escrow, this_month, "-50", 409)


def test_an_everyday_account_is_not_shown_under_a_category(
    app: App, books: Folder
) -> None:
    books.fill(
        accounts=ACCOUNTS.replace(TAGS[LOAN], f"{TAGS[LOAN]}, budget:{MORTGAGE}", 1),
        entries=PAYMENTS,
    )
    assert app.account(LOAN)["budget_under"] == MORTGAGE
    files = books.files()

    account = app.send("PATCH", "/api/account", {"everyday": True}, id=LOAN)
    assert account["budget_under"] is None
    assert books.declared("tag:^budget$") == []
    read(app, "2024-11")

    app.undo(app.changes()[0]["id"])
    assert books.files() == files
    assert app.account(LOAN)["budget_under"] == MORTGAGE


SAVED = f"""\
2024-11-02 Paycheck
    {CHECKING}  900 USD
    {SALARY}

2024-11-03 Market
    {GROCERIES}  250 USD
    {CHECKING}

2024-11-04 To savings
    {SAVINGS}  200 USD
    {CHECKING}

2024-11-05 Something is missing
    {SAVINGS}  -3 USD
    {UNEXPLAINED}
"""


@pytest.mark.parametrize("other_side", [CHECKING, f"{CHECKING}  -400 USD"])
def test_the_other_side_of_a_rule_is_not_a_target(
    app: App, books: Folder, other_side: str
) -> None:
    """People who write a rule for hledger usually have it balance, like a transaction."""
    books.fill(
        accounts=ACCOUNTS,
        entries=SAVED,
        budget=f"~ monthly from 2024-10\n    {FOOD}  400 USD\n    {other_side}\n",
    )

    budget = read(app, "2024-11")
    lines = lines_of(budget)
    assert set(lines) == {FOOD, SALARY, SAVINGS}
    with_target = {place: ln for place, ln in lines.items() if ln["target"]}
    assert set(with_target) == {FOOD}
    assert target(lines[FOOD]) == ("USD", Decimal(-400), False, True)
    assert value(lines[FOOD]["actual"]) == usd("-250")


def check_idle(app: App, month: str, amount: str) -> None:
    """The target of savings is listed, and nothing counts toward it."""
    budget = read(app, month)
    line = lines_of(budget)[SAVINGS]
    assert target(line) == ("USD", Decimal(amount), False, False)
    assert value(line["actual"]) == usd("0")
    assert line["parts"] == []
    assert SAVINGS not in budget["targetable"]
    refused(app, SAVINGS, month, "-5", 422)


def test_a_rule_for_an_everyday_account_alone(app: App, books: Folder) -> None:
    everyday = TAGS_OF_SAVINGS.replace("kind:savings", "kind:savings, everyday:")
    books.fill(
        accounts=ACCOUNTS.replace(TAGS_OF_SAVINGS, everyday),
        entries=SAVED,
        budget=f"~ monthly from 2024-10\n    ({SAVINGS})  10 USD\n",
    )

    check_idle(app, "2024-11", "-10")


def test_the_target_of_an_account_that_became_an_everyday_one(
    app: App, books: Folder
) -> None:
    books.fill(accounts=ACCOUNTS, entries=SAVED)
    put(app, SAVINGS, "2024-10", "-100")
    line = lines_of(read(app, "2024-11"))[SAVINGS]
    assert value(line["actual"]) == usd("-200")
    app.send("PATCH", "/api/account", {"everyday": True}, id=SAVINGS)

    for month in ("2024-10", "2024-11", "2024-12"):
        check_idle(app, month, "-100")
    with_target = read(app, "2024-11")

    # It can be removed for one month, and from one on. That changes nothing else.
    def listed() -> list[bool]:
        return [SAVINGS in lines_of(app.get("/api/budget", month=m)) for m in MONTHS]

    assert listed() == [False, False, *[True] * 7]
    put(app, SAVINGS, "2024-11", None, only=True)
    assert listed() == [False, False, True, False, *[True] * 5]
    without = read(app, "2024-11")
    for total in ("in", "out", "left", "unexplained", "not_shown"):
        assert with_target[total] == without[total], total
    assert value(without["in"]) == usd("900")
    assert value(without["out"]) == usd("-250")
    assert value(without["unexplained"]) == usd("-3")
    others = [line for line in with_target["lines"] if line["id"] != SAVINGS]
    assert without["lines"] == others
    put(app, SAVINGS, "2024-12", None)
    assert listed() == [False, False, True, *[False] * 6]


def test_a_category_with_a_comma_in_its_name(app: App, books: Folder) -> None:
    """hledger ends the value of a tag at a comma. It works, or it says why it doesn't."""
    category = "Expenses:Home, sweet home"
    books.fill(accounts=f"{ACCOUNTS}account {category}\n", entries=PAYMENTS)
    body = {"budget_under": category}

    response = app.client.patch("/api/account", params={"id": LOAN}, json=body)
    if response.is_success:
        assert app.account(LOAN)["budget_under"] == category
        assert parts(lines_of(read(app, "2024-11"))[category]) == {LOAN: usd("-599.60")}
    else:
        detail = app.refused("PATCH", "/api/account", body, id=LOAN)
        assert "comma" in detail


def test_a_category_that_is_only_a_level(app: App, books: Folder) -> None:
    declared = f"account Expenses:Home\naccount {MORTGAGE}\n"
    books.fill(
        accounts=ACCOUNTS.replace(declared, ""),
        entries=PAYMENTS.replace(f"    {MORTGAGE}  5 USD\n", ""),
    )
    assert MORTGAGE in read(app, "2024-11")["targetable"]

    app.send("PATCH", "/api/account", {"budget_under": MORTGAGE}, id=LOAN)
    put(app, MORTGAGE, "2024-11", "-1600")

    line = lines_of(read(app, "2024-11"))[MORTGAGE]
    assert value(line["target"]["value"]) == usd("-1600")
    assert parts(line) == {INTEREST: usd("-900.40"), LOAN: usd("-599.60")}

    # Only categories: a bank isn't something in the books.
    refused(app, "Assets:Vanguard", "2024-11", "-5", 422)


def test_only_a_category_can_be_what_an_account_is_shown_under(
    app: App, books: Folder
) -> None:
    books.fill(accounts=ACCOUNTS, entries=PAYMENTS)

    body = {"budget_under": MORTGAGE}
    app.refused("PATCH", "/api/account", body, status=422, id=CHECKING)
    for wrong in (BROKERAGE, CHECKING, UNEXPLAINED, "Expenses:Nope", "Mortgage", ""):
        body = {"budget_under": wrong}
        app.refused("PATCH", "/api/account", body, status=422, id=LOAN)

    # One that's gone, by hand, is as good as none.
    tagged = f"{LOAN}  ; budget:Expenses:Gone, kind:loan"
    books.edit("accounts.journal", f"{LOAN}  ; kind:loan", tagged)
    budget = read(app, "2024-11")
    assert actuals(budget)[LOAN] == usd("-599.60")


@pytest.mark.parametrize("body", [{"name": "Home"}, {"name": "New", "bank": "Ally"}])
def test_renaming_takes_the_target_and_the_place_along(
    app: App, books: Folder, body: dict[str, str]
) -> None:
    books.fill(
        accounts=ACCOUNTS.replace(TAGS[LOAN], f"{TAGS[LOAN]}, budget:{MORTGAGE}", 1),
        entries=PAYMENTS,
        budget=f"~ monthly from 2024-09 to 2024-12\n    ({SIMILAR})  80 USD\n"
        f"~ monthly from 2024-12 to 2025-01\n    ({SIMILAR})  90 USD\n",
    )
    before, planned, files = read(app, "2024-11"), targets(app), books.files()

    new = {}
    for loan in (LOAN, SIMILAR):
        named = {**body, "name": f"{body['name']} {len(new)}"}
        new[loan] = app.send("PATCH", "/api/account", named, id=loan)["id"]

    def renamed(line: dict[str, Any]) -> dict[str, Any]:
        named = [{**p, "id": new.get(p["id"], p["id"])} for p in line["parts"]]
        return {
            **line,
            "id": new.get(line["id"], line["id"]),
            "parts": named,
            "query": "",
        }

    after = read(app, "2024-11")
    assert [{**line, "query": ""} for line in after["lines"]] == [
        renamed(line) for line in before["lines"]
    ]
    assert app.account(new[LOAN])["budget_under"] == MORTGAGE
    assert targets(app) == [
        {new.get(place, place): target for place, target in month.items()}
        for month in planned
    ]

    app.undo(app.changes()[0]["id"])
    app.undo(app.changes()[2]["id"])
    assert books.files() == files
