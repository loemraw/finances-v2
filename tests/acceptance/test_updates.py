"""Recording what an account holds on a date, and what something is worth."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from .driver import ASSETS, App, Folder, held, holding, number, optional, total

SAVINGS = "Assets:Ally Bank:Savings"
BROKERAGE = "Assets:Vanguard:Brokerage"
RETIREMENT = "Assets:Vanguard:Retirement"
CARD = "Liabilities:Chase:Card"
UNEXPLAINED = "Equity:Unexplained changes"


def start(books: Folder) -> None:
    books.fill(
        accounts=f"""\
{ASSETS}
account {SAVINGS}  ; kind:savings, bank:Ally Bank, everyday:
account {CARD}  ; kind:credit_card, bank:Chase, everyday:
account {BROKERAGE}  ; kind:investments, bank:Vanguard
account {RETIREMENT}  ; kind:investments, bank:Vanguard
account Equity:Start
account Expenses:Food
""",
        prices=f"P {books.day(-40)} VTI 200 USD\n",
        entries=f"""\
{books.day(-90)} Start
    {SAVINGS}  100 USD
    {BROKERAGE}  50.25 USD
    {BROKERAGE}  40 VTI
    {RETIREMENT}  10 VTI
    Equity:Start

{books.day(-30)} Groceries
    Expenses:Food  10 USD
    {SAVINGS}
""",
    )


def test_a_quantity(app: App, books: Folder) -> None:
    start(books)
    before = app.changes()

    answer = app.update(SAVINGS, asset="USD", quantity="250.75", note="From the app")

    assert answer["newer"] is False
    assert held(answer["account"]) == {"USD": Decimal("250.75")}
    assert answer["account"] == app.account(SAVINGS)
    assert answer["account"]["updated"] == books.day()
    assert app.gained(before) == 1

    # hledger holds it too, and books the 160.75 it didn't know about.
    assert books.balance(SAVINGS) == {"USD": Decimal("250.75")}
    assert books.balance(UNEXPLAINED) == {"USD": Decimal("-160.75")}

    entry = app.register(SAVINGS, "USD")["entries"][0]
    assert (entry["date"], entry["is_update"]) == (books.day(), True)
    assert number(entry["change"]) == Decimal("160.75")
    assert number(entry["balance"]) == Decimal("250.75")
    assert "From the app" in app.get(f"/api/entries/{entry['id']}")["text"]


def test_a_price_counts_in_every_account_and_changes_no_quantity(
    app: App, books: Folder
) -> None:
    start(books)
    before, register = app.changes(), app.register(BROKERAGE, "VTI")
    quantities = books.balances()

    answer = app.update(BROKERAGE, asset="VTI", price="295.10", date=books.day(-1))

    assert answer["newer"] is False
    vti = holding(answer["account"], "VTI")
    assert (optional(vti["price"]), vti["price_date"]) == (
        *(Decimal("295.10"), books.day(-1)),
    )
    assert answer["account"]["updated"] == books.day(-1)
    # 50.25 + 40 * 295.10, and 10 * 295.10
    assert total(answer["account"]) == (Decimal("11854.25"), [])
    assert total(app.account(RETIREMENT)) == (Decimal(2951), [])
    assert (books.day(-1), "VTI", Decimal("295.10"), "USD") in books.prices()
    assert books.balances() == quantities
    assert app.register(BROKERAGE, "VTI") == register
    assert app.gained(before) == 1


def test_a_quantity_with_a_price_is_one_change(app: App, books: Folder) -> None:
    start(books)
    before, files = app.changes(), books.files()

    answer = app.update(BROKERAGE, asset="VTI", quantity="45.5", price="300")

    # The dollars in the same account stay.
    amounts = {"USD": Decimal("50.25"), "VTI": Decimal("45.5")}
    assert held(answer["account"]) == books.balance(BROKERAGE) == amounts
    assert total(answer["account"]) == (Decimal("13700.25"), [])  # 50.25 + 45.5 * 300
    assert (books.day(), "VTI", Decimal(300), "USD") in books.prices()
    assert app.gained(before) == 1

    app.undo(app.changes()[0]["id"])
    assert books.files() == files


def test_a_price_of_zero_is_a_price(app: App, books: Folder) -> None:
    """Worth nothing isn't the same as having no price."""
    start(books)

    def worthless(account: dict[str, Any], asset: str) -> None:
        found = holding(account, asset)
        assert (optional(found["price"]), optional(found["value"])) == (0, 0)
        assert found["price_date"] == books.day()

    # For something new.
    account = app.update(SAVINGS, asset="FTT", quantity="25", price="0")["account"]
    worthless(account, "FTT")
    assert number(holding(account, "FTT")["quantity"]) == 25
    assert total(account) == (Decimal(90), [])
    assert (books.day(), "FTT", Decimal(0), "USD") in books.prices()

    # And for something that had a price, in every account that holds it.
    account = app.update(BROKERAGE, asset="VTI", price="0.00")["account"]
    worthless(account, "VTI")
    assert total(account) == (Decimal("50.25"), [])
    account = app.account(RETIREMENT)  # which holds nothing else
    worthless(account, "VTI")
    assert total(account) == (Decimal(0), [])

    # It counts as valued everywhere else, so it comes before what has no price.
    app.update(SAVINGS, asset="Painting", quantity="1")
    overview = app.get("/api/accounts")
    assert total(overview) == (Decimal("140.25"), ["Painting"])
    banks = {bank["bank"]: total(bank) for bank in overview["banks"]}
    assert banks["Vanguard"] == (Decimal("50.25"), [])
    [usd, *zeros, painting] = overview["assets"]
    assert (usd["asset"], painting["asset"]) == ("USD", "Painting")
    assert {a["asset"]: optional(a["value"]) for a in zeros} == {"FTT": 0, "VTI": 0}
    assert {optional(share["value"]) for a in zeros for share in a["accounts"]} == {0}
    prices = {a["symbol"]: a["price"] for a in app.get("/api/book")["assets"]}
    assert optional(prices["FTT"]) == optional(prices["VTI"]) == 0

    # A later price counts again.
    account = app.update(BROKERAGE, asset="VTI", price="300")["account"]
    assert total(account) == (Decimal("12050.25"), [])


