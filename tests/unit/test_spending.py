"""Spending on Budgets and the full cash flow, on the same isolated books."""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.books import Books
from app.config import Settings
from app.main import create_app
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

type Report = dict[str, Any]

CHECKING = "Assets:Checking"
BROKERAGE = "Assets:Brokerage"
FOOD = "Expenses:Food"
RENT = "Expenses:Rent"
GROCERIES = "Expenses:Food:Groceries"
TAKEOUT = "Expenses:Takeout"
SALARY = "Income:Salary"
ACCOUNTS = f"""\
commodity 1,000.00 USD  ; main:
commodity 1. JPY
account {CHECKING}  ; everyday:
account {BROKERAGE}  ; kind:investments
account {FOOD}
account {GROCERIES}
account {RENT}
account {TAKEOUT}
account {SALARY}
"""


@contextmanager
def opened(
    folder: Path,
    hledger: str,
    entries: str = "",
    rules: str = "",
    accounts: str = "",
    prices: str = "",
) -> Iterator[TestClient]:
    books = Books.create(folder / "books", hledger=hledger)
    with books.write("Set up") as draft:
        draft.put("accounts.journal", ACCOUNTS + accounts)
        draft.put("budget.journal", rules)
        if prices:
            draft.put("prices.journal", prices)
        if entries:
            for entry in entries.strip().split("\n\n"):
                draft.add(entry + "\n")
    key = folder / "key"
    key.write_bytes(Fernet.generate_key())
    settings = Settings(
        books_dir=folder / "books",
        connections_dir=folder / "connections",
        fernet_key_file=key,
        hledger_bin=hledger,
        sync_times="",
    )
    with TestClient(create_app(settings)) as app:
        yield app


def budget(app: TestClient, month: str) -> Report:
    result: Report = (
        app.get("/api/budget", params={"month": month}).raise_for_status().json()
    )
    return result


def change(app: TestClient, month: str, place: str, amount: str | None) -> None:
    body = {"id": place, "month": month, "amount": amount, "only_month": True}
    app.put("/api/budget/target", json=body).raise_for_status()


def number(amount: str) -> Decimal:
    assert isinstance(amount, str)
    return Decimal(amount)


def amounts(row: Report, *names: str) -> tuple[Decimal, ...]:
    assert all(row[name]["missing"] == [] for name in names)
    return tuple(number(row[name]["value"]) for name in names)


def figures(row: Report) -> tuple[Decimal, ...]:
    return amounts(row, "budgeted", "spent", "remaining")


def test_including_takeout_at_zero_removing_and_undoing(
    tmp_path: Path, hledger: str
) -> None:
    payments = [
        (1, RENT, 3000),
        (3, GROCERIES, 342),
        (4, SALARY, -4100),
        (10, GROCERIES, 418),
        (17, GROCERIES, 270),
        (18, SALARY, -4100),
        (18, BROKERAGE, 1000),
        (21, TAKEOUT, 40),
        (23, GROCERIES, 370),
    ]
    entries = "\n".join(
        f"2024-12-{day:02} Payment\n    {place}  {amount} USD\n    {CHECKING}\n"
        for day, place, amount in payments
    )
    rules = "".join(
        f"~ monthly from 2024-11\n    ({place})  {amount} USD\n"
        for place, amount in [
            (RENT, 3000),
            (GROCERIES, 1000),
            (BROKERAGE, 1000),
            (SALARY, -8200),
        ]
    )

    def check(included: bool) -> None:
        report = budget(app, "2024-12")
        flow = (
            app.get("/api/flow", params={"from": "2024-12-01", "to": "2024-12-27"})
            .raise_for_status()
            .json()
        )
        for full in (report, flow):
            assert amounts(full, "in", "out", "left") == (8200, -5440, 2760)
        spending = report["spending"]
        extra = 40 if included else 0
        summary = spending["summary"]
        assert figures(summary) == (5000, 5400 + extra, -400 - extra)
        rows = {row["id"]: figures(row) for row in spending["included"]}
        assert rows == {
            RENT: (3000, 3000, 0),
            GROCERIES: (1000, 1400, -400),
            BROKERAGE: (1000, 1000, 0),
            **({TAKEOUT: (0, 40, -40)} if included else {}),
        }
        assert [row["id"] for row in spending["outside"]] == (
            [] if included else [TAKEOUT]
        )
        assert amounts(spending, "outside_spent") == (40 - extra,)
        assert set(spending["eligible"]) == (set() if included else {TAKEOUT})
        steps = {
            1: 3000,
            3: 3342,
            10: 3760,
            17: 4030,
            18: 5030,
            21: 5030 + extra,
            23: 5400 + extra,
        }
        assert len(summary["days"]) == 31
        for day, point in enumerate(summary["days"], 1):
            assert point["date"] == f"2024-12-{day:02}"
            assert (
                number(point["spent"])
                == steps[max(start for start in steps if start <= day)]
            )
            assert number(point["pace"]) == round(Decimal(5000 * day) / 31, 2)
        assert [budget(app, month)["spending"] for month in adjacent] == before

    with opened(tmp_path, hledger, entries, rules) as app:
        adjacent = ("2024-11", "2025-01")
        before = [budget(app, month)["spending"] for month in adjacent]
        check(False)
        change(app, "2024-12", TAKEOUT, "0")
        check(True)
        change(app, "2024-12", TAKEOUT, None)
        check(False)
        latest = app.get("/api/history").json()["changes"][0]
        assert "budget" in latest["message"].lower()
        app.post(f"/api/history/{latest['id']}/undo", json={}).raise_for_status()
        check(True)


