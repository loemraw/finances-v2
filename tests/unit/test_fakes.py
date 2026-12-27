"""The stand-in for SimpleFIN, and the one between the app and Plaid's sandbox."""

from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Iterator
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from dev.fakes import plaid, simplefin

DAY = 24 * 60 * 60


@pytest.fixture
def bridge(tmp_path: Path) -> Iterator[httpx.Client]:
    """The stand-in for SimpleFIN."""
    srv = simplefin.make_server("127.0.0.1", 0, tmp_path / "sfin.json")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{srv.server_address[1]}") as http:
            yield http
    finally:
        srv.shutdown()
        srv.server_close()


def connect(bridge: httpx.Client) -> str:
    """The address of the accounts, with the user and the password in it."""
    token = bridge.get("/simplefin/create").text
    claimed = bridge.post(base64.b64decode(token).decode())
    assert claimed.status_code == 200
    return f"{claimed.text}/accounts"


def test_simplefin_exchanges_a_token_once(bridge: httpx.Client) -> None:
    token = bridge.post("/_control/token", json={}).json()["token"]
    claim = base64.b64decode(token).decode()
    access = bridge.post(claim)
    assert access.status_code == 200
    assert bridge.post(claim).status_code == 403
    assert bridge.post("/simplefin/claim/MADEUP").status_code == 403

    params = {"version": "2"}
    assert bridge.get(f"{access.text}/accounts", params=params).status_code == 200
    assert bridge.get("/simplefin/accounts", params=params).status_code == 403
    wrong = bridge.get("/simplefin/accounts", params=params, auth=("someone", "else"))
    assert wrong.status_code == 403

    bridge.post("/_control/revoke", json={})
    assert bridge.get(f"{access.text}/accounts", params=params).status_code == 403


def test_simplefin_answers_for_the_dates_asked(bridge: httpx.Client) -> None:
    now = int(time.time())
    days = (0, 10, 44, 60, 89, 100)
    transactions = [{"id": str(n), "posted": now - n * DAY} for n in days]
    waiting = {"id": "waiting", "posted": 0, "pending": True}
    account = {"id": "a", "balance": "1.00", "transactions": [*transactions, waiting]}
    bridge.post("/_control/set-state", json={"accounts": [account]})
    address = connect(bridge)

    def ask(**dates: int) -> tuple[list[str], list[str]]:
        """Which transactions there are, and the codes of the errors."""
        params = {name.replace("_", "-"): value for name, value in dates.items()}
        answer = bridge.get(address, params={"version": 2, **params}).json()
        [found] = answer["accounts"]
        errors = [error["code"] for error in answer["errlist"]]
        return [t["id"] for t in found["transactions"]], errors

    assert ask(start_date=now - 45 * DAY) == (["0", "10", "44"], [])
    # The end isn't included.
    span = {"start_date": now - 60 * DAY, "end_date": now - 10 * DAY}
    assert ask(**span) == (["44", "60"], ["gen.api"])
    assert ask(start_date=now - 101 * DAY)[0] == ["0", "10", "44", "60", "89"]
    assert ask(start_date=now - DAY, pending=1) == (["0", "waiting"], [])
    assert ask(balances_only=1) == ([], [])

    asked = bridge.get("/_control/requests").json()["requests"]
    assert [request["path"] for request in asked] == ["/claim"] + ["/accounts"] * 5
    assert asked[2]["query"] == {
        "version": "2",
        "start-date": str(span["start_date"]),
        "end-date": str(span["end_date"]),
    }


def test_simplefin_fails_as_told(bridge: httpx.Client) -> None:
    address = f"{connect(bridge)}?version=2"

    bridge.post("/_control/fail", json={"mode": "401"})  # as `just explore` sends it
    assert bridge.get(address).status_code == 401
    bridge.post("/_control/fail", json={"mode": "500", "after": 1})
    assert [bridge.get(address).status_code for _ in range(3)] == [200, 500, 500]
    for mode in ("network", "halfway"):
        bridge.post("/_control/fail", json={"mode": mode})
        with pytest.raises(httpx.RemoteProtocolError):
            bridge.get(address)

    # Starting over keeps the access, so the app stays connected.
    error = {"code": "con.auth", "msg": "Log in", "conn_id": "CON-river"}
    bridge.post("/_control/set-state", json={"errlist": [error]})
    bridge.post("/_control/fail", json={"mode": None})
    assert error in bridge.get(address).json()["errlist"]
    bridge.post("/_control/reset", json={})
    assert error not in bridge.get(address).json()["errlist"]


