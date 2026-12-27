"""Where the money went in a month: every line, the totals, and what doesn't count."""

from __future__ import annotations

from decimal import Decimal

from .budgets import (
    actuals,
    check_left,
    counted,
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
WALLET = "Assets:Wallet"
CARD = "Liabilities:Chase:Card"
OLD_CARD = "Liabilities:Chase:Old Card"
LOAN = "Liabilities:Wells Fargo:Mortgage"
BROKERAGE = "Assets:Vanguard:Brokerage"
RETIREMENT = "Assets:Vanguard:401k"
SALARY = "Income:Salary"
INTEREST_EARNED = "Income:Interest"
DIVIDENDS = "Income:Dividends"
TAXES = "Expenses:Taxes"
FOOD = "Expenses:Food"
GROCERIES = "Expenses:Food:Groceries"
RESTAURANTS = "Expenses:Food:Restaurants"
FOOD_COURT = "Expenses:Food court"
MORTGAGE = "Expenses:Home:Mortgage"
INTEREST = "Expenses:Home:Mortgage:Interest"
TRAVEL = "Expenses:Travel"
SHOPPING = "Expenses:Shopping"
GIFTS = "Expenses:Gifts"
OPENING = "Equity:Opening balances"
UNEXPLAINED = "Equity:Unexplained changes"

ACCOUNTS = f"""\
{ASSETS}commodity 1,000.00 EUR
commodity 1. JPY

account {CHECKING}  ; kind:checking, bank:Ally Bank, everyday:
account {SAVINGS}  ; kind:savings, bank:Ally Bank, everyday:
account {WALLET}  ; everyday:
account {CARD}  ; kind:credit_card, bank:Chase, everyday:
account {OLD_CARD}  ; kind:credit_card, bank:Chase, everyday:, closed:2025-03-01
account {LOAN}  ; kind:loan, bank:Wells Fargo
account {BROKERAGE}  ; kind:investments, bank:Vanguard
account {RETIREMENT}  ; kind:investments, bank:Vanguard
account {SALARY}
account {INTEREST_EARNED}
account {DIVIDENDS}
account {TAXES}
account {FOOD}
account {GROCERIES}
account {RESTAURANTS}
account {FOOD_COURT}
account Expenses:Home
account {MORTGAGE}
account {INTEREST}
account {TRAVEL}
account {SHOPPING}
account {GIFTS}
account {OPENING}
account {UNEXPLAINED}
"""

PRICES = """\
P 2024-10-31 EUR 1.10 USD
P 2024-11-17 EUR 1.20 USD
P 2024-11-25 EUR 1.50 USD
P 2024-11-12 VTI 300 USD
"""

NOVEMBER = f"""\
2024-10-31 Groceries in October
    {GROCERIES}  999 USD
    {CARD}

2024-11-01 Groceries on the first day
    {GROCERIES}  10 USD
    {CARD}

2024-11-01 Paycheck
    {CHECKING}  3,500.00 USD
    {RETIREMENT}  400.00 USD
    {TAXES}  1,100.25 USD
    {SALARY}  -5,000.25 USD

2024-11-02 Mortgage payment
    {INTEREST}  900.40 USD
    {LOAN}  599.60 USD
    {CHECKING}  -1,500.00 USD

2024-11-03 Whole Foods  ; everyday: lunch
    {GROCERIES}  84.20 USD
    {CARD}

2024-11-05 Dinner
    {RESTAURANTS}  60 USD
    {OLD_CARD}

2024-11-06 Paid the card
    {CARD}  500 USD
    {CHECKING}

2024-11-07 Coats
    {SHOPPING}  120 USD
    {CARD}

2024-11-08 To savings
    {SAVINGS}  300 USD
    {CHECKING}

2024-11-09 To the brokerage
    {BROKERAGE}  1,000 USD
    {CHECKING}

2024-11-10 A trade inside it  ; everyday: no, only this once
    {BROKERAGE}  2 VTI @ 290 USD
    {BROKERAGE}  -580 USD

2024-11-12 A share straight from checking
    {BROKERAGE}  1 VTI @ 310 USD
    {CHECKING}  -310 USD

2024-11-13 Back from the brokerage
    {CHECKING}  200 USD
    {BROKERAGE}

2024-11-14 A dividend that stays there
    {BROKERAGE}  25 USD
    {DIVIDENDS}

2024-11-15 Interest on savings
    {SAVINGS}  4.10 USD
    {INTEREST_EARNED}

2024-11-16 Hotel
    {TRAVEL}  100 EUR @ 1.12 USD
    {CARD}  -112 USD

2024-11-18 Museum
    {TRAVEL}  20 EUR
    {WALLET}

2024-11-19 Euros for the wallet
    {WALLET}  50 EUR @ 1.18 USD
    {CHECKING}  -59 USD

2024-11-20 One coat returned
    {CARD}  45.50 USD
    {SHOPPING}

2024-11-21 Something is missing
    {CHECKING}  -12.34 USD
    {UNEXPLAINED}

2024-11-22 Something turned up
    {SAVINGS}  2 USD
    {UNEXPLAINED}

2024-11-23 A fee added to the loan
    {INTEREST}  15 USD
    {LOAN}

2024-11-24 Costco
    {GROCERIES}  50 USD
    {SHOPPING}  25 USD
    {CARD}  -40 USD
    {CHECKING}

2024-11-30 Groceries on the last day
    {GROCERIES}  20.50 USD
    {CARD}

2024-12-01 Groceries in December
    {GROCERIES}  999 USD
    {CARD}
"""

# In the order of the page: money out before money in, and the largest first.
LINES = {
    BROKERAGE: "-1110",  # 1000 + 310 as paid - 200
    TAXES: "-1100.25",
    INTEREST: "-900.40",
    LOAN: "-599.60",
    RETIREMENT: "-400",
    GROCERIES: "-164.70",  # 10 + 84.20 + 50 + 20.50
    TRAVEL: "-136",  # 100 * 1.12 as paid, and 20 * 1.20, the price of that day
    SHOPPING: "-99.50",  # 120 - 45.50 + 25
    RESTAURANTS: "-60",
    SALARY: "5000.25",
    INTEREST_EARNED: "4.10",
}
TOTALS = {
    "in": usd("5004.35"),
    "out": usd("-4570.45"),
    "left": usd("433.90"),
    "unexplained": usd("-10.34"),
}


def test_every_line_of_a_real_month(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS, entries=NOVEMBER, prices=PRICES)

    budget = read(app, "2024-11")
    lines = budget["lines"]

    assert actuals(budget) == {place: usd(amount) for place, amount in LINES.items()}
    assert {total: value(budget[total]) for total in TOTALS} == TOTALS
    assert [line["id"] for line in lines] == list(LINES)
    assert [line["direction"] for line in lines] == ["out"] * 9 + ["in"] * 2
    assert all(line["target"] is None and line["parts"] == [] for line in lines)
    assert budget["not_shown"] is None

    # The months around it have only what is theirs.
    for month in ("2024-10", "2024-12"):
        budget = read(app, month)
        assert actuals(budget) == {GROCERIES: usd("-999")}
        assert value(budget["unexplained"]) == usd("0")


def test_the_same_month_with_targets_and_one_line_for_the_mortgage(
    app: App, books: Folder
) -> None:
    books.fill(
        accounts=ACCOUNTS.replace("kind:loan", f"kind:loan, budget:{MORTGAGE}"),
        entries=NOVEMBER,
        prices=PRICES,
        budget=f"""\
~ monthly from 2024-09
    ({FOOD})  200 USD
~ monthly from 2024-09
    ({SALARY})  -4,000 USD
~ monthly from 2024-09
    ({BROKERAGE})  500 USD
~ monthly from 2024-09
    ({GIFTS})  300 USD
""",
    )

    budget = read(app, "2024-11")
    lines = budget["lines"]

    # Those with a target are first, and go by their targets.
    assert [(ln["id"], ln["direction"], value(ln["actual"])) for ln in lines] == [
        (BROKERAGE, "out", usd("-1110")),
        (GIFTS, "out", usd("0")),
        (FOOD, "out", usd("-224.70")),
        (SALARY, "in", usd("5000.25")),
        (MORTGAGE, "out", usd("-1500")),
        (TAXES, "out", usd("-1100.25")),
        (RETIREMENT, "out", usd("-400")),
        (TRAVEL, "out", usd("-136")),
        (SHOPPING, "out", usd("-99.50")),
        (INTEREST_EARNED, "in", usd("4.10")),
    ]
    targets = [
        (value(ln["target"]["value"]), value(ln["target"]["left"]))
        for ln in lines
        if ln["target"]
    ]
    assert targets == [
        (usd("-500"), usd("610")),  # over
        (usd("-300"), usd("-300")),  # all of it left
        (usd("-200"), usd("24.70")),
        (usd("4000"), usd("-1000.25")),  # more came in
    ]
    assert parts(lines[2]) == {GROCERIES: usd("-164.70"), RESTAURANTS: usd("-60")}
    assert parts(lines[4]) == {INTEREST: usd("-900.40"), LOAN: usd("-599.60")}
    # None of this changes what came in and went out.
    assert {total: value(budget[total]) for total in TOTALS} == TOTALS


def test_each_query_finds_what_is_behind_its_figure(app: App, books: Folder) -> None:
    def found(budget: dict[str, object]) -> dict[str, list[str]]:
        return {
            name: found_by(books, line["query"])
            for name, line in lines_of(budget).items()
        }

    books.fill(accounts=ACCOUNTS, entries=NOVEMBER, prices=PRICES)
    budget = read(app, "2024-11")
    groceries = [
        *("Costco", "Groceries on the first day", "Groceries on the last day"),
        "Whole Foods",
    ]
    apart = {
        SALARY: ["Paycheck"],
        INTEREST_EARNED: ["Interest on savings"],
        TAXES: ["Paycheck"],
        RETIREMENT: ["Paycheck"],
        SHOPPING: ["Coats", "Costco", "One coat returned"],
        TRAVEL: ["Hotel", "Museum"],
        # Not the trade, nor the dividend.
        BROKERAGE: [
            *("A share straight from checking", "Back from the brokerage"),
            "To the brokerage",
        ],
    }
    assert found(budget) == {
        **apart,
        # Not the fee, which no everyday account paid.
        INTEREST: ["Mortgage payment"],
        LOAN: ["Mortgage payment"],
        GROCERIES: groceries,
        RESTAURANTS: ["Dinner"],
    }
    unexplained = ["Something is missing", "Something turned up"]
    assert found_by(books, budget["unexplained_query"]) == unexplained

    # A line that sums up several finds what's behind all of them, also what only made the
    # loan smaller.
    books.fill(
        accounts=ACCOUNTS.replace("kind:loan", f"kind:loan, budget:{MORTGAGE}"),
        entries=f"{NOVEMBER}\n2024-11-25 Paid extra\n    {LOAN}  50 USD\n    {CHECKING}",
        prices=PRICES,
        budget=f"~ monthly from 2024-09\n    ({FOOD})  200 USD\n",
    )
    assert found(read(app, "2024-11")) == {
        **apart,
        FOOD: sorted([*groceries, "Dinner"]),
        MORTGAGE: ["Mortgage payment", "Paid extra"],
    }


def test_the_transactions_say_which_part_of_them_counted(
    app: App, books: Folder
) -> None:
    def check(budget: dict[str, object]) -> None:
        for name, line in lines_of(budget).items():
            assert counted(app, line["query"]) == number(line["actual"]["value"]), name

    books.fill(accounts=ACCOUNTS, entries=NOVEMBER, prices=PRICES)
    budget = read(app, "2024-11")
    check(budget)
    assert counted(app, budget["unexplained_query"]) == Decimal("-10.34")

    # Of the paycheck, 5,000.25 are the salary and 400 went to the 401k.
    def parts_of(place: str) -> dict[str, Decimal]:
        query = lines_of(budget)[place]["query"]
        page = app.transactions(q=query, counted=True)["transactions"]
        return {found["payee"]: number(found["counted"]) for found in page}

    assert parts_of(SALARY) == {"Paycheck": Decimal("5000.25")}
    assert parts_of(RETIREMENT) == {"Paycheck": -400}
    # 100 euros as paid, and 20 euros at the price of that day.
    assert parts_of(TRAVEL) == {"Hotel": -112, "Museum": -24}
    # Money that came back counts the other way.
    returned = {"Coats": -120, "One coat returned": Decimal("45.50"), "Costco": -25}
    assert parts_of(SHOPPING) == returned

    # An ordinary search has none of it.
    page = app.transactions(q="Costco")
    assert page["counted_total"] is None
    assert page["transactions"][0]["counted"] is None

    # With the mortgage as one line, and a target that joins several.
    books.fill(
        accounts=ACCOUNTS.replace("kind:loan", f"kind:loan, budget:{MORTGAGE}"),
        entries=NOVEMBER,
        prices=PRICES,
        budget=f"~ monthly from 2024-09\n    ({FOOD})  200 USD\n",
    )
    budget = read(app, "2024-11")
    check(budget)
    assert parts_of(MORTGAGE) == {"Mortgage payment": -1500}

    # Euros without a price count as nothing, and without a main asset there's no figure at all.
    books.fill(accounts=ACCOUNTS, entries=NOVEMBER)
    budget = read(app, "2024-11")
    assert parts_of(TRAVEL) == {"Hotel": -112, "Museum": 0}
    books.fill(accounts=ACCOUNTS.replace("  ; main:", ""), entries=NOVEMBER)
    params = {"q": lines_of(budget)[TRAVEL]["query"], "counted": True}
    assert app.client.get("/api/transactions", params=params).status_code == 409


def test_what_no_line_shows_is_said(app: App, books: Folder) -> None:
    """Rare ones, where the everyday accounts change by something else than the rest says."""
    conversion = "Equity:Conversion"
    books.fill(
        accounts=f"{ACCOUNTS}account {conversion}\n",
        prices=PRICES,
        entries=f"""\
2024-09-05 With nothing on the other side
    ({CHECKING})  50 USD
    ({WALLET})  500 JPY

2024-10-31 Dinner, which hledger counts in November
    {RESTAURANTS}  40 USD  ; date:2024-11-02
    {CARD}

2024-12-05 Euros through equity
    {WALLET}  50 EUR
    {conversion}  -50 EUR
    {conversion}  59 USD
    {CHECKING}  -59 USD

2025-01-05 Euros through equity, also with a price
    {WALLET}  50 EUR @ 1.18 USD
    {conversion}  -50 EUR
    {conversion}  59 USD
    {CHECKING}  -59 USD
""",
    )

    expected = {
        "2024-09": ({}, (Decimal(50), ["JPY"])),
        "2024-10": ({}, usd("-40")),
        "2024-11": ({RESTAURANTS: usd("-40")}, usd("40")),
        # An exchange is worth what was paid, with a price in the text or without one.
        "2024-12": ({}, None),
        "2025-01": ({}, None),
    }
    for month, (lines, not_shown) in expected.items():
        budget = read(app, month)
        assert actuals(budget) == lines
        assert value(budget["unexplained"]) == usd("0")
        found = budget["not_shown"]
        assert (found and value(found)) == not_shown, month


def test_a_purchase_that_was_returned_counts_nowhere(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
2024-11-03 Lamp
    {SHOPPING}  80 USD
    {CARD}

2024-11-04 Lamp returned
    {CARD}  80 USD
    {SHOPPING}

2024-11-05 Refund for last month
    {CARD}  30 USD
    {TRAVEL}
""",
    )

    budget = read(app, "2024-11")
    found = actuals(budget)
    assert found.pop(SHOPPING, usd("0")) == usd("0")
    assert found == {TRAVEL: usd("30")}
    assert lines_of(budget)[TRAVEL]["direction"] == "in"
    assert value(budget["in"]) == value(budget["left"]) == usd("30")
    assert value(budget["out"]) == usd("0")

    # With a target it's money that came back, and still counts as in.
    for target, direction, left in (("50", "out", "-80"), ("0", "in", "-30")):
        rule = f"~ monthly from 2024-11\n    ({TRAVEL})  {target} USD\n"
        (books.path / "budget.journal").write_text(rule)
        budget = read(app, "2024-11")
        line = lines_of(budget)[TRAVEL]
        assert line["direction"] == direction
        assert value(line["target"]["left"]) == usd(left)
        assert value(budget["in"]) == usd("30")


def test_what_has_no_price_is_named(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
2024-11-03 Train
    {TRAVEL}  1000 JPY
    {WALLET}

2024-11-04 Flight
    {TRAVEL}  110 USD
    {CARD}

2024-11-05 Souvenir
    {GIFTS}  500 JPY
    {WALLET}

2024-11-06 Paycheck
    {CHECKING}  400 USD
    {SALARY}
""",
    )

    budget = read(app, "2024-11")
    assert actuals(budget) == {
        TRAVEL: (Decimal(-110), ["JPY"]),
        GIFTS: (None, ["JPY"]),
        SALARY: usd("400"),
    }
    assert lines_of(budget)[GIFTS]["direction"] == "out"
    assert value(budget["in"]) == usd("400")
    assert value(budget["out"]) == (Decimal(-110), ["JPY"])
    assert value(budget["left"]) == (Decimal(290), ["JPY"])

    # What's left of a target needs both.
    limits = {TRAVEL: "200 USD", GIFTS: "50 USD", SHOPPING: "3000 JPY"}
    rules = [f"~ monthly from 2024-11\n    ({p})  {a}\n" for p, a in limits.items()]
    books.append("budget.journal", "".join(rules))
    lines = lines_of(read(app, "2024-11"))
    assert {
        place: (
            value(lines[place]["target"]["value"]),
            value(lines[place]["target"]["left"]),
        )
        for place in limits
    } == {
        TRAVEL: (usd("-200"), (Decimal(-90), ["JPY"])),
        GIFTS: (usd("-50"), (None, ["JPY"])),
        SHOPPING: ((None, ["JPY"]), (None, ["JPY"])),
    }


def test_every_digit_is_kept(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        prices="P 2024-11-01 BTC 60,000.5 USD\n",
        entries=f"""\
2024-11-03 Paid in bitcoin
    {GIFTS}  0.123456789012345678 BTC
    {WALLET}

2024-11-04 Half a cent
    {SHOPPING}  1.005 USD
    {CARD}
""",
        budget=f"~ monthly from 2024-11\n    ({GIFTS})  0.00000000001 BTC\n",
    )

    budget = app.get("/api/budget", month="2024-11")
    gift = -Decimal("0.123456789012345678") * Decimal("60000.5")
    lines = lines_of(budget)
    assert number(lines[GIFTS]["actual"]["value"]) == gift
    check_left(lines[GIFTS])
    target = lines[GIFTS]["target"]
    assert number(target["amount"]["quantity"]) == Decimal("-0.00000000001")
    assert number(target["value"]["value"]) == Decimal("-0.000000600005")
    assert number(lines[SHOPPING]["actual"]["value"]) == Decimal("-1.005")
    assert number(budget["out"]["value"]) == gift - Decimal("1.005")


def test_opening_balances_count_nowhere(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
2024-11-01 Where it all began
    {CHECKING}  5,000 USD
    {CARD}  -300 USD
    {LOAN}  -200,000 USD
    {BROKERAGE}  12 VTI @ 280 USD
    {OPENING}

2024-11-01 Savings, found later
    {SAVINGS}  900 USD
    {OPENING}

2024-11-02 Found some
    {CHECKING}  7 USD
    {UNEXPLAINED}

2024-11-03 Paid extra
    {LOAN}  20 USD
    {CHECKING}
""",
    )

    budget = read(app, "2024-11")
    assert actuals(budget) == {LOAN: usd("-20")}
    assert value(budget["in"]) == usd("0")
    assert value(budget["unexplained"]) == usd("7")
    assert found_by(books, budget["unexplained_query"]) == ["Found some"]
    assert found_by(books, lines_of(budget)[LOAN]["query"]) == ["Paid extra"]


def test_this_month_counts_up_to_today(app: App, books: Folder) -> None:
    this_month = books.day()[:7]
    following = months(this_month, 2)[1]
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
{books.day()} Today
    {SHOPPING}  5 USD
    {CARD}

{books.day(1)} Tomorrow
    {SHOPPING}  70 USD
    {CARD}
""",
        budget=f"~ monthly from {this_month}\n    ({SHOPPING})  600 USD\n"
        f"~ weekly from 2024-01-01\n    ({FOOD})  50 USD\n",
    )

    budget = read(app, this_month)
    line = lines_of(budget)[SHOPPING]
    assert value(line["actual"]) == usd("-5")
    assert found_by(books, line["query"]) == ["Today"]
    # The targets count in full, also one for every week.
    [in_full] = goals(books, this_month, 1)
    assert in_full[SHOPPING] == -600 and in_full[FOOD] <= -200
    assert {i: value(ln["target"]["value"]) for i, ln in lines_of(budget).items()} == {
        place: (goal, []) for place, goal in in_full.items()
    }
    assert app.get("/api/budget") == budget

    # Tomorrow may be in the next month, where it doesn't count yet either.
    line = lines_of(read(app, following))[SHOPPING]
    assert value(line["actual"]) == usd("0")
    assert value(line["target"]["value"]) == usd("-600")
    assert found_by(books, line["query"]) == []


def test_a_month_that_is_not_one(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS)

    for wrong in ("2024-13", "2024-00", "2024", "2024-11-01", "November"):
        response = app.client.get("/api/budget", params={"month": wrong})
        assert response.status_code == 422, wrong


def test_without_a_main_asset(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS.replace("  ; main:", ""), entries=NOVEMBER)

    response = app.client.get("/api/budget", params={"month": "2024-11"})
    assert response.status_code == 409
    assert response.json()["detail"].rstrip(".") == "Choose your main asset first"


def test_without_everyday_accounts_nothing_counts(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS.replace(", everyday:", "").replace("  ; everyday:", ""),
        entries=NOVEMBER,
        prices=PRICES,
        budget=f"~ monthly from 2024-09\n    ({FOOD})  200 USD\n",
    )

    budget = read(app, "2024-11")
    assert actuals(budget) == {FOOD: usd("0")}
    for total in TOTALS:
        assert value(budget[total]) == usd("0")


def test_a_category_with_a_target_sums_up_what_is_inside(
    app: App, books: Folder
) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
2024-11-03 Market
    {GROCERIES}  100 USD
    {CARD}

2024-11-04 Dinner
    {RESTAURANTS}  40 USD
    {CARD}

2024-11-05 Dinner for all, paid back
    {CARD}  70 USD
    {RESTAURANTS}

2024-11-06 Something to eat
    {FOOD}  7.50 USD
    {CARD}

2024-11-07 Pizza
    {FOOD_COURT}  9 USD
    {CARD}
""",
    )
    inside = {GROCERIES: usd("-100"), RESTAURANTS: usd("30"), FOOD: usd("-7.50")}

    before = read(app, "2024-11")
    assert actuals(before) == {**inside, FOOD_COURT: usd("-9")}

    books.append("budget.journal", f"~ monthly from 2024-11\n    ({FOOD})  200 USD\n")
    budget = read(app, "2024-11")
    assert actuals(budget) == {FOOD: usd("-77.50"), FOOD_COURT: usd("-9")}
    assert parts(lines_of(budget)[FOOD]) == inside
    # A target changes no total.
    assert value(budget["in"]) == value(before["in"]) == usd("30")
    assert value(budget["out"]) == value(before["out"]) == usd("-116.50")
