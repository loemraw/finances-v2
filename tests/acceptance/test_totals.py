"""What the accounts are worth, by account, by bank and by asset."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from .driver import ASSETS, Amounts, App, Folder, held, holding, number, optional, total

CHECKING = "Assets:Ally Bank:Checking"
SAVINGS = "Assets:Ally Bank:Savings"
OLD_SAVINGS = "Assets:Ally Bank:Old Savings"
CARD = "Liabilities:Chase:Card"
BROKERAGE = "Assets:Vanguard:Brokerage"
RETIREMENT = "Assets:Vanguard:Retirement"
OLD_LOAN = "Liabilities:Gone Bank:Old Loan"
CABIN = "Assets:Cabin"
DRAWER = "Assets:Drawer"
HOME = "Assets:Home"

ACCOUNTS = f"""\
{ASSETS}commodity 1,000.00 EUR
commodity 1. Bike

account {CHECKING}  ; kind:checking, bank:Ally Bank, last4:1234, everyday:
account {SAVINGS}  ; kind:savings, bank:Ally Bank, everyday:
account {OLD_SAVINGS}  ; kind:savings, bank:Ally Bank, closed:2024-03-01
account {CARD}  ; kind:credit_card, bank:Chase, everyday:
account {BROKERAGE}  ; kind:investments, bank:Vanguard
account {RETIREMENT}  ; kind:investments, bank:Vanguard
account {OLD_LOAN}  ; kind:loan, bank:Gone Bank, closed:2024-03-01
account {CABIN}
account {DRAWER}
account {HOME}
account Equity:Start
account Expenses:Food
"""


def household(books: Folder, *, main: bool = True) -> None:
    day = books.day
    opening = [
        (CHECKING, "5,500.75 USD"),
        (SAVINGS, "10 USD"),
        (SAVINGS, "2 Painting"),
        (SAVINGS, "1 Bike"),
        (OLD_SAVINGS, "1,000 USD"),
        (OLD_SAVINGS, "1 Painting"),
        (OLD_SAVINGS, "7 VTI"),
        (CARD, "-450.25 USD"),
        (BROKERAGE, "1,850.75 USD"),
        (BROKERAGE, "42.125 VTI"),
        (RETIREMENT, "10 VTI"),
        (OLD_LOAN, "-300 USD"),
        (CABIN, "-1 Painting"),
        (DRAWER, "-30 EUR"),
        (HOME, "1 House"),
    ]
    entries = [
        f"{day(-400)} Start\n    {account}  {amount}\n    Equity:Start"
        for account, amount in opening
    ] + [
        f"{day(-20)} Sold the bike\n    {SAVINGS}  -1 Bike\n    Equity:Start",
        f"{day()} Groceries\n    Expenses:Food  80.25 USD\n    {CHECKING}",
        f"{day(1)} Not yet\n    Expenses:Food  999 USD\n    {CHECKING}",
    ]
    books.fill(
        accounts=ACCOUNTS if main else ACCOUNTS.replace("  ; main:", ""),
        prices=(
            f"P {day(-400)} VTI 200 USD\n"
            f"P {day(-3)} VTI 295 USD\n"
            f"P {day(1)} VTI 1 USD\n"
            f"P {day(-90)} House 5 BTC\n"
            f"P {day(-5)} BTC 60,000.50 USD\n"
            f"P {day(-200)} BTC 20,000 USD\n"
            # A price the other way round, which hledger turns into 2 USD for a EUR.
            f"P {day(-30)} USD 0.5 EUR\n"
        ),
        entries="\n\n".join(entries),
    )


HOLDINGS = {
    CHECKING: {"USD": "5420.50"},
    SAVINGS: {"USD": "10", "Painting": "2"},
    OLD_SAVINGS: {"USD": "1000", "Painting": "1", "VTI": "7"},
    CARD: {"USD": "-450.25"},
    BROKERAGE: {"USD": "1850.75", "VTI": "42.125"},
    RETIREMENT: {"VTI": "10"},
    OLD_LOAN: {"USD": "-300"},
    CABIN: {"Painting": "-1"},
    DRAWER: {"EUR": "-30"},
    HOME: {"House": "1"},
}


def exact(amounts: dict[str, str]) -> Amounts:
    return {asset: Decimal(quantity) for asset, quantity in amounts.items()}


def shares(asset: dict[str, Any]) -> dict[str, tuple[Decimal, Decimal | None]]:
    found = {
        a["id"]: (number(a["quantity"]), optional(a["value"]))
        for a in asset["accounts"]
    }
    assert len(found) == len(asset["accounts"])
    return found


def test_totals_at_every_level(app: App, books: Folder) -> None:
    household(books)

    overview = app.get("/api/accounts")
    accounts = {a["id"]: a for a in overview["accounts"]}

    assert {i: held(a) for i, a in accounts.items()} == {
        i: exact(amounts) for i, amounts in HOLDINGS.items()
    }
    assert {i: total(a) for i, a in accounts.items()} == {
        CHECKING: (Decimal("5420.50"), []),
        SAVINGS: (Decimal(10), ["Painting"]),
        OLD_SAVINGS: (Decimal(3065), ["Painting"]),  # 1000 + 7 * 295
        CARD: (Decimal("-450.25"), []),
        BROKERAGE: (Decimal("14277.625"), []),  # 1850.75 + 42.125 * 295
        RETIREMENT: (Decimal(2950), []),
        OLD_LOAN: (Decimal(-300), []),
        CABIN: (None, ["Painting"]),
        DRAWER: (Decimal(-60), []),
        HOME: (Decimal("300002.5"), []),  # 5 * 60000.50
    }

    # Closed accounts are left out, and so is the bank that has only a closed one.
    assert [(b["bank"], *total(b)) for b in overview["banks"]] == [
        ("Ally Bank", Decimal("5430.50"), ["Painting"]),
        ("Chase", Decimal("-450.25"), []),
        ("Vanguard", Decimal("17227.625"), []),
        (None, Decimal("299942.5"), ["Painting"]),
    ]
    assert total(overview) == (Decimal("322150.375"), ["Painting"])

    # One account alone says the same as the list.
    for account_id in (SAVINGS, CABIN, HOME, OLD_SAVINGS):
        assert app.account(account_id) == accounts[account_id]


def test_totals_agree_with_hledger(app: App, books: Folder) -> None:
    household(books)

    overview = app.get("/api/accounts")
    quantities = books.balances("^Assets", "^Liabilities")
    values = books.balances("^Assets", "^Liabilities", value_in="USD")

    def agrees(node: dict[str, Any], amounts: Amounts) -> None:
        value, missing = total(node)
        assert value == amounts.get("USD")
        assert missing == sorted(set(amounts) - {"USD"})

    assert {a["id"] for a in overview["accounts"]} == set(quantities)
    for account in overview["accounts"]:
        assert held(account) == quantities[account["id"]]
        agrees(account, values[account["id"]])

    still_open = ("not:tag:^closed$", "^Assets", "^Liabilities")
    agrees(overview, books.total(*still_open, value_in="USD"))
    for bank in overview["banks"]:
        query = f"tag:^bank$=^{bank['bank']}$" if bank["bank"] else "not:tag:^bank$"
        agrees(bank, books.total(query, *still_open, value_in="USD"))


def test_prices_and_the_date_behind_a_value(app: App, books: Folder) -> None:
    household(books)
    accounts = app.accounts()

    def price(account_id: str, asset: str) -> tuple[Decimal | None, str | None]:
        found = holding(accounts[account_id], asset)
        return optional(found["price"]), found["price_date"]

    # Tomorrow's price doesn't count yet, and the older one no longer does.
    assert price(BROKERAGE, "VTI") == (Decimal(295), books.day(-3))
    assert price(DRAWER, "EUR") == (Decimal(2), books.day(-30))
    assert price(HOME, "House") == (Decimal("300002.5"), books.day(-5))  # through BTC
    assert price(SAVINGS, "Painting") == (None, None)
    assert number(holding(accounts[SAVINGS], "Bike")["quantity"]) == 0  # still listed
    assert price(CHECKING, "USD")[0] is None  # the main asset has none
    assert number(holding(accounts[BROKERAGE], "USD")["value"]) == Decimal("1850.75")
    assert number(holding(accounts[BROKERAGE], "VTI")["value"]) == Decimal("12426.875")
    assert holding(accounts[SAVINGS], "Painting")["value"] is None

    assert {i: a["updated"] for i, a in accounts.items()} == {
        CHECKING: books.day(),  # not tomorrow
        SAVINGS: books.day(-20),
        OLD_SAVINGS: books.day(-3),
        CARD: books.day(-400),
        BROKERAGE: books.day(-3),
        RETIREMENT: books.day(-3),
        OLD_LOAN: books.day(-400),
        CABIN: books.day(-400),
        DRAWER: books.day(-30),
        HOME: books.day(-5),  # when its value last changed, through BTC
    }

    assets = {a["symbol"]: a for a in app.get("/api/book")["assets"]}
    assert set(assets) == {"USD", "VTI", "BTC", "House", "Painting", "EUR", "Bike"}
    assert assets["VTI"]["name"] == "Vanguard Total Market"
    assert assets["USD"]["name"] is None
    assert optional(assets["VTI"]["price"]) == Decimal(295)
    assert assets["VTI"]["price_date"] == books.day(-3)
    assert optional(assets["BTC"]["price"]) == Decimal("60000.50")
    assert assets["Painting"]["price"] is assets["USD"]["price"] is None
    assert {s for s in ("USD", "VTI", "BTC", "House") if assets[s]["held"]} == {
        "USD",
        "VTI",
        "House",
    }


def test_what_the_books_say_about_an_account(app: App, books: Folder) -> None:
    household(books)
    accounts = app.accounts()

    def facts(account_id: str) -> tuple[Any, ...]:
        a = accounts[account_id]
        return (a["name"], a["bank"], a["last4"], a["kind"], a["everyday"], a["closed"])

    assert facts(CHECKING) == ("Checking", "Ally Bank", "1234", "checking", True, None)
    assert facts(CARD) == ("Card", "Chase", None, "credit_card", True, None)
    assert facts(BROKERAGE) == (
        *("Brokerage", "Vanguard", None, "investments", False, None),
    )
    assert facts(OLD_LOAN) == (
        *("Old Loan", "Gone Bank", None, "loan", False, "2024-03-01"),
    )
    assert facts(HOME) == ("Home", None, None, "other", False, None)

    book = app.get("/api/book")
    assert book["main"] == "USD"
    assert book["problem"] is None
    # Including the bank that only a closed account uses.
    assert book["banks"] == ["Ally Bank", "Chase", "Gone Bank", "Vanguard"]


def test_a_bank_that_the_name_does_not_repeat(app: App, books: Folder) -> None:
    books.fill(accounts=f"{ASSETS}account Assets:Ally:Checking  ; bank:Ally Bank\n")

    account = app.account("Assets:Ally:Checking")
    assert (account["name"], account["bank"]) == ("Ally:Checking", "Ally Bank")


def test_by_asset(app: App, books: Folder) -> None:
    household(books)

    overview = app.get("/api/accounts")
    assets = overview["assets"]

    # Highest value first, a debt after what is owned, and last what has no price.
    # Nobody holds the bike any more, and closed accounts don't count.
    order = ["House", "VTI", "USD", "EUR", "Painting"]
    assert [a["asset"] for a in assets] == order
    house, vti, usd, eur, painting = assets

    def figures(asset: dict[str, Any]) -> tuple[Decimal | None, ...]:
        return tuple(optional(asset[key]) for key in ("quantity", "price", "value"))

    assert figures(house) == (Decimal(1), Decimal("300002.5"), Decimal("300002.5"))
    # 42.125 + 10, times 295
    assert figures(vti) == (Decimal("52.125"), Decimal(295), Decimal("15376.875"))
    assert vti["price_date"] == books.day(-3)
    # 5420.50 + 10 - 450.25 + 1850.75
    assert figures(usd) == (Decimal(6831), None, Decimal(6831))
    assert figures(eur) == (Decimal(-30), Decimal(2), Decimal(-60))
    assert figures(painting) == (Decimal(1), None, None)
    assert painting["price_date"] is None

    assert shares(vti) == {
        BROKERAGE: (Decimal("42.125"), Decimal("12426.875")),
        RETIREMENT: (Decimal(10), Decimal(2950)),
    }
    assert shares(usd) == {
        CHECKING: (Decimal("5420.50"), Decimal("5420.50")),
        SAVINGS: (Decimal(10), Decimal(10)),
        CARD: (Decimal("-450.25"), Decimal("-450.25")),
        BROKERAGE: (Decimal("1850.75"), Decimal("1850.75")),
    }
    assert shares(painting) == {
        SAVINGS: (Decimal(2), None),
        CABIN: (Decimal(-1), None),
    }

    # The two views add up to the same net worth.
    values = [number(a["value"]) for a in assets if a["value"] is not None]
    assert sum(values) == number(overview["total"]["value"])


def test_without_a_main_asset_there_are_quantities_but_no_values(
    app: App, books: Folder
) -> None:
    household(books, main=False)

    assert app.get("/api/book")["main"] is None
    overview = app.get("/api/accounts")

    assert {a["id"]: held(a) for a in overview["accounts"]} == {
        i: exact(amounts) for i, amounts in HOLDINGS.items()
    }
    nodes = [overview, *overview["banks"], *overview["accounts"]]
    assert [n["total"]["value"] for n in nodes] == [None] * len(nodes)
    for account in overview["accounts"]:
        assert total(account)[1] == sorted(held(account))
        for item in account["holdings"]:
            assert item["price"] is item["value"] is None
    assert total(overview)[1] == ["EUR", "House", "Painting", "USD", "VTI"]
    quantities = {a["asset"]: number(a["quantity"]) for a in overview["assets"]}
    assert quantities["VTI"] == Decimal("52.125")
    assert {a["value"] for a in overview["assets"]} == {None}

    # Nor can a price be recorded, because there's nothing to give it in.
    update = {"asset": "VTI", "quantity": "1", "price": "2", "date": books.day()}
    app.refused("POST", "/api/account/updates", update, status=422, id=BROKERAGE)
    app.update(BROKERAGE, asset="VTI", quantity="1")
    assert books.balance(BROKERAGE)["VTI"] == 1


def test_an_account_with_nothing_in_it(app: App, books: Folder) -> None:
    for assets, value in (
        (ASSETS, Decimal(0)),
        (ASSETS.replace("  ; main:", ""), None),
    ):
        books.fill(accounts=f"{assets}account {CHECKING}  ; bank:Ally Bank\n")
        account = app.account(CHECKING)
        assert (total(account), account["holdings"]) == ((value, []), [])
        assert account["updated"] is None


def test_choosing_the_main_asset(app: App, books: Folder) -> None:
    household(books, main=False)

    for symbol in ("", 'U"SD', "US;D", "US\nD"):
        app.refused("PUT", "/api/book/main", {"symbol": symbol})

    app.send("PUT", "/api/book/main", {"symbol": "USD"})  # something already held
    assert app.get("/api/book")["main"] == "USD"
    assert total(app.get("/api/accounts")) == (Decimal("322150.375"), ["Painting"])

    # It can't be changed, or chosen twice.
    app.refused("PUT", "/api/book/main", {"symbol": "EUR"}, status=409)
    app.refused("PUT", "/api/book/main", {"symbol": "USD"}, status=409)

    # One that is already there is used, however it's typed, and keeps its own capitals.
    for typed, symbol in (("usd", "USD"), ("House", "House")):
        household(books, main=False)
        before = set(books.hledger("commodities").splitlines())
        app.send("PUT", "/api/book/main", {"symbol": typed})
        assert app.get("/api/book")["main"] == symbol
        assert set(books.hledger("commodities").splitlines()) == before

    # Or something the books don't know yet, which is stored in capitals.
    household(books, main=False)
    app.send("PUT", "/api/book/main", {"symbol": "nzd", "name": "New Zealand Dollar"})
    book = app.get("/api/book")
    assert book["main"] == "NZD"
    [asset] = [a for a in book["assets"] if a["symbol"] == "NZD"]
    assert (asset["name"], asset["held"]) == ("New Zealand Dollar", False)
    assert "NZD" in books.hledger("commodities").split()


def test_banks_and_accounts_are_in_order(app: App, books: Folder) -> None:
    amounts = {
        "Assets:Zions:Cash": 1,
        "Assets:Under the bed": 2,
        "Assets:ally:Zoo": 4,
        "Assets:Mercury:Cash": 8,
        "Assets:ally:Holiday": 16,
        "Liabilities:ally:Loan": -32,
        "Assets:Jar": 64,
    }

    def directive(account: str) -> str:
        parts = account.split(":")
        return f"account {account}" + (f"  ; bank:{parts[1]}" if parts[2:] else "")

    books.fill(
        accounts=ASSETS
        + "\n".join([*map(directive, amounts), "account Equity:Start"])
        + "\n",
        entries="\n\n".join(
            f"{books.day(-9)} Start\n    {account}  {amount} USD\n    Equity:Start"
            for account, amount in amounts.items()
        ),
    )

    overview = app.get("/api/accounts")

    # Alphabetical whatever the case, with no bank at the end.
    assert [(b["bank"], *total(b)) for b in overview["banks"]] == [
        ("ally", Decimal(-12), []),
        ("Mercury", Decimal(8), []),
        ("Zions", Decimal(1), []),
        (None, Decimal(66), []),
    ]
    names = {
        bank: [a["name"] for a in overview["accounts"] if a["bank"] == bank]
        for bank in ("ally", None)
    }
    assert names == {"ally": ["Holiday", "Loan", "Zoo"], None: ["Jar", "Under the bed"]}
    assert app.get("/api/book")["banks"] == ["ally", "Mercury", "Zions"]


def test_an_account_below_another_counts_once(app: App, books: Folder) -> None:
    books.fill(
        accounts=ASSETS
        + "account Assets:Vault\naccount Assets:Vault:Box\naccount Equity:Start\n",
        entries=(
            f"{books.day(-9)} Start\n    Assets:Vault  10 USD\n"
            "    Assets:Vault:Box  5 USD\n    Equity:Start"
        ),
    )

    accounts = app.accounts()
    assert held(accounts["Assets:Vault"]) == {"USD": Decimal(10)}
    assert held(accounts["Assets:Vault:Box"]) == {"USD": Decimal(5)}
    assert total(app.get("/api/accounts")) == (Decimal(15), [])

    # Recording what's in the outer one leaves the inner one alone.
    app.update("Assets:Vault", asset="USD", quantity="20")
    assert books.balance("Assets:Vault") == {"USD": Decimal(20)}
    assert books.balance("Assets:Vault:Box") == {"USD": Decimal(5)}
    assert total(app.get("/api/accounts")) == (Decimal(25), [])


PLAIN = f"""\
{ASSETS}
account {CHECKING}  ; bank:Ally Bank
account {SAVINGS}  ; bank:Ally Bank
account {BROKERAGE}  ; bank:Vanguard
account {DRAWER}
account Equity:Start
"""


def adds_up(app: App) -> Decimal:
    """Net worth, once the accounts, the banks and the assets are known to add up to it."""
    overview = app.get("/api/accounts")
    active = [a for a in overview["accounts"] if a["closed"] is None]
    worth = number(overview["total"]["value"])

    assert sum(number(a["total"]["value"]) for a in active) == worth
    assert {b["bank"]: number(b["total"]["value"]) for b in overview["banks"]} == {
        bank: sum(number(a["total"]["value"]) for a in active if a["bank"] == bank)
        for bank in {a["bank"] for a in active}
    }
    assert sum(number(a["value"]) for a in overview["assets"]) == worth
    for asset in overview["assets"]:
        found = {a["id"]: held(a).get(asset["asset"]) for a in active}
        assert {i: quantity for i, (quantity, _) in shares(asset).items()} == {
            i: quantity for i, quantity in found.items() if quantity
        }
        assert sum(q for q, _ in shares(asset).values()) == number(asset["quantity"])
        assert sum(v or 0 for _, v in shares(asset).values()) == number(asset["value"])
    return worth


def plain_accounts(
    books: Folder, *, accounts: str = PLAIN, of_all: str = "", of_one: str = ""
) -> None:
    """Four accounts worth 1111, with tags on a transaction or on one of its postings."""
    books.fill(
        accounts=accounts,
        prices=f"P {books.day(-9)} VTI 10 USD\n",
        entries=f"""\
{books.day(-9)} Start{of_all}
    {CHECKING}  1 USD{of_one}
    {SAVINGS}  10 USD
    {BROKERAGE}  10 VTI
    {DRAWER}  1000 USD
    Equity:Start
