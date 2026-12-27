"""What a change was mostly about, and which payees were only partly about an account."""

from __future__ import annotations

import os
import shutil
from datetime import date, timedelta
from pathlib import Path

from app.books import Books
from app.schemas import LargestOut
from app.services.changes import read_changes, read_days

ROOT = Path(__file__).resolve().parent.parent.parent
TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)
RETIREMENT = "Assets:401k"


def payday(folder: Path) -> Books:
    """The market falls on the day when a part of the paycheck goes to the 401k."""
    program = os.environ.get("HLEDGER_BIN") or shutil.which("hledger")
    books = Books.create(
        folder / "books", hledger=program or str(ROOT / ".local" / "bin" / "hledger")
    )
    with books.write("Set up") as draft:
        draft.put(
            "accounts.journal",
            "account Assets:Checking  ; everyday:\n"
            f"account {RETIREMENT}\naccount Income:Salary\n"
            "account Expenses:Food\naccount Expenses:Home\naccount Equity:Opening\n"
            "commodity 1,000.00 USD  ; main:\ncommodity 1,000.00 VTI\n",
        )
        draft.put(
            "prices.journal", f"P {YESTERDAY} VTI 100 USD\nP {TODAY} VTI 88 USD\n"
        )
        draft.add(
            f"{YESTERDAY} Opening\n"
            f"    {RETIREMENT}     100 VTI\n"
            "    Equity:Opening  -100 VTI\n"
        )
        draft.add(
            f"{TODAY} Payroll\n"
            "    Income:Salary   -5000 USD\n"
            "    Assets:Checking  4400 USD\n"
            f"    {RETIREMENT}       600 USD\n"
        )
        draft.add(f"{TODAY} Shop\n    Expenses:Food  30 USD\n    Assets:Checking\n")
        draft.add(f"{TODAY} Shop\n    Expenses:Home  -20 USD\n    Assets:Checking\n")
    return books


def test_the_largest_reason_is_from_what_moved_it_more(tmp_path: Path) -> None:
    books = payday(tmp_path)

    [day] = read_days(books, TODAY, 1, RETIREMENT).days
    assert (day.change, day.money, day.prices) == ("-600", "600", "-1200")
    assert day.largest == LargestOut(kind="price", name="VTI", effect="-1200")

    [day] = read_days(books, TODAY, 1, None).days
    assert (day.change, day.money, day.prices) == ("3790", "4990", "-1200")
    assert day.largest is not None
    assert (day.largest.name, day.largest.effect) == ("Income:Salary", "5000")


def test_only_a_transaction_that_went_both_ways_is_split(tmp_path: Path) -> None:
    """Something bought and something returned at one shop are two transactions."""
    books = payday(tmp_path)

    def split(account: str | None) -> list[str]:
        return read_changes(books, YESTERDAY, TODAY, account).money.split

    assert split(RETIREMENT) == ["Payroll"]
    assert split("Assets:Checking") == ["Payroll"]
    assert split(None) == []
