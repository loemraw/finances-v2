"""What changed: every difference between two days is explained in full."""

from __future__ import annotations

import random
from decimal import Decimal
from typing import Any

import pytest

from .budgets import usd, value
from .changes import ask, day_after, effects_of, explained, read_files
from .driver import ASSETS, App, Folder, number

CHECKING = "Assets:Ally Bank:Checking"
SECOND = "Assets:Ally Bank:Checking 2"
OLD = "Assets:Ally Bank:Old Savings"
CARD = "Liabilities:Chase:Card"
# As someone may have called it by hand.
LOAN = "Liabilities:Wells + Fargo (US):Home = 30 yr."
BROKERAGE = "Assets:Vanguard:Brokerage"
CASH = "Assets:Vanguard:Brokerage:Cash"  # an account of its own, below the other
RETIREMENT = "Assets:Vanguard:401k"
WALLET = "Assets:Wallet"
SALARY = "Income:Salary"
DIVIDENDS = "Income:Dividends"
TAXES = "Expenses:Taxes"
FOOD = "Expenses:Food"
GROCERIES = "Expenses:Food:Groceries"
FOOD_COURT = "Expenses:Food court"
TRAVEL = "Expenses:Travel"
INTEREST = "Expenses:Home:Interest"
OPENING = "Equity:Opening balances"
UNEXPLAINED = "Equity:Unexplained changes"
CONVERSION = "Equity:Conversion"
TRADING = "Equity:Trading"
EXCHANGE = "Equity:Exchange"

OWN = [CHECKING, SECOND, CARD, LOAN, BROKERAGE, CASH, RETIREMENT, WALLET]
PLACES = [
    *(SALARY, DIVIDENDS, TAXES, FOOD, GROCERIES, FOOD_COURT, TRAVEL, INTEREST),
    *(OPENING, UNEXPLAINED, CONVERSION, TRADING, EXCHANGE),
]
ACCOUNTS = f"""\
{ASSETS}commodity 1,000.00 EUR
commodity 1. JPY
commodity 1,000.0000 VXUS
commodity 1,000.0000 VWCE

account {CHECKING}  ; kind:checking, bank:Ally Bank, everyday:
account {SECOND}  ; kind:checking, bank:Ally Bank, everyday:
account {OLD}  ; kind:savings, bank:Ally Bank, closed:2024-11-20
account {CARD}  ; kind:credit_card, bank:Chase, everyday:
account {LOAN}  ; kind:loan
account {BROKERAGE}  ; kind:investments, bank:Vanguard
account {CASH}  ; kind:investments, bank:Vanguard
account {RETIREMENT}  ; kind:investments, bank:Vanguard
account {WALLET}
""" + "".join(f"account {place}\n" for place in PLACES)

PRICES = """\
P 2024-01-02 VTI 280 USD
P 2024-01-02 VXUS 60.25 USD
P 2024-01-02 EUR 1.10 USD
P 2024-10-31 VTI 290.55 USD
P 2024-11-04 VTI 295.01 USD
P 2024-11-05 VTI 293.40 USD
P 2024-11-05 EUR 1.0875 USD
P 2024-11-05 VWCE 118.32 EUR
P 2024-11-08 VTI 301.99 USD
P 2024-11-08 VXUS 61.5 USD
P 2024-11-14 BTC 60,000.5 USD
P 2024-11-18 EUR 1.12 USD
P 2024-11-18 VTI 299.07 USD
P 2024-11-25 BTC 58,123.45 USD
P 2024-12-02 VWCE 121.7 EUR
P 2024-12-02 VTI 305.15 USD
"""

