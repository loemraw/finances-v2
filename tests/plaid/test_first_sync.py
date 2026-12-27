"""What comes in from a bank: every figure, the way round it counts, and nothing incomplete."""

from __future__ import annotations

import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx
import pytest

from .banks import (
    BROKERAGE,
    CARD,
    CHECKING,
    MORTGAGE,
    PLATYPUS,
    SAVINGS,
    STILL_COMING,
    TARTAN,
    WAIT,
    Banks,
    account,
    in_order,
    is_out,
    left,
    new,
    opening,
)

HOLDINGS = "/investments/holdings/get"


def day_before(banks: Banks) -> str:
    """The one before the first that most of these bring in."""
    return banks.day(-31)


def test_every_kind_of_account(banks: Banks) -> None:
    day = banks.day
    ids = banks.plaid.ids(day(-30), day(0), 0)
    banks.plaid.tell(
        "transactions",
        change={
            ids["Late Kiosk"]: {
                "merchant_name": "Kiosk",
                "original_description": "KIOSK 0042",
            },
            ids["To the other app"]: {"authorized_date": None},
            ids["Thanks"]: {"pending": True},
        },
    )
    before = banks.app.changes()
    choices = banks.chosen(
        PLATYPUS, new("Checking", "Savings", "Card", "Mortgage", "Brokerage")
    )
    for choice in choices:
        choice["owed"] = False  # which Plaid always says itself
    path = f"/api/connections/{banks.at(PLATYPUS)['id']}/accounts"
    body = {"since": day(-30), "accounts": choices}
    answer = banks.app.send("POST", path, body)

    accounts = {"Checking": CHECKING, "Savings": SAVINGS, "Card": CARD}
    expected = banks.expected(accounts, 0)
    texts = {entry.text for entry in expected}
    assert "Shoes" in {text.partition(" | ")[2] or text for text in texts}
    halves = [e for e in expected if e.text.endswith(("To savings", "From checking"))]
    assert len(halves) == 2
    listed = [entry for entry in banks.listed() if "→" not in entry.text]
    kiosk = [entry for entry in listed if entry.text == "Kiosk | KIOSK 0042"]
    [move] = [entry for entry in banks.listed() if "→" in entry.text]
    waiting = [e for e in expected if e.text.endswith("Thanks")]
    kiosk_was = [e for e in expected if e.text.endswith("Late Kiosk")]
    gone = [*halves, *waiting, *kiosk_was]
    assert [e for e in listed if e not in kiosk] == in_order(
        e for e in expected if e not in gone
    )
    assert [entry.changes[CHECKING] for entry in kiosk] == [Decimal("-9.99")]
    assert (move.date, move.changes) == (
        day(-6),
        {CHECKING: Decimal(-200), SAVINGS: Decimal(200)},
    )
    assert (answer["added"], answer["moves"], answer["balances"]) == (10, 1, 5)

    books = banks.books.balances()
    assert books[CHECKING] == {"USD": Decimal("1000.10")}
    assert books[SAVINGS] == {"USD": Decimal("5000.01")}
    assert books[CARD] == {"USD": Decimal("-300.25")}
    assert books[MORTGAGE] == {"USD": Decimal("-250000.50")}
    # Cash is what's left: 5000.13 - 1200.25 - 12.3456 * 104.9967, which is 1296.2472…
    assert books[BROKERAGE] == {
        "VTI": Decimal("12.3456"),
        "SPAXX": Decimal("1200.25"),
        "USD": Decimal("2503.63"),
    }
    prices = {(asset, price) for _, asset, price, _ in banks.books.prices()}
    assert ("VTI", Decimal("104.9967")) in prices
    # Before the first day: 1000.10 - 2350 + 86.40 + 2 * 5.50 + 1200 + 200 + 75 + 33 + 9.99
    assert opening(banks, CHECKING) == (day(-31), Decimal("265.49"))
    assert opening(banks, CARD) == (day(-31), Decimal("-275.15"))

    assert banks.app.gained(before) == 1
    message = banks.app.changes()[0]["message"]
    assert message.startswith(f"Sync {PLATYPUS}: 10 new transactions, 1 move")
    heard = banks.plaid.ask("/item/get", 0)["status"]["transactions"]
    moment = datetime.fromisoformat(heard["last_successful_update"])
    here = moment.astimezone(ZoneInfo(banks.books.time_zone)).date().isoformat()
    for account_id in (CHECKING, SAVINGS, CARD):
        says = banks.app.account(account_id)["bank_says"]
        assert (says["date"], says["differs"]) == (here, False)

    # What was pending comes in once it isn't any more.
    banks.plaid.works()
    assert banks.sync_at(PLATYPUS)["added"] == 1
    assert banks.sync_at(PLATYPUS)["added"] == 0