def test_simplefin_starts_with_accounts_that_add_up(bridge: httpx.Client) -> None:
    since = int(time.time()) - 40 * DAY
    params = {"version": 2, "start-date": since}
    answer = bridge.get(connect(bridge), params=params).json()

    found = {account["id"]: account for account in answer["accounts"]}
    names = {"ACT-checking", "ACT-savings", "ACT-card", "ACT-brokerage"}
    assert found.keys() == names
    banks = {connection["conn_id"] for connection in answer["connections"]}
    assert {account["conn_id"] for account in found.values()} == banks
    assert all(account["transactions"] for account in found.values())
    assert answer["errlist"] == []
    # It's owed, and the shares are part of the balance.
    assert -2000 < float(found["ACT-card"]["balance"]) < 0
    brokerage = found["ACT-brokerage"]
    held = sum(float(holding["market_value"]) for holding in brokerage["holdings"])
    assert 0 < held < float(brokerage["balance"])

    # A month later, only new transactions have changed the balances.
    now = time.time()
    before = {a["id"]: a for a in simplefin.made_up_accounts(now)}
    for account in simplefin.made_up_accounts(now + 30 * DAY):
        old = before[account["id"]]
        known = {transaction["id"] for transaction in old["transactions"]}
        new = [t for t in account["transactions"] if t["id"] not in known]
        change = sum(Decimal(transaction["amount"]) for transaction in new)
        assert Decimal(old["balance"]) + change == Decimal(account["balance"])


# --- Between the app and Plaid ----------------------------------------------------------------