def test_a_price_replaces_only_the_same_kind_of_price_of_that_day(
    app: App, books: Folder
) -> None:
    start(books)
    day = books.day(-3)
    in_euros = f"P {day} VTI 250.50 EUR  ; from the broker\n"
    in_dollars = f"P {day} VTI 280 USD  ; checked: twice\n"
    others = f"P {books.day(-4)} VTI 1 USD\nP {day} BTC 5 USD\n"
    books.append("accounts.journal", "commodity 1,000.00 EUR\n")
    books.append("prices.journal", f"{others}{in_dollars}{in_euros}")
    before = books.text("prices.journal")

    app.update(BROKERAGE, asset="VTI", price="295.15", date=day)

    now = books.text("prices.journal")
    assert now == before.replace("VTI 280 USD", "VTI 295.15 USD")
    assert (day, "VTI", Decimal("250.50"), "EUR") in books.prices()
    assert optional(holding(app.account(BROKERAGE), "VTI")["price"]) == Decimal(
        "295.15"
    )


def test_a_debt_keeps_the_sign_that_was_typed(app: App, books: Folder) -> None:
    start(books)
    worth = number(app.get("/api/accounts")["total"]["value"])

    for typed in ("-450.25", "-1200", "20", "-0.01"):
        account = app.update(CARD, asset="USD", quantity=typed)["account"]
        assert held(account) == {"USD": Decimal(typed)} == books.balance(CARD)
        assert total(account) == (Decimal(typed), [])
        assert number(app.get("/api/accounts")["total"]["value"]) == (
            worth + Decimal(typed)
        )

    # The same sign for an account that usually holds something.
    account = app.update(SAVINGS, asset="USD", quantity="-5")["account"]
    assert held(account) == {"USD": Decimal(-5)} == books.balance(SAVINGS)

    # Paid off: nothing is held or owed.
    account = app.update(CARD, asset="USD", quantity="0")["account"]
    assert held(account) == {} == books.balance(CARD)
    assert number(holding(account, "USD")["quantity"]) == 0
    assert total(account) == (Decimal(0), [])