# Every kind of transaction, most of them on a day with other prices than were paid.
EVERYTHING = f"""\
2024-01-02 Opening balances
    {CHECKING}  5,200.10 USD
    {OLD}  640 USD
    {CARD}  -310.40 USD
    {BROKERAGE}  20.5 VTI @ 150 USD
    {RETIREMENT}  40 VXUS
    {WALLET}  300 EUR
    {OPENING}

2024-06-15 Groceries in summer
    {GROCERIES}  80 USD
    {CARD}

2024-11-01 Acme
    {CHECKING}  3,500.00 USD
    {RETIREMENT}  1.3333 VTI @@ 400.00 USD
    {TAXES}  1,100.25 USD
    {SALARY}  -5,000.25 USD

2024-11-02 * Whole Foods | for the week
    {GROCERIES}  84.20 USD
    {CARD}

2024-11-02 Mortgage payment
    {INTEREST}  900.40 USD
    {LOAN}  599.60 USD
    {CHECKING}  -1,500.00 USD

2024-11-04 Bought better than the day's price
    {BROKERAGE}  2 VTI @ 290 USD
    {CHECKING}

2024-11-05 Sold worse than the day's price
    {BROKERAGE}  -1.25 VTI @ 289.99 USD
    {CASH}  362.4875 USD

2024-11-05 One fund for another
    {BROKERAGE}  -3 VTI @@ 14.4 VXUS
    {BROKERAGE}  14.4 VXUS

2024-11-06 And back, somewhere else
    {RETIREMENT}  1.5 VTI
    {RETIREMENT}  -7.2 VXUS @@ 1.5 VTI

2024-11-06 A fund that has its price in euros
    {BROKERAGE}  3 VWCE @ 117.5 EUR
    {WALLET}  -352.5 EUR

2024-11-07 Paid the card
    {CARD}  300 USD
    {CHECKING}

2024-11-08 Moved some shares
    {RETIREMENT}  4 VTI
    {BROKERAGE}

2024-11-09 The last of an account that was closed later
    {CHECKING}  640 USD
    {OLD}

2024-11-10 Euros through equity
    {WALLET}  500 EUR
    {CONVERSION}  -500 EUR
    {CONVERSION}  561.25 USD
    {CHECKING}  -561.25 USD

2024-11-11 Euros through equity, by another name
    {WALLET}  20 EUR
    {TRADING}  -20 EUR
    {TRADING}  21.05 USD
    {SECOND}  -21.05 USD

2024-11-12 Hotel
    {TRAVEL}  120.40 EUR
    {WALLET}

2024-11-13 Museum, on the card
    {TRAVEL}  20 EUR @ 1.0999 USD
    {CARD}  -21.998 USD

2024-11-14 Bitcoin, with its first price
    {WALLET}  0.123456789012345678 BTC @@ 7,300 USD
    {CHECKING}

2024-11-15 A dividend, spent on more of it
    {BROKERAGE}  0.1234 VTI @@ 37.21 USD
    {DIVIDENDS}

2024-11-19 An account that was forgotten
    {SECOND}  900 USD
    {LOAN}  -200,000 USD
    {OPENING}

2024-11-20 Something is missing
    {CHECKING}  -12.34 USD
    {UNEXPLAINED}

2024-11-21 Some bitcoin turned up
    {WALLET}  = 0.2 BTC
    {UNEXPLAINED}

2024-11-22 Refund
    {CARD}  30 USD
    {GROCERIES}

2024-11-25 Lunch and more
    {FOOD}  9.50 USD
    {FOOD_COURT}  12.005 USD
    {CARD}

2024-12-02 Groceries in December
    {GROCERIES}  999 USD
    {CARD}
"""


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2024-11-13", "2024-11-14"),
        ("2024-11-03", "2024-11-10"),
        ("2024-11-10", "2024-11-17"),
        ("2024-01-01", "2024-12-31"),
    ],
)
def test_every_kind_of_transaction_is_explained(
    app: App, books: Folder, start: str, end: str
) -> None:
    books.fill(accounts=ACCOUNTS, entries=EVERYTHING, prices=PRICES)

    explained(app, start, end)
    for account in (*OWN, OLD):
        explained(app, start, end, account)


