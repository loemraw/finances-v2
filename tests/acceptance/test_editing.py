"""Changing the category, the review mark or the text of a transaction."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .driver import ASSETS, App, Folder

CHECKING = "Assets:Ally Bank:Checking"
SAVINGS = "Assets:Ally Bank:Savings"
CARD = "Liabilities:Chase:Card"
FOOD = "Expenses:Food"
GROCERIES = "Expenses:Food:Groceries"
FOODSTUFF = "Expenses:Foodstuff"
FUN = "Expenses:Fun"
FUN_HOUSE = "Expenses:Fun House"
SALARY = "Income:Salary"
SNACKS = "Expenses:Food:Snacks"

# Not in the order of their names.
ACCOUNTS = f"""\
{ASSETS}commodity 1,000.00 EUR

account {CHECKING}  ; kind:checking, bank:Ally Bank, everyday:
account {SAVINGS}  ; kind:savings, bank:Ally Bank, everyday:
account {CARD}  ; kind:credit_card, bank:Chase, everyday:
account {SALARY}
account {GROCERIES}
account {FUN_HOUSE}
account {FOODSTUFF}
account {FUN}
account {FOOD}
account Equity:Start
"""


def category(app: App, entry_id: str, name: str) -> None:
    body = {"expected": app.text(entry_id), "category": name}
    app.send("PATCH", f"/api/transactions/{entry_id}", body)


def used(app: App) -> dict[str, int]:
    listed = app.get("/api/categories")["categories"]
    names = [c["id"] for c in listed]
    assert names == sorted(set(names))
    return {c["id"]: c["used"] for c in listed}


def test_only_the_category_and_the_mark_change(app: App, books: Folder) -> None:
    def text(day: int, rest: str) -> str:
        return f"{books.day(day)}{rest}"

    # What each one is, what is asked, and what it is after that.
    odd = f"""\
   !  (12)  {FOOD}   Café | for  {FOOD}  ; id:odd, trip:{FOOD}
    ; {FOOD} is right
    *  {FOOD}         12.50 USD  ; {FOOD}, shared:sam
      ;   {FOOD}  1 USD
    {CARD}   ; {FOOD}, no amount  """
    odd_after = f"""\
   *  (12)  {FOOD}   Café | for  {FOOD}  ; id:odd, trip:{FOOD}
    ; {FOOD} is right
    *  {FUN_HOUSE}         12.50 USD  ; {FOOD}, shared:sam
      ;   {FOOD}  1 USD
    {CARD}   ; {FOOD}, no amount  """
    twice = f"""\
 * Two lines  ; id:twice
    {CARD}  -10 USD
