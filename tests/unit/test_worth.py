"""What counts for a figure, which has to be the same on every page."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from pathlib import Path

import pytest
from app.books import Books
from app.services.budget import read_budget
from app.services.changes import read_changes
from app.services.flow import read_flow
from app.services.overview import read_overview
from app.services.register import read_register
from app.services.transaction_edits import review_all
from app.services.transactions import read_transactions

ROOT = Path(__file__).resolve().parent.parent.parent


def new_books(folder: Path) -> Books:
    program = os.environ.get("HLEDGER_BIN") or shutil.which("hledger")
    return Books.create(
        folder / "books", hledger=program or str(ROOT / ".local" / "bin" / "hledger")
    )


def test_an_exchange_without_a_price_counts_as_what_was_paid(tmp_path: Path) -> None:
    """hledger would leave out `Equity:Conversion`, and count the euros at the day's price."""
    today = date.today()
    books = new_books(tmp_path)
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


def test_a_part_counts_on_its_own_day(tmp_path: Path) -> None:
    books = new_books(tmp_path)
    with books.write("Set up") as draft:
        draft.put(
            "accounts.journal",
            "account Assets:Checking  ; everyday:\n"
            "account Expenses:Food\naccount Expenses:Travel\n"
            "commodity 1,000.00 USD  ; main:\n",
        )
        shop, early, kiosk = (
            draft.add(entry)
            for entry in (
                (
                    "2026-01-04 ! Shop\n"
                    "    Expenses:Food     30 USD  ; date:2026-02-06\n"
                    "    Expenses:Travel    5 USD\n"
                    "    Assets:Checking\n"
                ),
                (
                    "2026-02-08 ! Early\n"
                    "    Expenses:Food      7 USD  ; [2026-01-20]\n"
                    "    Expenses:Travel    9 USD\n"
                    "    Assets:Checking\n"
                ),
                "2026-02-09 ! Kiosk\n    Expenses:Food  1 USD\n    Assets:Checking\n",
            )
        )
    food = 'date:2026-02 acct:"^Expenses:Food$"'
    first = read_transactions(books, food, before=None, limit=1, counted=True)
    assert (first.counted_total, first.counted_count) == ("-31", 2)
    rest = read_transactions(books, food, before=first.next, limit=1, counted=True)
    listed = [(one.id, one.counted) for one in first.transactions + rest.transactions]
    assert (listed, rest.next) == ([(kiosk, "-1"), (shop, "-30")], None)

    assert first.to_review_found == 2
    review_all(books, q=food, version=first.to_review_version, counted=True)
    left = read_transactions(books, "status:!", before=None, limit=9)
    assert [one.id for one in left.transactions] == [early]


def test_an_answer_is_asked_for_again_when_something_is_saved_meanwhile(
    tmp_path: Path,
) -> None:
    books = new_books(tmp_path)
    file = tmp_path / "books" / "accounts.journal"
    asked = []

    def ask() -> list[str]:
        asked.append(books.names().accounts)
        if len(asked) == 1:
            file.write_text("account Assets:Checking\n")
            raise KeyError("Assets:Checking")
        return [*books.names().accounts]

    assert books.at_once(ask) == ["Assets:Checking"]
    assert len(asked) == 2


@pytest.mark.parametrize(
    "read",
    [
        lambda books: read_overview(books, {}).accounts,
        lambda books: read_register(books, "Assets:Cash", "ZZA", before=None, limit=9),
        lambda books: read_transactions(books, "", before=None, limit=9),
    ],
    ids=["accounts", "register", "transactions"],
)
def test_a_page_is_about_one_state_when_something_is_saved_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: Callable[[Books], object]
) -> None:
    books = new_books(tmp_path)
    with books.write("Set up") as draft:
        draft.put(
            "accounts.journal",
            "account Assets:Cash\naccount Income:Salary\ncommodity 1,000.00 USD  ; main:\n",
        )
        draft.add("2026-01-05 Work\n    Assets:Cash  9000 USD\n    Income:Salary\n")
    ask, saved = books.outputs, []

    def save_then_ask(*commands: Sequence[str], also: str = "") -> list[str]:
        if not saved:
            saved.append(True)
            with books.write("Meanwhile") as draft:
                old = draft.read("accounts.journal")
                draft.put("accounts.journal", f"{old}commodity 1.000,00 ZZA\n")
                draft.add(
                    "2026-01-06 Broker\n"
                    "    Assets:Cash   1.234,50 ZZA @@ 2,000.00 USD\n"
                    "    Assets:Cash  -2,000.00 USD\n"
                )
        return ask(*commands, also=also)

    monkeypatch.setattr(books, "outputs", save_then_ask)
    answer = read(books)
    assert saved
    assert "1234.5" in str(answer)
    assert answer == read(books)


def test_a_comment_can_say_anything(tmp_path: Path) -> None:
    books = new_books(tmp_path)
    comment = "    ; before\n    ; === next ===\n    ; after\n"
    with books.write("Set up") as draft:
        draft.put(
            "accounts.journal",
            "account Assets:Cash\naccount Expenses:Food\ncommodity 1,000.00 USD  ; main:\n",
        )
        lunch = draft.add(
            f"2026-01-05 Lunch\n{comment}"
            f"    Expenses:Food  5 USD\n{comment}"
            "    Assets:Cash\n"
        )
    listed = read_transactions(books, "", before=None, limit=9)
    assert [(one.id, one.payee) for one in listed.transactions] == [(lunch, "Lunch")]
    [cash] = read_overview(books, {}).accounts.accounts
    assert [holding.quantity for holding in cash.holdings] == ["-5"]
