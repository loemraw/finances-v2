"""The first sync of an account: every figure is what the bank says it is."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pytest

from ..driver import number
from .bank import (
    BROKERAGE,
    CARD,
    CHECKING,
    EARNED,
    OPENING,
    SAVINGS,
    SPENT,
    UNEXPLAINED,
    Bank,
    account,
    midnight,
    moved,
    seen,
    shares,
)

GOLD = "Liabilities:River Bank:Gold"
LOAN = "Liabilities:River Bank:Loan"


def openings(bank: Bank, account_id: str) -> list[tuple[str, Decimal]]:
    """The date and the amount of each opening balance in US dollars."""
    entries = bank.app.register(account_id, "USD", limit=1000)["entries"]
    texts = {(e["date"], number(e["change"])) for e in entries}
    others = {(s.date, s.changes.get(account_id)) for s in bank.listed()}
    return sorted(texts - others)


def test_checking_a_card_and_a_loan(bank: Bank) -> None:
    """In new books, without a main asset. One bank counts what's owed as positive."""
    day = bank.day
    bank.reports(
        account(
            "Checking",
            "2350.75",
            moved("a", day(-20), "2350.00", "Birch & Co", description="PAYROLL"),
            moved("b", day(-9), "-86.40", "Green Basket"),
            moved("c", day(-2), "-05.50", "Corner Coffee"),
        ),
        # A purchase is negative although the debt it adds to is positive.
        account("Card", "640.10", moved("d", day(-4), "-40.10", "Green Basket")),
        account("Loan", "18000.00", moved("e", day(-4), "350.00", "Payment")),
        # This one was paid twice, so the bank owes them.
        account("Gold", "25.00"),
        account("Savings", "5000.00", moved("f", day(-4), "1.00", "Interest")),
    )
    bank.connect()
    before = bank.app.changes()
    names = ("Checking", "Card", "Loan", "Gold")
    path = f"/api/connections/{bank.connection()['id']}/accounts"
    body = {"since": day(-30), "accounts": bank.choices(*names, Card=True, Gold=False)}
    bank.app.refused("POST", path, body, status=422)  # what the loan's means is open

    choices = bank.choices(*names, Card=True, Loan=True, Gold=False)
    answer = bank.add(choices, since=-30)

    assert bank.listed() == [
        seen(day(-20), "Birch & Co | PAYROLL", "2350", CHECKING, EARNED),
        seen(day(-9), "Green Basket", "-86.40", CHECKING, SPENT),
        seen(day(-4), "Green Basket", "-40.10", CARD, SPENT),
        seen(day(-2), "Corner Coffee", "-5.50", CHECKING, SPENT),
    ]
    books = bank.books.balances()
    assert books[CHECKING] == {"USD": Decimal("2350.75")}
    assert books[CARD] == {"USD": Decimal("-640.10")}
    assert books[LOAN] == {"USD": Decimal(-18000)}
    assert books[GOLD] == {"USD": Decimal(25)}
    assert bank.books.declared("tag:^owed$=^yes$") == [CARD, LOAN]
    assert bank.books.declared("tag:^owed$=^no$") == [GOLD]
    assert UNEXPLAINED not in books and SAVINGS not in books

    # 2350.75 is what's there after 2350.00 - 86.40 - 5.50.
    assert openings(bank, CHECKING) == [(day(-31), Decimal("92.65"))]
    assert openings(bank, CARD) == [(day(-31), Decimal(-600))]

    assert (answer["added"], answer["moves"], answer["balances"]) == (4, 0, 4)
    assert answer["connection"] == bank.connection()
    assert datetime.fromisoformat(answer["connection"]["synced"]).tzinfo is not None
    assert {a["name"]: a["account"] for a in bank.connection()["accounts"]} == {
        "Checking": CHECKING,
        "Card": CARD,
        "Loan": LOAN,
        "Gold": GOLD,
        "Savings": None,
    }
    found = bank.app.accounts()
    assert {
        name: (a["kind"], a["everyday"], a["bank"]) for name, a in found.items()
    } == {
        CHECKING: ("checking", True, "River Bank"),
        CARD: ("credit_card", True, "River Bank"),
        LOAN: ("loan", False, "River Bank"),
        GOLD: ("credit_card", True, "River Bank"),
    }
    for name, owed in ((CARD, "-640.10"), (LOAN, "-18000")):
        says = found[name]["bank_says"]
        assert number(says["balance"]["quantity"]) == Decimal(owed)
        assert says["differs"] is False

    # The accounts and what's in them are one change.
    assert bank.app.gained(before) == 1
    assert bank.app.changes()[0]["message"].startswith("Sync SimpleFIN: 4 new trans")

    # What's owed turns around in every sync, also once the bank owes them.
    bank.reports(
        account("Checking", "2350.75"),
        account("Card", "-20.00", moved("g", day(-1), "660.10", "Refund")),
        account("Loan", "17650.00"),
        account("Gold", "25.00"),
        account("Savings", "5000.00"),
    )
    assert bank.sync()["balances"] == 1  # the loan's
    assert bank.books.balance(CARD) == {"USD": Decimal(20)}
    assert bank.books.balance(LOAN) == {"USD": Decimal(-17650)}
    assert bank.app.account(CARD)["bank_says"]["differs"] is False


