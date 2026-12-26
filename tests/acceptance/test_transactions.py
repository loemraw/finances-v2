"""The list of transactions, going through its pages, and adding to it."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

from .driver import ASSETS, Amounts, App, Folder, number

CHECKING = "Assets:Ally Bank:Checking"
SAVINGS = "Assets:Ally Bank:Savings"
BROKERAGE = "Assets:Vanguard:Brokerage"
RETIREMENT = "Assets:Vanguard:Retirement"
WALLET = "Assets:Wallet"
CARD = "Liabilities:Chase:Card"
FOOD = "Expenses:Food"
GROCERIES = "Expenses:Food:Groceries"
HOME = "Expenses:Home"
TAXES = "Expenses:Taxes"
SALARY = "Income:Salary"

ACCOUNTS = f"""\
{ASSETS}commodity 1,000.00 EUR
commodity 1.000000000000000000 ETH

account {CHECKING}  ; kind:checking, bank:Ally Bank, everyday:
account {SAVINGS}  ; kind:savings, bank:Ally Bank, everyday:
account {BROKERAGE}  ; kind:investments, bank:Vanguard
account {RETIREMENT}  ; kind:investments, bank:Vanguard
account {WALLET}
account {CARD}  ; kind:credit_card, bank:Chase, everyday:
account {FOOD}
account {GROCERIES}
account {HOME}
account {TAXES}
account {SALARY}
account Equity:Start
"""

Part = tuple[str, str, Decimal, tuple[str, Decimal] | None, str | None]


def part(
    account: str, quantity: str, asset: str = "USD", *, note: str | None = None
) -> Part:
    return account, asset, Decimal(quantity), None, note


def amounts(listed: list[dict[str, Any]]) -> Amounts:
    """What changed, without what stayed the same."""
    found = {a["asset"]: number(a["quantity"]) for a in listed}
    assert len(found) == len(listed), "an asset is listed twice"
    return {asset: quantity for asset, quantity in found.items() if quantity}


def parts(transaction: dict[str, Any]) -> list[Part]:
    return [
        (
            p["account"],
            p["amount"]["asset"],
            number(p["amount"]["quantity"]),
            p["cost"] and (p["cost"]["asset"], number(p["cost"]["quantity"])),
            p["note"],
        )
        for p in transaction["postings"]
    ]


def ids(page: dict[str, Any]) -> list[str]:
    return [transaction["id"] for transaction in page["transactions"]]


def test_each_kind_of_transaction(app: App, books: Folder) -> None:
    day = books.day
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
{day(-3)} * Corner Shop | milk and a lamp  ; id:split
    {GROCERIES}  40.25 USD  ; milk
    {HOME}  9.75 USD
    {CHECKING}

{day(-20)} * Opening balance  ; id:opening
    {CHECKING}  1,000 USD
    Equity:Start

{day(-19)} * ACME  ; id:pay
    {SALARY}  -4,000.50 USD
    {TAXES}  1,000 USD
    {CHECKING}

{day(-18)} ! Corner Shop | returned the lamp  ; id:refund
    {HOME}  -12.30 USD
    {CARD}

{day(-17)} * Set aside  ; id:move
    {SAVINGS}  500 USD
    {CHECKING}

{day(-16)} * Pay the card  ; id:fee
    {CARD}  101 USD
    {TAXES}  1.05 USD
    {CHECKING}  -102.05 USD

{day(-15)} * Vanguard  ; id:buy
    {BROKERAGE}  0.8191 VTI @@ 300.00 USD
    {CHECKING}  -300.00 USD

{day(-14)} * Move shares  ; id:shares
    {RETIREMENT}  0.5 VTI
    {BROKERAGE}  -0.5 VTI

{day(-13)} ! Trattoria  ; id:abroad
    {FOOD}  10 EUR @@ 11.50 USD
    {CARD}

{day(-12)} * Two purses  ; id:purses
    {FOOD}  10 USD
    {FOOD}  5 EUR
    {CHECKING}  -10 USD
    {WALLET}  -5 EUR

{day(-11)} * Staking  ; id:tiny
    {WALLET}  0.123456789012345678 ETH
    {SALARY}

{day(-10)} Two lines in one  ; id:twice
    {FOOD}  30 USD
    {CHECKING}  -10 USD
    {CHECKING}  -20 USD

{day(-9)} ! Sort out  ; id:sorted
    {HOME}  5 USD
    {GROCERIES}

{day(0)} * Today  ; id:today
    {FOOD}  1 USD
    {CHECKING}

{day(1)} ! Rent  ; id:rent
    {HOME}  900 USD
    {CHECKING}
""",
    )
    # As someone may write it.
    file = f"transactions/{day(-10)[:4]}.journal"
    slashes = day(-10).replace("-", "/")
    books.edit(file, f"{day(-10)} Two lines", f"{slashes} Two lines")

    page = app.transactions()

    everything = {t["id"]: t for t in page["transactions"]}
    assert ids(page) == [
        *("rent", "today", "split", "sorted", "twice", "tiny", "purses"),
        *("abroad", "shares", "buy", "fee", "move", "refund", "pay", "opening"),
    ]
    assert page["next"] is None
    assert (page["to_review"], page["to_review_found"]) == (4, 4)

    assert {
        t["id"]: (t["kind"], amounts(t["change"]), sorted(t["accounts"]))
        for t in everything.values()
    } == {
        "rent": ("spending", {"USD": Decimal(-900)}, [CHECKING]),
        "today": ("spending", {"USD": Decimal(-1)}, [CHECKING]),
        "split": ("spending", {"USD": Decimal(-50)}, [CHECKING]),
        "sorted": ("other", {}, []),  # touches no own account
        "twice": ("spending", {"USD": Decimal(-30)}, [CHECKING]),
        "tiny": ("income", {"ETH": Decimal("0.123456789012345678")}, [WALLET]),
        "purses": (
            *("other", {"USD": Decimal(-10), "EUR": Decimal(-5)}),
            [CHECKING, WALLET],
        ),
        "abroad": ("spending", {"USD": Decimal("-11.50")}, [CARD]),
        "shares": ("move", {}, [BROKERAGE, RETIREMENT]),
        "buy": (
            *("trade", {"USD": Decimal(-300), "VTI": Decimal("0.8191")}),
            [CHECKING, BROKERAGE],
        ),
        "fee": ("spending", {"USD": Decimal("-1.05")}, [CHECKING, CARD]),
        "move": ("move", {}, [CHECKING, SAVINGS]),
        "refund": ("income", {"USD": Decimal("12.30")}, [CARD]),
        "pay": ("income", {"USD": Decimal("3000.50")}, [CHECKING]),
        "opening": ("other", {"USD": Decimal(1000)}, [CHECKING]),
    }
    categories = {i: sorted(t["categories"]) for i, t in everything.items()}
    assert {i: found for i, found in categories.items() if found != [FOOD]} == {
        "rent": [HOME],
        "split": [GROCERIES, HOME],
        "sorted": [GROCERIES, HOME],
        "tiny": [SALARY],
        "shares": [],
        "buy": [],
        "fee": [TAXES],
        "move": [],
        "refund": [HOME],
        "pay": [TAXES, SALARY],
        "opening": ["Equity:Start"],
    }
    reviews = {i: t["review"] for i, t in everything.items()}
    assert {i: mark for i, mark in reviews.items() if mark != "reviewed"} == {
        "rent": "to_review",
        "sorted": "to_review",
        "abroad": "to_review",
        "refund": "to_review",
        "twice": None,
    }
    assert [i for i, t in everything.items() if t["upcoming"]] == ["rent"]

    split = everything["split"]
    assert (split["date"], split["payee"]) == (day(-3), "Corner Shop")
    assert split["note"] == "milk and a lamp"
    assert parts(split) == [
        part(GROCERIES, "40.25", note="milk"),
        part(HOME, "9.75"),
        part(CHECKING, "-50"),  # left out in the books
    ]
    twice = everything["twice"]
    assert (twice["date"], twice["payee"]) == (day(-10), "Two lines in one")
    assert twice["note"] is None
    assert parts(twice) == [
        part(FOOD, "30"),
        part(CHECKING, "-10"),
        part(CHECKING, "-20"),
    ]
    assert parts(everything["sorted"]) == [part(HOME, "5"), part(GROCERIES, "-5")]
    assert parts(everything["buy"]) == [
        (BROKERAGE, "VTI", Decimal("0.8191"), ("USD", Decimal(300)), None),
        part(CHECKING, "-300"),
    ]
    assert parts(everything["abroad"]) == [
        (FOOD, "EUR", Decimal(10), ("USD", Decimal("11.50")), None),
        part(CARD, "-11.50"),
    ]
    assert parts(everything["tiny"]) == [
        part(WALLET, "0.123456789012345678", "ETH"),
        part(SALARY, "-0.123456789012345678", "ETH"),
    ]

    # Looking changes nothing.
    head, files = books.head(), books.files()
    app.get("/api/categories")
    app.transactions(q="corner")
    assert app.transactions() == page
    assert (books.head(), books.files()) == (head, files)