""",
    )


@pytest.mark.parametrize(
    "tag", ["closed: x", "bank: Other", "bank:", "closed:, bank:-"]
)
def test_a_tag_in_a_transaction_says_nothing_about_an_account(
    app: App, books: Folder, tag: str
) -> None:
    plain_accounts(books)
    expected = app.get("/api/accounts")
    assert adds_up(app) == Decimal(1111)

    for place in ({"of_all": f"  ; {tag}"}, {"of_one": f"  ; {tag}"}):
        plain_accounts(books, **place)
        assert app.get("/api/accounts") == expected


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (f"{SAVINGS}  ; ", f"{SAVINGS}  ; Closed:2024-03-01, "),
        (f"{SAVINGS}  ; ", f"{SAVINGS}  ; closed:, "),
        (f"{SAVINGS}  ; bank:", f"{SAVINGS}  ; Bank:"),
        (f"{BROKERAGE}  ; bank:Vanguard", f"{BROKERAGE}  ; bank:-"),
        (f"{BROKERAGE}  ; bank:Vanguard", f"{BROKERAGE}  ; bank:"),
    ],
)
def test_accounts_banks_and_assets_add_up_with_unusual_tags(
    app: App, books: Folder, old: str, new: str
) -> None:
    assert PLAIN.count(old) == 1
    plain_accounts(books, accounts=PLAIN.replace(old, new))

    worth = adds_up(app)

    is_closed = app.account(SAVINGS)["closed"] is not None
    assert worth == (Decimal(1101) if is_closed else Decimal(1111))
    if new.endswith("bank:-"):
        # A bank with that name isn't the same as no bank.
        banks = {b["bank"]: total(b)[0] for b in app.get("/api/accounts")["banks"]}
        assert banks == {"Ally Bank": 11, "-": 100, None: 1000}


def test_accounts_declared_in_another_file_add_up(app: App, books: Folder) -> None:
    line = f"account {SAVINGS}  ; bank:Ally Bank\n"
    for tags in ("bank:Ally Bank", "bank:Chase", "closed:2024-03-01, bank:Ally Bank"):
        plain_accounts(books)
        books.edit("accounts.journal", line, "")
        books.append("prices.journal", f"account {SAVINGS}  ; {tags}\n")
        books.check()
        worth = adds_up(app)
        is_closed = app.account(SAVINGS)["closed"] is not None
        assert worth == (Decimal(1101) if is_closed else Decimal(1111))


def test_an_amount_left_out_counts_for_every_asset_it_covers(
    app: App, books: Folder
) -> None:
    plain_accounts(books)
    books.append(
        f"transactions/{books.day()[:4]}.journal",
        f"""
{books.day()} Moved
    {CHECKING}  -5 USD
    {CHECKING}  -3 VTI
    {CHECKING}  -2 BTC
    {RETIREMENT}
