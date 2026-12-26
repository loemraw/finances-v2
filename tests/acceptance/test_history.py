"""The list of changes, undoing one, and books that someone edits by hand."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from .driver import ASSETS, App, Folder, held, number, total

SAVINGS = "Assets:Ally Bank:Savings"
CHECKING = "Assets:Ally Bank:Checking"

Write = tuple[str, str, dict[str, Any], dict[str, str]]


def start(books: Folder) -> None:
    books.fill(
        accounts=f"{ASSETS}account {SAVINGS}  ; kind:savings, bank:Ally Bank, everyday:\n"
        f"account {CHECKING}  ; kind:checking, bank:Ally Bank, everyday:\n"
        "account Equity:Start\n",
        entries=f"{books.day(-9)} Start  ; id:start\n"
        f"    {SAVINGS}  100 USD\n    Equity:Start",
    )


def pages(app: App, limit: int) -> list[list[dict[str, Any]]]:
    found: list[list[dict[str, Any]]] = []
    before = None
    while True:
        params = {"before": before} if before else {}
        page = app.get("/api/history", limit=limit, **params)
        found.append(page["changes"])
        before = page["next"]
        if before is None:
            return found
        assert len(page["changes"]) == limit


def test_every_change_is_listed_newest_first(app: App, books: Folder) -> None:
    start(books)
    app.update(SAVINGS, asset="USD", quantity="120")
    app.send("PATCH", "/api/account", {"last4": "7777"}, id=SAVINGS)

    [patched, updated, *_] = app.changes()
    assert "last4:7777" in patched["diff"] and "accounts.journal" in patched["diff"]
    assert "120" in updated["diff"] and "transactions/" in updated["diff"]
    for change in (patched, updated):
        assert change["message"].strip()
        assert change["can_undo"] is True
        at = datetime.fromisoformat(change["at"])
        assert abs(datetime.now(UTC) - at) < timedelta(minutes=5)

    # Pages of any size give the same list, down to the change that created the books.
    everything = [change for page in pages(app, 50) for change in page]
    assert [change for page in pages(app, 3) for change in page] == everything
    assert len({change["id"] for change in everything}) == len(everything)
    times = [datetime.fromisoformat(change["at"]) for change in everything]
    assert times == sorted(times, reverse=True)
    undoable = [change["can_undo"] for change in everything]
    assert undoable == [True] * (len(everything) - 1) + [False]
    first = everything[-1]["id"]
    app.refused("POST", f"/api/history/{first}/undo", {}, status=409)

    # Looking changes nothing.
    head = books.head()
    for path in ("/api/book", "/api/accounts", "/api/history"):
        app.get(path)
    assert books.head() == head


def test_undo_leaves_later_changes_alone(app: App, books: Folder) -> None:
    start(books)
    # The first update ever, of something new. What it declares is used by the next ones.
    when = books.day(-5)
    app.update(SAVINGS, asset="SOL", quantity="3", price="20", date=when)
    first = app.changes()[0]
    app.update(CHECKING, asset="SOL", quantity="2", date=when)
    app.update(CHECKING, asset="USD", quantity="30", date=when)
    assert total(app.get("/api/accounts")) == (Decimal(230), [])  # 100 + 5 * 20 + 30

    app.undo(first["id"])

    # Its entry and its price are gone, and the later ones are as they were.
    assert held(app.account(SAVINGS)) == books.balance(SAVINGS) == {"USD": Decimal(100)}
    amounts = {"USD": Decimal(30), "SOL": Decimal(2)}
    assert held(app.account(CHECKING)) == books.balance(CHECKING) == amounts
    unexplained = {"USD": Decimal(-30), "SOL": Decimal(-2)}
    assert books.balance("Equity:Unexplained changes") == unexplained
    assert books.prices() == set()
    assert total(app.get("/api/accounts")) == (Decimal(130), ["SOL"])

    # An undo is a change like any other.
    undone = app.changes()[0]
    assert undone["can_undo"] is True
    app.undo(undone["id"])
    assert held(app.account(SAVINGS)) == {"USD": Decimal(100), "SOL": Decimal(3)}
    assert total(app.get("/api/accounts")) == (Decimal(230), [])


def test_undo_is_refused_once_something_later_depends_on_it(
    app: App, books: Folder
) -> None:
    start(books)

    # The same entry changed again.
    app.send("PATCH", "/api/account", {"last4": "1111"}, id=SAVINGS)
    first = app.changes()[0]
    app.send("PATCH", "/api/account", {"last4": "2222"}, id=SAVINGS)
    app.refused("POST", f"/api/history/{first['id']}/undo", {}, status=409)
    assert app.account(SAVINGS)["last4"] == "2222"

    # An account that is in use by now.
    body = {"name": "New", "bank": "Chase", "kind": "savings"}
    account = app.send("POST", "/api/accounts", body)
    created = app.changes()[0]
    app.update(account["id"], asset="USD", quantity="5")
    app.refused("POST", f"/api/history/{created['id']}/undo", {}, status=409)

    # From the last change back, it works.
    app.undo(app.changes()[0]["id"])
    app.undo(created["id"])
    assert account["id"] not in app.accounts()

    app.refused("POST", "/api/history/0123456789abcdef/undo", {}, status=404)


def test_changes_made_by_hand_show_up_at_once(app: App, books: Folder) -> None:
    start(books)
    assert total(app.get("/api/accounts")) == (Decimal(100), [])
    before = app.changes()
    file = f"transactions/{books.day()[:4]}.journal"

    books.append(
        file,
        f"\n{books.day()} By hand\n    {CHECKING}  12.34 USD\n    {SAVINGS}\n",
    )

    assert held(app.account(CHECKING)) == {"USD": Decimal("12.34")}
    [entry] = app.register(CHECKING, "USD")["entries"]
    assert (entry["description"], entry["is_update"]) == ("By hand", False)
    assert "By hand" in app.get(f"/api/entries/{entry['id']}")["text"]
    now = app.changes()
    assert now[1]["id"] == before[0]["id"]
    assert "By hand" in now[0]["diff"]

    # The same number of characters, as an editor would save it.
    books.edit(file, "12.34 USD", "56.78 USD")
    books.edit("accounts.journal", "kind:savings", "kind:loan")
    account = app.account(SAVINGS)
    assert held(account) == {"USD": Decimal("43.22")}
    assert account["kind"] == "loan"

    # A write by the app comes after it, as a change of its own.
    books.edit("accounts.journal", "kind:loan", "kind:loan, last4:9999")
    app.send("PATCH", "/api/account", {"everyday": False}, id=SAVINGS)
    [by_app, by_hand, *_] = app.changes()
    assert "+" in by_hand["diff"] and "last4:9999" in by_hand["diff"]
    app.undo(by_app["id"])
    account = app.account(SAVINGS)
    assert (account["everyday"], account["last4"]) == (True, "9999")

    app.undo(app.changes()[2]["id"])
    assert app.account(SAVINGS)["last4"] is None


def test_books_that_no_longer_pass_the_check(app: App, books: Folder) -> None:
    start(books)
    writes = writes_that_work(app, books)
    file = f"transactions/{books.day()[:4]}.journal"
    mistake = (
        f"{books.day()} Typo\n    Assets:Ally Bank:Chekcing  5 USD\n    {SAVINGS}\n"
    )
    line = books.text(file).count("\n") + 1
    books.append(file, mistake)

    # The message is hledger's, and says where to look.
    problem = app.get("/api/book")["problem"]
    assert "Assets:Ally Bank:Chekcing" in problem
    assert f"{file}:{line}" in problem
    assert str(books.path) not in problem

    # hledger can still read them, so they are still shown.
    assert held(app.account(SAVINGS)) == {"USD": Decimal(95)}
    assert number(app.get("/api/accounts")["total"]["value"]) >= 95
    assert app.changes()

    # Nothing can be written, and the mistake stays as it was typed.
    refused_while_broken(app, books, writes, because="Assets:Ally Bank:Chekcing")

    books.edit(file, "Chekcing", "Checking")
    assert app.get("/api/book")["problem"] is None
    app.send("PATCH", "/api/account", {"last4": "1"}, id=SAVINGS)
    assert held(app.account(CHECKING)) == {"USD": Decimal(5)}


def test_books_that_hledger_cannot_read(app: App, books: Folder) -> None:
    start(books)
    writes = writes_that_work(app, books)
    file = f"transactions/{books.day()[:4]}.journal"
    line = books.text(file).count("\n") + 1
    books.append(file, "this is not a transaction\n")

    problem = app.get("/api/book")["problem"]
    assert f"{file}:{line}" in problem
    assert str(books.path) not in problem
    assert app.client.get("/api/accounts").status_code < 500
    refused_while_broken(app, books, writes, because=f"{file}:{line}")

    books.edit(file, "this is not a transaction\n", "")
    assert app.get("/api/book")["problem"] is None
    app.send("PATCH", "/api/account", {"last4": "1"}, id=SAVINGS)
    assert held(app.account(SAVINGS)) == {"USD": Decimal(100)}


def writes_that_work(app: App, books: Folder) -> list[Write]:
    """One of each kind, to try again once the books are broken."""
    app.send("PATCH", "/api/account", {"last4": "5555"}, id=CHECKING)
    change = app.changes()[0]["id"]
    text = app.get("/api/entries/start")["text"]
    update = {"asset": "USD", "quantity": "1", "date": books.day()}
    return [
        ("POST", "/api/accounts", {"name": "New", "kind": "other"}, {}),
        ("PATCH", "/api/account", {"last4": "1"}, {"id": SAVINGS}),
        ("POST", "/api/account/updates", update, {"id": SAVINGS}),
        ("DELETE", "/api/entries/start", {"expected": text}, {}),
        ("POST", f"/api/history/{change}/undo", {}, {}),
    ]


def refused_while_broken(
    app: App, books: Folder, writes: list[Write], *, because: str
) -> None:
    """Every write says what hledger says, and leaves the files as they were typed."""
    files, head = books.files(), books.head()
    for method, path, body, params in writes:
        response = app.client.request(method, path, json=body, params=params)
        assert response.status_code == 422, response.text
        assert because in response.json()["detail"]
        assert str(books.path) not in response.text
        assert (books.files(), books.head()) == (files, head)
