"""What comes in from a bank: every figure, the way round it counts, and nothing incomplete."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from .banks import (
    BROKERAGE,
    CARD,
    CHECKING,
    MORTGAGE,
    PLATYPUS,
    SAVINGS,
    STILL_COMING,
    Banks,
    account,
    in_order,
    left,
    new,
)

OPENING = "Equity:Opening balances"
HOLDINGS = "/investments/holdings/get"
WAIT = "PLAID_HISTORY_WAIT_SECONDS"
QUIET = "PLAID_HISTORY_QUIET_SECONDS"
LONG_AGO = -60


def day_before(banks: Banks) -> str:
    """The one before the first that most of these bring in."""
    return banks.day(-31)


def opening(banks: Banks, account_id: str) -> tuple[str, Decimal]:
    entries = banks.books.entries(f"acct:^{OPENING}$", "date:2000-")
    [found] = [
        (entry["tdate"], posting)
        for entry in entries
        for posting in entry["tpostings"]
        if posting["paccount"] == account_id
    ]
    [amount] = found[1]["pamount"]
    quantity = amount["aquantity"]
    exact = Decimal(quantity["decimalMantissa"]).scaleb(-quantity["decimalPlaces"])
    return found[0], exact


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


def is_out(banks: Banks, *names: str) -> None:
    """Nothing about these accounts is in the books or in their history."""
    left_out = {a["name"]: a for a in banks.at(PLATYPUS)["accounts"]}
    written = "\n".join([*banks.books.files().values(), banks.books.saved_changes()])
    for name in names:
        assert left_out[name]["account"] is None
        assert left_out[name]["id"] not in written
        assert f"{PLATYPUS}:{name}" not in written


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


@pytest.mark.parametrize("has", ["nothing yet", "only a part"])
def test_the_books_while_it_waits_for_history(banks: Banks, has: str) -> None:
    """They can be read and changed, and what changed is still there afterwards."""
    banks.bring_in(PLATYPUS, new("Savings"))
    before = banks.listed()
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
        assert banks.listed() == before
        assert banks.app.accounts().keys() >= {SAVINGS}
        banks.app.update(SAVINGS, asset="USD", quantity="4999.00")
        assert not waiting.done()
        banks.plaid.works()
        answer = waiting.result()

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

    banks.plaid.works()
    banks.bring_in(PLATYPUS, new("Checking", "Card"))
    expected = banks.expected({"Checking": CHECKING, "Card": CARD}, 0)
    assert banks.listed() == in_order(expected)
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}
    assert opening(banks, CHECKING) == (day_before(banks), Decimal("265.49"))
    assert not any(a["problem"] for a in banks.at(PLATYPUS)["accounts"])


def test_another_problem_isnt_waited_for(banks: Banks) -> None:
    banks.plaid.fails("ITEM_LOGIN_REQUIRED", bank=0)
    start = time.monotonic()
    answer = banks.bring_in(PLATYPUS, new("Checking", "Card"))
    assert time.monotonic() - start < 60, "It would have waited two minutes."
    assert answer["connection"]["problem"]["needs_login"]
    is_out(banks, "Checking", "Card")

    banks.plaid.works()
    banks.bring_in(PLATYPUS, new("Checking", "Card"))
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}
    assert banks.at(PLATYPUS)["problem"] is None


def share_savings_later(banks: Banks) -> dict[str, str]:
    """Someone chooses it at the bank just now, which lists it at once, without its history.

    Nothing can be chosen in the sandbox without a browser, so it's hidden at first. The answer has
    the ids of its transactions by their text.
    """
    connection = banks.at(PLATYPUS)
    [savings] = [a["id"] for a in connection["accounts"] if a["name"] == "Savings"]
    banks.plaid.tell("hide", accounts=[savings])
    banks.bring_in(PLATYPUS, new("Checking"))
    names = {a["name"] for a in banks.sync_at(PLATYPUS)["connection"]["accounts"]}
    assert "Checking" in names and "Savings" not in names

    sent = banks.plaid.transactions(banks.day(LONG_AGO), banks.day(0), 0)
    ids = {t["name"]: t["transaction_id"] for t in sent if t["account_id"] == savings}
    assert set(ids) == {"Old gift", "From checking", "Thanks"}

    banks.open_page(connection["id"])
    banks.plaid.tell("transactions", leave_out=list(ids.values()))
    banks.plaid.tell("hide", accounts=[])
    # Plaid's page says that it worked, and asks for a phone number. Many close it there.
    banks.plaid.person("finish", until="connected")
    answer = banks.finish()
    assert [c["id"] for c in answer["connections"]] == [connection["id"]]
    assert (answer["gave_up"], answer["waiting"]) == (False, False)
    assert len(banks.connections()) == 2
    return ids


def has_heard(banks: Banks, *, but_not: Sequence[str] = ()) -> None:
    """Plaid got something from the bank just now, and lacks these."""
    banks.plaid.tell("transactions", leave_out=but_not)
    banks.plaid.tell("behind", heard=datetime.now(UTC).isoformat())


def try_savings(banks: Banks) -> dict[str, Any] | None:
    """Brings it in, and answers with its problem."""
    answer = banks.bring_in(PLATYPUS, new("Savings"), since=LONG_AGO)
    accounts = {a["name"]: a for a in answer["connection"]["accounts"]}
    problem: dict[str, Any] | None = accounts["Savings"]["problem"]
    return problem


def savings_is_whole(banks: Banks, first: str, *, without: str = "") -> None:
    """With each of what Plaid has, and nothing twice after another sync."""
    assert banks.sync_at(PLATYPUS)["added"] == 0
    listed = [entry.changes for entry in banks.listed()]
    its = sorted(changes[SAVINGS] for changes in listed if SAVINGS in changes)
    sent = banks.expected({"Savings": SAVINGS}, 0, since=LONG_AGO)
    assert its == sorted(e.changes[SAVINGS] for e in sent if e.text != without)
    assert banks.books.balance(SAVINGS) == {"USD": Decimal("5000.01")}
    assert banks.says(SAVINGS) == (Decimal("5000.01"), False)
    assert opening(banks, SAVINGS) == (banks.day(LONG_AGO - 1), Decimal(first))
    # The other half of one of them came in long before.
    [moved] = [changes for changes in listed if {SAVINGS, CHECKING} <= set(changes)]
    assert moved == {SAVINGS: Decimal(200), CHECKING: Decimal(-200)}
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}


@pytest.mark.parametrize("banks", [{WAIT: "1"}], indirect=True, ids=[""])
def test_an_account_that_is_shared_later(banks: Banks) -> None:
    """Plaid has nothing of it at first, then the last 30 days, and says neither time."""
    ids = share_savings_later(banks)
    before = banks.books.files()

    def stays_out() -> None:
        problem = try_savings(banks)
        assert problem and problem["message"] == STILL_COMING
        is_out(banks, "Savings")
        assert banks.books.files() == before

    stays_out()
    has_heard(banks, but_not=[ids["Old gift"]])
    stays_out()
    has_heard(banks)
    assert try_savings(banks) is None
    savings_is_whole(banks, "4699.00")


@pytest.mark.parametrize("banks", [{WAIT: "1", QUIET: "20"}], indirect=True, ids=[""])
def test_an_account_with_only_recent_transactions(banks: Banks) -> None:
    """There's never anything older, so it's enough that nothing new has come for a while."""
    ids = share_savings_later(banks)
    has_heard(banks, but_not=[ids["Old gift"]])
    started = time.monotonic()
    problem = try_savings(banks)
    assert problem and problem["message"] == STILL_COMING
    is_out(banks, "Savings")
    banks.stack.restart()
    # The time goes on meanwhile. Neither that nor another try starts it again.
    while try_savings(banks):
        assert time.monotonic() - started < 60
        time.sleep(1)
    assert time.monotonic() - started > 19
    savings_is_whole(banks, "4799.00", without="Old gift")


@pytest.mark.parametrize("banks", [{WAIT: "1"}], indirect=True, ids=[""])
def test_an_account_from_today_on(banks: Banks) -> None:
    """It needs no history, so it isn't waited for. What comes of it later is in the balance."""
    share_savings_later(banks)
    answer = banks.bring_in(PLATYPUS, new("Savings"), since=0)
    assert all(a["problem"] is None for a in answer["connection"]["accounts"])
    has_heard(banks)
    assert banks.sync_at(PLATYPUS)["added"] == 0
    assert not [e for e in banks.listed() if SAVINGS in e.changes]
    assert banks.books.balance(SAVINGS) == {"USD": Decimal("5000.01")}
    assert opening(banks, SAVINGS) == (banks.day(-1), Decimal("5000.01"))