""",
    )
    books.append("accounts.journal", f"account {RETIREMENT}  ; bank:Vanguard\n")
    books.append("prices.journal", f"P {books.day(-9)} BTC 1000 USD\n")

    moved = exact({"USD": "5", "VTI": "3", "BTC": "2"})
    account = app.account(RETIREMENT)
    assert held(account) == moved == books.balance(RETIREMENT)
    assert total(account) == (Decimal(2035), [])  # 5 + 3 * 10 + 2 * 1000
    assert account["updated"] == books.day()
    assert adds_up(app) == Decimal(1111)
    for asset, quantity in moved.items():
        [entry] = app.register(RETIREMENT, asset)["entries"]
        assert number(entry["change"]) == number(entry["balance"]) == quantity


@pytest.mark.parametrize("priced", [True, False])
def test_shares_bought_with_a_price_next_to_them_count_like_others(
    app: App, books: Folder, *, priced: bool
) -> None:
    books.fill(
        accounts=PLAIN,
        prices=f"P {books.day(-9)} VTI 200 USD\n" if priced else "",
        entries=f"""\
{books.day(-9)} Bought
    {BROKERAGE}  10 VTI {{100 USD}}
    Equity:Start

{books.day(-8)} Given
    {BROKERAGE}  3 VTI
    Equity:Start