def test_a_brokerage_account(bank: Bank) -> None:
    day = bank.day
    bank.reports(
        account(
            "Checking",
            "400.00",
            moved("a", day(-6), "-500.00", "Transfer to Summit"),
        ),
        account(
            "Brokerage",
            "5840.75",
            moved("b", day(-5), "500.00", "Deposit"),
            moved("inside-1", day(-4), "-300.00", "Bought VTI"),
            moved("inside-2", day(-3), "12.25", "Dividend"),
            bank="Summit Investments",
            holdings=[
                shares("VTI", "10", "3000.00"),
                shares("VTI", "2.5", "750.00"),
                shares("BRK.B", "3", "1000.00"),
                shares("", "100", "1050.00", description="Target 2050 Fund"),
            ],
        ),
    )

    answer = bank.start("Checking", "Brokerage")

    # The cash is what's left of the balance: 5840.75 - 5800.00.
    assert bank.books.balance(BROKERAGE) == {
        "USD": Decimal("40.75"),
        "VTI": Decimal("12.5"),
        "BRK.B": Decimal(3),
        "Target 2050 Fund": Decimal(100),
    }
    assert bank.books.balance(CHECKING) == {"USD": Decimal(400)}
    prices = {asset: price for _, asset, price, unit in bank.books.prices()}
    assert (prices["VTI"], prices["Target 2050 Fund"]) == (300, Decimal("10.5"))
    assert abs(prices["BRK.B"] * 3 - 1000) < Decimal("0.01")
    value = bank.books.total(BROKERAGE, value_in="USD")["USD"]
    assert abs(value - Decimal("5840.75")) < Decimal("0.01")

    # What happens inside isn't listed, but what comes from an everyday account is.
    [move] = bank.listed()
    assert move.changes == {CHECKING: Decimal(-500), BROKERAGE: Decimal(500)}
    assert move.mark == "!"
    # Both got an opening balance, and it counts once that one also has shares and prices.
    assert (answer["moves"], answer["balances"]) == (1, 2)
    assert UNEXPLAINED not in bank.books.balances()
    for entry in bank.books.entries():
        touched = " ".join(posting["paccount"] for posting in entry["tpostings"])
        if BROKERAGE in touched and "Equity:" in touched:
            assert entry["tstatus"] != "Pending"

    says = bank.app.account(BROKERAGE)["bank_says"]
    assert number(says["balance"]["quantity"]) == Decimal("5840.75")
    assert says["differs"] is False


def test_nothing_is_missing_from_a_long_time(bank: Bank) -> None:
    """SimpleFIN leaves out what's over 90 days, so it takes several requests."""
    day = bank.day
    noon = 12 * 60 * 60
    every = [moved(f"m{n}", day(-n), "-1.00", f"Day {n:03}") for n in range(1, 104)]
    # Banks also give noon, and time zones reach from 12 hours behind to 14 ahead.
    for transaction in every[::2]:
        transaction["posted"] += noon
        transaction["transacted_at"] += noon
    bank.reports(account("Checking", "50.00", *every))

    answer = bank.start("Checking", since=-100)

    expected = {(day(-n), f"Day {n:03}") for n in range(1, 101)}
    listed = [(entry.date, entry.text) for entry in bank.listed()]
    assert set(listed) == expected and len(listed) == len(expected)
    assert answer["added"] == 100
    assert bank.books.balance(CHECKING) == {"USD": Decimal(50)}
    assert openings(bank, CHECKING) == [(day(-101), Decimal(150))]

    now = datetime.now(UTC).timestamp()
    spans = [
        float(query.get("end-date", now)) - float(query["start-date"])
        for query in bank.asked()
        if "start-date" in query and query.get("balances-only") != "1"
    ]
    assert len(spans) >= 3 and max(spans) <= 45 * 24 * 60 * 60 + 60
    assert bank.connection()["problem"] is None


