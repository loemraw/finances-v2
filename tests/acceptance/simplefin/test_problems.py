"""When SimpleFIN or one of the banks has a problem, and connections that go on."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from typing import Any

import pytest

from .bank import (
    CARD,
    CHECKING,
    SAVINGS,
    SPENT,
    Bank,
    Seen,
    account,
    midnight,
    moved,
    seen,
    shares,
)

SUMMIT = "Summit Investments"


def test_one_bank_with_a_problem(bank: Bank) -> None:
    day = bank.day
    held = [shares("VTI", "10", "3000.00")]
    kiosk = moved("1", day(-3), "-10.00", "Kiosk")
    bank.reports(
        account("Checking", "90.00"),
        account("Card", "0.00"),
        account("Savings", "5.00", bank=SUMMIT),
        account("Brokerage", "3000.00", bank=SUMMIT, holdings=held),
    )
    bank.connect()
    choices = bank.choices("Checking", "Card", "Savings", "Brokerage")
    bank.add(choices, since=-30)

    bank.reports(
        account("Checking", "80.00", kiosk),
        account("Card", "0.00"),
        account("Savings", "5.00", bank=SUMMIT),
        account("Brokerage", "3000.00", bank=SUMMIT, holdings=held),
        errors=[
            {
                "code": "con.auth",
                "msg": "Summit Investments needs you to log in <b>again</b>",
                "conn_id": "CON-summit",
            },
            {
                "code": "act.failed",
                "msg": "This card is missing data",
                "conn_id": "CON-river",
                "account_id": "ACT-Card",
            },
            {"code": "gen.notice", "msg": "Your subscription ends soon"},
            {"code": "gen.api", "msg": "Hello developer"},
        ],
    )
    assert bank.sync()["added"] == 1

    assert bank.listed() == [seen(day(-3), "Kiosk", "-10", CHECKING, SPENT)]
    problems = bank.problems()
    assert problems["Checking"] is None
    for name in ("Savings", "Brokerage"):  # every account of that bank
        problem = problems[name]
        assert problem is not None
        assert "Summit Investments needs you to log in" in problem["message"]
        assert problem["url"]
    assert problems["Card"] is not None
    assert "This card is missing data" in problems["Card"]["message"]
    general = bank.connection()["problem"]
    assert "Your subscription ends soon" in general["message"]
    assert "developer" not in str(bank.connection())
    assert bank.connection()["synced"] is not None

    # All of it goes away once it's solved.
    bank.reports(
        account("Checking", "80.00", kiosk),
        account("Card", "0.00"),
        account("Savings", "5.00", bank=SUMMIT),
        account("Brokerage", "3000.00", bank=SUMMIT, holdings=held),
    )
    bank.sync()
    assert set(bank.problems().values()) == {None}
    assert bank.connection()["problem"] is None


@pytest.mark.parametrize("problem", ["left out", "with an error", "unreadable"])
def test_nothing_is_missed_while_an_account_has_a_problem(
    bank: Bank, problem: str
) -> None:
    """The card isn't there in the first sync, comes empty with an error, or makes no sense."""
    day = bank.day
    has = [
        moved("0", day(-70), "-7.00", "Before"),
        moved("1", day(-59), "-10.00", "Kiosk"),
        moved("2", day(-2), "-20.00", "Cinema"),
    ]
    checking = account("Checking", "50.00", moved("1", day(-1), "-1.00", "Tea"))
    error = {"code": "act.failed", "msg": "Try later", "account_id": "ACT-Card"}
    bank.reports(checking, account("Card", "-130.00", *has))
    bank.connect()
    choices = bank.choices("Checking", "Card")
    if problem == "left out":
        bank.reports(checking)
    elif problem == "with an error":
        bank.reports(checking, account("Card", "-130.00"), errors=[error])
    else:
        bank.reports(checking, account("Card", "N/A", *has))

    bank.add(choices, since=-60)

    tea = seen(day(-1), "Tea", "-1", CHECKING, SPENT)
    assert bank.listed() == [tea]
    assert bank.books.balances(CARD) == {}
    assert bank.problems()["Checking"] is None
    assert bank.problems()["Card"] is not None
    card = {a["name"]: a for a in bank.connection()["accounts"]}["Card"]
    assert card["account"] == CARD

    bank.reports(checking, account("Card", "-130.00", *has))
    assert bank.sync()["added"] == 2
    assert bank.listed() == [
        seen(day(-59), "Kiosk", "-10", CARD, SPENT),
        seen(day(-2), "Cinema", "-20", CARD, SPENT),
        tea,
    ]
    assert bank.books.balance(CARD) == {"USD": Decimal(-130)}
    assert bank.books.balance(CHECKING) == {"USD": Decimal(50)}
    assert bank.problems()["Card"] is None


