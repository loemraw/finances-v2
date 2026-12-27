"""What the editor for hledger text asks: reading a text, new categories, payees, other halves."""

from __future__ import annotations

import csv
import json
import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from io import StringIO
from pathlib import Path
from random import Random
from typing import Any

import httpx
import pytest

from .driver import ASSETS, Amounts, App, Folder, number

CHECKING = "Assets:Ally Bank:Checking"
SAVINGS = "Assets:Ally Bank:Savings"
BROKERAGE = "Assets:Vanguard:Brokerage"
WALLET = "Assets:Wallet"
CARD = "Liabilities:Chase:Card"
FOOD = "Expenses:Food"
GROCERIES = "Expenses:Food:Groceries"
FUN = "Expenses:Fun"
PETS = "Expenses:Food:Pets"
SALARY = "Income:Salary"
GAINS = "Income:Gains"
TIPS = "Income:Tips"
START = "Equity:Start"
ACCOUNTS = f"""\
{ASSETS.replace("VTI  ; ", "VTI  ; lots:, ")}commodity 1,000.00 EUR

account {CHECKING}  ; kind:checking, bank:Ally Bank, everyday:
account {SAVINGS}  ; kind:savings, bank:Ally Bank, everyday:
account {BROKERAGE}  ; kind:investments, bank:Vanguard
account {WALLET}
account {CARD}  ; kind:credit_card, bank:Chase, everyday:
account {FOOD}
account {GROCERIES}
account {FUN}
account {SALARY}
account {GAINS}
account {START}
"""

Row = tuple[str, str, Decimal]
Part = tuple[int, str, Amounts, bool, bool]  # line, account, amounts, is_rest, is_new


def answer_to(app: App, text: str, entry_id: str | None = None) -> httpx.Response:
    """What the app says about a text, after checking that it wrote nothing for it."""
    before = app.books.files(), app.books.head()
    body = {"text": text} | ({"id": entry_id} if entry_id else {})
    response = app.client.post("/api/entries/read", json=body)
    assert (app.books.files(), app.books.head()) == before
    assert response.status_code < 500, response.text
    return response


def read(app: App, text: str, entry_id: str | None = None) -> dict[str, Any]:
    response = answer_to(app, text, entry_id)
    assert response.status_code == 200, f"{text}\n{response.text}"
    reading: dict[str, Any] = response.json()
    assert bool(reading["parts"]) is (reading["problem"] is None), reading
    lines = text.split("\n")
    for part in reading["parts"]:
        assert part["account"] in lines[part["line"] - 1], part
    if reading["problem"]:
        message, line = reading["problem"]["message"], reading["problem"]["line"]
        assert message and "/" not in message, "it names a file"
        assert line is None or 1 <= line <= len(lines)
    return reading


def parts(reading: dict[str, Any]) -> list[Part]:
    assert reading["problem"] is None, reading["problem"]
    return [
        (
            part["line"],
            part["account"],
            {a["asset"]: number(a["quantity"]) for a in part["amounts"]},
            part["is_rest"],
            part["is_new"],
        )
        for part in reading["parts"]
    ]


def rows(reading: dict[str, Any]) -> list[Row]:
    return [
        (part["account"], amount["asset"], number(amount["quantity"]))
        for part in reading["parts"]
        for amount in part["amounts"]
    ]


def rows_in_the_books(app: App, entry_id: str) -> list[Row]:
    """The same of a transaction that's saved, from the app and from hledger itself."""
    listed = [
        (p["account"], p["amount"]["asset"], number(p["amount"]["quantity"]))
        for p in app.transaction(entry_id)["postings"]
    ]
    # Its CSV has every decimal, and its JSON only ten.
    query = f"tag:^id$=^{entry_id}$"
    printed = app.books.hledger("print", "-x", "-O", "csv", query)
    of_hledger = [
        (
            row["account"].strip("()[]"),
            row["commodity"],
            Decimal(row["amount"].replace(",", "")),
        )
        for row in csv.DictReader(StringIO(printed))
    ]
    assert listed == of_hledger
    return listed