def test_every_digit_is_kept(app: App, books: Folder) -> None:
    long = "12345678901234.123456789012345678"  # more than a decimal has by default
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
{books.day(-3)} * Opening  ; id:opening
    {BROKERAGE}  {long} VTI
    Equity:Start

{books.day(-2)} * Move  ; id:move
    {RETIREMENT}  {long} VTI
    {BROKERAGE}  -{long} VTI

{books.day(-1)} * Stock split  ; id:split
    {RETIREMENT}  {long} VTI
    {RETIREMENT}  0.000000000000000001 VTI
    Equity:Start

{books.day()} * By weight  ; id:weight
    {FOOD}  8.123456 USD
    {CHECKING}
""",
    )

    weight, split, move, opening = app.transactions()["transactions"]

    assert (move["kind"], amounts(move["change"])) == ("move", {})
    assert parts(move) == [
        part(RETIREMENT, long, "VTI"),
        part(BROKERAGE, f"-{long}", "VTI"),
    ]
    assert amounts(opening["change"]) == {"VTI": Decimal(long)}
    assert parts(opening)[1] == part("Equity:Start", f"-{long}", "VTI")
    assert amounts(split["change"]) == {"VTI": Decimal(f"{long[:-1]}9")}
    # More than its asset is shown with.
    assert amounts(weight["change"]) == {"USD": Decimal("-8.123456")}
    assert parts(weight) == [part(FOOD, "8.123456"), part(CHECKING, "-8.123456")]


def test_books_without_transactions(app: App, books: Folder) -> None:
    books.fill(accounts=ASSETS)

    for page in (app.transactions(), app.transactions(q="corner shop")):
        assert (page["transactions"], page["next"]) == ([], None)
        assert (page["to_review"], page["to_review_found"]) == (0, 0)
        assert isinstance(page["to_review_version"], str)
    assert app.get("/api/categories") == {"categories": []}


def through_the_pages(
    app: App,
    limit: int | None,
    *,
    between: Callable[[int, str], None] = lambda number, last: None,
    **params: Any,
) -> list[list[str]]:
    """The ids on each page. `between` runs before "Show older", with the page's number
    and the last id on it."""
    pages: list[list[str]] = []
    params |= {"limit": limit} if limit else {}
    while True:
        page = app.transactions(**params)
        pages.append(ids(page))
        assert len(pages) < 200, "the pages never end"
        if page["next"] is None:
            return pages
        assert len(pages[-1]) == (limit or 100)
        between(len(pages), pages[-1][-1])
        params["before"] = page["next"]


def many(books: Folder, *, mark: str = "*") -> list[str]:
    """130 transactions, three a day, so that pages end in the middle of one. Every
    fifth only moves an amount between categories. Returns their ids, newest first."""
    books.fill(
        accounts=ACCOUNTS,
        entries="\n\n".join(
            f"{books.day(-60 + n // 3)} {mark} Shop {n}  ; id:e{n}\n"
            f"    {FOOD}  {n + 1} USD\n    {CHECKING if n % 5 else HOME}"
            for n in range(130)
        ),
    )
    return [f"e{n}" for n in reversed(range(130))]


def test_pages_have_every_transaction_once(app: App, books: Folder) -> None:
    expected = many(books)

    assert through_the_pages(app, None) == [expected[:100], expected[100:]]
    # 65 fits exactly twice, and leaves no empty page. With each size, some page ends
    # with one that touches no own account, and with 7 some also start with one.
    for limit in (7, 65):
        pages = through_the_pages(app, limit)
        assert len(pages) == (19 if limit == 7 else 2)
        assert [i for page in pages for i in page] == expected

    # A search has pages of its own: 9, 19, ... 129.
    pages = through_the_pages(app, 4, q="desc:9$")
    assert pages == [
        ["e129", "e119", "e109", "e99"],
        ["e89", "e79", "e69", "e59"],
        ["e49", "e39", "e29", "e19"],
        ["e9"],
    ]
    # By the category of those that touch no own account.
    pages = through_the_pages(app, 10, q="home")
    assert pages == [expected[4:50:5], expected[54:100:5], expected[104::5]]


def test_pages_while_transactions_are_added_and_reviewed(
    app: App, books: Folder
) -> None:
    expected = many(books, mark="!")
    dates = {i: books.day(-60 + int(i[1:]) // 3) for i in expected}

    def add(page: int, last: str) -> None:
        """One on the day where the page ended, and one today."""
        if page > 2:
            return
        for date in (dates[last], books.day()):
            body = {"date": date, "payee": "New", "amount": "-1"}
            body |= {"account": CHECKING, "category": FOOD}
            app.send("POST", "/api/transactions", body)

    # Each page ends with one that touches no own account.
    # Those above what's already shown don't move anything below it.
    pages = through_the_pages(app, 30, between=add)
    assert [i for page in pages for i in page] == expected

    def review(page: int, last: str) -> None:
        """The last one on the page is no longer in what the search finds."""
        if page <= 2:
            body = {"expected": app.text(last), "review": "reviewed"}
            app.send("PATCH", f"/api/transactions/{last}", body)

    pages = through_the_pages(app, 30, between=review, q="status:!")
    assert [i for page in pages for i in page] == expected
    assert app.transactions(q="status:!")["to_review"] == 128


# What the two parts of a transaction say: a day of their own, or the id of a transaction
# before it, after it or on the same day. hledger's reports about parts go by these.
APART = ["a", "b", "c", "d", "e", "f"]


def with_parts_apart(books: Folder) -> list[str]:
    """Returns the day of each transaction, which moves 1 USD, 2 USD and so on."""
    day = books.day
    comments = [
        ("", "id:f"),
        (f"date:{day(1)}", f"date:{day(-2)}"),
        ("id:d", ""),
        ("", "id:a"),
        ("id:d", "id:c"),
        ("", f"date:{day(-9)}, id:b"),
    ]
    days = [day(offset) for offset in (-6, -5, -4, -3, -3, -1)]
    entries = [
        f"{when} ! Shop {name}  ; id:{name}\n"
        f"    {FOOD}  {n} USD  ; {of_category}\n"
        f"    {CARD}  -{n} USD  ; {of_card}"
        for n, (name, when, (of_category, of_card)) in enumerate(
            zip(APART, days, comments, strict=True), start=1
        )
    ]
    books.fill(accounts=ACCOUNTS, entries="\n\n".join(entries))
    return days


def changes_only_its_own(transaction: dict[str, Any]) -> bool:
    amount = Decimal(-1 - APART.index(transaction["id"]))
    return amounts(transaction["change"]) == {"USD": amount} and (
        (transaction["kind"], len(transaction["postings"])) == ("spending", 2)
    )


def test_listing_parts_with_a_date_or_an_id(app: App, books: Folder) -> None:
    days = with_parts_apart(books)

    for params in ({}, {"q": "shop"}, {"q": "status:!"}):
        for limit in (1, 2, 4):
            pages = through_the_pages(app, limit, **params)
            assert [i for page in pages for i in page] == APART[::-1]
    for offset, expected in ((-5, ["b"]), (-2, []), (1, []), (-3, ["d", "e"])):
        q = f"date:{books.day(offset)}"
        assert sorted(ids(app.transactions(q=q))) == expected == books.ids(q)

    page = app.transactions()
    assert (page["to_review"], page["to_review_found"]) == (6, 6)
    listed = page["transactions"][::-1]
    assert [t["date"] for t in listed] == days
    assert not any(t["upcoming"] for t in listed)
    assert [t["id"] for t in listed if not changes_only_its_own(t)] == []


def test_changing_parts_with_a_date_or_an_id(app: App, books: Folder) -> None:
    with_parts_apart(books)

    for i in ("a", "b", "c", "d", "f"):
        body = {"expected": app.text(i), "category": HOME}
        answer = app.send("PATCH", f"/api/transactions/{i}", body)
        assert (answer["id"], answer["categories"]) == (i, [HOME])
        assert changes_only_its_own(answer), i
        assert answer == app.transaction(i)

    # Only the ones that were searched, and not those that their parts name.
    q = '"shop d"'
    app.review_all(q, app.transactions(q=q)["to_review_version"])
    assert ids(app.transactions(q="status:!")) == ["f", "e", "c", "b", "a"]


def start(books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
{books.day(-30)} * Start  ; id:start
    {CHECKING}  1,000 USD
    {WALLET}  0.5 BTC
    Equity:Start
""",
    )