def test_the_latest_of_one_day_counts(app: App, books: Folder) -> None:
    start(books)

    for quantity, price in (("1", "100"), ("3", "120"), ("2", "110")):
        answer = app.update(BROKERAGE, asset="VTI", quantity=quantity, price=price)
        assert answer["newer"] is False
        found = holding(answer["account"], "VTI")
        assert number(found["quantity"]) == Decimal(quantity)
        assert optional(found["price"]) == Decimal(price)

    assert books.balance(BROKERAGE)["VTI"] == Decimal(2)
    value = books.balances(f"^{RETIREMENT}$", value_in="USD")
    assert value == {RETIREMENT: {"USD": Decimal(1100)}}


def test_confirming_the_same_quantity_records_the_date(app: App, books: Folder) -> None:
    start(books)
    before = app.changes()
    assert app.account(SAVINGS)["updated"] == books.day(-30)

    account = app.update(SAVINGS, asset="USD", quantity="90")["account"]

    assert held(account) == {"USD": Decimal(90)}
    assert account["updated"] == books.day()
    assert app.gained(before) == 1


def test_an_earlier_date_stays_behind_what_came_later(app: App, books: Folder) -> None:
    start(books)
    newest = app.update(SAVINGS, asset="USD", quantity="500", date=books.day(-10))
    assert newest["newer"] is False

    # Between the start and the groceries, both before the figure of ten days ago.
    answer = app.update(SAVINGS, asset="USD", quantity="70", date=books.day(-60))

    assert answer["newer"] is True
    assert held(answer["account"]) == books.balance(SAVINGS) == {"USD": Decimal(500)}
    entries = app.register(SAVINGS, "USD")["entries"]
    figures = [(e["date"], number(e["change"]), number(e["balance"])) for e in entries]
    assert figures == [
        (books.day(-10), Decimal(440), Decimal(500)),
        (books.day(-30), Decimal(-10), Decimal(60)),
        (books.day(-60), Decimal(-30), Decimal(70)),
        (books.day(-90), Decimal(100), Decimal(100)),
    ]


def test_something_later_that_is_not_an_update_also_counts_as_newer(
    app: App, books: Folder
) -> None:
    start(books)

    # The groceries of thirty days ago still come off.
    answer = app.update(SAVINGS, asset="USD", quantity="70", date=books.day(-60))
    assert answer["newer"] is True
    assert held(answer["account"]) == {"USD": Decimal(60)} == books.balance(SAVINGS)

    # Later dollars in the same account say nothing about its shares.
    app.update(BROKERAGE, asset="USD", quantity="1", date=books.day(-5))
    answer = app.update(BROKERAGE, asset="VTI", quantity="33", date=books.day(-20))
    assert answer["newer"] is False
    assert held(answer["account"])["VTI"] == Decimal(33)


def test_an_earlier_price_does_not_replace_the_current_one(
    app: App, books: Folder
) -> None:
    start(books)

    answer = app.update(BROKERAGE, asset="VTI", price="1", date=books.day(-41))

    assert answer["newer"] is True
    vti = holding(answer["account"], "VTI")
    assert (optional(vti["price"]), vti["price_date"]) == (Decimal(200), books.day(-40))
    assert (books.day(-41), "VTI", Decimal(1), "USD") in books.prices()