\t{CARD}\t\t-20.00 USD ; again
  {GROCERIES}  ; left out"""
    abroad = f"""\
 ! Trattoria  ; id:abroad
    {CARD}  -11.50 USD = -84 USD
    {FOOD}  10 EUR @@ 11.50 USD  ;lunch"""
    cases: tuple[tuple[str, int, str, dict[str, str], str], ...] = (
        ("odd", -9, odd, {"category": FUN_HOUSE, "review": "reviewed"}, odd_after),
        # To one that the old name contains, and the other way round.
        ("twice", -8, twice, {"category": FOOD}, twice.replace(GROCERIES, FOOD)),
        # The mark stays when it isn't asked for.
        (
            "abroad",
            -8,
            abroad,
            {"category": GROCERIES},
            abroad.replace(FOOD, GROCERIES),
        ),
        # Only the mark, next to other text that has one.
        (
            *("mark", -8, f" ! Yahoo! * 2 ; id:mark\n    {FUN}  1 USD\n    {CARD}"),
            {"review": "reviewed"},
            f" * Yahoo! * 2 ; id:mark\n    {FUN}  1 USD\n    {CARD}",
        ),
        (
            *("none", -7, f" (A1) Yahoo!  ; id:none\n    {FUN}  1 USD\n    {CARD}"),
            {"review": "reviewed"},
            f" * (A1) Yahoo!  ; id:none\n    {FUN}  1 USD\n    {CARD}",
        ),
        (
            *("back", -7, f" * Shop  ; id:back\n    {FUN}  1 USD\n    {CARD}"),
            {"review": "to_review"},
            f" ! Shop  ; id:back\n    {FUN}  1 USD\n    {CARD}",
        ),
        # A part outside own accounts that isn't a category yet.
        (
            *(
                "gift",
                -7,
                f" * Gift  ; id:gift\n    {SAVINGS}  5 USD\n    Equity:Start",
            ),
            {"category": SALARY},
            f" * Gift  ; id:gift\n    {SAVINGS}  5 USD\n    {SALARY}",
        ),
    )
    twins = [
        f"{text(-8, twice).replace('id:twice', f'id:twin{n}')}\n\n" for n in (1, 2)
    ]
    blocks = [text(day, before) for _, day, before, _, _ in cases]
    books.fill(
        accounts=ACCOUNTS,
        entries=twins[0] + "\n\n".join(blocks) + "\n\n" + twins[1],
    )
    app.get("/api/history")
    files, answers = books.files(), {}

    for entry_id, day, before, asked, after in cases:
        entry, changes = app.text(entry_id), app.changes()
        assert entry == text(day, before)

        body = {"expected": entry, **asked}
        answers[entry_id] = app.send("PATCH", f"/api/transactions/{entry_id}", body)

        name = f"transactions/{books.day(day)[:4]}.journal"
        assert files[name].count(entry) == 1
        files[name] = files[name].replace(entry, text(day, after))
        assert books.text(name) == files[name], entry_id
        assert books.files() == files
        assert app.gained(changes) == 1

    # hledger books them there, and each answer said so.
    listed = {t["id"]: t for t in app.transactions()["transactions"]}
    for entry_id, _, _, asked, after in cases:
        now = listed[entry_id]
        assert now == answers[entry_id]
        mark = "to_review" if after.lstrip().startswith("!") else "reviewed"
        assert now["review"] == mark
        if "category" in asked:
            assert now["categories"] == [asked["category"]]

    # Undoing one leaves the others.
    app.undo(app.changes()[len(cases) - 1]["id"])
    assert app.text("odd") == text(-9, odd)
    assert app.text("twice") == text(-8, twice.replace(GROCERIES, FOOD))


def test_changes_that_are_refused(app: App, books: Folder) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
{books.day(-5)} * Split  ; id:split
    {FOOD}  1 USD
    {FUN}  2 USD
    {CARD}

{books.day(-5)} * Same category twice  ; id:same
    {FOOD}  1 USD
    {FOOD}  2 USD
    {CARD}

{books.day(-5)} * Move  ; id:move
    {SAVINGS}  1 USD
    {CHECKING}

{books.day(-5)} * Shop  ; id:shop
    {FOOD}  1 USD
    {CARD}
""",
    )

    def refused(entry_id: str, body: dict[str, Any], status: int | None = 422) -> None:
        body = {"expected": app.text(entry_id), **body}
        path = f"/api/transactions/{entry_id}"
        app.refused("PATCH", path, body, status=status)

    for entry_id in ("split", "same"):
        refused(entry_id, {"category": FUN_HOUSE})
        refused(entry_id, {"new_category": SNACKS})
    refused("move", {"category": FUN}, None)
    for name in ("Expenses:Foood", "Expenses:Fo", SAVINGS):
        refused("shop", {"category": name})
    for name in ("Assets:New", "Equity:New", "Expenses", "Expensesx:New", "New"):
        refused("shop", {"new_category": name})
    for name in ("Expenses:A  5 USD", "Expenses:A\n    Assets:B", "Expenses:A ; b"):
        refused("shop", {"new_category": name}, None)
    refused("shop", {"review": "maybe"})

    # Another device, or the person's own editor, was first.
    old = app.text("shop")
    category(app, "shop", FUN)
    path = "/api/transactions/shop"
    for body in ({"category": GROCERIES}, {"review": "to_review"}):
        app.refused("PATCH", path, {"expected": old, **body}, status=409)
    app.refused("PATCH", path, {"category": GROCERIES})
    assert app.transaction("shop")["categories"] == [FUN]
    missing = {"expected": old, "category": FUN}
    app.refused("PATCH", "/api/transactions/nothing", missing, status=404)

    # A split can still be marked.
    body = {"expected": app.text("split"), "review": "to_review"}
    app.send("PATCH", "/api/transactions/split", body)
    assert app.text("split") == body["expected"].replace("* Split", "! Split")


