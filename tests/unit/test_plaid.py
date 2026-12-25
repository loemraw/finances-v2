"""Plaid integration: lifecycle endpoints and sync engine against the local boundary fake."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Self

import httpx
import pytest
from app.config import Settings
from app.main import create_app
from app.money import canonicalize_decimal_value, sum_decimals
from app.services.plaid_client import PlaidApiError, sanitize_message
from app.services.plaid_payloads import parse_sync_page
from app.services.plaid_sync import clip, derive_payee, pick_currency_symbol
from cryptography.fernet import Fernet
from fastapi import FastAPI

from dev.fakes import plaid as plaid_fake

ACCESS = "access-sandbox-main"
PUBLIC = "public-sandbox-main"


class SyncAsgiClient:
    """Synchronous wrapper around httpx.AsyncClient + ASGITransport with app lifespan."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self._runner = asyncio.Runner()
        self._lifespan_cm: Any = None
        self._client: httpx.AsyncClient | None = None

    def __enter__(self) -> Self:
        async def _start() -> None:
            self._lifespan_cm = self._app.router.lifespan_context(self._app)
            await self._lifespan_cm.__aenter__()
            self._client = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self._app),
                base_url="http://testserver",
            )

        self._runner.run(_start())
        return self

    def __exit__(self, *args: object) -> None:
        async def _stop() -> None:
            if self._client is not None:
                await self._client.aclose()
            if self._lifespan_cm is not None:
                await self._lifespan_cm.__aexit__(None, None, None)

        try:
            self._runner.run(_stop())
        finally:
            self._runner.close()

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        assert self._client is not None
        return self._runner.run(self._client.request(method, url, **kwargs))

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PATCH", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", url, **kwargs)


@dataclass
class PlaidHarness:
    api: SyncAsgiClient
    fake_url: str

    def fake(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        response = httpx.post(f"{self.fake_url}{path}", json=body or {})
        assert response.status_code == 200, response.text
        result: dict[str, Any] = response.json()
        return result

    def set_item(self, state: dict[str, Any], *, token: str = ACCESS) -> None:
        state.setdefault("item", {"item_id": "item-main", "products": ["transactions"]})
        self.fake(
            "/_control/set-state",
            {
                "public_tokens": {
                    PUBLIC: {"access_token": token, "item_id": "item-main"}
                },
                "items": {token: state},
            },
        )

    def requests(self) -> list[dict[str, Any]]:
        recorded: list[dict[str, Any]] = httpx.get(
            f"{self.fake_url}/_control/requests"
        ).json()["requests"]
        return recorded

    def connect(self, **overrides: Any) -> dict[str, Any]:
        response = self.api.post(
            "/api/plaid/items/exchange",
            json={"public_token": PUBLIC, "institution_name": "Fake Bank", **overrides},
        )
        assert response.status_code == 201, response.text
        result: dict[str, Any] = response.json()
        return result

    def sync(self, item_id: int, **body: Any) -> httpx.Response:
        return self.api.post(f"/api/plaid/items/{item_id}/sync", json=body)

    def account(self, account_id: int) -> dict[str, Any]:
        result: dict[str, Any] = self.api.get(f"/api/accounts/{account_id}").json()
        return result

    def transactions(self, **params: Any) -> list[dict[str, Any]]:
        response = self.api.get("/api/transactions", params={"limit": 200, **params})
        assert response.status_code == 200, response.text
        items: list[dict[str, Any]] = response.json()["items"]
        return items

    def commits(self, table_name: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": 200}
        if table_name:
            params["table_name"] = table_name
        result: list[dict[str, Any]] = self.api.get(
            "/api/history/commits", params=params
        ).json()
        return result


def _start_fake(tmp_path: Path) -> tuple[Any, str]:
    srv = plaid_fake.make_server("127.0.0.1", 0, tmp_path / "plaid_fake.json")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _settings(
    tmp_path: Path, fake_url: str, *, configured: bool = True, **extra: Any
) -> Settings:
    key_file = tmp_path / "fernet.key"
    key_file.write_text(Fernet.generate_key().decode(), encoding="utf-8")
    client_id_file = tmp_path / "plaid_client_id"
    secret_file = tmp_path / "plaid_secret"
    client_id_file.write_text("unit-client-id\n", encoding="utf-8")
    secret_file.write_text("unit-secret-value\n", encoding="utf-8")
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'plaid_unit.db'}",
        fernet_key_file=key_file,
        plaid_base_url=fake_url,
        plaid_client_id_file=client_id_file if configured else None,
        plaid_secret_file=secret_file if configured else None,
        **extra,
    )


@pytest.fixture()
def harness(tmp_path: Path) -> Iterator[PlaidHarness]:
    srv, fake_url = _start_fake(tmp_path)
    try:
        with SyncAsgiClient(create_app(_settings(tmp_path, fake_url))) as api:
            yield PlaidHarness(api=api, fake_url=fake_url)
    finally:
        srv.shutdown()
        srv.server_close()


def _depository(
    account_id: str = "acc-chk", current: Any = 5420.5, **kw: Any
) -> dict[str, Any]:
    return {
        "account_id": account_id,
        "name": kw.pop("name", "Everyday Checking"),
        "official_name": "Everyday Checking Plus",
        "mask": "0001",
        "type": kw.pop("type", "depository"),
        "subtype": kw.pop("subtype", "checking"),
        "balances": {
            "current": current,
            "iso_currency_code": kw.pop("iso", "USD"),
            "unofficial_currency_code": kw.pop("unofficial", None),
        },
        **kw,
    }


def _txn(
    txn_id: str, amount: Any, *, account_id: str = "acc-chk", **kw: Any
) -> dict[str, Any]:
    return {
        "transaction_id": txn_id,
        "account_id": account_id,
        "amount": amount,
        "date": kw.pop("date", "2026-12-01"),
        "pending": kw.pop("pending", False),
        "iso_currency_code": kw.pop("iso", "USD"),
        "unofficial_currency_code": kw.pop("unofficial", None),
        "name": kw.pop("name", "COFFEE SHOP 123"),
        "merchant_name": kw.pop("merchant_name", "Coffee Shop"),
        "personal_finance_category": {"primary": "FOOD", "detailed": "FOOD_COFFEE"},
        "payment_channel": "in store",
        **kw,
    }


def _pages(*pages: dict[str, Any]) -> dict[str, Any]:
    """Chain pages: page i is served for cursor "" (i=0) or f"c{i}" and points at the next."""
    out: dict[str, Any] = {}
    for index, page in enumerate(pages):
        key = "" if index == 0 else f"c{index}"
        out[key] = {
            "added": [],
            "modified": [],
            "removed": [],
            "next_cursor": f"c{index + 1}",
            "has_more": index < len(pages) - 1,
            **page,
        }
    return out


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_decimal_helpers_are_exact_and_round_only_past_18_digits() -> None:
    assert canonicalize_decimal_value(Decimal("5420.50")) == "5420.5"
    assert canonicalize_decimal_value(Decimal("1E+2")) == "100"
    assert canonicalize_decimal_value(Decimal("-0.00")) == "0"
    assert (
        canonicalize_decimal_value(Decimal("0.1234567890123456785"))
        == "0.123456789012345679"
    )
    with pytest.raises(ValueError):
        canonicalize_decimal_value(Decimal("1" * 40))
    wide = [Decimal("12345678901234567890.123456789012345678")] * 2
    assert sum_decimals(wide) == Decimal("24691357802469135780.246913578024691356")