def test_what_the_rules_cover(tmp_path: Path, hledger: str) -> None:
    accounts = """\
account Expenses:Mortgage
account Expenses:Mortgage:Interest
account Liabilities:Loan  ; kind:loan, budget:Expenses:Mortgage
account Assets:Wallet  ; everyday:
account Assets:Reserve
account Assets:Incoming
account Assets:Unused
account Expenses:Return
account Expenses:Clothes
account Income:Bonus
"""
    rules = """\
~ monthly from 2024-01
    (Expenses:Food)  120 USD
~ monthly from 2024-01
    (Expenses:Mortgage)  100 USD
~ monthly from 2024-01
    (Assets:Brokerage)  0 USD
~ monthly from 2024-01
    (Expenses:Return)  0 USD
~ monthly from 2024-01  ; left as written
    (Assets:Incoming)  -500 USD
~ monthly from 2024-01
    (Assets:Wallet)  50 USD
~ monthly from 2024-01
    (Income:Salary)  -1000 USD
~ weekly from 2024-01-01
    (Expenses:Clothes)  5 USD
"""
    entries = """\
2024-02-01 Split shop
    Expenses:Food  15 USD
    Expenses:Food:Groceries  60 USD
    Expenses:Takeout  12 USD
    Assets:Checking

2024-02-01 Mortgage
    Expenses:Mortgage:Interest  30 USD
    Liabilities:Loan  60 USD
    Assets:Checking

2024-02-02 Transfers
    Assets:Brokerage  -8 USD
    Assets:Reserve  -100 USD
    Assets:Wallet  100 USD
    Assets:Checking

2024-02-03 Reversals
    Income:Salary  150 USD
    Income:Bonus  55 USD
    Expenses:Rent  -30 USD
    Expenses:Return  -5 USD
    Assets:Checking
"""
    with opened(tmp_path, hledger, entries, rules, accounts) as app:
        report = budget(app, "2024-02")
        lines = {row["id"]: row for row in report["lines"]}
        assert lines["Expenses:Clothes"]["target"]["by_hand"]
        assert lines["Assets:Wallet"]["target"]
        assert lines[SALARY]["target"]
        spending = report["spending"]
        assert {row["id"]: figures(row) for row in spending["included"]} == {
            FOOD: (120, 75, 45),
            "Expenses:Mortgage": (100, 90, 10),
            BROKERAGE: (0, -8, 8),
            "Expenses:Return": (0, -5, 5),
            "Expenses:Clothes": (20, 0, 20),
        }
        assert figures(spending["summary"]) == (240, 152, 88)
        days = spending["summary"]["days"]
        assert len(days) == 29
        assert [number(day["spent"]) for day in days] == [165, 157] + [152] * 27
        assert number(days[-1]["pace"]) == 240
        assert {row["id"]: amounts(row, "spent") for row in spending["outside"]} == {
            TAKEOUT: (12,),
            RENT: (-30,),
        }
        assert amounts(spending, "outside_spent") == (-18,)
        assert set(spending["eligible"]) == {
            RENT,
            TAKEOUT,
            "Assets:Unused",
            "Assets:Reserve",
        }
        change(app, "2024-02", TAKEOUT, "0")
        assert rules in (tmp_path / "books/budget.journal").read_text()


def test_a_zero_plan_and_a_purchase_returned_in_full(
    tmp_path: Path, hledger: str
) -> None:
    entries = """\
2024-02-01 Buy
    Expenses:Rent  1.234567890123456 USD
    Assets:Checking

2024-02-29 Return
    Expenses:Rent  -1.234567890123456 USD
    Assets:Checking
"""
    with opened(tmp_path, hledger, entries) as app:
        assert budget(app, "2024-02")["spending"]["summary"] is None
        change(app, "2024-02", RENT, "0")
        summary = budget(app, "2024-02")["spending"]["summary"]
        assert figures(summary) == (0, 0, 0)
        days = summary["days"]
        assert [number(day["spent"]) for day in days] == [
            Decimal("1.234567890123456")
        ] * 28 + [0]
        assert all(number(day["pace"]) == 0 for day in days)