def test_a_week_worked_out_by_hand(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        prices="""\
P 2024-11-01 VTI 300 USD
P 2024-11-01 EUR 1.10 USD
P 2024-11-05 VTI 310 USD
P 2024-11-07 EUR 1.20 USD
P 2024-11-08 VTI 305 USD
""",
        entries=f"""\
2024-11-01 Opening balances
    {CHECKING}  2,000 USD
    {BROKERAGE}  10 VTI
    {WALLET}  100 EUR
    {OPENING}

2024-11-03 Whole Foods
    {GROCERIES}  96.40 USD
    {CARD}

2024-11-04 Acme
    {CHECKING}  1,500 USD
    {TAXES}  500 USD
    {SALARY}

2024-11-05 Two shares
    {BROKERAGE}  2 VTI @ 302 USD
    {CHECKING}

2024-11-06 Hotel
    {TRAVEL}  40 EUR
    {WALLET}
""",
    )

    week = explained(app, "2024-11-01", "2024-11-08")
    assert value(week["start"]) == usd("5110")  # 2000 + 10 * 300 + 100 * 1.10
    # 2896 in checking, -96.40 on the card, 12 * 305, and 60 * 1.20
    assert value(week["end"]) == usd("6531.60")
    assert value(week["change"]) == usd("1421.60")
    assert number(week["money"]["total"]) == Decimal("1359.60")
    assert effects_of(week["money"]["reasons"], "account") == {
        SALARY: 2000,
        TAXES: -500,
        GROCERIES: Decimal("-96.40"),
        TRAVEL: -44,  # 40 * 1.10, the price of that day
    }
    assert number(week["prices"]["total"]) == 62
    # 12 * 305 without 10 * 300 and the 604 that were paid, and 60 * 1.20 + 44 without 110.
    effects = effects_of(week["prices"]["reasons"], "asset")
    assert effects == {"VTI": 56, "EUR": 6}
    [shares] = [r for r in week["prices"]["reasons"] if r["asset"] == "VTI"]
    assert number(shares["quantity"]) == 12
    assert (number(shares["from_price"]), number(shares["to_price"])) == (300, 305)
    assert shares["is_first"] is False

    # The day of the trade: buying at a better price counts as well.
    trade = explained(app, "2024-11-04", "2024-11-05")
    assert trade["money"]["reasons"] == []
    effects = effects_of(trade["prices"]["reasons"], "asset")
    assert effects == {"VTI": 116}  # 10 * 10 + 2 * 8

    # For one account, the move from the other one is a reason.
    shares_only = explained(app, "2024-11-01", "2024-11-08", BROKERAGE)
    [move] = shares_only["money"]["reasons"]
    assert (move["kind"], move["account"]) == ("account", CHECKING)
    assert number(move["effect"]) == 604


def test_the_payees_that_mattered_most(app: App, books: Folder) -> None:
    spent = [
        *(("Aldi", 50), ("Costco", 70), ("Aldi", 45), ("Bodega", 5), ("Deli", 20)),
        ("Whole Foods | for Sam", 15),
    ]
    entries = [
        f"2024-11-{day:02} {payee}\n    {GROCERIES}  {amount} USD\n    {CARD}"
        for day, (payee, amount) in enumerate(spent, 3)
    ]
    entries.append(f"2024-11-09 Snack\n    {FOOD}  500 USD\n    {CARD}")
    books.fill(accounts=ACCOUNTS, entries="\n\n".join(entries))

    def groceries(start: str) -> dict[str, Any]:
        change = explained(app, start, "2024-11-15")
        [found] = [r for r in change["money"]["reasons"] if r["account"] == GROCERIES]
        return dict(found)

    # Aldi came to 95 in two times.
    assert groceries("2024-11-01")["payees"] == ["Aldi", "Costco", "Deli"]
    assert groceries("2024-11-01")["count"] == 6
    assert groceries("2024-11-05")["payees"] == ["Deli", "Whole Foods", "Bodega"]
    assert groceries("2024-11-07")["payees"] == ["Whole Foods"]


def test_a_first_price_and_none_at_all(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        prices="P 2024-11-10 Painting 2,000 USD\nP 2024-11-20 Painting 2,100 USD\n",
        entries=f"""\
2024-11-01 Opening balances
    {CHECKING}  100 USD
    {WALLET}  1 Painting
    {OPENING}

2024-11-12 Found in a drawer
    {WALLET}  5000 JPY
    {UNEXPLAINED}

2024-11-13 Snack
    {FOOD}  4 USD
    {CARD}

2024-11-25 Changed some money
    {WALLET}  1000 JPY @@ 7 USD
    {CHECKING}
""",
    )

    first = explained(app, "2024-11-05", "2024-11-10")
    assert value(first["start"]) == (Decimal(100), ["Painting"])
    assert value(first["end"]) == usd("2100")
    [painting] = first["prices"]["reasons"]
    assert painting["is_first"] is True
    assert number(painting["effect"]) == 2000
    second = explained(app, "2024-11-10", "2024-11-20", CHECKING)
    assert second["prices"]["reasons"] == []

    # What has no price is named, and everything else is still explained.
    unknown = explained(app, "2024-11-10", "2024-11-15", balanced=False)
    assert value(unknown["end"]) == (Decimal(2096), ["JPY"])
    assert unknown["not_explained"] is None
    assert number(unknown["money"]["total"]) == -4
    drawer = explained(app, "2024-11-01", "2024-11-02", WALLET, balanced=False)
    assert value(drawer["start"]) == value(drawer["end"]) == (None, ["Painting"])

    # Bought, and still without a price: the money is gone, so that has to be said somewhere.
    explained(app, "2024-11-24", "2024-11-25", balanced=False)


