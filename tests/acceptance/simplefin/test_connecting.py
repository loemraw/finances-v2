"""Connecting SimpleFIN, and keeping the access to it safe."""

from __future__ import annotations

import base64
import re
import subprocess
from pathlib import Path

import httpx
from cryptography.fernet import Fernet

from ..conftest import LiveStack
from ..driver import number
from .bank import CHECKING, Bank, SimpleFIN, account, midnight, moved, shares

CONNECT = "/api/connections/simplefin"


def encoded(address: str) -> str:
    return base64.b64encode(address.encode()).decode()


def everyone(bank: Bank) -> None:
    yesterday = midnight(bank.day(-1))
    held = [shares("VTI", "10", "3000.00"), shares("BND", "5", "350.00")]
    bank.reports(
        account("Checking", "1204.50", **{"balance-date": yesterday}),
        account("Card", "-310.00"),
        account("Brokerage", "3500.00", bank="Summit Investments", holdings=held),
    )


def test_connecting_lists_the_accounts(bank: Bank) -> None:
    everyone(bank)
    bank.app.get("/api/book")
    before = bank.books.files(), bank.books.head()

    connection = bank.connect()

    assert connection["provider"] == "simplefin"
    assert "River Bank" in connection["name"]
    assert "Summit Investments" in connection["name"]
    assert (connection["synced"], connection["problem"]) == (None, None)
    found = {a["name"]: a for a in connection["accounts"]}
    assert {name: (a["bank"], a["holdings"]) for name, a in found.items()} == {
        "Checking": ("River Bank", 0),
        "Card": ("River Bank", 0),
        "Brokerage": ("Summit Investments", 2),
    }
    balance = found["Checking"]["balance"]
    assert (balance["asset"], number(balance["quantity"])) == ("USD", number("1204.50"))
    assert found["Checking"]["balance_date"] == bank.day(-1)
    for each in found.values():  # all start at "Leave it out"
        assert (each["account"], each["problem"]) == (None, None)

    # Looking at it again asks nobody, and none of this is in the books.
    asked = bank.asked()
    assert bank.connection() == connection
    assert bank.asked() == asked
    assert (bank.books.files(), bank.books.head()) == before


def test_a_token_works_once(bank: Bank) -> None:
    token = bank.token()
    # As it may arrive from a mail or a terminal.
    pasted = f"  {token[:30]}\n   {token[30:60]} \r\n{token[60:]}\n\n"
    first = bank.app.client.post(CONNECT, json={"token": pasted})
    assert first.status_code == 201, first.text

    for refused in (token, encoded(f"{bank.url}/simplefin/claim/MADEUP")):
        why = bank.app.refused("POST", CONNECT, {"token": refused}, status=409).lower()
        assert "used" in why and "wrong" in why and "disable" in why
    assert bank.connection()["id"] == first.json()["id"]


def test_what_isnt_a_token_is_refused(bank: Bank, elsewhere: SimpleFIN) -> None:
    for token in (
        "",
        "hello there",
        encoded("hello there"),
        encoded("file:///etc/hosts"),
        encoded("https://bank.example:99999/simplefin/claim/ABC"),
        encoded("http://bank.example/simplefin/claim/ABC"),
        elsewhere.token(),  # http, and not the address in the settings
        f"{bank.url}/simplefin/claim/ABC",  # not in base64
    ):
        bank.app.refused("POST", CONNECT, {"token": token}, status=422)

    assert bank.asked("/claim") == elsewhere.asked("/claim") == []
    assert bank.app.get("/api/connections") == {"connections": []}


def test_the_access_is_never_sent_elsewhere(bank: Bank, elsewhere: SimpleFIN) -> None:
    # A token that's exchanged for an address without https.
    address = elsewhere.url.replace("://", "://someone:secret@") + "/simplefin"
    bank.tell("set-state", access_url=address)
    body = {"token": bank.token()}
    assert bank.app.client.post(CONNECT, json=body).is_error
    bank.tell("set-state", access_url=None)

    # An answer that says to ask somewhere else.
    for connection in bank.app.get("/api/connections")["connections"]:
        bank.app.without_content("DELETE", f"/api/connections/{connection['id']}", {})
    bank.connect()
    bank.tell("set-state", redirect=f"{elsewhere.url}/simplefin/accounts")
    bank.sync_fails()

    assert elsewhere.asked() == []


def test_the_access_is_saved_before_anything_else(bank: Bank) -> None:
    """The token is used up by then, so losing it would mean starting over at SimpleFIN."""
    everyone(bank)
    bank.tell("fail", mode="500")
    bank.app.client.post(CONNECT, json={"token": bank.token()})
    assert bank.connection()["synced"] is None

    bank.tell("fail", mode=None)
    bank.sync()
    assert set(bank.problems()) == {"Checking", "Card", "Brokerage"}
    assert bank.connection()["problem"] is None


def test_a_restart_changes_nothing(bank: Bank, live_stack: LiveStack) -> None:
    bank.reports(account("Checking", "90.00", moved("1", bank.day(-3), "-10", "Kiosk")))
    bank.start("Checking")
    before = bank.connection()

    live_stack.restart()

    assert bank.connection() == before
    assert before["synced"] is not None
    assert bank.sync()["added"] == 0


