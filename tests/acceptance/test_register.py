"""What happened in an account, and deleting an entry."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .driver import ASSETS, App, Folder, held, number, total

CHECKING = "Assets:Ally Bank:Checking"
CHECKING_BELOW = f"{CHECKING}:Envelope"
CHECKING_TOO = "Assets:Ally Bank:Checking 2"
ACCOUNTS = f"""\
{ASSETS}
account {CHECKING}  ; kind:checking, bank:Ally Bank, everyday:
account {CHECKING_BELOW}
account {CHECKING_TOO}  ; kind:checking, bank:Ally Bank, everyday:
account Expenses:Food
account Equity:Start
"""


def rows(page: dict[str, Any]) -> list[tuple[str, str, Decimal, Decimal]]:
    return [
        (e["date"], e["description"], number(e["change"]), number(e["balance"]))
        for e in page["entries"]
    ]


def test_changes_and_balances_newest_first(app: App, books: Folder) -> None:
    day = books.day
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
{day(-9)} Start
    {CHECKING}  1,000 USD
    {CHECKING}  3 VTI
    {CHECKING_TOO}  7 USD
    Equity:Start

{day(-400)} Earliest, though not first in the file
    {CHECKING}  -20.50 USD
    Equity:Start

{day(-5)} Bakery  ; id:bakery
    Expenses:Food  4.25 USD
    {CHECKING}

{day(-5)} Refund from the bakery
    Expenses:Food  -1.25 USD
    {CHECKING}

{day(-4)} Set aside
    {CHECKING_BELOW}  100 USD
    {CHECKING}

{day(-3)} Two lines in one
    Expenses:Food  30 USD
    {CHECKING}  -10 USD
    {CHECKING}  -20 USD

{day(-2)} Sold a share
    {CHECKING}  -1 VTI @@ 295 USD
    {CHECKING}  295 USD

{day(-2)} Somewhere else
    {CHECKING_TOO}  -1 USD
    Equity:Start

{day(1)} Not yet
    Expenses:Food  1 USD
    {CHECKING}
""",
    )

    page = app.register(CHECKING, "USD")

    assert rows(page) == [
        (day(-2), "Sold a share", Decimal(295), Decimal("1141.50")),
        (day(-3), "Two lines in one", Decimal(-30), Decimal("846.50")),
        (day(-4), "Set aside", Decimal(-100), Decimal("876.50")),
        (day(-5), "Refund from the bakery", Decimal("1.25"), Decimal("976.50")),
        (day(-5), "Bakery", Decimal("-4.25"), Decimal("975.25")),
        (day(-9), "Start", Decimal(1000), Decimal("979.50")),
        (
            *(day(-400), "Earliest, though not first in the file"),
            *(Decimal("-20.50"), Decimal("-20.50")),
        ),
    ]
    assert page["next"] is None
    assert {e["is_update"] for e in page["entries"]} == {False}
    assert page["entries"][4]["id"] == "bakery"
    assert books.balance(CHECKING)["USD"] == Decimal("1141.50")
    assert held(app.account(CHECKING))["USD"] == Decimal("1141.50")

    # One asset at a time.
    assert rows(app.register(CHECKING, "VTI")) == [
        (day(-2), "Sold a share", Decimal(-1), Decimal(2)),
        (day(-9), "Start", Decimal(3), Decimal(3)),
    ]
    assert rows(app.register(CHECKING_BELOW, "USD")) == [
        (day(-4), "Set aside", Decimal(100), Decimal(100)),
    ]


def test_the_same_quantity_recorded_again_is_listed_again(
    app: App, books: Folder
) -> None:
    books.fill(accounts=ACCOUNTS)
    days = [books.day(-5), books.day(-3), books.day(-3), books.day()]
    for day in days:
        app.update(CHECKING, asset="USD", quantity="250.75", date=day)

    entries = app.register(CHECKING, "USD")["entries"]

    amount = Decimal("250.75")
    assert [
        (e["date"], number(e["change"]), number(e["balance"])) for e in entries
    ] == [
        (days[3], 0, amount),
        (days[2], 0, amount),
        (days[1], 0, amount),
        (days[0], amount, amount),
    ]
    assert all(entry["is_update"] for entry in entries)
    assert len({entry["id"] for entry in entries}) == len(entries)
    assert app.register(CHECKING, "VTI")["entries"] == []