def test_something_new(app: App, books: Folder) -> None:
    start(books)
    before = app.changes()

    # Digits and spaces in a symbol need quotes in the files, and nowhere else.
    answer = app.update(
        BROKERAGE,
        asset="VTI 2050",
        asset_name="Vanguard Target 2050",
        quantity="12.5",
        price="40.02",
    )

    assert app.gained(before) == 1
    found = holding(answer["account"], "VTI 2050")
    assert number(found["quantity"]) == Decimal("12.5")
    assert optional(found["price"]) == Decimal("40.02")
    assert optional(found["value"]) == Decimal("500.25")
    [asset] = [a for a in app.get("/api/book")["assets"] if a["symbol"] == "VTI 2050"]
    assert (asset["name"], asset["held"]) == ("Vanguard Target 2050", True)
    assert books.balance(BROKERAGE)["VTI 2050"] == Decimal("12.5")

    # A thing without a ticker is called what it was named.
    account = app.update(RETIREMENT, asset="Grandma's ring", quantity="1")["account"]
    assert held(account)["Grandma's ring"] == 1
    assert books.balance(RETIREMENT)["Grandma's ring"] == 1

    # Without a price, it says so instead of counting as nothing.
    account = app.update(BROKERAGE, asset="BRK.B", quantity="2")["account"]
    assert holding(account, "BRK.B")["price"] is None
    assert total(account) == (Decimal("8550.50"), ["BRK.B"])  # 50.25 + 8000 + 500.25


def test_every_digit_is_kept(app: App, books: Folder) -> None:
    start(books)

    for asset, quantity in (
        ("BTC", "0.00000001"),
        ("USD", "1234567890.12"),
        ("ETH", "1.123456789012345678"),
        ("SHIB", "-0.000000000000000001"),
    ):
        account = app.update(BROKERAGE, asset=asset, quantity=quantity)["account"]
        assert number(holding(account, asset)["quantity"]) == Decimal(quantity)
        listed = app.accounts()[BROKERAGE]
        assert number(holding(listed, asset)["quantity"]) == Decimal(quantity)
        entry = app.register(BROKERAGE, asset)["entries"][0]
        assert number(entry["balance"]) == Decimal(quantity)

    # A price can have more digits than money is shown with, and the value keeps them.
    account = app.update(RETIREMENT, asset="VTI", quantity="1.5", price="0.12345")
    assert optional(holding(account["account"], "VTI")["value"]) == Decimal("0.185175")


def test_no_digit_is_lost_in_a_large_amount(app: App, books: Folder) -> None:
    """More digits than Python's decimals keep when they're added up."""
    start(books)
    first, later = "12345678901.123456789012345678", "22345678901.123456789012345679"
    other = "10000000000.000000000000000002"

    app.update(BROKERAGE, asset="ETH", quantity=first, price="2", date=books.day(-1))
    app.update(BROKERAGE, asset="ETH", quantity=later)
    app.update(RETIREMENT, asset="ETH", quantity=other)

    # What hledger says, given out in full. Each is typed out: adding would round here too.
    both, change = "32345678901.123456789012345681", "10000000000.000000000000000001"
    worth = {
        later: "44691357802.246913578024691358",
        other: "20000000000.000000000000000004",
    }
    overview = app.get("/api/accounts")
    for account_id, quantity in ((BROKERAGE, later), (RETIREMENT, other)):
        [listed] = [a for a in overview["accounts"] if a["id"] == account_id]
        for account in (listed, app.account(account_id)):
            eth = holding(account, "ETH")
            assert (eth["quantity"], eth["value"]) == (quantity, worth[quantity])
    [eth] = [a for a in overview["assets"] if a["asset"] == "ETH"]
    assert (eth["quantity"], eth["value"]) == (both, "64691357802.246913578024691362")
    assert [(a["quantity"], a["value"]) for a in eth["accounts"]] == [
        (later, worth[later]),
        (other, worth[other]),
    ]
    # With 90 USD in savings, 50.25 USD in the brokerage, and 50 VTI at 200 USD.
    assert overview["total"]["value"] == "64691367942.496913578024691362"

    entries = app.register(BROKERAGE, "ETH")["entries"]
    assert [(e["change"], e["balance"]) for e in entries] == [
        (change, later),
        (first, first),
    ]