@pytest.mark.parametrize("banks", [{WAIT: "1"}], indirect=True, ids=[""])
@pytest.mark.parametrize("why", ["PRODUCT_NOT_READY", "ADDITIONAL_CONSENT_REQUIRED"])
def test_holdings_that_cant_be_read(banks: Banks, why: str) -> None:
    """They aren't counted as cash. That account stays out, and the others come in."""
    ids = banks.plaid.ids(banks.day(-30), banks.day(0), 0)
    banks.plaid.tell("transactions", leave_out=[ids["Late Kiosk"]])
    kind = "INVALID_INPUT" if why == "ADDITIONAL_CONSENT_REQUIRED" else "ITEM_ERROR"
    banks.plaid.fails(why, type=kind, path=HOLDINGS)
    answer = banks.bring_in(PLATYPUS, new("Checking", "Savings", "Brokerage"))
    problems = {a["name"]: a["problem"] for a in answer["connection"]["accounts"]}
    assert problems["Brokerage"]["message"]
    assert [name for name, problem in problems.items() if problem] == ["Brokerage"]
    assert answer["connection"]["problem"] is None
    is_out(banks, "Brokerage")
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}
    assert banks.books.balance(SAVINGS) == {"USD": Decimal("5000.01")}
    before = banks.listed()

    banks.plaid.fails("")
    banks.bring_in(PLATYPUS, new("Brokerage"))
    assert banks.books.balance(BROKERAGE)["VTI"] == Decimal("12.3456")
    assert banks.books.balance(BROKERAGE)["USD"] == Decimal("2503.63")
    assert not any(a["problem"] for a in banks.at(PLATYPUS)["accounts"])
    assert len(banks.listed()) == len(before)

    # If it happens later, what the account has stays, and the others still sync.
    held = banks.books.balance(BROKERAGE)
    banks.plaid.works()
    banks.plaid.fails(why, type=kind, path=HOLDINGS)
    answer = banks.sync_at(PLATYPUS)
    assert (answer["added"], answer["connection"]["problem"]) == (1, None)
    problems = {a["name"]: a["problem"] for a in answer["connection"]["accounts"]}
    assert problems["Brokerage"]["message"]
    assert [name for name, problem in problems.items() if problem] == ["Brokerage"]
    assert banks.books.balance(BROKERAGE) == held


def test_a_bank_of_the_sandbox(new_app: Banks) -> None:
    """All that its usual test bank has, against what it answers itself."""
    banks = new_app
    connection = banks.connect_at(PLATYPUS)
    banks.plaid.wait_for_history()
    names = [a["name"] for a in connection["accounts"]]
    banks.bring_in(PLATYPUS, new(*names))
    at = {a["name"]: a for a in banks.at(PLATYPUS)["accounts"]}
    assert not any(a["problem"] for a in at.values())

    about = banks.plaid.ask("/accounts/get")["accounts"]
    books = banks.books.balances()
    everyday = {}
    held = banks.plaid.ask(HOLDINGS)
    symbols = {
        s["security_id"]: s["ticker_symbol"] or s["name"] for s in held["securities"]
    }
    for bank_account in about:
        name = bank_account["name"]
        account_id = at[name]["account"]
        owed = bank_account["type"] in ("credit", "loan")
        balance = bank_account["balances"]["current"] * (-1 if owed else 1)
        if bank_account["type"] in ("depository", "credit"):
            everyday[name] = account_id
        shares_of: defaultdict[str, Decimal] = defaultdict(Decimal)
        cash = Decimal(balance)
        for holding in held["holdings"]:
            symbol = symbols[holding["security_id"]]
            is_here = holding["account_id"] == bank_account["account_id"]
            if is_here and not symbol.startswith("CUR:"):
                count = Decimal(holding["quantity"])
                shares_of[symbol] += count
                cash -= count * Decimal(holding["institution_price"])
        shares_of["USD"] = round(cash, 2)
        found = {asset: n for asset, n in shares_of.items() if n}
        assert books.get(account_id, {}) == found, name
    assert len(everyday) > 2
    assert len(books) > len(everyday)

    # Two alike may have become a move, which has the day of the first half.
    expected = banks.expected(everyday, 0)
    assert expected
    change: defaultdict[str, list[Decimal]] = defaultdict(list)
    sent: defaultdict[str, list[Decimal]] = defaultdict(list)
    for entry in banks.listed():
        for account_id in entry.changes.keys() & set(everyday.values()):
            change[account_id].append(entry.changes[account_id])
    for entry in expected:
        [account_id] = entry.changes.keys() & set(everyday.values())
        sent[account_id].append(entry.changes[account_id])
    assert {name: sorted(n) for name, n in change.items()} == {
        name: sorted(n) for name, n in sent.items()
    }


