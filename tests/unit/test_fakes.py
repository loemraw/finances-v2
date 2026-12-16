"""Unit tests for the local SimpleFIN and Plaid HTTP boundary fake harnesses."""

from __future__ import annotations

import threading
from pathlib import Path

import httpx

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