def test_balances_of_an_account_with_another_one_below_it(
    app: App, books: Folder
) -> None:
    """Each history is about its own account, as in the list."""
    broker, ira = "Assets:Broker", "Assets:Broker:IRA"
    day = books.day
    books.fill(
        accounts=f"{ASSETS}account {broker}\naccount {ira}\naccount Equity:Start\n",
        entries=f"""\
{day(-9)} First
    {broker}  100 USD
    Equity:Start

{day(-7)} Only below
    {ira}  40 USD
    Equity:Start

{day(-5)} Between the two
    {broker}  -5 USD
    {ira}

{day(-3)} Only above
    {broker}  20 USD
    Equity:Start

{day(-1)} Below again
    {ira}  7 USD
    Equity:Start
""",
    )

    own = {
        broker: [
            (day(-3), "Only above", Decimal(20), Decimal(115)),
            (day(-5), "Between the two", Decimal(-5), Decimal(95)),
            (day(-9), "First", Decimal(100), Decimal(100)),
        ],
        ira: [
            (day(-1), "Below again", Decimal(7), Decimal(52)),
            (day(-5), "Between the two", Decimal(5), Decimal(45)),
            (day(-7), "Only below", Decimal(40), Decimal(40)),
        ],
    }
    for account_id, expected in own.items():
        assert held(app.account(account_id)) == {"USD": expected[0][3]}
        assert rows(app.register(account_id, "USD")) == expected


def test_a_posting_with_its_own_date_counts_from_that_day(
    app: App, books: Folder
) -> None:
    day = books.day
    books.fill(
        accounts=ACCOUNTS,
        entries=f"""\
{day(-9)} Start
    {CHECKING}  100 USD
    Equity:Start

{day(-2)} Cleared later
    {CHECKING}  -30 USD  ; date:{day(5)}
    {CHECKING_TOO}  30 USD

{day(-1)} Partly later
    {CHECKING}  -1 USD
    {CHECKING}  -10 USD  ; date:{day(5)}
    Expenses:Food
""",
    )

    assert held(app.account(CHECKING)) == books.balance(CHECKING)
    assert held(app.account(CHECKING)) == {"USD": Decimal(99)}
    assert rows(app.register(CHECKING, "USD")) == [
        (day(-1), "Partly later", Decimal(-1), Decimal(99)),
        (day(-9), "Start", Decimal(100), Decimal(100)),
    ]
    # The other side of it counts already.
    assert rows(app.register(CHECKING_TOO, "USD")) == [
        (day(-2), "Cleared later", Decimal(30), Decimal(30)),
    ]


def test_an_asset_that_another_name_contains(app: App, books: Folder) -> None:
    """Symbols are names, not patterns to search for."""
    books.fill(
        accounts=ACCOUNTS + 'commodity 1. "BRK.B"\ncommodity 1. BRKXB\n'
        "commodity 1. VTIX\n",
        entries="\n\n".join(
            f"{books.day(-n)} Buy\n    {CHECKING}  {n} {symbol}\n    Equity:Start"
            for n, symbol in enumerate(['"BRK.B"', "BRKXB", "VTI", "VTIX"], start=1)
        ),
    )

    for n, symbol in enumerate(["BRK.B", "BRKXB", "VTI", "VTIX"], start=1):
        expected = [(books.day(-n), "Buy", Decimal(n), Decimal(n))]
        assert rows(app.register(CHECKING, symbol)) == expected