def test_adding(app: App, books: Folder) -> None:
    start(books)
    day = books.day
    listed, files = {"start"}, books.files()

    def add(**body: Any) -> dict[str, Any]:
        """Adds one, as one change, and returns it as the list has it."""
        changes = app.changes()
        answer = app.send("POST", "/api/transactions", body, status=201)
        assert app.gained(changes) == 1
        everything = app.transactions()["transactions"]
        [added] = [t for t in everything if t["id"] not in listed]
        listed.add(added["id"])
        assert answer == added
        assert (added["date"], added["review"]) == (body["date"], "reviewed")
        result: dict[str, Any] = added
        return result

    lunch = add(
        date=day(-1),
        payee="Trader Joe's",
        note="for the week",
        amount="-12.34",
        account=CARD,
        category=GROCERIES,
    )
    assert (lunch["payee"], lunch["note"]) == ("Trader Joe's", "for the week")
    assert (lunch["kind"], lunch["upcoming"]) == ("spending", False)
    assert amounts(lunch["change"]) == {"USD": Decimal("-12.34")}
    assert sorted(parts(lunch)) == [part(GROCERIES, "12.34"), part(CARD, "-12.34")]

    # In a year that has no file yet.
    pay = add(
        date=day(-800), payee="ACME", amount="2000", account=CHECKING, category=SALARY
    )
    assert (pay["kind"], pay["note"]) == ("income", None)
    assert amounts(pay["change"]) == {"USD": Decimal(2000)}

    move = add(
        date=day(1),
        payee="Set aside",
        amount="250.5",
        account=CHECKING,
        to_account=SAVINGS,
    )
    assert (move["kind"], move["upcoming"]) == ("move", True)
    assert sorted(parts(move)) == [part(CHECKING, "-250.5"), part(SAVINGS, "250.5")]

    coffee = add(
        date=day(),
        payee="Coffee",
        amount="-0.00012345",
        asset="BTC",
        account=WALLET,
        category=FOOD,
    )
    assert (coffee["kind"], coffee["upcoming"]) == ("spending", False)
    assert amounts(coffee["change"]) == {"BTC": Decimal("-0.00012345")}

    # The sign says which way the money went, also for a category of expenses.
    refund = add(
        date=day(), payee="Shop", amount="3.34", account=CARD, category=GROCERIES
    )
    assert refund["kind"] == "income"
    assert sorted(parts(refund)) == [part(GROCERIES, "-3.34"), part(CARD, "3.34")]

    # hledger has the same, with the move still to come.
    assert books.balances() == {
        CHECKING: {"USD": Decimal(3000)},
        WALLET: {"BTC": Decimal("0.49987655")},
        CARD: {"USD": Decimal(-9)},
        FOOD: {"BTC": Decimal("0.00012345")},
        GROCERIES: {"USD": Decimal(9)},
        SALARY: {"USD": Decimal(-2000)},
        "Equity:Start": {"USD": Decimal(-1000), "BTC": Decimal("-0.5")},
    }

    for change in app.changes()[:5]:
        app.undo(change["id"])
    left = {name: text for name, text in books.files().items() if text.strip()}
    assert left == {name: text for name, text in files.items() if text.strip()}


