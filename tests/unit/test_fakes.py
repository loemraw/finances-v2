"""Unit tests for the local SimpleFIN and Plaid HTTP boundary fake harnesses."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

from dev.fakes import plaid, simplefin


def test_simplefin_fake_state_and_failure_injection(tmp_path: Path) -> None:
    srv = simplefin.make_server("127.0.0.1", 0, tmp_path / "sfin.json")
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        assert httpx.get(f"{base}/_health").status_code == 200
        assert httpx.get(f"{base}/accounts").json()["accounts"] == []

        httpx.post(
            f"{base}/_control/set-state",
            json={
                "accounts": [
                    {"id": "acct-1", "name": "Test Checking", "balance": "100.00"}
                ]
            },
        )
        accounts = httpx.get(f"{base}/accounts").json()["accounts"]
        assert len(accounts) == 1
        assert accounts[0]["id"] == "acct-1"

        httpx.post(f"{base}/_control/fail", json={"mode": "401"})
        assert httpx.get(f"{base}/accounts").status_code == 401

        httpx.post(f"{base}/_control/reset", json={})
        assert httpx.get(f"{base}/accounts").status_code == 200
        assert httpx.get(f"{base}/accounts").json()["accounts"] == []
    finally:
        srv.shutdown()
        srv.server_close()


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