def save(app: App, entry_id: str, text: str, **more: Any) -> None:
    body = {"expected": app.text(entry_id), "text": text, **more}
    app.send("PUT", f"/api/entries/{entry_id}", body)


def not_saved(app: App, entry_id: str, text: str, **more: Any) -> None:
    body = {"expected": app.text(entry_id), "text": text, **more}
    status = 422 if more else None
    app.refused("PUT", f"/api/entries/{entry_id}", body, status=status)


def shop(entry_id: str, day: str = "2024-05-02", amount: str = "1") -> str:
    return f"{day} Shop  ; id:{entry_id}\n    {FOOD}  {amount} USD\n    {CARD}"


# --- Reading ---------------------------------------------------------------------------------


def test_what_a_text_says(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS)
    app.changes()

    def usd(quantity: str) -> Amounts:
        return {"USD": Decimal(quantity)}

    fine: dict[str, tuple[str, str | None, list[Part]]] = {
        "the rest, below comments": (
            f"""\
2024-05-02 ! (12) Whole Foods | for the week  ; trip:Lisbon
    ; {GROCERIES} is right
    {GROCERIES}  62.10 USD  ; shared:Sam
    ; and more
    {CARD}
""",
            "to_review",
            [
                (3, GROCERIES, usd("62.10"), False, False),
                (5, CARD, usd("-62.10"), True, False),
            ],
        ),
        "a cost and many decimals": (
            f"""\
2024-05-02 * Bitcoin
    {WALLET}  0.123456789012 BTC @@ 1,234.50 USD
    {CHECKING}""",
            "reviewed",
            [
                (2, WALLET, {"BTC": Decimal("0.123456789012")}, False, False),
                (3, CHECKING, usd("-1234.50"), True, False),
            ],
        ),
        "a rest of two assets": (
            f"2024-05-02 Trip\n    {FOOD}  5 USD\n    {FUN}  7 EUR\n    {WALLET}",
            None,
            [
                (2, FOOD, usd("5"), False, False),
                (3, FUN, {"EUR": Decimal(7)}, False, False),
                (4, WALLET, {"USD": Decimal(-5), "EUR": Decimal(-7)}, True, False),
            ],
        ),
        "a name that isn't there": (
            f"2024-05-02 Cat food\n    {PETS}  5 USD\n    Assets:Ch",
            None,
            [
                (2, PETS, usd("5"), False, True),
                (3, "Assets:Ch", usd("-5"), True, True),
            ],
        ),
        # hledger reads the amount as a part of the name, and doesn't mind.
        "one space instead of two": (
            f"2024-05-02 Shop\n    {FOOD} 5 USD\n    {CARD}  -5 USD",
            None,
            [
                (2, f"{FOOD} 5 USD", usd("5"), True, True),
                (3, CARD, usd("-5"), False, False),
            ],
        ),
    }
    for name, (text, review, expected) in fine.items():
        reading = read(app, text)
        assert parts(reading) == expected, name
        assert reading["review"] == review, name

    wrong = {
        "two left out": f"2024-05-02 Shop\n    {FOOD}\n    {CARD}",
        "one space, twice": f"2024-05-02 Shop\n    {FOOD} 5 USD\n    {CARD} -5 USD",
        "unbalanced": f"2024-05-02 Shop\n    {FOOD}  5 USD\n    {CARD}  -4 USD",
        "a bad date": f"2024-13-02 Shop\n    {FOOD}  5 USD\n    {CARD}",
        "a bad amount": f"2024-05-02 Shop\n    {FOOD}  5..5 USD\n    {CARD}",
    }
    problems = {name: read(app, text)["problem"] for name, text in wrong.items()}
    said = {name: problem["message"] for name, problem in problems.items()}
    # Each is a sentence or two about what was typed, and not what hledger prints.
    for name, message in said.items():
        assert "\n" not in message and " | " not in message, name
        assert len(message) < 200 and message[-1] in ".?", name
    for typed in ("two spaces", FOOD, "5 USD"):
        assert typed in said["one space, twice"]
    assert "1 USD" in said["unbalanced"]
    assert "2024-13-02" in said["a bad date"]
    assert "5..5" in said["a bad amount"]
    assert problems["a bad date"]["line"] == 1
    assert problems["a bad amount"]["line"] == 2