def test_what_cannot_be_added(app: App, books: Folder) -> None:
    start(books)
    valid = {"date": books.day(), "payee": "Shop", "amount": "5", "account": CHECKING}

    def refused(body: dict[str, Any], status: int | None = 422) -> None:
        app.refused("POST", "/api/transactions", body, status=status)

    refused(valid)
    refused({**valid, "category": FOOD, "to_account": SAVINGS})
    refused({**valid, "to_account": SAVINGS, "amount": "-5"})
    for amount in ("", "abc", "1,5", "5 USD", "1e2", "0.0000000000000000001"):
        refused({**valid, "category": FOOD, "amount": amount})
    refused({**valid, "category": FOOD, "date": "2026-02-30"})
    refused({**valid, "category": "Expenses:Foood"}, None)
    refused({**valid, "category": FOOD, "account": "Assets:Chekcing"}, None)
    refused({**valid, "to_account": "Assets:Chekcing"}, None)


def test_text_that_means_something_to_hledger(app: App, books: Folder) -> None:
    """A payee arrives as it was typed or is refused, and never changes an amount."""
    start(books)
    body = {"date": books.day(), "amount": "-1", "account": CHECKING, "category": FOOD}
    before = {t["id"]: t for t in app.transactions()["transactions"]}

    for payee in (
        *("(US) Store", "! Urgent", "* Star", "Shop ; id:start", "Shop  ; x"),
        f"Shop\n    {CARD}  -100 USD",
        f"Shop\n\n{books.day()} More\n    {CARD}  -100 USD\n    {FOOD}",
    ):
        files = books.files()
        response = app.client.post("/api/transactions", json={**body, "payee": payee})
        assert response.status_code < 500, payee
        after = {t["id"]: t for t in app.transactions()["transactions"]}
        if response.is_success:
            [added] = [t for i, t in after.items() if i not in before]
            assert added["payee"] == payee
            assert amounts(added["change"]) == {"USD": Decimal(-1)}
        else:
            assert (after, books.files()) == (before, files)
        assert before.items() <= after.items()
        before = after
        assert books.balance(CARD) == {}
        books.check()