def test_a_group_valued_at_an_inverse_price_keeps_every_digit_through_month_end(
    tmp_path: Path, hledger: str
) -> None:
    entries = """\
2024-12-03 First
    Expenses:Food:A  1 GBP
    Assets:Checking

2024-12-04 Second
    Expenses:Food:B  1 GBP
    Assets:Checking
"""
    with opened(
        tmp_path,
        hledger,
        entries,
        rules="~ monthly from 2024-12\n    (Expenses:Food)  90 USD\n",
        accounts="commodity 1,000.00 GBP\naccount Expenses:Food:A\naccount Expenses:Food:B\n",
        prices="P 2024-12-01 USD 3 GBP\n",
    ) as app:
        spending = budget(app, "2024-12")["spending"]
        [food] = spending["included"]
        summary = spending["summary"]
        # Rounding each third separately would lose the last digit.
        third = Decimal("0.333333333333333333")
        both = Decimal("0.666666666666666667")
        assert amounts(food, "spent") == amounts(summary, "spent") == (both,)
        assert [number(day["spent"]) for day in summary["days"]] == [0, 0, third] + [
            both
        ] * 28


def test_missing_prices_only_affect_the_part_that_needs_them(
    tmp_path: Path, hledger: str
) -> None:
    entries = """\
2024-02-01 Shop
    Expenses:Rent  5 USD
    Assets:Checking

2024-02-02 Abroad
    Expenses:Takeout  10 JPY
    Assets:Checking
"""
    with opened(
        tmp_path,
        hledger,
        entries,
        "~ monthly from 2024-01\n    (Expenses:Rent)  7 USD\n",
    ) as app:
        spending = budget(app, "2024-02")["spending"]
        unknown = {"value": None, "missing": ["JPY"]}
        assert spending["outside_spent"] == spending["outside"][0]["spent"] == unknown
        assert figures(spending["summary"]) == (7, 5, 2)
        assert number(spending["summary"]["days"][-1]["spent"]) == 5
        change(app, "2024-02", TAKEOUT, "-1")
        spending = budget(app, "2024-02")["spending"]
        summary = spending["summary"]
        assert summary["days"] is summary["remaining"] is None
        assert number(summary["spent"]["value"]) == 5
        assert summary["spent"]["missing"] == ["JPY"]
        rent, takeout = spending["included"]
        assert figures(rent) == (7, 5, 2)
        assert takeout["spent"] == unknown
        assert takeout["remaining"] is None


def test_today_is_the_last_actual_day(tmp_path: Path, hledger: str) -> None:
    today = date.today()
    tomorrow = today + timedelta(days=1)
    month = str(today)[:7]
    count = monthrange(today.year, today.month)[1]
    following = str(today.replace(day=count) + timedelta(days=1))[:7]
    entries = f"""\
{today} Today
    Expenses:Rent  5 USD
    Assets:Checking

{tomorrow} Later
    Expenses:Rent  10 USD
    Assets:Checking
"""
    with opened(
        tmp_path,
        hledger,
        entries,
        f"~ monthly from {month}\n    (Expenses:Rent)  12 USD\n",
    ) as app:
        spending = budget(app, month)["spending"]
        assert spending["today"] == app.get("/api/book").json()["today"] == str(today)
        assert figures(spending["summary"]) == (12, 5, 7)
        days = spending["summary"]["days"]
        assert len(days) == count
        assert number(days[today.day - 1]["spent"]) == 5
        assert all(day["spent"] is None for day in days[today.day :])
        assert number(days[-1]["pace"]) == 12
        future = budget(app, following)["spending"]["summary"]
        assert figures(future) == (12, 0, 12)
        assert all(day["spent"] is None for day in future["days"])


def test_a_spending_edit_cannot_replace_an_incoming_plan(
    tmp_path: Path, hledger: str
) -> None:
    rules = """\
~ monthly from 2024-01 to 2024-05
    (Assets:Brokerage)  200 USD
~ monthly from 2024-05
    (Assets:Brokerage)  -100 USD
~ monthly from 2024-05 to 2024-06  ; only-this-month:
    (Expenses:Rent)  -50 USD
"""
    with opened(tmp_path, hledger, rules=rules) as app:
        path = "/api/budget/target?spending=true"
        body = {"id": BROKERAGE, "month": "2024-02", "only_month": False}
        for month, only in [("2024-02", False), ("2024-05", True)]:
            for amount in ("-125", None):
                edit = {**body, "month": month, "only_month": only, "amount": amount}
                refused = app.put(path, json=edit)
                assert refused.status_code == 409
                assert refused.json()["detail"]
                assert (tmp_path / "books/budget.journal").read_text() == rules
        # A later exception survives a change from February on.
        app.put(path, json={**body, "id": RENT, "amount": "-125"}).raise_for_status()
        may = budget(app, "2024-05")
        assert may["spending"]["summary"] is None
        assert {
            line["id"]: number(line["target"]["amount"]["quantity"])
            for line in may["lines"]
        } == {
            RENT: 50,
            BROKERAGE: 100,
        }
        # The original signed endpoint can still deliberately change the incoming plan.
        change(app, "2024-05", BROKERAGE, "75")
        lines = budget(app, "2024-05")["lines"]
        brokerage = next(row for row in lines if row["id"] == BROKERAGE)
        assert number(brokerage["target"]["amount"]["quantity"]) == 75
