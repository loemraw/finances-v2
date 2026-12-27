"""The app starts, creates books when there are none, and serves the pages."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

import httpx

from .conftest import LiveStack, run_live_stack
from .driver import App, held, number


def test_the_stack_serves_pages_health_and_the_bank_fakes(
    live_stack: LiveStack,
) -> None:
    account = quote("Assets:Ally Bank:Savings 50/50", safe="")
    for path in ("/", "/accounts", f"/accounts/{account}", "/history"):
        page = httpx.get(live_stack.app_url + path)
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert "<title>finances-v2</title>" in page.text

    health = httpx.get(f"{live_stack.app_url}/api/health").json()
    assert set(health) == {"status", "version", "hledger"}
    assert health["status"] == "ok"
    assert "2." in health["hledger"]

    missing = httpx.get(f"{live_stack.app_url}/api/nothing-here")
    assert missing.status_code == 404

    assert httpx.get(f"{live_stack.simplefin_url}/_health").status_code == 200
    assert httpx.get(f"{live_stack.plaid_url}/_health").status_code == 200


def test_new_books_from_nothing_to_a_first_balance_and_a_restart(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "books"
    folder.mkdir()  # The shared stack covers a folder that doesn't exist.

    with (
        run_live_stack(
            tmp_path / "first", books=folder, log_filename="acceptance-new.log"
        ) as stack,
        stack.client() as client,
    ):
        app = App(client, stack.books)
        assert app.get("/api/book") == {
            "today": str(date.today()),
            "main": None,
            "assets": [],
            "banks": [],
            "problem": None,
        }
        overview = app.get("/api/accounts")
        assert overview["accounts"] == overview["banks"] == overview["assets"] == []
        assert overview["total"]["value"] is None

        # Creating the books is all that has happened, and it can't be undone.
        [created] = app.changes()
        assert created["can_undo"] is False
        app.refused("POST", f"/api/history/{created['id']}/undo", {}, status=409)

        account = app.send("POST", "/api/accounts", {"name": "Wallet", "kind": "other"})
        app.update(account["id"], asset="CHF", quantity="120.50")
        app.send("PUT", "/api/book/main", {"symbol": "CHF"})
        assert number(app.get("/api/accounts")["total"]["value"]) == Decimal("120.50")
        assert stack.books.balance(account["id"]) == {"CHF": Decimal("120.50")}
        before = stack.books.files(), app.changes()
        assert [c["can_undo"] for c in before[1]] == [True, True, True, False]

    with (
        run_live_stack(
            tmp_path / "second", books=folder, log_filename="acceptance-restart.log"
        ) as stack,
        stack.client() as client,
    ):
        app = App(client, stack.books)
        assert held(app.account(account["id"])) == {"CHF": Decimal("120.50")}
        assert (stack.books.files(), app.changes()) == before