def test_undoing_the_first_use_of_a_new_category(app: App, books: Folder) -> None:
    shops = "\n\n".join(
        f"{books.day(-n)} ! Shop {n}  ; id:s{n}\n    {FOOD}  {n} USD\n    {CARD}"
        for n in (1, 2, 3)
    )
    books.fill(accounts=ACCOUNTS, entries=shops)
    unused = dict.fromkeys((GROCERIES, FOODSTUFF, FUN, FUN_HOUSE, SALARY), 0)
    assert {k: v for k, v in used(app).items() if k != FOOD} == unused
    changes, files = app.changes(), books.files()

    body = {"expected": app.text("s1"), "new_category": SNACKS, "review": "reviewed"}
    app.send("PATCH", "/api/transactions/s1", body)
    first = app.changes()[0]["id"]
    assert app.gained(changes) == 1
    assert SNACKS in books.declared()
    assert app.transaction("s1")["categories"] == [SNACKS]
    assert used(app)[SNACKS] == 1
    second_use = app.text("s2")
    category(app, "s2", SNACKS)
    category(app, "s3", FUN_HOUSE)
    later = [change["id"] for change in app.changes()[:2]]
    assert {k: v for k, v in used(app).items() if k != FOOD} == {
        **unused,
        SNACKS: 2,
        FUN_HOUSE: 1,
    }

    app.undo(first)

    # The later use keeps the category, and only the first one is back to what it was.
    assert app.text("s1") == body["expected"]
    assert app.transaction("s1")["review"] == "to_review"
    assert app.text("s2") == second_use.replace(FOOD, SNACKS)
    assert used(app)[SNACKS] == 1
    amounts = {FOOD: 1, SNACKS: 2, FUN_HOUSE: 3}
    balances = books.balances("^Expenses:")
    assert balances == {name: {"USD": Decimal(n)} for name, n in amounts.items()}

    # From the last change back, nothing of it is left.
    app.undo(app.changes()[0]["id"])
    for change in later:
        app.undo(change)
    app.undo(first)
    assert books.files() == files


def test_marking_all_as_reviewed(app: App, books: Folder) -> None:
    # More than fit on a page, between others that stay as they are.
    joe, other = "Trader Joe's ! 3", "Trader Vic's ! 3"
    payees = [f"! {joe}", f"! {other}"] * 105 + [joe, f"* {joe}", f"! {other}"]
    books.fill(
        accounts=ACCOUNTS,
        entries="\n\n".join(
            f"{books.day(-(n // 4))} {payee}  ; id:e{n}, ! me\n"
            f"    {FOOD}   {n + 1} USD  ; ! 1\n    {CARD}"
            for n, payee in enumerate(payees)
        ),
    )
    files = books.files()
    q = "trader joe's status:!"
    # What the button counts: neither what fits on the page nor what was found.
    for search, found in ((q, 105), ("trader joe's", 107)):
        first = app.transactions(q=search)
        rest = app.transactions(q=search, before=first["next"])
        sizes = [len(page["transactions"]) for page in (first, rest)]
        assert sizes == [100, found - 100]
        for page in (first, rest):
            assert (page["to_review_found"], page["to_review"]) == (105, 211)
    path = "/api/transactions/review"

    app.refused("POST", path, {"q": q, "count": 104}, status=409)
    app.refused("POST", path, {"q": q, "count": 106}, status=409)
    app.refused("POST", path, {"q": "amt:lots", "count": 105}, status=422)

    # Without the mark in the search, those that aren't to review don't count.
    for search in (q, "trader joe's"):
        changes = app.changes()
        app.review_all(search, 105)
        assert app.gained(changes) == 1
        after = {
            name: "\n".join(
                f"{line[:10]} * {line[13:]}"
                if joe in line and line[10:13] == " ! "
                else line
                for line in text.split("\n")
            )
            for name, text in files.items()
        }
        assert books.files() == after
        assert app.transactions(q=q)["transactions"] == []
        everything = app.transactions()
        assert (everything["to_review"], everything["to_review_found"]) == (106, 106)
        app.undo(app.changes()[0]["id"])
        assert books.files() == files

    # One that arrived after the page was opened isn't marked unseen.
    books.append(
        f"transactions/{books.day()[:4]}.journal",
        f"\n{books.day()} ! Trader Joe's  ; id:new\n    {FOOD}  1 USD\n    {CARD}\n",
    )
    app.refused("POST", path, {"q": q, "count": 105}, status=409)
    app.review_all("", 212)
    assert app.transactions()["to_review"] == 0


