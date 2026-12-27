"""What an exchange counts as, which has to be the same on every page."""

from __future__ import annotations

import os
import shutil
from datetime import date, timedelta
from pathlib import Path

from app.books import Books
from app.services.budget import read_budget
from app.services.changes import read_changes
from app.services.flow import read_flow
from app.services.transactions import read_transactions

ROOT = Path(__file__).resolve().parent.parent.parent


def test_an_exchange_without_a_price_counts_as_what_was_paid(tmp_path: Path) -> None:
    """hledger would leave out `Equity:Conversion`, and count the euros at the day's price."""
    today = date.today()
    program = os.environ.get("HLEDGER_BIN") or shutil.which("hledger")
    books = Books.create(
        tmp_path / "books",
        hledger=program or str(ROOT / ".local" / "bin" / "hledger"),
    )
    with books.write("Set up") as draft:
        draft.put(
            "accounts.journal",
            "account Assets:Checking  ; everyday:\n"
            "account Assets:Euros\naccount Equity:Conversion\n"
            "commodity 1,000.00 USD  ; main:\ncommodity 1,000.00 EUR\n",
        )
        draft.put("prices.journal", f"P {today} EUR 1.20 USD\n")
        draft.add(
            f"{today} Exchange\n"
            "    Assets:Euros        50 EUR\n"
            "    Equity:Conversion  -50 EUR\n"
            "    Equity:Conversion   59 USD\n"
            "    Assets:Checking    -59 USD\n"
        )

    budget = read_budget(books, None)
    [line] = budget.lines
    assert (line.id, line.actual.value) == ("Assets:Euros", "-59")
    assert (budget.left.value, budget.not_shown) == ("-59", None)
    listed = read_transactions(books, line.query, before=None, limit=1, counted=True)
    assert (listed.counted_total, listed.counted_count) == ("-59", 1)

    assert read_flow(books, today, today).left.value == "-59"

    change = read_changes(books, today - timedelta(days=1), today, None)
    assert (change.money.total, change.not_explained) == ("0", None)
    assert [(reason.asset, reason.effect) for reason in change.prices.reasons] == [
        ("EUR", "1")
    ]