@pytest.mark.parametrize("name", [CONVERSION, TRADING, EXCHANGE])
def test_an_exchange_through_equity(app: App, books: Folder, name: str) -> None:
    books.fill(
        accounts=ACCOUNTS,
        prices="P 2024-11-01 EUR 1.20 USD\n",
        entries=f"""\
2024-11-02 Opening balances
    {CHECKING}  100 USD
    {OPENING}

2024-11-05 Euros
    {WALLET}  50 EUR
    {name}  -50 EUR
    {name}  59 USD
    {CHECKING}  -59 USD
""",
    )

    # hledger knows what the first two are for. The third is equity like any other.
    change = explained(app, "2024-11-04", "2024-11-05")
    assert value(change["change"]) == usd("1")
    by_money, by_prices = (1, 0) if name == EXCHANGE else (0, 1)
    assert number(change["money"]["total"]) == by_money
    assert number(change["prices"]["total"]) == by_prices


def test_what_does_not_add_up_is_said(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        prices="P 2024-11-01 VTI 285.37 USD\n",
        entries=f"""\
2024-11-05 With nothing on the other side
    ({CHECKING})  50 USD

2024-11-06 The same, and a snack
    ({CHECKING})  50 USD
    {FOOD}  4 USD
    {CARD}

2024-11-07 Balances only once it's rounded
    {BROKERAGE}  1.234 VTI @ 285.37 USD
    {CHECKING}  -352.15 USD

2024-11-10 Dinner, which the bank counted later
    {FOOD}  40 USD
    {CARD}  -40 USD  ; date:2024-11-12
""",
    )

    alone = explained(app, "2024-11-04", "2024-11-05", balanced=False)
    assert number(alone["not_explained"]) == 50
    assert number(alone["money"]["total"]) == number(alone["prices"]["total"]) == 0
    rounded = explained(app, "2024-11-06", "2024-11-07", balanced=False)
    assert number(rounded["not_explained"]) == Decimal("-0.00342")

    # Each part of the dinner alone, and then both.
    for day in ("2024-11-10", "2024-11-12"):
        explained(app, day_after(day, -1), day, balanced=False)
    dinner = explained(app, "2024-11-09", "2024-11-12", balanced=False)
    assert value(dinner["change"]) == usd("-40")
    assert dinner["not_explained"] is None
    assert effects_of(dinner["money"]["reasons"], "account") == {FOOD: -40}

    # The days say it too.
    days = app.get("/api/changes/days", to="2024-11-12", days=9)["days"]
    for day in days:
        single = ask(app, day_after(day["date"], -1), day["date"])
        assert day["not_explained"] == single["not_explained"], day
    assert number(days[7]["not_explained"]) == 50
    # Nothing that's known made it go up. The snack did the opposite.
    assert [number(day["change"]) for day in days[6:8]] == [46, 50]
    assert [day["largest"] for day in days[6:8]] == [None, None]


def largest(change: dict[str, Any]) -> list[dict[str, Any]]:
    """What a day can say it mostly was. More than one if they're equally large."""
    money = [
        {"kind": reason["kind"], "name": reason["account"], "effect": reason["effect"]}
        for reason in change["money"]["reasons"]
    ]
    prices = [
        {
            "kind": "no_price" if reason["to_price"] is None else "price",
            "name": reason["asset"],
            "effect": reason["effect"],
        }
        for reason in change["prices"]["reasons"]
    ]
    whole = number(change["change"]["value"])

    def most(effects: list[Decimal]) -> Decimal | None:
        """The largest one that goes the same way as the change."""
        return max((e for e in effects if e * whole > 0), key=abs, default=None)

    totals = [number(change[part]["total"]) for part in ("money", "prices")]
    found = []
    for total, reasons in zip(totals, (money, prices), strict=True):
        if total == most(totals):
            effect = most([number(reason["effect"]) for reason in reasons])
            found += [r for r in reasons if number(r["effect"]) == effect]
    return found