def test_what_depends_on_the_other_transactions(app: App, books: Folder) -> None:
    lunch = f"2024-05-02 Lunch  ; id:lunch\n    {WALLET}  = 80 USD\n    {FOOD}"
    sold = f"""\
2024-06-03 Sold  ; id:sold
    {BROKERAGE}  -12 VTI @ 250 USD
    {CHECKING}  3,000 USD
    {GAINS}"""
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
2024-05-01 Cash  ; id:cash
    {WALLET}  100 USD
    {START}

{lunch}

2024-05-02 Later that day  ; id:later
    {WALLET}  -30 USD
    {FUN}

2024-06-01 Ten shares  ; id:ten
    {BROKERAGE}  10 VTI {{200 USD}}
    {CHECKING}

2024-06-02 And ten  ; id:more
    {BROKERAGE}  10 VTI {{220 USD}}
    {CHECKING}

{sold}
""",
    )
    app.changes()

    def saved_as_read(entry_id: str, text: str) -> list[Row]:
        found = rows(read(app, text, entry_id))
        without = text.replace(f"  ; id:{entry_id}", "")
        assert without != text and rows(read(app, without, entry_id)) == found
        if text != app.text(entry_id):
            save(app, entry_id, text)
        assert rows_in_the_books(app, entry_id) == found
        return found

    # Of the 100 in the wallet, some were left after lunch. Only the food is a rest.
    assert [part["is_rest"] for part in read(app, lunch, "lunch")["parts"]] == [0, 1]
    assert saved_as_read("lunch", lunch)[0] == (WALLET, "USD", -20)
    less = lunch.replace("80", "64.50")
    assert saved_as_read("lunch", less)[0] == (WALLET, "USD", Decimal("-35.50"))
    # Shares bought for 200 go first, then those for 220.
    assert saved_as_read("sold", sold)[-1] == (GAINS, "USD", -560)
    fewer = sold.replace("-12 VTI", "-8 VTI").replace("3,000", "2,000")
    assert saved_as_read("sold", fewer)[-1] == (GAINS, "USD", -400)

    # A balance that it doesn't come to, and more shares than there are.
    for entry_id, text in (
        ("later", app.text("later").replace("-30 USD", "-30 USD = 99 USD")),
        ("sold", sold.replace("-12 VTI", "-21 VTI").replace("3,000", "5,250")),
    ):
        assert read(app, text, entry_id)["problem"], text
        not_saved(app, entry_id, text)
    right = app.text("later").replace("-30 USD", "-30 USD = 34.50 USD")
    assert saved_as_read("later", right)[0] == (WALLET, "USD", -30)


def test_a_rest_of_nothing(app: App, books: Folder) -> None:
    """What the others leave is zero, in more than one asset."""
    books.fill(accounts=ACCOUNTS, entries=shop("shop"))
    app.changes()
    for assets in (["USD"], ["BTC", "USD"], ["BTC", "EUR", "USD"]):
        lines = [
            f"    {account}  {sign}5 {asset}"
            for asset in assets
            for account, sign in ((WALLET, "-"), (SAVINGS, ""))
        ]
        text = "\n".join(["2024-05-02 Shop  ; id:shop", *lines, f"    {FOOD}"])
        reading = read(app, text, "shop")
        *others, (_, account, amounts, is_rest, _) = parts(reading)
        assert len(others) == len(lines)
        assert (account, is_rest) == (FOOD, True)
        assert not any(amounts.values()), amounts
        save(app, "shop", text)
        saved = [row for row in rows_in_the_books(app, "shop") if row[2]]
        assert saved == [row for row in rows(reading) if row[2]]


def made_up(random: Random, entry_id: str) -> tuple[str, str | None, list[int], bool]:
    """A text, its review, the lines of its parts, and whether it's one that can be saved."""

    def written(quantity: Decimal) -> str:
        return f"{quantity:,f}" if random.random() < 0.3 else f"{quantity:f}"

    def quantity() -> Decimal:
        places = random.choice((0, 1, 2, 2, 2, 3, 8, 12))
        found = Decimal(random.randint(1, 10 ** (places + 4))).scaleb(-places)
        return -found if random.random() < 0.2 else found

    mark, review = random.choice(
        ((" !", "to_review"), (" *", "reviewed"), ("", None)),
    )
    code = random.choice(("", " (A 12)", " ()"))
    payee = random.choice(("Café", "A & B's #5", "3 ! Brothers *", "50% off", "Ünal"))
    note = random.choice(("", " | for the week", " | a | b"))
    tags = random.choice(("", ", trip:Lisbon 2024", f", {FOOD}  5 USD"))
    day = f"2024-{random.randint(1, 12):02}-{random.randint(1, 28):02}"
    lines = [f"{day}{mark}{code} {payee}{note}  ; id:{entry_id}{tags}"]
    at: list[int] = []

    def put(account: str, amount: str = "") -> None:
        if random.random() < 0.2:
            lines.append(f"    ; {FOOD}  1 USD, or not")
        gap = random.choice(("  ", "    ", "\t\t"))
        comment = random.choice(("", "", "  ; = 5 USD", " ;note:x"))
        own_mark = random.choice(("", "", "", "! ", "* "))
        indent = random.choice(("    ", "  ", "\t"))
        amount = f"{gap}{amount}" if amount else ""
        comment = comment if amount or comment.startswith("  ") else ""
        lines.append(f"{indent}{own_mark}{account}{amount}{comment}")
        at.append(len(lines))

    owed: dict[str, Decimal] = {}
    for _ in range(random.randint(1, 4)):
        account = random.choice((FOOD, GROCERIES, FUN, SAVINGS, WALLET))
        amount, asset = quantity(), random.choice(("USD", "USD", "USD", "EUR", "BTC"))
        text, paid = f"{written(amount)} {asset}", amount
        if asset != "USD" and random.random() < 0.6:
            price = abs(quantity())
            each = random.random() < 0.5
            text += f" {'@' if each else '@@'} {written(price)} USD"
            paid = amount * price if each else price.copy_sign(amount)
            asset = "USD"
        owed[asset] = owed.get(asset, Decimal(0)) + paid
        put(account, text)
    if random.random() < 0.2:
        put(f"({SAVINGS})", f"{written(quantity())} USD")
    if random.random() < 0.2:
        amount = quantity()
        put(f"[{SAVINGS}]", f"{written(amount)} USD")
        put(f"[{WALLET}]", f"{written(-amount)} USD")

    kind = random.choice(("rest", "rest", "written", "written", "wrong"))
    if kind == "rest":
        put(CARD)
    else:
        if kind == "wrong":
            owed["USD"] = owed.get("USD", Decimal(0)) + 1
        for asset, total in owed.items():
            put(CARD, f"{written(-total)} {asset}")
    if kind == "wrong" and random.random() < 0.3:
        lines[0] = lines[0].replace(day, "2024-02-30")
    return "\n".join(lines), review, at, kind != "wrong"


