"""The list of changes, undoing one, and books that someone edits by hand."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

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
        assert (change["can_undo"], change["undone"]) == (True, False)
        at = datetime.fromisoformat(change["at"])
        assert abs(datetime.now(UTC) - at) < timedelta(minutes=5)

    # Pages of any size give the same list, down to the change that created the books.
    everything = [change for page in pages(app, 50) for change in page]
    assert [change for page in pages(app, 3) for change in page] == everything
    assert len({change["id"] for change in everything}) == len(everything)
    times = [datetime.fromisoformat(change["at"]) for change in everything]
    assert times == sorted(times, reverse=True)
    *later, first = everything
    assert (first["can_undo"], first["undone"]) == (False, False)
    # Other tests have undone some of these.
    assert all(change["can_undo"] is not change["undone"] for change in later)
    app.refused("POST", f"/api/history/{first['id']}/undo", {}, status=409)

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


def states(app: App, *changes: dict[str, Any]) -> list[tuple[bool, bool]]:
    """Whether each change is undone, and whether it can be."""
    now = {change["id"]: change for change in app.changes()}
    return [(now[c["id"]]["undone"], now[c["id"]]["can_undo"]) for c in changes]


DONE, UNDONE = (False, True), (True, False)


def test_an_undone_change_says_so_until_it_is_redone(app: App, books: Folder) -> None:
    start(books)
    app.update(SAVINGS, asset="USD", quantity="120")
    update = app.changes()[0]
    app.send("PATCH", "/api/account", {"last4": "7777"}, id=CHECKING)
    other = app.changes()[0]
    assert states(app, update, other) == [DONE, DONE]

    app.undo(update["id"])
    undo = app.changes()[0]
    assert undo["message"].startswith("Undo: ")
    assert states(app, update, other, undo) == [UNDONE, DONE, DONE]
    app.refused("POST", f"/api/history/{update['id']}/undo", {}, status=409)

    # Also on a page that doesn't hold the undo itself.
    page = app.get("/api/history", limit=1, before=other["id"])["changes"]
    assert [(c["id"], c["undone"]) for c in page] == [(update["id"], True)]

    app.undo(undo["id"])
    redo = app.changes()[0]
    assert redo["message"].startswith("Redo: ")
    assert "Undo" not in redo["message"]
    assert held(app.account(SAVINGS)) == {"USD": Decimal(120)}
    assert states(app, update, other, undo, redo) == [DONE, DONE, UNDONE, DONE]

    # And round again, from the change itself.
    app.undo(update["id"])
    assert held(app.account(SAVINGS)) == {"USD": Decimal(100)}
    assert states(app, update, other) == [UNDONE, DONE]


def test_undoing_one_of_two_changes_with_the_same_message(
    app: App, books: Folder
) -> None:
    start(books)
    app.update(SAVINGS, asset="USD", quantity="120")
    app.update(SAVINGS, asset="USD", quantity="120")
    [second, first, *_] = app.changes()
    assert first["message"] == second["message"]

    app.undo(first["id"])
    assert states(app, first, second) == [UNDONE, DONE]
    undo = app.changes()[0]

    app.undo(second["id"])
    assert states(app, first, second) == [UNDONE, UNDONE]
    assert held(app.account(SAVINGS)) == {"USD": Decimal(100)}

    # Both undos have the same message too. This one brings back only the first.
    assert undo["message"] == app.changes()[0]["message"]
    app.undo(undo["id"])
    assert states(app, first, second) == [DONE, UNDONE]


def test_messages_say_enough_to_find_a_mistake(app: App, books: Folder) -> None:
    start(books)

    def says(*parts: str) -> None:
        """The newest message holds these, however it writes thousands and minus signs."""
        message = app.changes()[0]["message"].replace(",", "").replace("\u2212", "-")
        assert [part for part in parts if part not in message] == [], message

    app.update(SAVINGS, asset="USD", quantity="33000.75")
    says("USD", "Savings", "Ally Bank", "33000.75")
    app.update(CHECKING, asset="USD", quantity="-450.25")
    says("USD", "Checking", "Ally Bank", "-450.25")
    app.update(CHECKING, asset="BTC", quantity="0.00000001", price="60000")
    says("BTC", "Checking", "Ally Bank", "0.00000001", "60000")

    app.update(SAVINGS, asset="VTI", price="301.12")
    says("VTI", "301.12", "USD")

    entry = app.register(SAVINGS, "USD")["entries"][0]
    text = app.get(f"/api/entries/{entry['id']}")["text"]
    app.delete(entry["id"], expected=text)
    says(entry["description"], books.day(), "Savings", "Ally Bank")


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


@pytest.mark.parametrize("body", [{"name": "Rainy day"}, {"bank": "Chase"}])
def test_a_new_name_is_not_undone_once_the_account_was_used_under_it(
    app: App, books: Folder, body: dict[str, str]
) -> None:
    """Otherwise the account would be split in two."""
    start(books)
    account = app.send("PATCH", "/api/account", body, id=SAVINGS)
    renaming = app.changes()[0]["id"]

    # What happens elsewhere doesn't matter.
    app.update(CHECKING, asset="USD", quantity="30")
    app.undo(renaming)
    assert held(app.account(SAVINGS)) == {"USD": Decimal(100)}
    assert account["id"] not in app.accounts()
    app.undo(app.changes()[0]["id"])  # so that it has the new name again

    def used() -> None:
        worth = total(app.get("/api/accounts"))
        app.refused("POST", f"/api/history/{renaming}/undo", {}, status=409)
        assert total(app.get("/api/accounts")) == worth
        assert SAVINGS not in app.accounts()

    app.update(account["id"], asset="USD", quantity="120")
    used()
    app.undo(app.changes()[0]["id"])

    # By hand, also in an account under it.
    file = f"transactions/{books.day()[:4]}.journal"
    entry = f"\n{books.day()} By hand\n    {{}}  5 USD\n    {CHECKING}\n"
    books.append(file, entry.format(account["id"]))
    used()
    books.edit(file, f"    {account['id']}  5 USD", f"    {account['id']}:Goals  5 USD")
    books.append("accounts.journal", f"account {account['id']}:Goals\n")
    used()

    # Changing it back on the account's page works instead, and takes everything along.
    old = {"name": "Savings", "bank": "Ally Bank"}
    app.send("PATCH", "/api/account", old, id=account["id"])
    assert books.balances(f"^{SAVINGS}") == {
        SAVINGS: {"USD": Decimal(100)},
        f"{SAVINGS}:Goals": {"USD": Decimal(5)},
    }


@pytest.mark.parametrize("own", [{"closed": "2026-03-01"}, {"last4": "1234"}])
def test_undoing_a_rename_says_nothing_about_another_account(
    app: App, books: Folder, own: dict[str, str]
) -> None:
    """With its old name back, it would be above the accounts of a bank with that name."""
    books.fill(accounts=ASSETS)
    app.send("POST", "/api/accounts", {"name": "Broker", "kind": "investments"})
    app.send("PATCH", "/api/account", own, id="Assets:Broker")
    app.send("PATCH", "/api/account", {"name": "Old broker"}, id="Assets:Broker")
    renaming = app.changes()[0]["id"]
    body = {"name": "Joint", "bank": "Broker", "kind": "investments"}
    joint = app.send("POST", "/api/accounts", body)["id"]
    app.update(joint, asset="USD", quantity="500")
    before = app.get("/api/accounts")
    assert total(before) == (Decimal(500), [])

    app.refused("POST", f"/api/history/{renaming}/undo", {}, status=409)

    assert app.get("/api/accounts") == before
    account = app.account(joint)
    assert (account["closed"], account["last4"]) == (None, None)
    assert held(account) == {"USD": Decimal(500)}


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