def test_paging(app: App, books: Folder) -> None:
    # Three a day, so that pages also end in the middle of a day.
    amounts = [n * n - 1000 for n in range(1, 131)]
    dates = [books.day(-60 + n // 3) for n in range(130)]
    books.fill(
        accounts=ACCOUNTS,
        entries="\n\n".join(
            f"{day} Entry {n}  ; id:e{n}\n    {CHECKING}  {amount} USD\n    Equity:Start"
            for n, (day, amount) in enumerate(zip(dates, amounts, strict=True))
        ),
    )
    expected = [
        (day, f"Entry {n}", Decimal(amounts[n]), Decimal(sum(amounts[: n + 1])))
        for n, day in enumerate(dates)
    ][::-1]

    first = app.register(CHECKING, "USD")
    assert rows(first) == expected[:100]
    second = app.register(CHECKING, "USD", before=first["next"])
    assert rows(second) == expected[100:]
    assert second["next"] is None

    for size in (7, 65):  # 65 fits exactly twice, and leaves no empty page
        found, before = [], None
        for _ in range(130 // size + 1):
            page = app.register(
                CHECKING,
                "USD",
                limit=size,
                **({"before": before} if before else {}),
            )
            assert 1 <= len(page["entries"]) <= size
            found += rows(page)
            before = page["next"]
            if before is None:
                break
        assert before is None
        assert found == expected


def test_deleting_an_update_goes_back_to_what_was_there(
    app: App, books: Folder
) -> None:
    books.fill(
        accounts=ACCOUNTS,
        entries=f"{books.day(-9)} Start\n    {CHECKING}  100 USD\n    Equity:Start",
    )
    app.update(CHECKING, asset="USD", quantity="250")
    [update, first] = app.register(CHECKING, "USD")["entries"]
    assert (update["is_update"], first["is_update"]) == (True, False)
    entry = app.get(f"/api/entries/{update['id']}")
    before = app.changes()

    path = f"/api/entries/{update['id']}"
    app.delete(update["id"], expected=entry["text"])

    assert held(app.account(CHECKING)) == {"USD": Decimal(100)}
    assert books.balance(CHECKING) == {"USD": Decimal(100)}
    assert rows(app.register(CHECKING, "USD")) == [
        (books.day(-9), "Start", Decimal(100), Decimal(100))
    ]
    assert app.gained(before) == 1
    assert app.client.get(path).status_code == 404
    app.refused("DELETE", path, {"expected": entry["text"]}, status=404)

    app.undo(app.changes()[0]["id"])
    assert app.get(path)["text"] == entry["text"]
    assert held(app.account(CHECKING)) == {"USD": Decimal(250)}


def test_deleting_what_changed_since_it_was_opened_is_refused(
    app: App, books: Folder
) -> None:
    text = (
        f"{books.day(-3)}   Bakery  ; id:bakery, with odd   spacing\n"
        f"    Expenses:Food      4.25 USD  ; bread\n    {CHECKING}"
    )
    before = f"{books.day(-9)} Start\n    {CHECKING}  100 USD\n    Equity:Start"
    after = f"{books.day(-2)} Later\n    {CHECKING}  1 USD\n    Equity:Start"
    books.fill(accounts=ACCOUNTS, entries=f"{before}\n\n{text}\n\n{after}")
    entry = app.get("/api/entries/bakery")
    assert (entry["id"], entry["text"]) == ("bakery", text)
    file = f"transactions/{books.day(-3)[:4]}.journal"
    assert entry["file"] == file
    lines = books.text(file).splitlines()
    assert lines[entry["line"] - 1] == text.splitlines()[0]

    # Another device, or the person's own editor.
    books.edit(file, "4.25 USD", "5.25 USD")

    path = "/api/entries/bakery"
    app.refused("DELETE", path, {"expected": text}, status=409)
    app.refused("DELETE", path, {})
    assert total(app.account(CHECKING)) == (Decimal("95.75"), [])

    current = app.get(path)["text"]
    assert current == text.replace("4.25", "5.25")
    app.delete("bakery", expected=current)
    assert total(app.account(CHECKING)) == (Decimal(101), [])
    assert [e["tdescription"] for e in books.entries()] == ["Start", "Later"]
    left = "".join(t for f, t in books.files().items() if f.startswith("transactions/"))
    assert "Bakery" not in left