def test_what_is_read_is_what_is_saved(app: App, books: Folder) -> None:
    random = Random(2)
    ids = [f"e{n}" for n in range(12)]
    texts = [made_up(random, entry_id) for entry_id in ids]
    can_be_saved = "\n".join(text for text, _, _, is_right in texts if is_right)
    for kind in (
        *(" ! ", " * ", "(A 12)", " | ", "trip:", ";note:x", "or not", "\t"),
        *(" @ ", " @@ ", f"({SAVINGS})", f"[{SAVINGS}]", " EUR", " BTC", ","),
        *(f"{CARD}\n", f"{CARD}  "),  # a rest, and one that's written
    ):
        assert kind in can_be_saved, f"{kind!r} isn't among them: take another seed"
    assert re.search(r"\.\d{12} ", can_be_saved)
    books.fill(accounts=ACCOUNTS, entries="\n\n".join(map(shop, ids)))
    app.changes()

    refused = 0
    for entry_id, (text, review, lines, is_right) in zip(ids, texts, strict=True):
        reading = read(app, text, entry_id)
        assert (reading["problem"] is None) is is_right, f"{text}\n{reading}"
        if not is_right:
            not_saved(app, entry_id, text)
            refused += 1
            continue
        save(app, entry_id, text)
        assert rows(reading) == rows_in_the_books(app, entry_id), text
        assert [part["line"] for part in reading["parts"]] == lines, text
        assert reading["review"] == app.transaction(entry_id)["review"] == review, text
    assert 2 <= refused <= 4