def test_disconnecting(bank: Bank, live_stack: LiveStack) -> None:
    bank.reports(account("Checking", "90.00", moved("1", bank.day(-3), "-10", "Kiosk")))
    bank.start("Checking")
    held, listed = bank.books.balances(), bank.listed()
    gone = f"/api/connections/{bank.connection()['id']}"
    asked = bank.asked()

    bank.app.without_content("DELETE", gone, {})

    assert bank.app.get("/api/connections") == {"connections": []}
    assert kept(live_stack, bank.given()) == set()
    assert (bank.books.balances(), bank.listed()) == (held, listed)
    assert bank.app.account(CHECKING)["bank_says"] is None  # by hand from now on
    bank.app.refused("POST", f"{gone}/sync", {}, status=404)
    assert bank.asked() == asked


def test_the_access_never_shows(bank: Bank, live_stack: LiveStack) -> None:
    """Whatever happens: not in the books or their history, an answer, the log, or a file."""
    answers: list[str] = []

    def keep(response: httpx.Response) -> None:
        response.read()
        answers.append(f"{response.headers}\n{response.text}")

    bank.app.client.event_hooks["response"].append(keep)
    bank.reports(account("Checking", "90.00", moved("1", bank.day(-3), "-10", "Kiosk")))
    post, put = bank.app.client.post, bank.app.client.put

    # Requests that go wrong with a good token in them, and one that works.
    token = bank.token()
    tokens = [token]
    for body in ({"tokn": token}, {"token": token, "x": 1}, {"token": [token]}, token):
        assert post(CONNECT, json=body).status_code == 422
    assert post(CONNECT, json={"token": token}).status_code == 201
    assert post(CONNECT, json={"token": token}).status_code == 409
    bank.add(bank.choices("Checking"), since=-30)

    given = bank.given()
    assert kept(live_stack, given) == set(given.values())

    # Everything that can go wrong at SimpleFIN.
    path = f"/api/connections/{bank.connection()['id']}"
    for mode in ("401", "402", "403", "500", "network", "halfway", "garbage"):
        bank.tell("fail", mode=mode)
        post(f"{path}/sync", json={})
        bank.connection()
    bank.tell("fail", mode=None)

    # And when it repeats the access in its messages.
    [(user, password)] = given.items()
    address = bank.url.replace("://", f"://{user}:{password}@")
    about = {"conn_id": "CON-river", "account_id": "ACT-Checking"}
    errors = [
        {"code": "gen.x", "msg": f"Kaput at {address}/simplefin"},
        {"code": "act.x", "msg": f"Broken with {password}"} | about,
        {"code": "act.x", "msg": f"Broken with {encoded(f'{user}:{password}')}"}
        | about,
    ]
    bank.reports(account("Checking", "90.00"), errors=errors)
    connection = bank.sync()["connection"]
    assert "Kaput" in connection["problem"]["message"]
    assert "Broken" in connection["accounts"][0]["problem"]["message"]

    bank.reports(account("Checking", "90.00"))
    bank.tell("revoke")
    post(f"{path}/sync", json={})
    tokens.append(bank.token())
    assert put(f"{path}/token", json={"token": tokens[1]}).is_success
    assert put(f"{path}/token", json={"token": tokens[1]}).status_code == 409
    given |= bank.given()
    assert len(given) == 2
    bank.sync()
    bank.app.changes()
    bank.app.without_content("DELETE", path, {})

    addresses = [base64.b64decode(each).decode() for each in tokens]
    logins = [encoded(f"{user}:{password}") for user, password in given.items()]
    secret = [
        *tokens,
        *(address.rpartition("/")[2] for address in addresses),
        *given,
        *given.values(),
        *logins,
    ]
    assert len(set(secret)) == 10
    places = {
        "an answer": "\n".join(answers).encode(),
        "the log": live_stack.log_path.read_bytes(),
        "the history": everything_in_git(bank.books.path),
    } | {
        str(path): path.read_bytes()
        for path in live_stack.workdir.rglob("*")
        if path.is_file() and path.name != "simplefin.json"  # the stand-in's own
    }
    assert b"Kiosk" in places["the history"]
    assert b"/api/connections/simplefin" in places["the log"]
    shown = {
        where
        for where, content in places.items()
        if any(each.encode() in content for each in secret)
    }
    assert shown == set()


def everything_in_git(folder: Path) -> bytes:
    """Every object, also those that no commit has any more."""
    command = ["git", "-C", str(folder), "cat-file", "--batch-all-objects", "--batch"]
    return subprocess.run(command, check=True, capture_output=True).stdout


def kept(stack: LiveStack, given: dict[str, str]) -> set[str]:
    """Which passwords the app has in its files. It takes the app's key to read them."""
    key = Fernet((stack.workdir / "fernet.key").read_text().strip())
    found = set()
    for path in stack.connections.rglob("*"):
        if path.is_file():
            assert path.stat().st_mode & 0o077 == 0, f"others can read {path}"
            content = path.read_bytes()
            for each in (*given, *given.values()):
                assert each.encode() not in content, f"{path} has it in plain text"
            for locked in re.findall(rb"gAAAAA[\w=-]+", content):
                opened = key.decrypt(locked).decode()
                found |= {each for each in given.values() if each in opened}
    return found