HOW = ["500", "network", "halfway", "garbage", "empty", "too long"]


@pytest.mark.parametrize("how", HOW)
def test_a_sync_that_stops(bank: Bank, how: str) -> None:
    """In the first sync after some of the answers, and later in the only one."""
    day = bank.day

    def goes_wrong(after: int) -> None:
        if how == "too long":
            bank.tell("set-state", padding=21_000_000)
        else:
            bank.tell("fail", mode=how, after=after)

    def works_again() -> None:
        bank.tell("fail", mode=None)
        bank.tell("set-state", padding=0)

    has = [moved(str(n), day(-n), "-1.00", f"Day {n}") for n in (2, 30, 60, 80)]
    bank.reports(account("Checking", "100.00", *has))
    bank.connect()
    choices = bank.choices("Checking")
    path = f"/api/connections/{bank.connection()['id']}/accounts"

    goes_wrong(after=1)
    body = {"since": day(-90), "accounts": choices}
    assert bank.app.client.post(path, json=body).status_code == 502
    assert bank.books.balances() == {} and bank.listed() == []

    works_again()
    if bank.connection()["accounts"][0]["account"] is None:
        bank.add(choices, since=-90)
    else:
        bank.sync()
    assert [entry.date for entry in bank.listed()] == [day(-n) for n in (80, 60, 30, 2)]
    assert bank.books.balance(CHECKING) == {"USD": Decimal(100)}

    new = moved("new", day(-1), "-1.00", "New")
    bank.reports(account("Checking", "99.00", *has, new))
    goes_wrong(after=0)
    bank.sync_fails()
    works_again()
    assert bank.sync()["added"] == 1
    assert bank.connection()["problem"] is None
    assert bank.books.balance(CHECKING) == {"USD": Decimal(99)}


@pytest.mark.parametrize("how", ["taken back", "402"])
def test_a_new_token_repairs_the_connection(bank: Bank, how: str) -> None:
    day = bank.day
    before = moved("0", day(-9), "-5.00", "Before")
    kiosk = moved("1", day(-3), "-10.00", "Kiosk")
    checking = account("Checking", "90.00", before, kiosk)
    bank.reports(checking, account("Card", "0.00"))
    bank.start("Checking", "Card", since=-7)
    connection = bank.connection()
    if how == "taken back":
        bank.tell("revoke")
    else:  # the subscription ended
        bank.tell("fail", mode=how)
    kept = bank.books.files()
    answer = bank.sync()
    assert (answer["added"], answer["moves"], answer["balances"]) == (0, 0, 0)
    assert answer["connection"]["problem"]["message"]
    assert bank.connection()["problem"] == answer["connection"]["problem"]
    assert bank.connection()["synced"] == connection["synced"]
    assert bank.books.files() == kept
    assert [a["account"] for a in bank.connection()["accounts"]] == [CHECKING, CARD]

    # A token that doesn't work changes nothing.
    bank.tell("fail", mode=None)
    path = f"/api/connections/{connection['id']}/token"
    bank.app.refused("PUT", path, {"token": "hello"}, status=422)
    used = bank.token()
    body = {"token": used}
    assert bank.app.send("PUT", path, body)["id"] == connection["id"]
    bank.app.refused("PUT", path, body, status=409)

    # The same accounts go on, and SimpleFIN doesn't know one of them any more.
    tea = moved("2", day(-1), "-1.00", "Tea")
    bank.reports(account("Checking", "89.00", before, kiosk, tea))
    assert bank.sync()["added"] == 1
    assert bank.listed() == [
        seen(day(-3), "Kiosk", "-10", CHECKING, SPENT),
        seen(day(-1), "Tea", "-1", CHECKING, SPENT),
    ]
    assert bank.books.balance(CHECKING) == {"USD": Decimal(89)}
    after = bank.connection()
    assert (after["id"], after["problem"]) == (connection["id"], None)
    assert [a["account"] for a in after["accounts"]] == [CHECKING, CARD]
    assert bank.problems()["Checking"] is None
    assert bank.problems()["Card"] is not None