def test_only_one_transaction_is_read(app: App, books: Folder, tmp_path: Path) -> None:
    books.fill(accounts=ACCOUNTS, entries=shop("shop"))
    app.changes()
    elsewhere = tmp_path / "hidden-name.txt"
    elsewhere.write_text(
        "2024-01-01 hidden-payee\n    hidden-account  7177 USD\n    x\n"
    )
    good = shop("shop")
    assert parts(read(app, good, "shop")) == parts(read(app, good))

    refused = [
        f"include {elsewhere}",
        f"!include {elsewhere}",
        f"  include {elsewhere}",
        f"include timedot:{elsewhere}",
        "include accounts.journal",
        "include *.journal",
        f"{good}\n\ninclude {elsewhere}",
        f"{good}\ninclude {elsewhere}",
        f"{good}\r\ninclude {elsewhere}",
        f"include {elsewhere}\n\n{good}",
        f"{good}\n\n{shop('other')}",
        f"{good}\n{shop('other')}",
        f"account {PETS}\n\n{good}",
        f"{good}\n\nP 2024-01-01 VTI 1 USD",
        "commodity 1. XYZ",
        f"alias {FOOD}={FUN}\n{good}",
        f"apply account Assets\n\n{good}",
        f"comment\n{good}",
        f"~ monthly\n    {FOOD}  5 USD\n    {CARD}",
        f"= {FOOD}\n    ({FUN})  1",
        "; only a comment",
        "Shop",
        "",
        "  \n\n",
    ]
    for text in refused:
        for entry_id in (None, "shop"):
            response = answer_to(app, text, entry_id)
            said = response.text.replace(json.dumps(str(elsewhere))[1:-1], "")
            assert "hidden" not in said and "7177" not in said, said
            assert str(books.path) not in said, said
            assert SAVINGS not in said, said
            assert response.status_code == 422, f"{text}\n{said}"
        not_saved(app, "shop", text)

    # A file that's there and one that isn't get the same answer.
    here, gone = (answer_to(app, f"include {name}") for name in (elsewhere, "/no/such"))
    unnamed = [
        response.text.replace(name, "…")
        for response, name in ((here, str(elsewhere)), (gone, "/no/such"))
    ]
    assert unnamed[0] == unnamed[1]


def test_reading_while_something_is_saved(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS, entries=f"{shop('a')}\n\n{shop('b')}")
    changes = app.changes()

    def ask(n: int) -> httpx.Response:
        body = {"text": shop("b", amount=str(n)), "id": "b"}
        return app.client.post("/api/entries/read", json=body)

    with ThreadPoolExecutor(4) as pool:
        answers = pool.map(ask, range(1, 31))
        for n in range(2, 8):
            save(app, "a", shop("a", amount=str(n)))
        found = list(answers)

    for n, response in enumerate(found, start=1):
        assert response.status_code == 200, response.text
        assert rows(response.json()) == [(FOOD, "USD", n), (CARD, "USD", -n)]
    assert app.gained(changes) == 6
    assert (app.text("a"), app.text("b")) == (shop("a", amount="7"), shop("b"))


# --- New categories and payees ---------------------------------------------------------------