""",
    )

    def holds(quantity: int) -> None:
        overview = app.get("/api/accounts")
        [account] = [a for a in overview["accounts"] if a["id"] == BROKERAGE]
        assert held(account) == {"VTI": Decimal(quantity)} == books.balance(BROKERAGE)
        worth = (Decimal(quantity * 200), []) if priced else (None, ["VTI"])
        assert total(account) == worth
        [vti] = overview["assets"]
        assert number(vti["quantity"]) == quantity
        assert optional(vti["value"]) == worth[0]
        entries = app.register(BROKERAGE, "VTI")["entries"]
        assert number(entries[0]["balance"]) == quantity
        assert sum(number(entry["change"]) for entry in entries) == quantity

    holds(13)
    app.update(BROKERAGE, asset="VTI", quantity="20")
    holds(20)


@pytest.mark.parametrize(
    "line", ['commodity ""', "commodity 1,000.00", "account  ; no name", "account"]
)
def test_a_declaration_without_a_name_breaks_nothing(
    app: App, books: Folder, line: str
) -> None:
    plain_accounts(books)
    app.send("PATCH", "/api/account", {"last4": "1"}, id=SAVINGS)
    change = app.changes()[0]["id"]
    [entry] = app.register(CHECKING, "USD")["entries"]
    books.append("accounts.journal", f"{line}\n")

    # Either hledger refuses the books and the app says so, or everything still works.
    problem = app.get("/api/book")["problem"]

    def asked(method: str, path: str, body: Any = None, **params: Any) -> None:
        response = app.client.request(method, path, json=body, params=params)
        assert response.status_code < 500, f"{method} {path}: {response.text}"
        assert response.is_success or problem, f"{method} {path}: {response.text}"

    asked("GET", "/api/accounts")
    asked("GET", "/api/account", id=SAVINGS)
    asked("GET", "/api/account/register", id=CHECKING, asset="USD")
    asked("GET", f"/api/entries/{entry['id']}")
    asked("GET", "/api/history")
    if problem is None:
        assert adds_up(app) == Decimal(1111)
    update = {"asset": "VTI", "quantity": "2", "price": "20", "date": books.day()}
    asked("POST", "/api/account/updates", update, id=SAVINGS)
    asked("POST", "/api/account/updates", {**update, "asset": "New"}, id=SAVINGS)
    asked("POST", "/api/accounts", {"name": "New", "bank": "Chase", "kind": "other"})
    asked("PATCH", "/api/account", {"name": "Pot"}, id=CHECKING)
    asked("POST", f"/api/history/{change}/undo", {})
    if problem is None:
        assert adds_up(app) == 1111 + 100 + 2 * 20 * 2


def test_an_amount_that_is_only_a_number_is_a_problem_with_the_books(
    app: App, books: Folder
) -> None:
    plain_accounts(books, accounts=f'{PLAIN}commodity ""\n')
    books.append(
        f"transactions/{books.day()[:4]}.journal",
        f"\n{books.day()} No asset\n    {DRAWER}  5\n    Equity:Start\n",
    )
    books.check()  # hledger doesn't mind

    assert app.get("/api/book")["problem"]
    assert app.client.get("/api/history").is_success
    for path, params in (
        ("/api/accounts", {}),
        ("/api/account", {"id": DRAWER}),
        ("/api/account/register", {"id": DRAWER, "asset": "USD"}),
    ):
        assert app.client.get(path, params=params).status_code in (200, 422)
    body = {"asset": "USD", "quantity": "1", "date": books.day()}
    app.refused("POST", "/api/account/updates", body, status=422, id=SAVINGS)