def test_assets_declared_with_a_decimal_comma(app: App, books: Folder) -> None:
    """hledger reads 1.234 EUR as a thousand here. The app must write what it means."""
    books.fill(
        accounts="commodity 1.000,00 EUR  ; main:\ncommodity 1.000,0000 VTI\n"
        f"account {BROKERAGE}\n"
    )

    for typed in ("1.234", "1234.5", "-0.125", "1000"):
        account = app.update(BROKERAGE, asset="VTI", quantity=typed)["account"]
        assert held(account) == {"VTI": Decimal(typed)} == books.balance(BROKERAGE)
    for typed in ("1.234", "1295.5", "2000"):
        account = app.update(BROKERAGE, asset="VTI", price=typed)["account"]
        assert optional(holding(account, "VTI")["price"]) == Decimal(typed)
        value = books.balances(value_in="EUR")[BROKERAGE]
        assert total(account) == (value["EUR"], []) == (1000 * Decimal(typed), [])


def test_a_number_that_hledger_would_read_differently_is_refused(
    app: App, books: Folder
) -> None:
    """After `decimal-mark ,` a point groups thousands: 1.234 is 1234, and 1.5 is 15."""
    start(books)
    transactions = f"transactions/{books.day()[:4]}.journal"

    # The price first, because a second one of the same day goes where the first one is.
    for file, field in (("prices.journal", "price"), (transactions, "quantity")):
        books.append(file, "decimal-mark ,\n")
        for typed in ("1.234", "1.5"):
            body = {"asset": "VTI", field: typed, "date": books.day()}
            app.refused("POST", "/api/account/updates", body, id=BROKERAGE)
        # Where the line doesn't reach, it does no harm.
        other = {"quantity": "price", "price": "quantity"}[field]
        app.update(BROKERAGE, asset="VTI", **{other: "1.234"})
        assert number(holding(app.account(BROKERAGE), "VTI")[other]) == Decimal("1.234")
        books.edit(file, "decimal-mark ,\n", "")


@pytest.mark.parametrize(
    "alias",
    [
        f"alias {SAVINGS} = {CARD}",
        f"alias Assets:Ally Bank = {BROKERAGE}",
        f"alias /^{SAVINGS}$/ = {RETIREMENT}",
    ],
)
def test_an_alias_never_sends_an_update_to_another_account(
    app: App, books: Folder, alias: str
) -> None:
    """It covers only what comes after it, so the account is still there."""
    start(books)
    books.append("accounts.journal", f"account {BROKERAGE}:Savings\n")
    books.append(f"transactions/{books.day()[:4]}.journal", f"{alias}\n")
    assert held(app.account(SAVINGS)) == {"USD": Decimal(90)}

    # Also when it says what is there already, or gives a price as well.
    for figures in (
        {"asset": "USD", "quantity": "250.75"},
        {"asset": "USD", "quantity": "90"},
        {"asset": "VTI", "quantity": "3", "price": "5"},
    ):
        body = {**figures, "date": books.day()}
        app.refused("POST", "/api/account/updates", body, id=SAVINGS)

    # What it doesn't cover still works.
    app.update(RETIREMENT, asset="VTI", quantity="11")
    assert books.balance(RETIREMENT) == {"VTI": Decimal(11)}