def test_a_new_category_comes_with_the_change(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS, entries=f"{shop('a')}\n\n{shop('b')}")
    changes, files = app.changes(), books.files()
    text = f"{shop('a')}\n    {PETS}  5 USD\n    {TIPS}  -2 USD"

    assert [p["is_new"] for p in read(app, text, "a")["parts"]] == [0, 0, 1, 1]
    not_saved(app, "a", text)
    not_saved(app, "a", text, new_categories=[PETS])
    save(app, "a", text, new_categories=[PETS, TIPS])

    assert app.gained(changes) == 1
    assert {PETS, TIPS} <= set(books.declared())
    assert app.text("a") == text
    assert not any(p["is_new"] for p in read(app, text, "a")["parts"])
    app.undo(app.changes()[0]["id"])
    assert books.files() == files


def test_a_new_category_that_is_refused(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS, entries=shop("a"))
    text = shop("a")

    not_saved(app, "a", text.replace("Shop", "Store"), new_categories=[PETS])
    below = text.replace(FOOD, PETS)
    not_saved(app, "a", below, new_categories=[PETS, "Expenses:Food:Birds"])
    not_saved(app, "a", below, new_categories=["Expenses:Food:Pet"])
    for name in ("Assets:New", "Liabilities:New", "Equity:New", "Expensesx:New", "New"):
        not_saved(app, "a", text.replace(FOOD, name), new_categories=[name])
    for name in (f"{PETS}\naccount Assets:New", f"{PETS}  ; everyday:", f"{PETS}\n"):
        not_saved(app, "a", below, new_categories=[name])
    save(app, "a", below, new_categories=[PETS])


def test_payees(app: App, books: Folder) -> None:
    books.fill(accounts=ACCOUNTS)
    assert app.get("/api/payees") == {"payees": []}

    names = ["Bo", "Café", "Aldi", "Aldi | for the week", "! Café", "* Aldi", "Aldi 2"]
    entries = [shop(f"e{n}").replace("Shop", name) for n, name in enumerate(names)]
    books.fill(accounts=ACCOUNTS, entries="\n\n".join(entries))

    payees = app.get("/api/payees")["payees"]
    assert [p["name"] for p in payees[:2]] == ["Aldi", "Café"]
    used = {p["name"]: p["used"] for p in payees}
    assert len(payees) == len(used)
    assert used == {"Aldi": 3, "Café": 2, "Bo": 1, "Aldi 2": 1}


# --- The other half of a move ----------------------------------------------------------------


def entry(entry_id: str, day: str, *lines: str) -> str:
    """Named like its id, and with a category for the rest."""
    return "\n    ".join((f"{day} {entry_id}  ; id:{entry_id}", *lines))


def halves(app: App, entry_id: str) -> list[str]:
    found = app.get(f"/api/transactions/{entry_id}/halves")["transactions"]
    listed = {t["id"]: t for t in app.transactions()["transactions"]}
    assert all(half == listed[half["id"]] for half in found)
    return [half["id"] for half in found]


def test_what_could_be_the_other_half(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries="\n\n".join(
            [
                entry("paid", "2024-06-15", f"{CHECKING}  -200 USD", FUN),
                entry("one", "2024-06-16", f"{CARD}  200 USD", FOOD),
                entry("two", "2024-06-13", f"{SAVINGS}  200.00 USD", SALARY),
                entry("three", "2024-06-18", SALARY, f"{CARD}  200 USD"),
                entry("seven", "2024-06-22", f"{BROKERAGE}  200 USD", SALARY),
                entry("eight", "2024-06-07", f"{CARD}  200 USD", SALARY),
                entry("nine", "2024-06-24", f"{CARD}  200 USD", SALARY),
                # None of these is one, although they're from the same day.
                entry("same account", "2024-06-15", f"{CHECKING}  200 USD", SALARY),
                entry("same way", "2024-06-15", f"{CARD}  -200 USD", FUN),
                entry("a cent more", "2024-06-15", f"{CARD}  200.01 USD", SALARY),
                entry("euros", "2024-06-15", f"{CARD}  200 EUR", SALARY),
                entry("a move", "2024-06-15", f"{CARD}  200 USD", SAVINGS),
                entry(
                    "split", "2024-06-15", f"{CARD}  200 USD", f"{FOOD}  -50 USD", FUN
                ),
                entry("equity", "2024-06-15", f"{CARD}  200 USD", START),
                # And with ten days as the most.
                entry("rent", "2024-09-15", f"{CHECKING}  -300 USD", FUN),
                entry("ten", "2024-09-25", f"{CARD}  300 USD", SALARY),
                entry("eleven", "2024-09-04", f"{CARD}  300 USD", SALARY),
            ]
        ),
    )
    assert halves(app, "paid") == ["one", "two", "three", "seven", "eight"]
    assert halves(app, "rent") == ["ten"]
    assert halves(app, "ten") == ["rent"]
    assert halves(app, "eleven") == []
    assert halves(app, "nine") == ["paid"]
    for entry_id in ("a move", "split", "equity"):
        assert halves(app, entry_id) == [], entry_id
    missing = app.client.get("/api/transactions/nothing/halves")
    assert missing.status_code == 404