KEYS = {"client_id": "the-id", "secret": "the-secret"}


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Answers in place of Plaid's sandbox, by path. It never leaves this computer."""
    answers: dict[str, Any] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            answer = answers.get(self.path, {"asked": body})
            answer = answer(body) if callable(answer) else answer
            raw = json.dumps(answer).encode()
            self.send_response(400 if "error_code" in answer else 200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(plaid, "SANDBOX", f"http://127.0.0.1:{server.server_port}")
    try:
        yield answers
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def between(sandbox: dict[str, Any]) -> Iterator[httpx.Client]:
    server = plaid.make_server("127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with httpx.Client(base_url=url) as http:
            for access in ("access-0", "access-1"):
                sandbox["/item/public_token/exchange"] = {"access_token": access}
                http.post("/item/public_token/exchange", json=KEYS)
            yield http
    finally:
        server.shutdown()
        server.server_close()


def test_plaid_passes_on_and_fails_as_told(
    between: httpx.Client, sandbox: dict[str, Any]
) -> None:
    first, second = (KEYS | {"access_token": f"access-{n}"} for n in range(2))
    assert between.post("/accounts/get", json=first).json() == {"asked": first}
    sandbox["/item/get"] = {"error_code": "ITEM_NOT_FOUND"}
    answer = between.post("/item/get", json=first)
    assert (answer.status_code, answer.json()) == (400, sandbox["/item/get"])

    def fail(**how: Any) -> None:
        assert between.post("/_control/fail", json=how).status_code == 200

    def status(path: str, body: dict[str, Any]) -> int:
        return between.post(path, json=body).status_code

    fail(code="ITEM_LOGIN_REQUIRED", bank=0)
    answer = between.post("/accounts/get", json=first).json()
    assert (answer["error_type"], answer["error_code"]) == (
        "ITEM_ERROR",
        "ITEM_LOGIN_REQUIRED",
    )
    assert status("/accounts/get", second) == 200
    fail(code="RATE_LIMIT", status=429, path="/accounts/get", after=1)
    assert between.post("/_control/count", json={}).json() == {"count": 0}
    assert [status("/accounts/get", first) for _ in range(3)] == [200, 429, 429]
    assert between.post("/_control/count", json={}).json() == {"count": 2}
    assert status("/transactions/get", first) == 200
    fail(code="network")
    with pytest.raises(httpx.RemoteProtocolError):
        between.post("/accounts/get", json=first)
    assert status("/link/token/get", KEYS | {"link_token": "x"}) == 200
    between.post("/_control/reset", json={})
    assert status("/accounts/get", first) == 200

    ask = {"path": "/x", "bank": 0, "body": {"count": 1}}
    asked = between.post("/_control/ask", json=ask).json()["asked"]
    assert asked == first | {"count": 1}
    ask["bank"] = 7
    assert between.post("/_control/ask", json=ask).status_code == 502


def test_plaid_has_someone_at_its_page(
    between: httpx.Client, sandbox: dict[str, Any]
) -> None:
    page = {"hosted_link_url": "https://plaid.example/1", "link_token": "link-1"}
    sandbox["/link/token/create"] = page
    sandbox["/link/token/get"] = {"link_token": "link-1"}
    sandbox["/sandbox/public_token/create"] = {"public_token": "public-1"}
    sandbox["/institutions/get_by_id"] = {"institution": {"name": "Some Bank"}}
    between.post("/link/token/create", json=KEYS)

    def visits() -> list[Any]:
        body = KEYS | {"link_token": "link-1"}
        answer = between.post("/link/token/get", json=body).json()
        found: list[Any] = answer.get("link_sessions", [])
        return found

    assert visits() == []
    between.post("/_control/person", json={"does": "open"})
    assert "finished_at" not in visits()[0]
    between.post("/_control/person", json={"does": "give_up"})
    [left] = visits()
    assert left["exit"] and left["finished_at"]
    assert left["exit"]["metadata"]["link_session_id"] == left["link_session_id"]
    assert not left["results"]["item_add_results"]
    between.post("/_control/person", json={"does": "connect"})
    visit = visits()[1]
    [result] = visit["results"]["item_add_results"]
    assert visit["started_at"] < visit["finished_at"]
    assert not visit.get("exit")
    assert (result["public_token"], result["institution"]["name"]) == (
        "public-1",
        "Some Bank",
    )

    # A login again says that it worked before it's over, and what it was for at the end.
    page |= {"hosted_link_url": "https://plaid.example/2", "link_token": "link-2"}
    sandbox["/item/get"] = {"item": {"institution_id": "ins_1"}}
    between.post("/link/token/create", json=KEYS | {"access_token": "access-1"})

    def views() -> tuple[bool, bool, int]:
        body = KEYS | {"link_token": "link-2"}
        [visit] = between.post("/link/token/get", json=body).json()["link_sessions"]
        seen = {e["event_metadata"].get("view_name") for e in visit["events"]}
        added = visit["results"]["item_add_results"]
        return "CONNECTED" in seen, "finished_at" in visit, len(added)

    for until, seen in {
        "at_bank": (False, False, 0),
        "connected": (True, False, 0),
        "done": (True, True, 1),
    }.items():
        between.post("/_control/person", json={"does": "finish", "until": until})
        assert views() == seen

    def holds(text: str) -> list[str]:
        found: list[str] = between.post("/_control/holds", json={"text": text}).json()
        return found["found"]

    assert holds("nothing to see") == []
    text = "the-secret, access-1, public-1 and link-1"
    assert holds(text) == ["a key", "access", "public token", "link token"]


def test_plaid_changes_what_it_was_told(
    between: httpx.Client, sandbox: dict[str, Any]
) -> None:
    listed = [
        {"transaction_id": f"t{n}", "account_id": "a", "amount": n} for n in range(5)
    ]

    def page(body: dict[str, Any]) -> dict[str, Any]:
        start, count = body["options"]["offset"], body["options"]["count"]
        return {
            "transactions": listed[start : start + count],
            "total_transactions": len(listed),
        }

    sandbox["/transactions/get"] = page
    body = KEYS | {"access_token": "access-0"}

    def ask(offset: int) -> tuple[list[tuple[str, int]], int]:
        options = {"offset": offset, "count": 2}
        answer = between.post("/transactions/get", json=body | {"options": options})
        found = answer.json()
        sent = [(t["transaction_id"], t["amount"]) for t in found["transactions"]]
        return sent, found["total_transactions"]

    change = {"t2": {"transaction_id": "other", "amount": 9}}
    told = {"leave_out": ["t0"], "change": change, "answers": 1}
    between.post("/_control/transactions", json=told)
    assert ask(0) == ([("t1", 1), ("other", 9)], 4)
    assert ask(0) == ([("t0", 0), ("t1", 1)], 5)  # the next one is as it was

    old = {"account_id": "a", "balances": {"current": 5}}
    heard = {"transactions": {"last_successful_update": "today"}}
    sandbox["/accounts/get"] = {"accounts": [old]}
    sandbox["/item/get"] = {"status": heard}
    behind = {"heard": None, "balances": {"a": 3}}
    between.post("/_control/behind", json=behind)
    between.post("/_control/ids", json={"a": "b"})
    [account] = between.post("/accounts/get", json=body).json()["accounts"]
    assert account == {"account_id": "b", "balances": {"current": 3}}
    status = between.post("/item/get", json=body).json()["status"]
    assert status == {"transactions": {"last_successful_update": None}}
    sandbox["/transactions/sync"] = {"transactions_update_status": "COMPLETE"}
    between.post("/_control/behind", json={"history": "PART"})
    found = between.post("/transactions/sync", json=body).json()
    assert found == {"transactions_update_status": "PART"}
    assert between.post("/_control/count", json={}).json() == {"count": 1}
    between.post("/_control/hide", json={"accounts": ["a"]})
    assert between.post("/accounts/get", json=body).json() == {"accounts": []}
    assert ask(0) == ([], 0)
    # The app knows the new id, and the sandbox the old one.
    asked: list[Any] = []
    sandbox["/x"] = lambda body: asked.append(body["options"]) or {}
    between.post("/x", json=body | {"options": {"account_ids": ["b"]}})
    assert asked == [{"account_ids": ["a"]}]