@pytest.mark.parametrize("account", [None, BROKERAGE])
def test_the_days_add_up_to_the_period(
    app: App, books: Folder, account: str | None
) -> None:
    books.fill(accounts=ACCOUNTS, entries=EVERYTHING, prices=PRICES)
    params = {"account": account} if account else {}
    days = app.get("/api/changes/days", to="2024-11-15", days=15, **params)["days"]

    dates = [f"2024-11-{day:02}" for day in range(15, 0, -1)]
    assert [day["date"] for day in days] == dates
    period = ask(app, "2024-10-31", "2024-11-15", account)
    for part, total in (
        ("change", period["change"]["value"]),
        ("money", period["money"]["total"]),
        ("prices", period["prices"]["total"]),
    ):
        assert sum(number(day[part]) for day in days) == number(total), part

    for day in days:
        alone = ask(app, day_after(day["date"], -1), day["date"], account)
        assert day["end"] == alone["end"]
        assert day["not_explained"] is alone["not_explained"] is None
        assert number(day["change"]) == number(alone["change"]["value"])
        assert number(day["money"]) == number(alone["money"]["total"])
        assert number(day["prices"]) == number(alone["prices"]["total"])
        assert day["largest"] in (largest(alone) or [None]), day


def test_the_largest_reason_goes_the_same_way(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        prices="""\
P 2024-11-01 VTI 300 USD
P 2024-11-01 VXUS 60 USD
P 2024-11-05 VTI 275 USD
P 2024-11-05 VXUS 55 USD
P 2024-11-06 VTI 285 USD
P 2024-11-08 VTI 245 USD
P 2024-11-10 VTI 265 USD
""",
        entries=f"""\
2024-11-01 Opening balances
    {CHECKING}  2,000 USD
    {RETIREMENT}  10 VTI
    {RETIREMENT}  40 VXUS
    {OPENING}

2024-11-05 Acme
    {CHECKING}  3,500 USD
    {RETIREMENT}  400 USD
    {TAXES}  1,100 USD
    {SALARY}

2024-11-06 Took some out
    {CHECKING}  100 USD
    {RETIREMENT}

2024-11-07 From a flea market
    {WALLET}  1 Painting @@ 500 USD
    {CHECKING}

2024-11-08 Acme
    {CHECKING}  300 USD
    {SALARY}

2024-11-08 A dividend
    {CHECKING}  200 USD
    {DIVIDENDS}

2024-11-10 Hotel
    {TRAVEL}  150 USD
    {CARD}

2024-11-10 Groceries
    {GROCERIES}  90 USD
    {CARD}
""",
    )

    def days(**params: str) -> dict[str, tuple[Decimal, Any]]:
        found = app.get("/api/changes/days", to="2024-11-10", days=6, **params)["days"]
        return {
            day["date"][-2:]: (
                number(day["change"]),
                day["largest"]
                and (
                    day["largest"]["kind"],
                    day["largest"]["name"],
                    number(day["largest"]["effect"]),
                ),
            )
            for day in found
        }

    assert days() == {
        "05": (3450, ("income", SALARY, 5000)),
        "06": (100, ("price", "VTI", 100)),
        "07": (-500, ("no_price", "Painting", -500)),
        "08": (100, ("income", SALARY, 300)),  # although the price did -400
        "09": (0, None),
        "10": (-40, ("spending", TRAVEL, -150)),  # although the price did 200
    }
    retirement = days(account=RETIREMENT)
    # Prices did -450 and the paycheck 400. Its largest parts are 5000 and -3500.
    assert retirement["05"] == (-50, ("price", "VTI", -250))
    assert retirement["06"] == (0, None)  # 100 from prices, and 100 taken out
    assert retirement["07"] == (0, None)