def join(app: App, one: str, other: str) -> dict[str, Any]:
    body = {
        "expected": app.text(one),
        "other": other,
        "other_expected": app.text(other),
    }
    move: dict[str, Any] = app.send("POST", f"/api/transactions/{one}/join", body)
    assert move["kind"] == "move"
    assert move == app.transaction(move["id"])
    return move


@pytest.fixture
def two_by_hand(app: App, books: Folder) -> list[str]:
    books.fill(
        accounts=ACCOUNTS,
        entries="\n\n".join(
            [
                entry("paid", "2024-06-15", f"{CHECKING}  -200 USD  ; slowly", FUN),
                entry("arrived", "2024-06-17", f"{CARD}  200 USD", "; at last", FOOD),
                entry("more", "2024-06-17", f"{CARD}  201 USD", FOOD),
                entry("late", "2024-06-26", f"{CARD}  200 USD", FOOD),
                entry("again", "2024-06-15", f"{CHECKING}  200 USD", FUN),
                entry("a move", "2024-06-15", f"{CARD}  200 USD", SAVINGS),
                entry(
                    "split", "2024-06-15", f"{CARD}  200 USD", f"{FOOD}  -50 USD", FUN
                ),
            ]
        ),
    )
    return ["paid", "arrived"]


def test_joining_two_by_hand(app: App, books: Folder, two_by_hand: list[str]) -> None:
    changes, files, balances = app.changes(), books.files(), books.balances("type:AL")

    for one, other in (two_by_hand, reversed(two_by_hand)):
        move = join(app, one, other)

        assert move["id"] in two_by_hand
        assert sorted(move["accounts"]) == sorted([CHECKING, CARD])
        assert "slowly" in move["text"] and "at last" in move["text"]
        assert len(app.transactions()["transactions"]) == 6
        assert books.balances("type:AL") == balances
        assert app.gained(changes) == 1

        # No bank says what the two were, so there's only undo.
        assert app.get(f"/api/entries/{move['id']}")["recognized_move"] is False
        app.refused("POST", f"/api/transactions/{move['id']}/apart", {})
        app.undo(app.changes()[0]["id"])
        assert books.files() == files
        changes = app.changes()


def test_two_that_cannot_be_joined(app: App, two_by_hand: list[str]) -> None:
    def refused(one: str, other: str, status: int | None, **old: str) -> None:
        body = {
            "expected": app.text(one),
            "other": other,
            "other_expected": app.text(other) if other != "nothing" else "",
        }
        path = f"/api/transactions/{one}/join"
        app.refused("POST", path, body | old, status=status)

    paid, arrived = two_by_hand
    for other in ("more", "late", "again", "a move", "split", paid):
        refused(paid, other, 422)
        refused(other, paid, 422)
    refused(paid, "nothing", None)

    # Someone changed one of them after the question was asked, even if only the comment.
    for changed in two_by_hand:
        old = app.text(changed)
        save(app, changed, old.replace("  ; id:", "  ; new, id:"))
        refused(
            paid,
            arrived,
            409,
            **{"expected" if changed == paid else "other_expected": old},
        )
        refused(
            arrived,
            paid,
            409,
            **{"expected" if changed == arrived else "other_expected": old},
        )
    join(app, paid, arrived)
