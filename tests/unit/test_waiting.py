"""Bringing in accounts while a bank at Plaid is still sending its history, without Plaid."""

from __future__ import annotations

import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.config import Settings
from app.main import create_app
from app.services import plaid
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

HEARD = date.today() - timedelta(days=2)
BOUGHT = date.today() - timedelta(days=20)
STILL_SENDING = "Your bank is still sending its history. Try again in a few minutes."


def account(key: str, name: str) -> dict[str, Any]:
    balances = {"current": 100, "iso_currency_code": "USD"}
    return {"account_id": key, "name": name, "type": "depository", "balances": balances}


class Bank:
    """What Plaid answers about a bank with two accounts, of which one has a transaction."""

    has_all = False

    def ask(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        accounts = [account("a", "Everyday"), account("b", "Rainy day")]
        bank = {"public_token": "p", "institution": {"name": "River Bank"}}
        sent = {
            "transaction_id": "t",
            "account_id": "a",
            "amount": 12,
            "date": str(BOUGHT),
            "name": "Corner Hardware",
        }
        answers: dict[str, dict[str, Any]] = {
            "/link/token/create": {
                "link_token": "l",
                "hosted_link_url": "https://money.example.com",
                "expiration": "2100-01-01T00:00:00Z",
            },
            "/link/token/get": {
                "link_sessions": [{"results": {"item_add_results": [bank]}}]
            },
            "/item/public_token/exchange": {"access_token": "a", "item_id": "i"},
            "/item/get": {
                "item": {"institution_name": "River Bank"},
                "status": {
                    "transactions": {"last_successful_update": f"{HEARD}T12:00"}
                },
            },
            "/item/remove": {},
            "/accounts/get": {"accounts": accounts},
            "/transactions/sync": {
                "transactions_update_status": "HISTORICAL_UPDATE_COMPLETE"
                if self.has_all
                else "INITIAL_UPDATE_COMPLETE"
            },
            "/transactions/get": {
                "accounts": accounts,
                "transactions": [sent],
                "total_transactions": 1,
            },
        }
        return answers[path]


@pytest.mark.parametrize("comes_in_time", [True, False])
def test_waiting_for_the_history_shows_until_it_is_over(
    comes_in_time: bool, tmp_path: Path, hledger: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    bank = Bank()
    monkeypatch.setattr(plaid.Plaid, "_ask", lambda _, path, body: bank.ask(path, body))
    monkeypatch.setattr(plaid, "_PAUSE", 0.05)
    key = tmp_path / "key"
    key.write_bytes(Fernet.generate_key())
    settings = Settings(
        books_dir=tmp_path / "books",
        connections_dir=tmp_path / "connections",
        fernet_key_file=key,
        hledger_bin=hledger,
        plaid_history_wait_seconds=20 if comes_in_time else 1,
        sync_times="",
    )
    with TestClient(create_app(settings)) as app:

        def shown() -> dict[str, Any]:
            found: dict[str, Any] = app.get("/api/connections").json()["connections"][0]
            return found

        app.post("/api/connections/plaid/links", json={"connection": None})
        app.post("/api/connections/plaid/links/finish")
        assert shown()["waiting_for_history"] is False

        new = {"bank": "River Bank", "kind": "checking"}
        body = {
            "since": str(date.today() - timedelta(days=60)),
            "accounts": [
                {"id": "a", "new": {**new, "name": "Everyday"}},
                {"id": "b", "new": {**new, "name": "Rainy day"}},
            ],
        }
        path = f"/api/connections/{shown()['id']}/accounts"
        answers: list[httpx.Response] = []
        thread = threading.Thread(
            target=lambda: answers.append(app.post(path, json=body))
        )
        thread.start()
        until = time.monotonic() + 10
        while not (now := shown())["waiting_for_history"]:
            assert time.monotonic() < until, "It never said so."
            time.sleep(0.02)
        assert now["syncing"] is True
        bank.has_all = comes_in_time
        thread.join()

        assert answers[0].status_code == 200, answers[0].text
        now = shown()
        assert answers[0].json()["connection"] == now
        assert (now["waiting_for_history"], now["syncing"]) == (False, False)
        accounts = app.get("/api/accounts").json()["accounts"]
        if comes_in_time:
            assert now["problem"] is None
            # Also the one with an older transaction.
            assert [one["updated"] for one in accounts] == [str(HEARD)] * 2
        else:
            assert now["problem"]["message"] == STILL_SENDING
            assert accounts == []

        app.delete(f"/api/connections/{now['id']}")
        if comes_in_time:
            days = {
                one["name"]: one["updated"]
                for one in app.get("/api/accounts").json()["accounts"]
            }
            assert days["Everyday"] != str(HEARD), "it's kept by hand from now on"