def test_history_that_takes_a_while(new_app: Banks) -> None:
    """Plaid gives a part of it at first, without saying so. One "Bring in" gets all of it."""
    banks = new_app
    day = banks.day
    many = [
        left(round(1 + n / 100, 2), f"No {n}", day(-2 - n // 4)) for n in range(600)
    ]
    old = [left(7, "Long ago", day(-700)), left(8, "A while ago", day(-300))]
    banks.connect_at(
        PLATYPUS,
        account("Checking", "depository", 900.5, *many),
        account("Savings", "depository", 50, *old, subtype="savings"),
    )
    answer = banks.bring_in(PLATYPUS, new("Savings"), since=-730)
    assert answer["added"] == 2
    expected = banks.expected({"Savings": SAVINGS}, 0, since=-730)
    assert banks.listed() == in_order(expected)
    assert opening(banks, SAVINGS) == (day(-731), Decimal(65))

    # One is missing from the first page, and is there when the second is read.
    newest = banks.plaid.transactions(day(-730), day(0))[0]
    leave_out = [newest["transaction_id"]]
    banks.plaid.tell("transactions", leave_out=leave_out, answers=1)
    answer = banks.bring_in(PLATYPUS, new("Checking"), since=-730)
    assert answer["added"] == 600
    accounts = {"Checking": CHECKING, "Savings": SAVINGS}
    expected = banks.expected(accounts, 0, since=-730)
    assert banks.listed() == in_order(expected)
    assert banks.books.balance(CHECKING) == {"USD": Decimal("900.5")}
    assert not any(a["problem"] for a in banks.at(PLATYPUS)["accounts"])
    assert banks.sync_at(PLATYPUS)["added"] == 0


def state(banks: Banks, bank: str = PLATYPUS) -> tuple[bool, bool]:
    """Whether it says that it syncs, and that it waits for the history."""
    connection = banks.at(bank)
    return connection["syncing"], connection["waiting_for_history"]


def wait_until_it_waits(banks: Banks) -> None:
    deadline = time.monotonic() + 30
    while state(banks) != (True, True):
        assert time.monotonic() < deadline, "It never said that it waits."
        time.sleep(0.1)


@pytest.mark.parametrize("has", ["nothing yet", "only a part"])
def test_the_books_while_it_waits_for_history(banks: Banks, has: str) -> None:
    """They can be read and changed, and what changed is still there afterwards."""
    banks.bring_in(PLATYPUS, new("Savings"))
    before = banks.listed()
    assert state(banks) == (False, False)
    if has == "nothing yet":
        banks.plaid.fails("PRODUCT_NOT_READY", path="/transactions/sync")
    else:
        ids = banks.plaid.ids(banks.day(-30), banks.day(0), 0)
        banks.plaid.tell("transactions", leave_out=[ids["Birch & Co"]])
        banks.plaid.tell("behind", history="INITIAL_UPDATE_COMPLETE")
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(banks.bring_in, PLATYPUS, new("Checking"))
        until = time.monotonic() + 30
        while not banks.plaid.tell("count")["count"]:
            assert time.monotonic() < until, "It never asked whether all is there."
            time.sleep(0.1)
        wait_until_it_waits(banks)
        assert state(banks, TARTAN) == (False, False)
        assert banks.listed() == before
        assert banks.app.accounts().keys() >= {SAVINGS}
        banks.app.update(SAVINGS, asset="USD", quantity="4999.00")
        assert not waiting.done()
        banks.plaid.works()
        answer = waiting.result()
        assert state(banks) == (False, False)

        # An ordinary sync never waits for that.
        banks.plaid.fails("PRODUCT_NOT_READY", path="/transactions/sync")
        sync = pool.submit(banks.sync_at, PLATYPUS)
        while not sync.done():
            assert not state(banks)[1]
            time.sleep(0.05)
        assert sync.result()["added"] == 0

    # One of the nine was the other half of what Savings had already.
    assert (answer["added"], answer["moves"]) == (8, 1)
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}
    assert banks.books.balance(SAVINGS) == {"USD": Decimal("4999.00")}


@pytest.mark.parametrize("banks", [{WAIT: "0"}, {WAIT: "2"}], indirect=True)
def test_history_that_doesnt_come(banks: Banks) -> None:
    banks.app.get("/api/history", limit=1)
    before = banks.books.files(), banks.books.head()
    banks.plaid.fails("PRODUCT_NOT_READY", path="/transactions/sync")
    answer = banks.bring_in(PLATYPUS, new("Checking", "Card"))

    assert (answer["added"], answer["moves"], answer["balances"]) == (0, 0, 0)
    assert (banks.books.files(), banks.books.head()) == before
    is_out(banks, "Checking", "Card")
    problems = {a["name"]: a["problem"] for a in banks.at(PLATYPUS)["accounts"]}
    for name in ("Checking", "Card"):
        assert problems[name]["message"] == STILL_COMING
    assert banks.at(PLATYPUS)["problem"]["message"] == STILL_COMING
    assert state(banks) == (False, False)

    banks.plaid.works()
    banks.bring_in(PLATYPUS, new("Checking", "Card"))
    expected = banks.expected({"Checking": CHECKING, "Card": CARD}, 0)
    assert banks.listed() == in_order(expected)
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}
    assert opening(banks, CHECKING) == (day_before(banks), Decimal("265.49"))
    connection = banks.at(PLATYPUS)
    assert connection["problem"] is None
    assert not any(a["problem"] for a in connection["accounts"])


