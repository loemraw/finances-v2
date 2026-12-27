"""The slowest questions, with about as many transactions as twenty years have."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .changes import ask, commit
from .conftest import hledger_program, run_live_stack, server_time_zone
from .driver import App, Folder, number
from .test_changes import ACCOUNTS, BROKERAGE, CARD, CHECKING, GROCERIES, SALARY

COUNT = 30_000
# Each takes one or two on a busy Mac. This only notices when one takes many times as long.
SECONDS = 20


def test_thirty_thousand_transactions(tmp_path: Path) -> None:
    books = Folder(tmp_path / "books", hledger_program(), server_time_zone())
    today = date.fromisoformat(books.day())
    entries, prices = [], []
    for count in range(COUNT):
        day = today - timedelta(days=(COUNT - 1 - count) // 4)
        if count % 40 == 0:
            parts = [f"{CHECKING}  3000.00 USD", SALARY]
            prices.append(f"P {day} VTI {200 + count / 400:.2f} USD")
        elif count % 40 == 1:
            parts = [f"{BROKERAGE}  1.25 VTI @@ 300.00 USD", CHECKING]
        else:
            parts = [f"{GROCERIES}  {1 + count % 97}.{count % 100:02} USD", CARD]
        lines = "\n".join(f"    {part}" for part in parts)
        entries.append(f"{day} Payee {count % 300}  ; id:n{count}\n{lines}")
    # The last one is entered after the others are in the history.
    late = f"{books.day(-5)} Late  ; id:late\n    {GROCERIES}  8 USD\n    {CARD}"
    for listed in (entries, [*entries, late]):
        books.fill(
            accounts=ACCOUNTS,
            prices="\n".join(prices) + "\n",
            entries="\n\n".join(listed),
        )
        if listed is entries:
            commit(books, books.day(-3), "12:00")

    with (
        run_live_stack(
            tmp_path, books=books.path, log_filename="acceptance-speed.log"
        ) as stack,
        stack.client() as client,
    ):
        app = App(client, stack.books)
        # The first look at the books isn't what this is about.
        app.get("/api/accounts")
        took: dict[str, float] = {}

        def timed(name: str, question: Callable[[], Any]) -> Any:
            start = time.monotonic()
            answer = question()
            took[name] = round(time.monotonic() - start, 1)
            return answer

        now, year_ago = books.day(), books.day(-365)
        change = timed("a year", lambda: ask(app, year_ago, now))
        timed("two days", lambda: ask(app, books.day(-2), now))
        timed("one account", lambda: ask(app, year_ago, now, CHECKING))
        timed("days", lambda: app.get("/api/changes/days", to=now, days=90))
        late_one = timed(
            "later", lambda: app.get("/api/changes/later", day=books.day(-3))
        )
        timed("flow", lambda: app.get("/api/flow", **{"from": year_ago, "to": now}))
        [groceries] = [
            reason
            for reason in change["money"]["reasons"]
            if reason["account"] == GROCERIES
        ]
        page = timed(
            "a list", lambda: app.transactions(q=groceries["query"], counted=True)
        )

        assert [found["id"] for found in late_one["transactions"]] == ["late"]
        assert number(page["counted_total"]) == number(groceries["effect"])
        assert groceries["count"] > 1000
        assert max(took.values()) < SECONDS, took
