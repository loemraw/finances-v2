"""Unit tests for the local SimpleFIN and Plaid HTTP boundary fake harnesses."""

from __future__ import annotations

import base64
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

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


def test_plaid_fake_state_and_failure_injection(tmp_path: Path) -> None:
    srv = plaid.make_server("127.0.0.1", 0, tmp_path / "plaid.json")
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        assert httpx.get(f"{base}/_health").status_code == 200
        assert httpx.post(f"{base}/accounts/get", json={}).json()["accounts"] == []

        httpx.post(
            f"{base}/_control/set-state",
            json={"accounts": [{"account_id": "p-1", "name": "Brokerage"}]},
        )
        assert len(httpx.post(f"{base}/accounts/get", json={}).json()["accounts"]) == 1

        httpx.post(f"{base}/_control/fail", json={"mode": "500"})
        assert httpx.post(f"{base}/accounts/get", json={}).status_code == 500

        httpx.post(f"{base}/_control/reset", json={})
        assert httpx.post(f"{base}/accounts/get", json={}).status_code == 200
    finally:
        srv.shutdown()
        srv.server_close()


def test_plaid_fake_multi_item_state_errors_pages_and_request_log(
    tmp_path: Path,
) -> None:
    srv = plaid.make_server("127.0.0.1", 0, tmp_path / "plaid.json")
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        creds = {"client_id": "cid", "secret": "sec"}

        assert httpx.post(f"{base}/link/token/create", json={}).status_code == 400
        link = httpx.post(f"{base}/link/token/create", json=creds).json()
        assert link["link_token"].startswith("link-sandbox-")

        exchanged = httpx.post(
            f"{base}/item/public_token/exchange",
            json={**creds, "public_token": "pub-1"},
        ).json()
        assert exchanged["access_token"] == "access-sandbox-pub-1"
        assert exchanged["item_id"] == "item-pub-1"

        token = "access-sandbox-a"
        httpx.post(
            f"{base}/_control/set-state",
            json={
                "institutions": {
                    "ins_1": {"institution_id": "ins_1", "name": "Bank One"}
                },
                "items": {
                    token: {
                        "item": {"item_id": "item-a", "products": ["transactions"]},
                        "accounts": [{"account_id": "acc-a"}],
                        "sync_pages": {
                            "": {
                                "added": [{"transaction_id": "t1"}],
                                "next_cursor": "c1",
                                "has_more": True,
                                "mutation_fail_times": 1,
                            },
                            "c1": {
                                "added": [{"transaction_id": "t2"}],
                                "next_cursor": "c2",
                            },
                        },
                        "endpoint_errors": {
                            "/accounts/balance/get": {
                                "status": 400,
                                "error_type": "ITEM_ERROR",
                                "error_code": "ITEM_LOGIN_REQUIRED",
                                "error_message": "login required",
                                "once": True,
                            }
                        },
                    }
                },
            },
        )
        httpx.post(f"{base}/_control/clear-requests", json={})

        inst = httpx.post(
            f"{base}/institutions/get_by_id", json={"institution_id": "ins_1"}
        )
        assert inst.json()["institution"]["name"] == "Bank One"
        unknown_inst = httpx.post(
            f"{base}/institutions/get_by_id", json={"institution_id": "x"}
        )
        assert unknown_inst.json()["error_code"] == "INVALID_INSTITUTION"

        item_body = {"access_token": token}
        assert (
            httpx.post(f"{base}/item/get", json=item_body).json()["item"]["item_id"]
            == "item-a"
        )
        accounts = httpx.post(f"{base}/accounts/get", json=item_body).json()
        assert accounts["accounts"] == [{"account_id": "acc-a"}]

        failed = httpx.post(f"{base}/accounts/balance/get", json=item_body)
        assert failed.status_code == 400
        assert failed.json()["error_code"] == "ITEM_LOGIN_REQUIRED"
        assert (
            httpx.post(f"{base}/accounts/balance/get", json=item_body).status_code
            == 200
        )

        mutated = httpx.post(f"{base}/transactions/sync", json=item_body)
        assert (
            mutated.json()["error_code"]
            == "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
        )
        page1 = httpx.post(
            f"{base}/transactions/sync", json={**item_body, "cursor": None}
        ).json()
        assert (page1["next_cursor"], page1["has_more"]) == ("c1", True)
        page2 = httpx.post(
            f"{base}/transactions/sync", json={**item_body, "cursor": "c1"}
        ).json()
        assert [t["transaction_id"] for t in page2["added"]] == ["t2"]
        idle = httpx.post(
            f"{base}/transactions/sync", json={**item_body, "cursor": "c2"}
        ).json()
        assert (idle["added"], idle["next_cursor"], idle["has_more"]) == (
            [],
            "c2",
            False,
        )

        httpx.post(
            f"{base}/_control/set-state",
            json={
                "endpoint_errors": {"/item/public_token/exchange": {"mode": "network"}}
            },
        )
        with pytest.raises(httpx.TransportError):
            httpx.post(f"{base}/item/public_token/exchange", json={"public_token": "p"})

        assert httpx.post(f"{base}/item/remove", json=item_body).status_code == 200
        revoked = httpx.post(f"{base}/accounts/get", json=item_body)
        assert revoked.json()["error_code"] == "ITEM_NOT_FOUND"

        recorded = httpx.get(f"{base}/_control/requests").json()["requests"]
        assert recorded[0] == {
            "method": "POST",
            "path": "/institutions/get_by_id",
            "body": {"institution_id": "ins_1"},
        }
        assert [r["path"] for r in recorded][-2:] == ["/item/remove", "/accounts/get"]
        assert httpx.post(f"{base}/_control/clear-requests", json={}).json() == {
            "status": "cleared"
        }
        assert httpx.get(f"{base}/_control/requests").json() == {"requests": []}
    finally:
        srv.shutdown()
        srv.server_close()


def test_plaid_fake_delays_one_answer_and_keeps_serving_others(tmp_path: Path) -> None:
    srv = plaid.make_server("127.0.0.1", 0, tmp_path / "plaid.json")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        body = {"access_token": "access-sandbox-slow"}
        delay = 0.5
        item = {"item": {"item_id": "slow"}, "endpoint_delays": {"/item/get": delay}}
        httpx.post(
            f"{base}/_control/set-state", json={"items": {body["access_token"]: item}}
        )

        with ThreadPoolExecutor() as pool:
            started = time.monotonic()
            slow = pool.submit(httpx.post, f"{base}/item/get", json=body)
            recorded: list[str] = []
            while not recorded and time.monotonic() - started < 5:
                log = httpx.get(f"{base}/_control/requests").json()["requests"]
                recorded = [r["path"] for r in log]
            assert httpx.post(f"{base}/accounts/get", json=body).status_code == 200
            assert not slow.done()
            assert recorded == ["/item/get"]
            assert slow.result().json()["item"]["item_id"] == "slow"
            assert time.monotonic() - started >= delay
    finally:
        srv.shutdown()
        srv.server_close()
