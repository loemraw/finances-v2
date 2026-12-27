"""What Banks and Accounts say while a lot comes in at once, and when nothing has for long."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest

from .bank import CARD, CHECKING, SAVINGS, SPENT, Bank, account, moved, seen


def days_ago(days: int) -> int:
    """At this time of the day, so that it's that day in any time zone."""
    return int((datetime.now(UTC) - timedelta(days=days)).timestamp())


def test_updated_is_the_day_of_the_banks_balance(bank: Bank) -> None:
    """Whatever the last transaction is, and also if there's none or nothing is new."""
    day = bank.day
    coffee = moved("1", day(-12), "-4.00", "Coffee")
    old = {"balance-date": days_ago(9)}
    bank.reports(
        account("Checking", "96.00", coffee),
        account("Savings", "50.00"),
        account("Card", "0.00", **old),
    )
    bank.start("Checking", "Savings", "Card")

    def updated() -> dict[str, str]:
        return {name: a["updated"] for name, a in bank.app.accounts().items()}

    assert updated() == {CHECKING: day(0), SAVINGS: day(0), CARD: day(-9)}

    # By hand, after what the bank said last.
    by_hand = f"{day(-2)} * Snack\n    {CARD}  -3 USD\n    {SPENT}"
    bank.write(entries=by_hand)
    assert updated()[CARD] == day(-9)

    later = {"balance-date": days_ago(4)}
    bank.reports(
        account("Checking", "96.00", coffee, **later),
        account("Savings", "50.00", **later),
        account("Card", "0.00"),
    )
    assert bank.sync()["added"] == 0
    assert updated()[CARD] == day(0)


@pytest.mark.parametrize("what", ["Bring in", "Sync"])
def test_the_request_is_cut_off(bank: Bank, what: str) -> None:
    """As by a proxy that doesn't wait that long. All of it comes in, once, and Banks says so."""
    day = bank.day
    lunch = moved("1", day(-6), "-12.00", "Lunch")
    bank.reports(account("Checking", "88.00", lunch), account("Card", "0.00"))
    bank.connect()
    path = f"/api/connections/{bank.connection()['id']}"
    body: dict[str, Any] = {
        "since": day(-30),
        "accounts": bank.choices("Checking", "Card"),
    }
    expected = [seen(day(-6), "Lunch", "-12", CHECKING, SPENT)]
    if what == "Sync":
        bank.app.send("POST", f"{path}/accounts", body)
        tea = moved("2", day(-1), "-3.00", "Tea")
        bank.reports(account("Checking", "85.00", lunch, tea), account("Card", "0.00"))
        expected.append(seen(day(-1), "Tea", "-3", CHECKING, SPENT))
    before = len(bank.app.changes())
    last = bank.connection()["last_sync"]

    bank.tell("set-state", delay=4)
    where, sent = ("accounts", body) if what == "Bring in" else ("sync", {})
    with (
        httpx.Client(base_url=bank.app.client.base_url, timeout=1.5) as impatient,
        pytest.raises(httpx.ReadTimeout),
    ):
        impatient.post(f"{path}/{where}", json=sent)
    now = bank.connection()
    assert (now["syncing"], now["waiting_for_history"]) == (True, False)
    assert now["last_sync"] == last

    deadline = time.monotonic() + 40
    while (now := bank.connection())["syncing"]:
        assert now["waiting_for_history"] is False
        assert time.monotonic() < deadline
        time.sleep(0.1)
    bank.tell("set-state", delay=0)
    assert now["problem"] is None and now["last_sync"] != last
    assert (now["last_sync"]["added"], now["last_sync"]["left_out"]) == (1, 0)
    assert {a["account"] for a in now["accounts"]} == {CHECKING, CARD}
    assert bank.listed() == expected
    assert len(bank.app.changes()) == before + 1
    left = Decimal(85 if what == "Sync" else 88)
    assert bank.books.balance(CHECKING) == {"USD": left}
    assert bank.sync()["added"] == 0
    assert bank.listed() == expected