def test_connecting_again_starts_over(bank: Bank) -> None:
    """One account continues, and the other comes in anew next to the old one."""
    day = bank.day
    checking = [moved(str(n), day(-n), "-1.00", f"Day {n}") for n in (9, 6, 3)]
    savings = [moved(str(n), day(-n), "2.00", f"Saved {n}") for n in (8, 4)]
    bank.reports(
        account("Checking", "100.00", *checking), account("Savings", "50.00", *savings)
    )
    bank.start("Checking", "Savings", since=-7)
    old = bank.connection()["id"]
    assert len(bank.listed()) == 3
    before = bank.listed()
    bank.app.without_content("DELETE", f"/api/connections/{old}", {})

    checking.append(moved("1", day(-1), "-1.00", "Day 1"))
    bank.reports(
        account("Checking", "99.00", *checking), account("Savings", "50.00", *savings)
    )
    connection = bank.connect()
    assert connection["id"] != old
    assert {a["account"] for a in connection["accounts"]} == {None}

    [first, second] = bank.choices("Checking", "Savings")
    second["new"]["name"] = "Savings again"
    choices = [{"id": first["id"], "account": CHECKING}, second]
    assert bank.add(choices, since=-20)["added"] == 3

    again = "Assets:River Bank:Savings again"
    came = [entry for entry in bank.listed() if entry not in before]
    assert came == [
        seen(day(-8), "Saved 8", "2", again, "Income:Unknown"),
        seen(day(-4), "Saved 4", "2", again, "Income:Unknown"),
        seen(day(-1), "Day 1", "-1", CHECKING, SPENT),
    ]
    assert len(bank.listed()) == 6
    assert bank.books.balance(CHECKING) == {"USD": Decimal(99)}
    assert bank.books.balance(SAVINGS) == bank.books.balance(again)
    assert bank.sync()["added"] == 0
    assert len(bank.listed()) == 6


def test_an_account_kept_by_hand_continues(bank: Bank) -> None:
    day = bank.day
    hand = "Assets:My bank:Everyday"
    bank.write(
        accounts=f"commodity 1,000.00 USD\naccount {hand}  ; kind:checking, everyday:\n"
        "account Expenses:Food\naccount Equity:Start\n",
        entries=f"{day(-60)} Start\n    {hand}  120 USD\n    Equity:Start\n\n"
        f"{day(-5)} * Market\n    Expenses:Food  20 USD\n    {hand}\n",
    )
    has = [
        moved("1", day(-20), "-3.00", "Forgotten"),
        moved("2", day(-5), "-20.00", "MARKET"),
        moved("3", day(-4), "-30.00", "Cinema"),
    ]
    bank.reports(account("Checking", "67.00", *has))
    bank.connect()
    [choice] = bank.choices("Checking")
    choices = [{"id": choice["id"], "account": hand}]
    assert bank.add(choices, since=-90)["added"] == 1

    # It has no other opening balance, and the bank knows of something they forgot.
    assert bank.listed()[-1] == seen(day(-4), "Cinema", "-30", hand, SPENT)
    assert bank.books.balance(hand) == {"USD": Decimal(70)}
    assert bank.app.account(hand)["bank_says"]["differs"] is True
    assert bank.app.account(hand)["kind"] == "checking"

    # The next sync asks for those days again, and still doesn't take them.
    assert bank.sync()["added"] == 0
    assert len(bank.books.entries()) == 3