def test_transactions_split_between_several_places(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
2024-11-04 Acme | October
    {CHECKING}  3,500 USD
    {RETIREMENT}  400 USD
    {TAXES}  1,100 USD
    {SALARY}

2024-11-05 Mortgage
    {INTEREST}  900 USD
    {LOAN}  600 USD
    {CHECKING}

2024-11-06 Costco
    {GROCERIES}  80 USD
    {TRAVEL}  40 USD
    {CARD}

2024-11-07 Costco
    {CARD}  30 USD
    {GROCERIES}

2024-11-08 Paid the card
    {CARD}  90 USD
    {CHECKING}

2024-11-18 Acme | November
    {CHECKING}  3,900 USD
    {TAXES}  1,100 USD
    {SALARY}

2024-11-19 Acme
    {CHECKING}  25 USD
    {SALARY}
""",
    )

    def split(account: str | None, start: str = "2024-11-01") -> list[str]:
        change = explained(app, start, "2024-11-30", account)
        return list(change["money"]["split"])

    assert split(None) == []
    assert split(RETIREMENT) == ["Acme"]
    # The mortgage payment went to two places, but both are where money went.
    assert split(CHECKING) == ["Acme"]
    assert split(CHECKING, "2024-11-18") == []
    # For the loan, it's 1,500 from checking, of which 900 went to the interest.
    assert split(LOAN) == ["Mortgage"]
    # A purchase and a refund at the same shop.
    assert split(CARD) == []


def test_the_end_is_what_accounts_says(app: App, books: Folder) -> None:
    today, month_ago = books.day(), books.day(-30)
    books.fill(
        accounts=ACCOUNTS,
        prices=f"P {books.day(-20)} VTI 299.0001 USD\nP {books.day(-1)} VTI 301.5 USD\n",
        entries=f"""\
{books.day(-40)} Opening balances
    {CHECKING}  1,000 USD
    {BROKERAGE}  3.14159 VTI
    {OPENING}

{books.day(-3)} Groceries
    {GROCERIES}  12.34 USD
    {CARD}

{books.day(1)} Groceries tomorrow
    {GROCERIES}  500 USD
    {CARD}
""",
    )
    # Updates as the app makes them, also for a day before others.
    app.update(CHECKING, asset="USD", quantity="905.5")
    app.update(CARD, asset="USD", quantity="-60", date=books.day(-5))
    app.update(WALLET, asset="BTC", quantity="0.5", price="60000")

    change = explained(app, month_ago, today)
    assert change["end"] == app.get("/api/accounts")["total"]
    for account in OWN:
        end = explained(app, month_ago, today, account)["end"]
        assert end == app.account(account)["total"]
    explained(app, books.day(-1), today)


def test_a_closed_account_that_still_holds_something(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        prices="P 2024-01-02 VTI 280 USD\nP 2024-11-08 VTI 300 USD\n",
        entries=f"""\
2024-01-02 Opening balances
    {CHECKING}  1,000 USD
    {OLD}  300 USD
    {OLD}  2 VTI
    {OPENING}

2024-11-03 Moved some of it
    {CHECKING}  120 USD
    {OLD}

2024-11-04 A fee of the old account
    {TAXES}  5 USD
    {OLD}

2024-11-05 Groceries
    {GROCERIES}  30 USD
    {CARD}
""",
    )

    # Accounts leaves it out, so money came from it as from any place, and its prices don't count.
    change = explained(app, "2024-11-01", "2024-11-30", left_out=[OLD])
    assert value(change["start"]) == usd("1000")
    effects = effects_of(change["money"]["reasons"], "account")
    assert effects == {OLD: 120, GROCERIES: -30}
    assert change["prices"]["reasons"] == []
    now = ask(app, "2024-11-01", books.day())
    assert now["end"] == app.get("/api/accounts")["total"]
    days = app.get("/api/changes/days", to="2024-11-05", days=3)["days"]
    assert [number(day["change"]) for day in days] == [-30, 0, 120]

    # Asked about by itself, it's like any other.
    alone = explained(app, "2024-11-01", "2024-11-30", OLD)
    assert value(alone["change"]) == usd("-85")

    # Once it's empty, it counts for the days when it wasn't.
    rest = f"""\
2024-12-02 The rest of it
    {CHECKING}  175 USD
    {OLD}

2024-12-02 The shares
    {BROKERAGE}  2 VTI
    {OLD}
"""
    books.append("transactions/2024.journal", f"\n{rest}")
    before = explained(app, "2024-11-01", "2024-11-30")
    assert value(before["start"]) == usd("1860")  # 1000 + 300 + 2 * 280


def test_what_cannot_be_asked(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS, entries=EVERYTHING, prices=PRICES)

    def status(path: str, **params: str) -> int:
        return app.client.get(f"/api/changes{path}", params=params).status_code

    def period(start: str, end: str, **params: str) -> int:
        return status("", **{"from": start, "to": end}, **params)

    for start, end in (
        ("2024-11-02", "2024-11-02"),
        ("2024-11-03", "2024-11-02"),
        ("2024-11-31", "2024-12-02"),
        ("yesterday", "2024-12-02"),
        ("2024-11-02", books.day(1)),
    ):
        assert period(start, end) == 422, (start, end)
    for wrong in ("Assets:Nope", "Assets:Ally Bank", "Checking", FOOD, OPENING):
        assert period("2024-11-01", "2024-11-02", account=wrong) == 422, wrong
        found = status("/days", to="2024-11-02", days="2", account=wrong)
        assert found == 422, wrong
    assert status("/days", to=books.day(1), days="2") == 422
    for count, expected in (("370", 200), ("371", 422), ("0", 422), ("-1", 422)):
        assert status("/days", to="2024-11-02", days=count) == expected, count

    # Before anything happened there's nothing, and that's no mistake.
    change = explained(app, "2020-01-01", "2020-02-01")
    assert value(change["start"]) == value(change["change"]) == usd("0")

    books.fill(accounts=ACCOUNTS.replace("  ; main:", ""), entries=EVERYTHING)
    assert period("2024-11-01", "2024-11-02") == 409
    assert status("/days", to="2024-11-02", days="2") == 409


def made_up(seed: int) -> tuple[str, str]:
    """A quarter of prices and transactions that nobody thought about."""
    rng = random.Random(seed)
    places = [*(SALARY, DIVIDENDS, TAXES, FOOD, GROCERIES), FOOD_COURT, UNEXPLAINED]
    assets = {"VTI": 300, "VXUS": 60, "EUR": 1, "BTC": 60000}

    def day() -> str:
        return day_after("2024-09-01", rng.randrange(90))

    def amount(most: int, decimals: int) -> str:
        whole = rng.randrange(1, most * 10**decimals)
        return f"{Decimal(whole).scaleb(-decimals):f}"

    prices = [f"P 2024-08-31 {asset} {start} USD" for asset, start in assets.items()]
    for asset in rng.choices(list(assets), k=60):
        prices.append(f"P {day()} {asset} {amount(2 * assets[asset], 3)} USD")
    entries = []
    for count in range(90):
        one, other = rng.sample(OWN, 2)
        place, another = rng.sample(places, 2)
        asset, sign = rng.choice(list(assets)), rng.choice(["", "-"])
        some, money = amount(9, rng.choice([0, 4, 8])), amount(900, 2)
        # What it costs has nothing to do with the day's price.
        parts = rng.choice(
            [
                [f"{one}  {sign}{money} USD", place],
                [f"{one}  {sign}{some} {asset}", place],
                [f"{one}  {sign}{some} {asset} @ {money} USD", other],
                [f"{one}  {sign}{some} {asset} @@ {money} USD", one],
                [f"{one}  {sign}{some} {asset}", other],
                [f"{one}  {sign}{some} VTI @@ {money} VXUS", other],
                [
                    f"{one}  {sign}{money} USD",
                    f"{other}  {some} EUR @ 1.{rng.randrange(1000):03} USD",
                    f"{place}  {amount(500, 2)} USD",
                    another,
                ],
            ]
        )
        lines = "\n".join(f"    {part}" for part in parts)
        entries.append(f"{day()} Number {count}\n{lines}")
    return "\n".join(prices) + "\n", "\n\n".join(entries)


@pytest.mark.parametrize("seed", range(3))
def test_random_books(app: App, books: Folder, seed: int) -> None:
    prices, entries = made_up(seed)
    books.fill(accounts=ACCOUNTS, entries=entries, prices=prices)
    app.changes()

    # These tests read the same in the files as hledger does.
    journal = read_files(app)
    held = {name: journal.held([name], books.day()) for name in journal.accounts}
    assert {name: found for name, found in held.items() if found} == books.balances(
        "type:AL"
    )

    for account in (None, *OWN):
        explained(app, "2024-09-20", "2024-10-20", account, queries=False)
    explained(app, "2024-08-31", "2024-11-30", queries=False)
    for day in app.get("/api/changes/days", to="2024-11-30", days=91)["days"]:
        before, after = (
            journal.worth(journal.accounts, end)
            for end in (day_after(day["date"], -1), day["date"])
        )
        assert value(day["end"]) == after
        change = (after[0] or 0) - (before[0] or 0)
        assert number(day["change"]) == change, day
        assert number(day["money"]) + number(day["prices"]) == change, day
        assert day["not_explained"] is None, day