def test_currency_payee_and_sanitize_helpers() -> None:
    assert pick_currency_symbol(" usd ", "BTC") == ("USD", True)
    assert pick_currency_symbol(None, "btc") == ("BTC", True)
    assert pick_currency_symbol("  ", None) == (None, False)
    assert pick_currency_symbol("U S D", "EUR") == (None, True)
    assert pick_currency_symbol(5, None) == (None, True)
    assert derive_payee("  ", " Name ") == "Name"
    assert derive_payee("Merchant", "Name") == "Merchant"
    assert clip("a" * 150 + " " * 20 + "b", 160) == "a" * 150
    cleaned = sanitize_message(
        "bad access-sandbox-abc123 for sec-ret and public-development-x9", ["sec-ret"]
    )
    assert "access-sandbox" not in cleaned
    assert "sec-ret" not in cleaned
    assert "public-development" not in cleaned


# ---------------------------------------------------------------------------
# Status, link tokens, configuration errors
# ---------------------------------------------------------------------------


def test_status_reports_configuration_without_secrets(tmp_path: Path) -> None:
    srv, fake_url = _start_fake(tmp_path)
    try:
        settings = _settings(tmp_path, fake_url, configured=False)
        with SyncAsgiClient(create_app(settings)) as api:
            status = api.get("/api/plaid/status")
            assert status.status_code == 200
            assert status.json() == {
                "configured": False,
                "environment_url": fake_url,
                "redirect_uri_configured": False,
                "item_count": 0,
                "active_item_count": 0,
                "login_required_count": 0,
                "error_count": 0,
                "disconnected_count": 0,
            }
            for path, body in (
                ("/api/plaid/link-tokens", {}),
                ("/api/plaid/items/exchange", {"public_token": "p"}),
                ("/api/plaid/sync", {}),
            ):
                response = api.post(path, json=body)
                assert response.status_code == 503, (path, response.text)
                assert "plaid_client_id" not in response.text
        bad_key = tmp_path / "fernet.key"
        settings = _settings(
            tmp_path, fake_url, plaid_redirect_uri="https://app.example/cb"
        )
        bad_key.write_text("not-a-key", encoding="utf-8")
        with SyncAsgiClient(create_app(settings)) as api:
            body = api.get("/api/plaid/status").json()
            assert body["configured"] is False
            assert body["redirect_uri_configured"] is True
        assert httpx.get(f"{fake_url}/_control/requests").json()["requests"] == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_link_token_create_and_update_modes(harness: PlaidHarness) -> None:
    created = harness.api.post("/api/plaid/link-tokens", json={})
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["mode"] == "create"
    assert body["item_id"] is None
    assert body["link_token"].startswith("link-sandbox-")
    sent = harness.requests()[-1]["body"]
    assert sent["products"] == ["transactions"]
    assert sent["optional_products"] == ["investments"]
    assert sent["user"] == {"client_user_id": "local-owner"}
    assert sent["country_codes"] == ["US"]
    assert "redirect_uri" not in sent

    harness.api.post(
        "/api/plaid/link-tokens",
        json={
            "products": ["investments", "investments", "transactions"],
            "redirect_uri": " https://app.example/oauth ",
        },
    )
    sent = harness.requests()[-1]["body"]
    assert sent["products"] == ["investments", "transactions"]
    assert "optional_products" not in sent
    assert sent["redirect_uri"] == "https://app.example/oauth"

    for bad in (
        {"products": []},
        {"products": ["transactions"], "optional_products": ["transactions"]},
        {"optional_products": ["transactions"]},
        {"products": ["identity"]},
        {"redirect_uri": "  "},
        {"account_selection_enabled": True},
        {"item_id": 1, "products": ["transactions"]},
        {"item_id": 1, "optional_products": []},
        {"item_id": "1"},
        {"unexpected": True},
    ):
        assert (
            harness.api.post("/api/plaid/link-tokens", json=bad).status_code == 422
        ), bad

    assert (
        harness.api.post("/api/plaid/link-tokens", json={"item_id": 99}).status_code
        == 404
    )
    assert (
        harness.api.post("/api/plaid/link-tokens", json={"item_id": 2**63}).status_code
        == 404
    )

    harness.set_item({"accounts": []})
    item = harness.connect(initial_sync=False)["item"]
    harness.fake("/_control/clear-requests")
    updated = harness.api.post(
        "/api/plaid/link-tokens",
        json={"item_id": item["id"], "account_selection_enabled": True},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["mode"] == "update"
    assert updated.json()["item_id"] == item["id"]
    sent = harness.requests()[-1]["body"]
    assert sent["access_token"] == ACCESS
    assert sent["update"] == {"account_selection_enabled": True}
    assert "products" not in sent

    harness.fake(
        "/_control/set-state",
        {
            "endpoint_errors": {
                "/link/token/create": {
                    "status": 500,
                    "error_type": "API_ERROR",
                    "error_code": "INTERNAL_SERVER_ERROR",
                    "error_message": f"boom {ACCESS}",
                    "once": True,
                }
            }
        },
    )
    failed = harness.api.post("/api/plaid/link-tokens", json={})
    assert failed.status_code == 502
    assert ACCESS not in failed.text


# ---------------------------------------------------------------------------
# Exchange and the initial sync
# ---------------------------------------------------------------------------


def _investment_state() -> dict[str, Any]:
    return {
        "item": {
            "item_id": "item-main",
            "institution_id": "ins_9",
            "billed_products": ["transactions", "investments"],
            "available_products": ["liabilities"],
        },
        "accounts": [
            _depository(),
            _depository(
                "acc-card", 450.0, name="Rewards Card", type="credit", subtype="cc"
            ),
            _depository(
                "acc-brk", 12000, name="Brokerage", type="investment", subtype="ira"
            ),
        ],
        "securities": [
            {
                "security_id": "sec-vti",
                "name": "Vanguard Total Stock Market ETF",
                "ticker_symbol": "VTI",
                "type": "etf",
                "is_cash_equivalent": False,
                "iso_currency_code": "USD",
                "close_price": 250.1,
                "close_price_as_of": "2026-12-14",
            },
            {
                "security_id": "sec-cash",
                "name": "U S Dollar",
                "ticker_symbol": "CUR:USD",
                "type": "cash",
                "is_cash_equivalent": True,
                "iso_currency_code": "USD",
            },
        ],
        "holdings": [
            {
                "account_id": "acc-brk",
                "security_id": "sec-vti",
                "quantity": 10.5,
                "institution_price": 251.25,
                "institution_price_as_of": "2026-12-15",
                "iso_currency_code": "USD",
            },
            {
                "account_id": "acc-brk",
                "security_id": "sec-cash",
                "quantity": 1234.56,
                "institution_price": 1,
                "iso_currency_code": "USD",
            },
        ],
        "sync_pages": _pages(
            {
                "added": [
                    _txn("t-coffee", 48.5),
                    _txn("t-refund", -25, merchant_name=None, name="  REFUND  "),
                    _txn("t-pending", 9.99, pending=True),
                    _txn(
                        "t-card", 100, account_id="acc-card", merchant_name="Card Shop"
                    ),
                ]
            }
        ),
    }


def test_exchange_creates_item_and_initial_sync_imports_everything(
    harness: PlaidHarness,
) -> None:
    harness.set_item(_investment_state())
    harness.fake(
        "/_control/set-state",
        {"institutions": {"ins_9": {"institution_id": "ins_9", "name": "Ninth Bank"}}},
    )
    exchanged = harness.api.post(
        "/api/plaid/items/exchange", json={"public_token": PUBLIC}
    )
    assert exchanged.status_code == 201, exchanged.text
    payload = exchanged.json()
    item = payload["item"]
    sync = payload["sync"]
    assert item["institution_id"] == "ins_9"
    assert item["institution_name"] == "Ninth Bank"
    assert item["products"] == ["transactions", "investments"]
    assert item["available_products"] == ["liabilities"]
    assert item["status"] == "active"
    assert "access_token" not in exchanged.text
    assert ACCESS not in exchanged.text

    assert sync["status"] == "ok"
    assert sync["synced_at"] is not None
    assert sync["accounts_created"] == 3
    assert sync["accounts_updated"] == 0
    assert sync["holdings_updated"] == 4
    assert sync["snapshots_created"] == 4
    assert sync["rates_created"] == 1
    assert sync["transactions_added"] == 3
    assert sync["transactions_skipped_pending"] == 1
    assert sync["warnings"] == []

    paths = [r["path"] for r in harness.requests()]
    assert paths == [
        "/item/public_token/exchange",
        "/item/get",
        "/institutions/get_by_id",
        "/accounts/get",
        "/investments/holdings/get",
        "/transactions/sync",
    ]
    assert harness.requests()[-1]["body"]["count"] == 500
    assert "cursor" not in harness.requests()[-1]["body"]

    accounts = {a["account_id"]: a for a in item["accounts"]}
    assert [a["account_name"] for a in item["accounts"]] == [
        "Brokerage",
        "Everyday Checking",
        "Rewards Card",
    ]
    by_name = {a["account_name"]: a["account_id"] for a in accounts.values()}
    checking = harness.account(by_name["Everyday Checking"])
    assert checking["source"] == "plaid"
    assert checking["institution_name"] == "Ninth Bank"
    assert checking["mask"] == "0001"
    assert [(h["asset"]["symbol"], h["quantity"]) for h in checking["holdings"]] == [
        ("USD", "5420.5")
    ]
    card = harness.account(by_name["Rewards Card"])
    assert [h["quantity"] for h in card["holdings"]] == ["-450"]
    brokerage = harness.account(by_name["Brokerage"])
    assert sorted(
        (h["asset"]["symbol"], h["quantity"]) for h in brokerage["holdings"]
    ) == [
        ("USD", "1234.56"),
        ("VTI", "10.5"),
    ]

    vti = next(
        h["asset"] for h in brokerage["holdings"] if h["asset"]["symbol"] == "VTI"
    )
    rates = harness.api.get(f"/api/assets/{vti['id']}/rates").json()
    assert [(r["rate"], r["as_of"], r["source"]) for r in rates] == [
        ("251.25", "2026-12-15T23:59:59Z", "plaid")
    ]

    txs = {t["payee"]: t for t in harness.transactions()}
    assert txs["Coffee Shop"]["amount"] == "-48.5"
    assert txs["Coffee Shop"]["status"] == "cleared"
    assert txs["Coffee Shop"]["reviewed"] is False
    assert txs["Coffee Shop"]["source"] == "plaid"
    assert txs["REFUND"]["amount"] == "25"
    assert txs["Card Shop"]["amount"] == "-100"
    assert txs["Card Shop"]["account_id"] == by_name["Rewards Card"]
    assert len(txs) == 3

    item_after = harness.api.get(f"/api/plaid/items/{item['id']}").json()
    assert item_after["last_synced_at"] == sync["synced_at"]

    for commit in harness.commits():
        text = json.dumps(commit)
        assert ACCESS not in text
        assert "unit-secret-value" not in text
    item_commits = harness.commits("plaid_item")
    actors = {c["actor"] for c in item_commits}
    assert actors == {"user", "plaid_sync"}
    insert = next(
        p
        for c in item_commits
        for p in c["patches"]
        if p["table_name"] == "plaid_item" and p["op"] == "insert"
    )
    assert insert["diff"]["access_token_encrypted"]["new"] == "[REDACTED]"

    duplicate = harness.api.post(
        "/api/plaid/items/exchange", json={"public_token": PUBLIC}
    )
    assert duplicate.status_code == 409
    assert len(harness.api.get("/api/plaid/items").json()) == 1


def test_resync_is_idempotent_and_advances_cursor(harness: PlaidHarness) -> None:
    harness.set_item(_investment_state())
    item = harness.connect()["item"]
    commits_before = len(harness.commits())
    harness.fake("/_control/clear-requests")

    again = harness.sync(item["id"])
    assert again.status_code == 200, again.text
    result = again.json()
    for counter in (
        "accounts_created",
        "accounts_updated",
        "holdings_updated",
        "snapshots_created",
        "rates_created",
        "transactions_added",
        "transactions_modified",
        "transactions_removed",
    ):
        assert result[counter] == 0, counter
    assert harness.requests()[-1]["body"]["cursor"] == "c1"
    assert len(harness.commits()) == commits_before + 1

    harness.sync(item["id"], refresh_balances=True)
    assert harness.requests()[-3]["path"] == "/accounts/balance/get"


# ---------------------------------------------------------------------------
# Failures, batch sync, update mode
# ---------------------------------------------------------------------------


def _login_required(path: str = "/accounts/get") -> dict[str, Any]:
    return {
        path: {
            "status": 400,
            "error_type": "ITEM_ERROR",
            "error_code": "ITEM_LOGIN_REQUIRED",
            "error_message": f"login required for {ACCESS}",
        }
    }


def test_sync_failure_records_error_and_keeps_synced_data(
    harness: PlaidHarness,
) -> None:
    base_state = {
        "accounts": [_depository()],
        "sync_pages": {
            "": {"added": [_txn("t1", 10)], "next_cursor": "c1", "has_more": False}
        },
    }
    harness.set_item(json.loads(json.dumps(base_state)))
    item = harness.connect()["item"]
    item_id = item["id"]
    synced_at = harness.api.get(f"/api/plaid/items/{item_id}").json()["last_synced_at"]

    harness.set_item(
        {**json.loads(json.dumps(base_state)), "endpoint_errors": _login_required()}
    )
    failed = harness.sync(item_id)
    assert failed.status_code == 502
    assert "ITEM_LOGIN_REQUIRED" in failed.text
    assert ACCESS not in failed.text
    stored = harness.api.get(f"/api/plaid/items/{item_id}").json()
    assert stored["status"] == "login_required"
    assert stored["error_code"] == "ITEM_LOGIN_REQUIRED"
    assert ACCESS not in (stored["error_message"] or "")
    assert stored["last_sync_error_at"] is not None
    assert stored["last_synced_at"] == synced_at
    assert len(harness.transactions()) == 1
    assert harness.commits("plaid_item")[0]["actor"] == "plaid_sync"

    status = harness.api.get("/api/plaid/status").json()
    assert (status["item_count"], status["login_required_count"]) == (1, 1)

    harness.fake("/_control/clear-requests")
    batch = harness.api.post("/api/plaid/sync", json={})
    assert batch.status_code == 200
    assert batch.json()["skipped_count"] == 1
    assert batch.json()["results"] == [
        {
            "item_id": item_id,
            "external_item_id": "item-main",
            "status": "skipped",
            "synced_at": None,
            "accounts_created": 0,
            "accounts_updated": 0,
            "holdings_updated": 0,
            "snapshots_created": 0,
            "rates_created": 0,
            "transactions_added": 0,
            "transactions_modified": 0,
            "transactions_removed": 0,
            "transactions_skipped_pending": 0,
            "warnings": [],
            "error_code": "ITEM_LOGIN_REQUIRED",
            "error_message": stored["error_message"],
        }
    ]
    assert harness.requests() == []

    still_failing = harness.api.post(
        f"/api/plaid/items/{item_id}/complete-update", json={}
    )
    assert still_failing.status_code == 200
    assert still_failing.json()["item"]["status"] == "login_required"
    assert still_failing.json()["sync"]["status"] == "login_required"

    harness.set_item(json.loads(json.dumps(base_state)))
    fixed = harness.api.post(f"/api/plaid/items/{item_id}/complete-update", json={})
    assert fixed.status_code == 200
    assert fixed.json()["item"]["status"] == "active"
    assert fixed.json()["item"]["error_code"] is None
    assert fixed.json()["sync"]["status"] == "ok"

    no_sync = harness.api.post(
        f"/api/plaid/items/{item_id}/complete-update", json={"sync": False}
    )
    assert no_sync.json()["sync"] is None
    assert (
        harness.api.post("/api/plaid/items/999/complete-update", json={}).status_code
        == 404
    )

    harness.set_item(
        {**base_state, "endpoint_errors": {"/accounts/get": {"mode": "network"}}}
    )
    network = harness.sync(item_id)
    assert network.status_code == 502
    stored = harness.api.get(f"/api/plaid/items/{item_id}").json()
    assert (stored["status"], stored["error_code"]) == ("error", "NETWORK_ERROR")


def test_batch_sync_isolates_failing_items(harness: PlaidHarness) -> None:
    healthy = {"item": {"item_id": "item-main"}, "accounts": [_depository()]}
    broken = {
        "item": {"item_id": "item-two"},
        "accounts": [_depository("acc-two")],
        "endpoint_errors": {
            "/accounts/get": {
                "status": 500,
                "error_type": "API_ERROR",
                "error_code": "INTERNAL_SERVER_ERROR",
                "error_message": "upstream down",
            }
        },
    }
    harness.fake(
        "/_control/set-state",
        {
            "public_tokens": {
                PUBLIC: {"access_token": ACCESS, "item_id": "item-main"},
                "public-two": {"access_token": "access-two", "item_id": "item-two"},
            },
            "items": {ACCESS: healthy, "access-two": {**broken, "endpoint_errors": {}}},
        },
    )
    first = harness.connect()["item"]
    second = harness.connect(public_token="public-two")["item"]
    harness.fake(
        "/_control/set-state", {"items": {ACCESS: healthy, "access-two": broken}}
    )

    batch = harness.api.post("/api/plaid/sync", json={"refresh_balances": False}).json()
    assert (batch["synced_count"], batch["failed_count"], batch["skipped_count"]) == (
        1,
        1,
        0,
    )
    assert [r["item_id"] for r in batch["results"]] == [first["id"], second["id"]]
    assert [r["status"] for r in batch["results"]] == ["ok", "error"]
    assert batch["results"][1]["error_code"] == "INTERNAL_SERVER_ERROR"
    assert batch["results"][1]["synced_at"] is None

    harness.api.post(
        f"/api/plaid/items/{second['id']}/disconnect", json={"force": True}
    )
    batch = harness.api.post("/api/plaid/sync").json()
    assert [r["item_id"] for r in batch["results"]] == [first["id"]]


def test_batch_sync_isolates_an_unexpected_error(
    harness: PlaidHarness, tmp_path: Path
) -> None:
    def state(name: str, balance: float) -> dict[str, Any]:
        added = [_txn(f"t-{name}", 5, account_id=f"acc-{name}")]
        return {
            "item": {"item_id": f"item-{name}", "products": ["transactions"]},
            "accounts": [_depository(f"acc-{name}", balance)],
            "sync_pages": _pages({"has_more": False}, {"added": added}),
        }

    names = ("broken", "healthy")
    tokens = {
        f"public-{n}": {"access_token": f"access-{n}", "item_id": f"item-{n}"}
        for n in names
    }

    def set_balances(balance: float) -> None:
        items = {f"access-{n}": state(n, balance) for n in names}
        harness.fake("/_control/set-state", {"public_tokens": tokens, "items": items})

    set_balances(10)
    items = [harness.connect(public_token=f"public-{n}")["item"] for n in names]
    account_ids = [item["accounts"][0]["account_id"] for item in items]

    # Nothing in the app expects the database itself to refuse this one transaction.
    with closing(sqlite3.connect(tmp_path / "plaid_unit.db")) as db:
        db.execute(
            """
            CREATE TRIGGER refuse_one BEFORE INSERT ON plaid_transaction
            WHEN NEW.external_transaction_id = 't-broken'
            BEGIN SELECT RAISE(ABORT, 'refused'); END
            """
        )
        db.commit()
    set_balances(20)
    response = harness.api.post("/api/plaid/sync")
    assert response.status_code == 200, response.text
    batch = response.json()
    assert [(r["status"], r["error_code"]) for r in batch["results"]] == [
        ("error", "SYNC_FAILED"),
        ("ok", None),
    ]
    assert (batch["synced_count"], batch["failed_count"]) == (1, 1)

    # The failed sync saved nothing, not even the balance it read first.
    quantities = [
        harness.account(account_id)["holdings"][0]["quantity"]
        for account_id in account_ids
    ]
    assert quantities == ["10", "20"]
    assert [len(harness.transactions(account_id=a)) for a in account_ids] == [0, 1]


def test_exchange_failures(harness: PlaidHarness) -> None:
    harness.fake(
        "/_control/set-state",
        {
            "endpoint_errors": {
                "/item/public_token/exchange": {
                    "status": 400,
                    "error_type": "INVALID_INPUT",
                    "error_code": "INVALID_PUBLIC_TOKEN",
                    "error_message": "bad token",
                    "once": True,
                }
            }
        },
    )
    failed = harness.api.post(
        "/api/plaid/items/exchange", json={"public_token": PUBLIC}
    )
    assert failed.status_code == 502
    assert harness.api.get("/api/plaid/items").json() == []
    assert harness.commits() == []

    for bad in (
        {},
        {"public_token": "  "},
        {"public_token": "x" * 513},
        {"public_token": PUBLIC, "institution_name": "x" * 121},
        {"public_token": PUBLIC, "initial_sync": "yes"},
        {"public_token": PUBLIC, "reason": " "},
    ):
        assert (
            harness.api.post("/api/plaid/items/exchange", json=bad).status_code == 422
        ), bad

    harness.set_item(
        {"accounts": [_depository()], "endpoint_errors": _login_required()}
    )
    created = harness.api.post(
        "/api/plaid/items/exchange",
        json={"public_token": PUBLIC, "institution_id": " ins_x "},
    )
    assert created.status_code == 201
    body = created.json()
    assert body["sync"]["status"] == "login_required"
    assert body["item"]["status"] == "login_required"
    assert body["item"]["institution_id"] == "ins_x"
    assert body["item"]["institution_name"] is None


# ---------------------------------------------------------------------------
# Disconnect
# ---------------------------------------------------------------------------


def test_disconnect_revokes_token_and_guards_allocations(harness: PlaidHarness) -> None:
    harness.set_item({"accounts": [_depository()]})
    item = harness.connect()["item"]
    item_id = item["id"]
    account_id = item["accounts"][0]["account_id"]

    assert harness.api.delete(f"/api/plaid/items/{item_id}").status_code == 405
    assert (
        harness.api.post("/api/plaid/items/77/disconnect", json={}).status_code == 404
    )

    fund = harness.api.post("/api/funds", json={"name": "Reserve"}).json()
    rules = harness.api.put(
        f"/api/accounts/{account_id}/allocation-rules",
        json={"rules": [{"target_fund_id": fund["id"], "rule_kind": "remainder"}]},
    )
    assert rules.status_code == 200, rules.text
    harness.fake("/_control/clear-requests")
    blocked = harness.api.post(
        f"/api/plaid/items/{item_id}/disconnect", json={"archive_accounts": True}
    )
    assert blocked.status_code == 409
    assert harness.requests() == []
    assert harness.api.get(f"/api/plaid/items/{item_id}").json()["status"] == "active"
    harness.api.put(f"/api/accounts/{account_id}/allocation-rules", json={"rules": []})

    harness.set_item(
        {
            "accounts": [_depository()],
            "endpoint_errors": {
                "/item/remove": {
                    "status": 500,
                    "error_type": "API_ERROR",
                    "error_code": "INTERNAL_SERVER_ERROR",
                    "error_message": "nope",
                }
            },
        }
    )
    upstream = harness.api.post(f"/api/plaid/items/{item_id}/disconnect", json={})
    assert upstream.status_code == 502
    assert harness.api.get(f"/api/plaid/items/{item_id}").json()["status"] == "active"

    harness.set_item({"accounts": [_depository()]})
    done = harness.api.post(f"/api/plaid/items/{item_id}/disconnect", json={})
    assert done.status_code == 200
    out = done.json()
    assert out["status"] == "disconnected"
    assert out["disconnected_at"] is not None
    assert out["accounts"][0]["account_status"] == "active"
    assert harness.requests()[-1]["path"] == "/item/remove"
    assert harness.api.get("/api/plaid/items").json() == []
    assert (
        len(harness.api.get("/api/plaid/items?include_disconnected=true").json()) == 1
    )
    assert harness.sync(item_id).status_code == 409
    assert (
        harness.api.post(f"/api/plaid/items/{item_id}/complete-update").status_code
        == 409
    )
    link = harness.api.post("/api/plaid/link-tokens", json={"item_id": item_id})
    assert link.status_code == 409

    commits_before = len(harness.commits())
    harness.fake("/_control/clear-requests")
    again = harness.api.post(f"/api/plaid/items/{item_id}/disconnect", json={})
    assert again.status_code == 200
    assert len(harness.commits()) == commits_before
    archived = harness.api.post(
        f"/api/plaid/items/{item_id}/disconnect", json={"archive_accounts": True}
    )
    assert archived.json()["accounts"][0]["account_status"] == "archived"
    assert harness.requests() == []
    patch = next(
        p
        for c in harness.commits("plaid_item")
        for p in c["patches"]
        if p["table_name"] == "plaid_item"
        and p["diff"].get("status", {}).get("new") == "disconnected"
    )
    assert patch["diff"]["access_token_encrypted"] == {
        "old": "[REDACTED:prev]",
        "new": None,
    }


def test_forced_disconnect_without_credentials(tmp_path: Path) -> None:
    srv, fake_url = _start_fake(tmp_path)
    try:
        settings = _settings(tmp_path, fake_url)
        with SyncAsgiClient(create_app(settings)) as api:
            harness = PlaidHarness(api=api, fake_url=fake_url)
            harness.set_item({"accounts": [_depository()]})
            item_id = harness.connect()["item"]["id"]
        assert settings.plaid_secret_file is not None
        settings.plaid_secret_file.write_text("", encoding="utf-8")
        with SyncAsgiClient(create_app(settings)) as api:
            refused = api.post(f"/api/plaid/items/{item_id}/disconnect", json={})
            assert refused.status_code == 503
            forced = api.post(
                f"/api/plaid/items/{item_id}/disconnect", json={"force": True}
            )
            assert forced.status_code == 200
            assert forced.json()["status"] == "disconnected"
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# Holdings: fallback, sold positions, unknown currency, user edits
# ---------------------------------------------------------------------------


def _holdings_by_symbol(
    harness: PlaidHarness, account_id: int
) -> dict[str | None, dict[str, Any]]:
    return {h["asset"]["symbol"]: h for h in harness.account(account_id)["holdings"]}


def test_investment_fallback_then_holdings_then_sold_position(
    harness: PlaidHarness,
) -> None:
    state = _investment_state()
    state["accounts"] = [state["accounts"][2]]
    state.pop("sync_pages")
    state["item"]["billed_products"] = ["investments"]
    not_ready = {
        "/investments/holdings/get": {
            "status": 400,
            "error_type": "ITEM_ERROR",
            "error_code": "PRODUCT_NOT_READY",
            "error_message": "not ready",
        }
    }
    harness.set_item({**json.loads(json.dumps(state)), "endpoint_errors": not_ready})
    connected = harness.connect()
    item_id = connected["item"]["id"]
    account_id = connected["item"]["accounts"][0]["account_id"]
    assert any("PRODUCT_NOT_READY" in w for w in connected["sync"]["warnings"])
    assert (
        "Plaid account 'Brokerage' recorded its reported balance instead of positions"
        in (connected["sync"]["warnings"])
    )
    assert "/transactions/sync" not in [r["path"] for r in harness.requests()]
    holdings = _holdings_by_symbol(harness, account_id)
    assert holdings["USD"]["quantity"] == "12000"
    usd_holding_id = holdings["USD"]["id"]

    harness.set_item(json.loads(json.dumps(state)))
    result = harness.sync(item_id).json()
    assert result["warnings"] == []
    holdings = _holdings_by_symbol(harness, account_id)
    assert holdings["USD"]["quantity"] == "1234.56"
    assert holdings["USD"]["id"] == usd_holding_id
    assert holdings["VTI"]["quantity"] == "10.5"

    sold = json.loads(json.dumps(state))
    sold["holdings"] = [sold["holdings"][1]]
    harness.set_item(sold)
    result = harness.sync(item_id).json()
    assert (result["holdings_updated"], result["snapshots_created"]) == (1, 1)
    vti = _holdings_by_symbol(harness, account_id)["VTI"]
    assert vti["quantity"] == "0"
    snapshots = harness.api.get(
        f"/api/accounts/{account_id}/holdings/{vti['id']}/snapshots"
    )
    assert snapshots.json()[0]["note"] == "Position closed in Plaid sync"
    assert harness.sync(item_id).json()["snapshots_created"] == 0

    # Falling back once positions exist must not add the balance on top of them.
    before = harness.account(account_id)["holdings"]
    harness.set_item({**sold, "endpoint_errors": not_ready})
    fallback = harness.sync(item_id)
    assert fallback.status_code == 200, fallback.text
    result = fallback.json()
    assert result["status"] == "ok"
    assert (
        "Plaid account 'Brokerage' kept its previously synced positions"
        in result["warnings"]
    )
    assert not any("reported balance" in w for w in result["warnings"])
    assert (result["holdings_updated"], result["snapshots_created"]) == (0, 0)
    assert harness.account(account_id)["holdings"] == before


def test_holdings_aggregate_and_rates_dedupe(harness: PlaidHarness) -> None:
    state = _investment_state()
    state["accounts"] = [state["accounts"][2]]
    state.pop("sync_pages")
    state["securities"].append(
        {
            "security_id": "sec-vti-2",
            "name": "VTI (second lot)",
            "ticker_symbol": "vti",
            "type": "etf",
            "iso_currency_code": "USD",
        }
    )
    state["holdings"].append(
        {
            "account_id": "acc-brk",
            "security_id": "sec-vti-2",
            "quantity": 0.25,
            "institution_price": 252,
            "institution_price_datetime": "2026-12-15T20:00:00-05:00",
            "iso_currency_code": "USD",
        }
    )
    state["holdings"].append(
        {"account_id": "acc-brk", "security_id": "sec-vti", "quantity": None}
    )
    harness.set_item(state)
    connected = harness.connect()
    account_id = connected["item"]["accounts"][0]["account_id"]
    holdings = _holdings_by_symbol(harness, account_id)
    assert holdings["VTI"]["quantity"] == "10.75"
    rates = harness.api.get(
        f"/api/assets/{holdings['VTI']['asset']['id']}/rates"
    ).json()
    assert [(r["rate"], r["as_of"]) for r in rates] == [("252", "2026-12-16T01:00:00Z")]
    assert connected["sync"]["rates_created"] == 1
    assert harness.sync(connected["item"]["id"]).json()["rates_created"] == 0


def test_unknown_currency_user_override_and_auto_upgrade(harness: PlaidHarness) -> None:
    eur = harness.api.post("/api/assets", json={"name": "Euro", "symbol": "EUR"}).json()
    state = {
        "accounts": [
            _depository(iso=None),
            _depository("acc-two", 7, name="Savings", iso=" "),
        ],
        "sync_pages": {
            "": {
                "added": [_txn("t1", 10, iso=None)],
                "next_cursor": "c1",
                "has_more": False,
            },
            "c1": {
                "added": [
                    _txn("t2", 20, iso=None),
                    _txn("t3", 5, iso="U S D", account_id="acc-two"),
                ],
                "next_cursor": "c2",
                "has_more": False,
            },
        },
    }
    harness.set_item(json.loads(json.dumps(state)))
    connected = harness.connect()
    sync = connected["sync"]
    assert any(
        "Everyday Checking" in w and "Unknown Currency" in w for w in sync["warnings"]
    )
    assert any("t1" in w for w in sync["warnings"])
    by_name = {
        a["account_name"]: a["account_id"] for a in connected["item"]["accounts"]
    }
    checking = harness.account(by_name["Everyday Checking"])
    unknown_holding = checking["holdings"][0]
    assert unknown_holding["asset"]["is_unknown"] is True
    assert harness.transactions()[0]["asset"]["is_unknown"] is True
    settings_before = harness.api.get("/api/settings").json()

    edited = harness.api.patch(
        f"/api/accounts/{by_name['Everyday Checking']}/holdings/{unknown_holding['id']}",
        json={"asset_id": eur["id"]},
    )
    assert edited.status_code == 200, edited.text

    state["accounts"][0]["balances"]["current"] = 6000
    harness.set_item(json.loads(json.dumps(state)))
    result = harness.sync(connected["item"]["id"]).json()
    assert not any("Everyday Checking" in w for w in result["warnings"])
    assert any("t3" in w for w in result["warnings"])
    checking = harness.account(by_name["Everyday Checking"])
    assert [
        (h["id"], h["asset"]["symbol"], h["quantity"]) for h in checking["holdings"]
    ] == [(unknown_holding["id"], "EUR", "6000")]
    t2 = next(t for t in harness.transactions() if t["amount"] == "-20")
    assert t2["asset"]["symbol"] == "EUR"
    t3 = next(t for t in harness.transactions() if t["amount"] == "-5")
    assert t3["asset"]["is_unknown"] is True
    assert harness.api.get("/api/settings").json() == settings_before

    savings_holding = harness.account(by_name["Savings"])["holdings"][0]
    assert savings_holding["asset"]["is_unknown"] is True
    state["accounts"][1]["balances"]["iso_currency_code"] = "usd"
    harness.set_item(json.loads(json.dumps(state)))
    result = harness.sync(connected["item"]["id"]).json()
    assert not any("Savings" in w for w in result["warnings"])
    upgraded = harness.account(by_name["Savings"])["holdings"]
    assert [(h["id"], h["asset"]["symbol"], h["quantity"]) for h in upgraded] == [
        (savings_holding["id"], "USD", "7")
    ]


def test_unofficial_currency_creates_asset_and_skips_unpriced_rates(
    harness: PlaidHarness,
) -> None:
    state = {
        "item": {"item_id": "item-main", "products": ["investments"]},
        "accounts": [
            _depository("acc-crypto", 0.5, name="Wallet", iso=None, unofficial="btc"),
            _depository("acc-brk", 0, name="Brokerage", type="investment"),
        ],
        "securities": [
            {"security_id": "sec-x", "name": "Mystery Fund", "type": "mutual fund"},
            {"security_id": "sec-cash", "type": "cash", "is_cash_equivalent": True},
        ],
        "holdings": [
            {
                "account_id": "acc-brk",
                "security_id": "sec-x",
                "quantity": 3,
                "institution_price": 9,
            },
            {"account_id": "acc-brk", "security_id": "sec-cash", "quantity": 40},
        ],
    }
    harness.set_item(state)
    connected = harness.connect()
    warnings = connected["sync"]["warnings"]
    assert any("Mystery Fund" in w and "no valid currency" in w for w in warnings)
    assert any("sec-cash" in w for w in warnings)
    by_name = {
        a["account_name"]: a["account_id"] for a in connected["item"]["accounts"]
    }
    wallet = harness.account(by_name["Wallet"])["holdings"]
    assert [
        (h["asset"]["symbol"], h["asset"]["name"], h["quantity"]) for h in wallet
    ] == [("BTC", "BTC", "0.5")]
    brokerage = harness.account(by_name["Brokerage"])["holdings"]
    assert sorted((h["asset"]["name"], h["quantity"]) for h in brokerage) == [
        ("Mystery Fund", "3"),
        ("sec-cash", "40"),
    ]
    assert not any(h["asset"]["is_unknown"] for h in brokerage)
    assert connected["sync"]["rates_created"] == 0


# ---------------------------------------------------------------------------
# Transactions: modified / removed events and user edits
# ---------------------------------------------------------------------------


def test_transaction_modifications_preserve_user_edits(harness: PlaidHarness) -> None:
    first_page = {
        "added": [
            _txn("t-reg", 4.5),
            _txn("t-unc", 10, merchant_name="Old Name"),
            _txn("t-rec", 20),
            _txn("t-del", 7),
            _txn("t-split", 30),
            _txn("t-xfer", 40),
            _txn("t-rm-rec", 3),
            _txn("t-rm-split", 6),
        ],
        "next_cursor": "c1",
        "has_more": False,
    }
    state: dict[str, Any] = {
        "accounts": [_depository()],
        "sync_pages": {"": first_page},
    }
    harness.set_item(json.loads(json.dumps(state)))
    connected = harness.connect()
    assert connected["sync"]["transactions_added"] == 8
    tx = {t["amount"]: t for t in harness.transactions(view="top_level")}

    def tid(amount: str) -> int:
        return int(tx[amount]["id"])

    usd_id = tx["-4.5"]["asset_id"]
    edits = [
        (
            "PATCH",
            f"/api/transactions/{tid('-4.5')}",
            {"payee": "My Coffee", "note": "mine"},
        ),
        ("PATCH", f"/api/transactions/{tid('-20')}", {"status": "reconciled"}),
        ("PATCH", f"/api/transactions/{tid('-3')}", {"status": "reconciled"}),
        ("DELETE", f"/api/transactions/{tid('-7')}", None),
        (
            "PUT",
            f"/api/transactions/{tid('-30')}/splits",
            {"splits": [{"amount": "-10"}, {"amount": "-20"}]},
        ),
        (
            "PUT",
            f"/api/transactions/{tid('-6')}/splits",
            {"splits": [{"amount": "-1"}, {"amount": "-5"}]},
        ),
    ]
    for method, url, body in edits:
        response = harness.api.request(method, url, json=body)
        assert response.status_code in (200, 204), (url, response.text)

    cash = harness.api.post("/api/accounts", json={"name": "Cash"}).json()
    counterpart = harness.api.post(
        "/api/transactions",
        json={
            "account_id": cash["id"],
            "date": "2026-12-01",
            "asset_id": usd_id,
            "amount": "40",
        },
    ).json()
    linked = harness.api.post(
        f"/api/transactions/{tid('-40')}/transfer-link",
        json={"counterpart_transaction_id": counterpart["id"]},
    )
    assert linked.status_code == 200, linked.text

    state["sync_pages"]["c1"] = {
        "added": [_txn("t-del", 7), _txn("t-pend", 1, pending=True)],
        "modified": [
            _txn(
                "t-reg", 50, date="2026-12-02", name="RENAMED", merchant_name="Renamed"
            ),
            _txn("t-unc", 11, merchant_name="New Name"),
            _txn("t-rec", 99),
            _txn("t-del", 1),
            _txn("t-split", 31, date="2026-12-05"),
            _txn("t-xfer", 41, date="2026-12-06"),
            _txn("t-new-mod", 2),
            _txn("t-pend-mod", 2, pending=True),
        ],
        "removed": [
            {"transaction_id": "t-rm-rec"},
            {"transaction_id": "t-rm-split"},
            {"transaction_id": "never-seen"},
        ],
        "next_cursor": "c2",
        "has_more": False,
    }
    harness.set_item(json.loads(json.dumps(state)))
    result = harness.sync(connected["item"]["id"]).json()
    assert result["transactions_added"] == 1
    assert result["transactions_modified"] == 4
    assert result["transactions_removed"] == 1
    assert result["transactions_skipped_pending"] == 2
    warnings = " | ".join(result["warnings"])
    assert "'t-rec' is reconciled" in warnings
    assert "'t-split' is a split; kept its amount" in warnings
    assert "'t-xfer' is a paired transfer; kept its amount" in warnings
    assert "'t-rm-rec'" in warnings

    def get(transaction_id: int) -> dict[str, Any]:
        response: dict[str, Any] = harness.api.get(
            f"/api/transactions/{transaction_id}"
        ).json()
        return response

    reg = get(tid("-4.5"))
    assert (reg["amount"], reg["date"], reg["payee"], reg["note"]) == (
        "-50",
        "2026-12-02",
        "My Coffee",
        "mine",
    )
    unc = get(tid("-10"))
    assert (unc["amount"], unc["payee"]) == ("-11", "New Name")
    rec = get(tid("-20"))
    assert (rec["amount"], rec["status"]) == ("-20", "reconciled")
    assert get(tid("-7"))["deleted_at"] is not None
    split = get(tid("-30"))
    assert (split["amount"], split["date"]) == ("-30", "2026-12-05")
    assert {child["date"] for child in split["splits"]} == {"2026-12-05"}
    xfer = get(tid("-40"))
    assert (xfer["amount"], xfer["date"], xfer["transfer_transaction_id"]) == (
        "-40",
        "2026-12-06",
        counterpart["id"],
    )
    assert get(tid("-3"))["deleted_at"] is None
    removed_split = get(tid("-6"))
    assert removed_split["deleted_at"] is not None
    assert all(child["deleted_at"] is not None for child in removed_split["splits"])
    assert any(
        t["payee"] == "Coffee Shop" and t["amount"] == "-2"
        for t in harness.transactions()
    )

    state["sync_pages"]["c2"] = {
        "removed": [{"transaction_id": "t-xfer"}],
        "next_cursor": "c3",
        "has_more": False,
    }
    harness.set_item(json.loads(json.dumps(state)))
    result = harness.sync(connected["item"]["id"]).json()
    assert result["transactions_removed"] == 1
    assert get(tid("-40"))["deleted_at"] is not None
    assert get(counterpart["id"])["transfer_transaction_id"] is None


def test_transactions_sync_retries_mutation_and_falls_back(
    harness: PlaidHarness,
) -> None:
    page = {"added": [_txn("t1", 1)], "next_cursor": "c1", "has_more": False}
    harness.set_item({"accounts": [_depository()], "sync_pages": {"": {**page}}})
    item_id = harness.connect(initial_sync=False)["item"]["id"]

    harness.set_item(
        {
            "accounts": [_depository()],
            "sync_pages": {"": {**page, "mutation_fail_times": 2}},
        }
    )
    harness.fake("/_control/clear-requests")
    result = harness.sync(item_id)
    assert result.status_code == 200, result.text
    assert result.json()["transactions_added"] == 1
    assert [r["path"] for r in harness.requests()].count("/transactions/sync") == 3

    harness.set_item(
        {
            "accounts": [_depository()],
            "sync_pages": {
                "c1": {
                    "added": [_txn("t2", 2)],
                    "next_cursor": "c2",
                    "has_more": False,
                    "mutation_fail_times": 3,
                }
            },
        }
    )
    failed = harness.sync(item_id)
    assert failed.status_code == 502
    assert "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION" in failed.text
    assert len(harness.transactions()) == 1

    harness.set_item(
        {
            "accounts": [_depository()],
            "endpoint_errors": {
                "/transactions/sync": {
                    "status": 400,
                    "error_type": "ITEM_ERROR",
                    "error_code": "PRODUCTS_NOT_SUPPORTED",
                    "error_message": "nope",
                }
            },
        }
    )
    fallback = harness.sync(item_id)
    assert fallback.status_code == 200
    assert any("PRODUCTS_NOT_SUPPORTED" in w for w in fallback.json()["warnings"])
    harness.set_item({"accounts": [_depository()], "sync_pages": {}})
    harness.fake("/_control/clear-requests")
    harness.sync(item_id)
    assert harness.requests()[-1]["body"]["cursor"] == "c1"


def test_archived_accounts_are_left_alone(harness: PlaidHarness) -> None:
    state = {
        "accounts": [_depository()],
        "sync_pages": {
            "": {"added": [_txn("t1", 1)], "next_cursor": "c1", "has_more": False}
        },
    }
    harness.set_item(json.loads(json.dumps(state)))
    connected = harness.connect()
    account_id = connected["item"]["accounts"][0]["account_id"]
    harness.api.patch(
        f"/api/accounts/{account_id}",
        json={"status": "archived", "name": "Renamed by me"},
    )
    state["accounts"][0]["balances"]["current"] = 1
    state["sync_pages"]["c1"] = {
        "added": [_txn("t2", 2)],
        "removed": [{"transaction_id": "t1"}],
        "next_cursor": "c2",
        "has_more": False,
    }
    harness.set_item(json.loads(json.dumps(state)))
    result = harness.sync(connected["item"]["id"]).json()
    assert result["status"] == "ok"
    assert (result["holdings_updated"], result["transactions_added"]) == (0, 0)
    assert result["transactions_removed"] == 0
    account = harness.account(account_id)
    assert (account["name"], account["status"]) == ("Renamed by me", "archived")
    assert account["holdings"][0]["quantity"] == "5420.5"


def test_out_of_range_item_ids_are_not_found(harness: PlaidHarness) -> None:
    huge = 2**63
    assert harness.api.get(f"/api/plaid/items/{huge}").status_code == 404
    for suffix in ("sync", "complete-update", "disconnect"):
        response = harness.api.post(f"/api/plaid/items/{huge}/{suffix}", json={})
        assert response.status_code == 404, suffix


def test_null_quantity_entries_are_ignored(harness: PlaidHarness) -> None:
    state = _investment_state()
    state["accounts"] = [state["accounts"][2]]
    state.pop("sync_pages")
    vti_entry = state["holdings"][0]
    state["holdings"] = [
        {**vti_entry, "quantity": 10},
        {
            "account_id": "acc-brk",
            "security_id": "sec-vti",
            "quantity": None,
            "institution_price": 251.25,
            "iso_currency_code": "USD",
        },
    ]
    harness.set_item(json.loads(json.dumps(state)))
    connected = harness.connect()
    item_id = connected["item"]["id"]
    account_id = connected["item"]["accounts"][0]["account_id"]
    vti = _holdings_by_symbol(harness, account_id)["VTI"]
    assert vti["quantity"] == "10"
    rates = harness.api.get(f"/api/assets/{vti['asset']['id']}/rates").json()
    assert [(r["rate"], r["as_of"]) for r in rates] == [
        ("251.25", "2026-12-15T23:59:59Z")
    ]

    state["holdings"] = [state["holdings"][1]]
    harness.set_item(json.loads(json.dumps(state)))
    result = harness.sync(item_id).json()
    assert result["status"] == "ok"
    assert (result["holdings_updated"], result["snapshots_created"]) == (0, 0)
    assert result["rates_created"] == 0
    after = _holdings_by_symbol(harness, account_id)["VTI"]
    assert (after["id"], after["quantity"], after["as_of"]) == (
        vti["id"],
        "10",
        vti["as_of"],
    )
    snapshots = harness.api.get(
        f"/api/accounts/{account_id}/holdings/{vti['id']}/snapshots"
    )
    assert len(snapshots.json()) == 1


def _cash_state(*entries: tuple[str, str | None, float]) -> dict[str, Any]:
    """Brokerage-only item holding one cash security per (security_id, iso, quantity)."""
    return {
        "item": {"item_id": "item-main", "products": ["investments"]},
        "accounts": [
            _depository(
                "acc-brk", 12000, name="Brokerage", type="investment", subtype="ira"
            )
        ],
        "securities": [
            {
                "security_id": security_id,
                "name": f"Cash {security_id}",
                "ticker_symbol": None,
                "type": "cash",
                "is_cash_equivalent": True,
                "iso_currency_code": iso,
            }
            for security_id, iso, _ in entries
        ],
        "holdings": [
            {
                "account_id": "acc-brk",
                "security_id": security_id,
                "quantity": quantity,
                "iso_currency_code": iso,
            }
            for security_id, iso, quantity in entries
        ],
    }


@pytest.mark.parametrize("lost_code", [None, "E U R"])
def test_cash_security_keeps_its_currency_with_a_warning(
    harness: PlaidHarness, lost_code: str | None
) -> None:
    state = _cash_state(("sec-eur", "EUR", 100))
    vti = _investment_state()["securities"][0]
    state["securities"].append(vti)
    state["holdings"].append(
        {"account_id": "acc-brk", "security_id": "sec-vti", "quantity": 3}
    )
    harness.set_item(json.loads(json.dumps(state)))
    connected = harness.connect()
    assert connected["sync"]["warnings"] == []
    item_id = connected["item"]["id"]
    account_id = connected["item"]["accounts"][0]["account_id"]
    eur = _holdings_by_symbol(harness, account_id)["EUR"]

    state["securities"][0]["iso_currency_code"] = lost_code
    state["holdings"][0].update(quantity=120, iso_currency_code=lost_code)
    vti["iso_currency_code"] = None
    harness.set_item(json.loads(json.dumps(state)))
    result = harness.sync(item_id).json()
    assert result["status"] == "ok"
    # VTI is identified by its ticker, so losing its currency only skips its price.
    assert [w for w in result["warnings"] if "usable currency" in w] == [
        "Plaid security 'Cash sec-eur' no longer reports a usable currency; kept EUR"
    ]
    holdings = _holdings_by_symbol(harness, account_id)
    assert set(holdings) == {"EUR", "VTI"}
    assert (holdings["EUR"]["id"], holdings["EUR"]["quantity"]) == (eur["id"], "120")


@pytest.mark.parametrize("reverse", [False, True])
def test_two_unidentified_positions_resolving_together_are_summed(
    harness: PlaidHarness, reverse: bool
) -> None:
    def put(iso: str | None) -> None:
        state = _cash_state(("sec-a", iso, 100), ("sec-b", iso, 50))
        if reverse:
            state["holdings"].reverse()
        harness.set_item(state)

    put(None)
    connected = harness.connect()
    account_id = connected["item"]["accounts"][0]["account_id"]
    before = harness.account(account_id)["holdings"]
    assert sorted(h["quantity"] for h in before) == ["100", "50"]

    put("EUR")
    result = harness.sync(connected["item"]["id"]).json()
    assert (result["status"], result["warnings"]) == ("ok", [])
    after = harness.account(account_id)["holdings"]
    assert {h["id"] for h in after} == {h["id"] for h in before}
    assert sorted((h["quantity"], h["asset"]["symbol"] == "EUR") for h in after) == [
        ("0", False),
        ("150", True),
    ]


def test_transactions_not_ready_keeps_cursor_and_commits_the_rest(
    harness: PlaidHarness,
) -> None:
    state = _investment_state()
    state["sync_pages"] = {}
    harness.set_item(json.loads(json.dumps(state)))
    connected = harness.connect()
    sync = connected["sync"]
    assert sync["status"] == "ok"
    assert (
        "Transactions are not ready in Plaid yet; will retry next sync"
        in sync["warnings"]
    )
    assert sync["accounts_created"] == 3
    assert sync["transactions_added"] == 0
    assert sync["rates_created"] > 0
    item = connected["item"]
    assert (item["status"], item["error_code"]) == ("active", None)
    brokerage = next(
        a["account_id"] for a in item["accounts"] if a["account_name"] == "Brokerage"
    )
    assert set(_holdings_by_symbol(harness, brokerage)) == {"VTI", "USD"}
    assert harness.transactions() == []

    state = _investment_state()
    harness.set_item(json.loads(json.dumps(state)))
    harness.fake("/_control/clear-requests")
    result = harness.sync(item["id"]).json()
    assert result["status"] == "ok"
    assert not any("not ready" in w for w in result["warnings"])
    assert result["transactions_added"] == 3
    first = next(r for r in harness.requests() if r["path"] == "/transactions/sync")
    assert "cursor" not in first["body"]

    # Once a cursor is saved, an empty answer leaves it in place.
    state["sync_pages"] = {"c1": {"next_cursor": "", "has_more": False}}
    for _ in range(2):
        harness.set_item(json.loads(json.dumps(state)))
        harness.fake("/_control/clear-requests")
        result = harness.sync(item["id"]).json()
        assert result["status"] == "ok"
        assert any("not ready" in w for w in result["warnings"])
        sent = [r for r in harness.requests() if r["path"] == "/transactions/sync"]
        assert [r["body"]["cursor"] for r in sent] == ["c1"]
    assert len(harness.transactions()) == 3


@pytest.mark.parametrize(
    "page",
    [
        {"next_cursor": "", "has_more": True},
        {"next_cursor": "  ", "has_more": True},
        {"next_cursor": 5, "has_more": False},
        {"next_cursor": None, "has_more": False},
    ],
)
def test_malformed_next_cursor_fails_the_sync(
    harness: PlaidHarness, page: dict[str, Any]
) -> None:
    harness.set_item({"accounts": [_depository()], "sync_pages": {"": page}})
    item_id = harness.connect(initial_sync=False)["item"]["id"]
    failed = harness.sync(item_id)
    assert failed.status_code == 502, failed.text
    stored = harness.api.get(f"/api/plaid/items/{item_id}").json()
    assert (stored["status"], stored["error_code"]) == ("error", "INVALID_RESPONSE")
    assert stored["accounts"] == []


def test_parse_sync_page_next_cursor_rules() -> None:
    path = "/transactions/sync"
    assert (
        parse_sync_page(path, {"next_cursor": "", "has_more": False}).next_cursor == ""
    )
    assert (
        parse_sync_page(path, {"next_cursor": " c1 ", "has_more": True}).next_cursor
        == "c1"
    )
    for response in (
        {"has_more": False},
        {"next_cursor": ["c1"], "has_more": False},
        {"next_cursor": "", "has_more": True},
    ):
        with pytest.raises(PlaidApiError) as raised:
            parse_sync_page(path, response)
        assert raised.value.error_code == "INVALID_RESPONSE"