def test_replacing_the_text(app: App, books: Folder) -> None:
    def shop(day: int, amount: str, entry_id: str) -> str:
        return (
            f"{books.day(day)} * Shop  ; id:{entry_id}, trip:lisbon\n"
            f"    {FOOD}   {amount} USD\n    {CARD}"
        )

    old = shop(-5, "10", "shop")
    entries = [shop(-5, "10", "before"), old, shop(-5, "10", "after")]
    books.fill(accounts=ACCOUNTS, entries="\n\n".join(entries))
    path, files, changes = "/api/entries/shop", books.files(), app.changes()
    assert app.text("shop") == old

    def refused(text: str) -> str:
        return app.refused("PUT", path, {"expected": old, "text": text}, status=422)

    # hledger says what is wrong with it.
    head = f"{books.day(-5)} * Shop  ; id:shop\n"
    assert "Foood" in refused(old.replace(FOOD, "Expenses:Foood"))
    assert "-9" in refused(f"{head}    {FOOD}  10 USD\n    {CARD}  -9 USD")
    for text in (
        *("", "Shop", old.replace("USD", "USDX"), f"{old}\n\n{shop(-4, '1', 'x')}"),
        *("include accounts.journal", old.replace("id:shop", "id:other")),
    ):
        refused(text)

    # A split, with a comment, and without the id. The app keeps it.
    new = (
        f"{books.day(-6)} ! Shop | twice\n    ; ask Sam\n"
        f"    {FOOD}      4 USD\n    {FUN}  6.5 USD  ; toy\n    {CARD}"
    )
    answer = app.send("PUT", path, {"expected": old, "text": new})

    assert app.gained(changes) == 1
    assert answer == app.get(path)
    text = answer["text"]
    assert "id:shop" in text and "lisbon" not in text
    for line in new.splitlines()[1:]:
        assert line in text.splitlines()
    name = f"transactions/{books.day(-5)[:4]}.journal"
    assert books.files() == {**files, name: files[name].replace(old, text)}
    shown = app.transaction("shop")
    assert (shown["date"], shown["payee"]) == (books.day(-6), "Shop")
    assert (shown["note"], shown["review"]) == ("twice", "to_review")
    assert sorted(shown["categories"]) == [FOOD, FUN]
    assert books.balances("^Expenses:") == {
        FOOD: {"USD": Decimal(24)},
        FUN: {"USD": Decimal("6.5")},
    }

    # Someone who still sees the old text can't put theirs over it.
    mine = {"expected": old, "text": old.replace("10 USD", "11 USD")}
    app.refused("PUT", path, mine, status=409)
    app.refused("PUT", path, {"text": mine["text"]})
    app.refused("PUT", "/api/entries/nothing", mine, status=404)

    app.undo(app.changes()[0]["id"])
    assert books.files() == files