def test_what_was_here_before_it_posted_comes_in_once(bank: Bank) -> None:
    """By hand, or from an earlier connection. Both date it when it happened."""
    day = bank.day
    bank.write(
        accounts=f"commodity 1,000.00 USD\naccount {CARD}  "
        "; kind:credit_card, bank:River Bank, everyday:\n"
        "account Expenses:Food\naccount Equity:Start\n",
        entries=f"{day(-60)} Start\n    {CARD}  -100 USD\n    Equity:Start\n\n"
        f"{day(-7)} * Dinner\n    Expenses:Food  20 USD\n    {CARD}\n",
    )
    dinner = moved("1", day(-5), "-20.00", "DINNER", transacted_at=midnight(day(-7)))
    tea = moved("2", day(-3), "-3.00", "Tea", transacted_at=midnight(day(-6)))
    lunch = moved("3", day(-1), "-9.00", "Lunch", transacted_at=midnight(day(-2)))
    bank.reports(account("Card", "-123.00", dinner, tea))
    expected = [
        Seen(
            day(-7), "*", "Dinner", {"Expenses:Food": Decimal(20), CARD: -Decimal(20)}
        ),
        seen(day(-6), "Tea", "-3", CARD, SPENT),
    ]

    def continue_it() -> None:
        bank.connect()
        [choice] = bank.choices("Card")
        body = [{"id": choice["id"], "account": CARD}]
        assert bank.add(body, since=-30)["added"] == 1
        assert bank.listed() == expected
        assert bank.sync()["added"] == 0
        assert bank.listed() == expected

    continue_it()
    assert bank.books.balance(CARD) == {"USD": Decimal(-123)}

    path = f"/api/connections/{bank.connection()['id']}"
    bank.app.without_content("DELETE", path, {})
    bank.reports(account("Card", "-132.00", dinner, tea, lunch))
    expected.append(seen(day(-2), "Lunch", "-9", CARD, SPENT))
    continue_it()
    assert bank.books.balance(CARD) == {"USD": Decimal(-132)}


def test_what_was_deleted_stays_away_after_connecting_again(bank: Bank) -> None:
    """The books have nothing on that day any more, but the bank's transactions are the same."""
    day = bank.day
    has = [moved("1", day(-6), "-10.00", "Kiosk"), moved("2", day(-3), "-3.00", "Tea")]
    bank.reports(account("Checking", "100.00", *has))
    bank.start("Checking")
    tea = bank.entry("Tea")
    bank.app.delete(tea["id"], expected=tea["text"])

    for number in (1, 2):  # once more, because it was another connection then
        path = f"/api/connections/{bank.connection()['id']}"
        bank.app.without_content("DELETE", path, {})
        has.append(moved(f"n{number}", day(number - 3), "-1.00", f"New {number}"))
        bank.reports(account("Checking", str(100 - number), *has))
        bank.connect()
        [choice] = bank.choices("Checking")
        body = [{"id": choice["id"], "account": CHECKING}]
        assert bank.add(body, since=-30)["added"] == 1
        assert bank.sync()["added"] == 0
        assert [entry.text for entry in bank.listed()] == [
            *("Kiosk", "New 1", "New 2")[: number + 1]
        ]


def test_too_many_requests(bank: Bank) -> None:
    bank.reports(account("Checking", "10.00"))
    bank.start("Checking")
    path = f"/api/connections/{bank.connection()['id']}/sync"
    statuses = []
    while not statuses or (statuses[-1] == 200 and len(statuses) < 25):
        statuses.append(bank.app.client.post(path, json={}).status_code)
    assert statuses[-1] == 429, statuses

    asked = len(bank.asked())
    # The token's exchange may count as one, and a sync may need more than one that's left.
    assert 18 <= asked <= 20
    assert re.search(r"\d", bank.app.refused("POST", path, {}, status=429))
    assert len(bank.asked()) == asked


def test_two_syncs_at_once(bank: Bank) -> None:
    bank.reports(account("Checking", "10.00"))
    bank.start("Checking")
    new = moved("1", bank.day(-1), "-1.00", "Tea")
    bank.reports(account("Checking", "9.00", new))
    path = f"/api/connections/{bank.connection()['id']}/sync"
    asked = len(bank.asked())
    bank.tell("set-state", delay=3)

    def sync() -> Any:
        return bank.app.client.post(path, json={})

    with ThreadPoolExecutor() as pool:
        first = pool.submit(sync)
        deadline = time.monotonic() + 10
        while len(bank.asked()) == asked and time.monotonic() < deadline:
            time.sleep(0.05)
        second = sync()
        assert second.status_code == 409, second.text
        assert not first.done()  # it's refused at once, and doesn't wait
        assert first.result().status_code == 200, first.result().text
    assert len(bank.asked()) == asked + 1

    assert bank.listed() == [seen(bank.day(-1), "Tea", "-1", CHECKING, SPENT)]
    bank.tell("set-state", delay=0)
    assert bank.sync()["added"] == 0