def test_something_without_a_ticker_can_have_a_long_name(
    app: App, books: Folder
) -> None:
    """The page sends the name as the asset then, so it fits like any other name."""
    start(books)

    for name in ("Subaru Outback 3.6R Limited 2019 (silver)", "Car " * 29 + "2019"):
        account = app.update(RETIREMENT, asset=name, quantity="1", price="21500")
        car = holding(account["account"], name)
        assert (number(car["quantity"]), number(car["value"])) == (1, 21500)
        assert books.balance(RETIREMENT)[name] == 1


def test_what_is_not_an_amount_or_a_date_is_refused(app: App, books: Folder) -> None:
    start(books)
    valid = {"asset": "VTI", "quantity": "1", "price": "2", "date": books.day()}

    def refused(body: dict[str, Any]) -> None:
        app.refused("POST", "/api/account/updates", body, status=422, id=BROKERAGE)

    not_amounts = ["", "abc", "1,5", "NaN", "Infinity", "1 USD", "1; x", "1\n2", "--1"]
    for text in (*not_amounts, "1e-7", "0.0000000000000000001"):  # 19 decimals
        for field in ("quantity", "price"):
            refused({**valid, field: text})
    for text in ("", "yesterday", "2026-02-30", "2026-01-01 x"):
        refused({**valid, "date": text})

    refused({"asset": "VTI", "date": books.day()})  # nothing to record
    refused({**valid, "price": "-2"})
    refused({**valid, "asset": "USD"})  # a price for the main asset itself
    refused({**valid, "surprise": "1"})
    refused({**valid, "asset": "V" * 121})


def test_a_date_can_be_one_day_ahead(app: App, books: Folder) -> None:
    """A browser can be a day ahead of the server, but not two."""
    start(books)
    body = {"asset": "USD", "quantity": "77", "date": books.day(2)}
    app.refused("POST", "/api/account/updates", body, status=422, id=SAVINGS)

    account = app.update(SAVINGS, asset="USD", quantity="77", date=books.day(1))

    # It's in the books, and counts from tomorrow.
    assert held(account["account"]) == {"USD": Decimal(90)}
    assert books.entries()[-1]["tdate"] == books.day(1)
    tomorrow = books.hledger(
        "balance", "-N", "-O", "csv", "--layout=bare", f"^{SAVINGS}$"
    )
    assert tomorrow.splitlines()[1:] == [f'"{SAVINGS}","USD","77.00"']


def test_a_closed_account_is_not_updated(app: App, books: Folder) -> None:
    start(books)
    app.send("PATCH", "/api/account", {"closed": books.day()}, id=SAVINGS)
    body = {"asset": "USD", "quantity": "1", "date": books.day()}

    app.refused("POST", "/api/account/updates", body, status=409, id=SAVINGS)

    app.send("PATCH", "/api/account", {"closed": None}, id=SAVINGS)
    assert held(app.update(SAVINGS, **body)["account"]) == {"USD": Decimal(1)}


def test_a_note_cannot_add_anything_to_the_books(app: App, books: Folder) -> None:
    start(books)

    for note in (
        f"hi\n    {CARD}  -100 USD",
        f"hi\n\n{books.day()} Sneaked in\n    {CARD}  -100 USD\n    Equity:Start",
        "id:mine, everyday:",
        "; | * (x) = 5 USD",
    ):
        response = app.client.post(
            "/api/account/updates",
            params={"id": SAVINGS},
            json={"asset": "USD", "quantity": "7", "date": books.day(), "note": note},
        )
        assert response.status_code < 500
        books.check()
        assert books.balance(CARD) == {}
        if response.is_success:
            entry = app.register(SAVINGS, "USD")["entries"][0]
            assert (number(entry["balance"]), entry["is_update"]) == (Decimal(7), True)
            assert app.get(f"/api/entries/{entry['id']}")["id"] == entry["id"]

    app.update(SAVINGS, asset="USD", quantity="8", note="Counted it, twice")
    assert books.balance(SAVINGS) == {"USD": Decimal(8)}