def test_dates(bank: Bank) -> None:
    zone = ZoneInfo(bank.books.time_zone)
    start = midnight(bank.day(-6))
    hour = 60 * 60

    def in_the_servers_zone(at: int) -> str:
        return datetime.fromtimestamp(at, zone).date().isoformat()

    late, early = start + 23 * hour, start + 3 * hour
    cases: dict[str, tuple[dict[str, Any], str]] = {
        "At midnight": ({}, bank.day(-6)),
        "At noon": ({"transacted_at": start + 12 * hour}, bank.day(-6)),
        "Late": ({"transacted_at": late}, in_the_servers_zone(late)),
        "Early": ({"transacted_at": early}, in_the_servers_zone(early)),
        "Before it posted": (
            {"transacted_at": midnight(bank.day(-9))},
            bank.day(-9),
        ),
        # It happened before the first day, but posted after. So it isn't in the opening balance.
        "Before the start": ({"transacted_at": midnight(bank.day(-15))}, bank.day(-15)),
        "Happens later": ({"transacted_at": midnight(bank.day(4))}, bank.day(0)),
        "Posts later": (
            {"posted": midnight(bank.day(1)), "transacted_at": midnight(bank.day(1))},
            bank.day(0),
        ),
        "Posts today": (
            {"posted": midnight(bank.day(0)) + 12 * hour, "transacted_at": None},
            bank.day(0),
        ),
    }
    transactions = [
        moved(name, bank.day(-6), "-2.00", name, **more)
        for name, (more, _) in cases.items()
    ]
    del transactions[-1]["transacted_at"]
    # The other way round: it's in the opening balance already.
    transactions.append(moved("before", bank.day(-13), "-3.00", "Posted too early"))
    transactions[-1]["transacted_at"] = midnight(bank.day(-5))
    # Neither late nor early falls on the same day in UTC for every server.
    assert {in_the_servers_zone(at) for at in (late, early)} != {bank.day(-6)}
    bank.reports(account("Checking", "100.00", *transactions))

    bank.start("Checking", since=-12)

    assert {entry.text: entry.date for entry in bank.listed()} == {
        name: expected for name, (_, expected) in cases.items()
    }
    assert bank.books.balance(CHECKING) == {"USD": Decimal(100)}


ODD_ID = "Demo, Savings; 50%/a:b"


def test_texts_stay_texts(bank: Bank) -> None:
    day = bank.day(-3)
    nasty = "Bread; and | Butter\n    Assets:Injected  1000 USD\n\n2020-01-01 Fake  ; closed:x"
    bank.reports(
        account(
            "Checking",
            "10.00",
            moved(
                "1", day, "-7.00", nasty, description="Shop", memo="id:mine, x:y\nend"
            ),
            moved("2", day, "-8.00", "Café ☕ 日本", description=nasty),
            moved("3", day, "-9.00", "", description="Only a description"),
            {"id": "4", "posted": midnight(day), "amount": "-6", "description": "Bare"},
            id=ODD_ID,
        ),
    )

    bank.start("Checking")

    entries = {-e.changes[CHECKING]: e for e in bank.listed()}
    assert {amount: e.changes for amount, e in entries.items()} == {
        Decimal(n): {CHECKING: Decimal(-n), SPENT: Decimal(n)} for n in (6, 7, 8, 9)
    }
    for amount in (7, 8):
        text = entries[Decimal(amount)].text
        assert "Bread" in text and "Butter" in text and "Fake" in text
        assert text.count("|") == 1  # between the payee and the description
    assert entries[Decimal(7)].text.split("|")[1].strip() == "Shop"
    assert entries[Decimal(8)].text.split("|")[0].strip() == "Café ☕ 日本"
    assert entries[Decimal(9)].text == "Only a description"
    assert entries[Decimal(6)].text == "Bare"
    for raw in bank.raw():
        tags = dict(raw["ttags"])
        assert not tags.keys() & {"closed", "x"} and tags["id"] != "mine"

    # The odd id of the account hasn't changed what else its line says.
    found = bank.app.account(CHECKING)
    assert (found["kind"], found["bank"], found["closed"]) == (
        *("checking", "River Bank"),
        None,
    )
    assert bank.books.declared("tag:synced=^simplefin/") == [CHECKING]
    [listed] = bank.connection()["accounts"]
    assert listed["id"] == f"CON-river:{quote(ODD_ID, safe='')}"
    assert bank.sync()["added"] == 0