def test_the_request_is_cut_off_while_it_waits(banks: Banks) -> None:
    """As by a proxy that doesn't wait that long. It goes on, and brings in everything once."""
    banks.plaid.fails("PRODUCT_NOT_READY", path="/transactions/sync")
    body = {
        "since": banks.day(-30),
        "accounts": banks.chosen(PLATYPUS, new("Checking", "Card")),
    }
    path = f"/api/connections/{banks.at(PLATYPUS)['id']}/accounts"
    with (
        httpx.Client(base_url=banks.stack.app_url, timeout=2) as impatient,
        pytest.raises(httpx.ReadTimeout),
    ):
        impatient.post(path, json=body)
    wait_until_it_waits(banks)
    banks.plaid.works()
    deadline = time.monotonic() + 60
    while state(banks)[0]:
        assert time.monotonic() < deadline
        time.sleep(0.1)

    connection = banks.at(PLATYPUS)
    assert (connection["problem"], state(banks)) == (None, (False, False))
    expected = banks.expected({"Checking": CHECKING, "Card": CARD}, 0)
    assert connection["last_sync"]["added"] == len(expected)
    assert banks.listed() == in_order(expected)
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}
    assert banks.sync_at(PLATYPUS)["added"] == 0


def test_another_problem_isnt_waited_for(banks: Banks) -> None:
    banks.plaid.fails("ITEM_LOGIN_REQUIRED", bank=0)
    start = time.monotonic()
    answer = banks.bring_in(PLATYPUS, new("Checking", "Card"))
    assert time.monotonic() - start < 60, "It would have waited two minutes."
    assert answer["connection"]["problem"]["needs_login"]
    is_out(banks, "Checking", "Card")

    # Nor is it if it comes up during the wait.
    banks.plaid.fails("PRODUCT_NOT_READY", path="/transactions/sync")
    start = time.monotonic()
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(banks.bring_in, PLATYPUS, new("Checking", "Card"))
        wait_until_it_waits(banks)
        banks.plaid.fails("ITEM_LOGIN_REQUIRED", bank=0)
        answer = waiting.result()
    assert time.monotonic() - start < 60
    assert answer["connection"]["problem"]["needs_login"]
    assert state(banks) == (False, False)
    is_out(banks, "Checking", "Card")

    banks.plaid.works()
    banks.bring_in(PLATYPUS, new("Checking", "Card"))
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}
    assert banks.at(PLATYPUS)["problem"] is None