def test_exchanges_through_equity(app: App, books: Folder) -> None:
    """hledger leaves the two parts in equity out of reports about what something cost."""
    equity = "Equity:Conversion"
    pounds = f"{equity}:GBP"
    books.fill(
        accounts=f"{ACCOUNTS}commodity 1,000.00 GBP\naccount {equity}\naccount {pounds}\n",
        entries=f"""\
2024-11-04 With a cost
    {equity}  -50 EUR
    {equity}  59 USD
    {WALLET}  50 EUR @@ 59 USD
    {CHECKING}  -59 USD

2024-11-05 Lunch in Lisbon
    {FOOD}  10 EUR @@ 11.50 USD
    {CARD}

2024-11-06 Without a cost
    {WALLET}  50 EUR
    {equity}  -50 EUR
    {equity}  60 USD
    {CHECKING}  -60 USD

2024-11-07 Several
    {WALLET}  20 EUR
    {equity}  -20 EUR
    {equity}  24 USD
    {CHECKING}  -24 USD
    {FOOD}  3 EUR @@ 3.60 USD
    {CARD}  -3.60 USD
    {CHECKING}  -13 USD
    {pounds}  13 USD
    {pounds}  -10 GBP
    {WALLET}  10 GBP  ; for the trip

2024-11-08 Groceries
    {GROCERIES}  5 USD
    {CARD}
""",
    )

    listed = app.transactions()["transactions"]
    assert {t["payee"]: parts(t) for t in listed} == {
        "Groceries": [part(GROCERIES, "5"), part(CARD, "-5")],
        "Several": [
            part(WALLET, "20", "EUR"),
            part(equity, "-20", "EUR"),
            part(equity, "24"),
            part(CHECKING, "-24"),
            (FOOD, "EUR", Decimal(3), ("USD", Decimal("3.60")), None),
            part(CARD, "-3.60"),
            part(CHECKING, "-13"),
            part(pounds, "13"),
            part(pounds, "-10", "GBP"),
            part(WALLET, "10", "GBP", note="for the trip"),
        ],
        "Without a cost": [
            part(WALLET, "50", "EUR"),
            part(equity, "-50", "EUR"),
            part(equity, "60"),
            part(CHECKING, "-60"),
        ],
        "Lunch in Lisbon": [
            (FOOD, "EUR", Decimal(10), ("USD", Decimal("11.50")), None),
            part(CARD, "-11.50"),
        ],
        "With a cost": [
            part(equity, "-50", "EUR"),
            part(equity, "59"),
            (WALLET, "EUR", Decimal(50), ("USD", Decimal(59)), None),
            part(CHECKING, "-59"),
        ],
    }
    assert [amounts(t["change"]) for t in listed] == [
        {"USD": Decimal(-5)},
        {"EUR": Decimal(20), "GBP": Decimal(10), "USD": Decimal("-40.60")},
        {"EUR": Decimal(50), "USD": Decimal(-60)},
        {"USD": Decimal("-11.50")},
        {"EUR": Decimal(50), "USD": Decimal(-59)},
    ]