def test_nothing_to_review_about_zero(bank: Bank) -> None:
    """A bank lists such as a check of a card, which changes nothing."""
    day = bank.day(-3)
    zeros = [moved("1", day, "0.00", "Check"), moved("2", day, "-0.00", "Check again")]
    bank.reports(account("Checking", "0.01", *zeros, moved("3", day, "0.01", "Cent")))
    bank.start("Checking")

    marks = {entry.text: entry.mark for entry in bank.listed()}
    assert marks == {"Check": "*", "Check again": "*", "Cent": "!"}
    assert bank.sync()["added"] == 0


def test_pending_ones_wait(bank: Bank) -> None:
    waiting = moved("p", bank.day(-1), "-30.00", "Hotel", pending=True, posted=0)
    bank.reports(account("Checking", "100.00", waiting))
    bank.start("Checking")
    assert bank.listed() == []

    posted = moved("p2", bank.day(-1), "-31.50", "Hotel")
    bank.reports(account("Checking", "68.50", posted))
    bank.sync()
    assert bank.listed() == [seen(bank.day(-1), "Hotel", "-31.5", CHECKING, SPENT)]


def test_currencies(bank: Bank) -> None:
    miles = "https://www.example.com/flight-miles"
    bank.reports(
        account(
            "Checking",
            "120.00",
            moved("1", bank.day(-2), "-3.00", "Café"),
            currency="EUR",
        ),
        account("Savings", "52000", currency=miles),
    )
    bank.connect()
    assert bank.problems()["Checking"] is None
    path = f"/api/connections/{bank.connection()['id']}/accounts"
    body = {"since": bank.day(-30), "accounts": bank.choices("Checking", "Savings")}
    bank.app.refused("POST", path, body)

    # The other one can come in, in a currency that's new to the books.
    bank.add(bank.choices("Checking"), since=-30)
    assert bank.books.balance(CHECKING) == {"EUR": Decimal(120)}
    assert bank.books.balance(SPENT) == {"EUR": Decimal(3)}
    assert bank.books.balance(OPENING) == {"EUR": Decimal(-123)}


@pytest.mark.parametrize("what", ["bank", "account", "name", "unknown", "twice"])
def test_what_cant_be_added(bank: Bank, what: str) -> None:
    transactions = [moved("1", bank.day(-2), "-3.00", "Kiosk")]
    bank.reports(
        account("Checking", "10.00"),
        account("Savings", "20.00", *transactions),
        account("Card", "-30.00", *transactions),
    )
    bank.start("Checking")
    [checking, savings, card] = bank.choices("Checking", "Savings", "Card")
    refused: dict[str, tuple[list[dict[str, Any]], int | None]] = {
        # One of the bank's accounts, or one of the books', that's connected already.
        "bank": ([savings, checking | {"new": checking["new"] | {"name": "B"}}], 409),
        "account": ([savings, {"id": card["id"], "account": CHECKING}], 409),
        "name": ([savings, card | {"new": checking["new"]}], 409),
        "unknown": ([savings, {"id": card["id"], "account": "Assets:Nope"}], None),
        "twice": ([savings, savings | {"new": savings["new"] | {"name": "B"}}], None),
    }
    choices, status = refused[what]
    path = f"/api/connections/{bank.connection()['id']}/accounts"
    body = {"since": bank.day(-30), "accounts": choices}

    bank.app.refused("POST", path, body, status=status)

    # Nothing of it is there, also not the one that was fine.
    connected = {a["name"]: a["account"] for a in bank.connection()["accounts"]}
    assert connected == {"Checking": CHECKING, "Savings": None, "Card": None}
