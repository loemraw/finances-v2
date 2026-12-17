"""Plaid integration: lifecycle endpoints and sync engine against the local boundary fake."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Self

import httpx
import pytest
from app.config import Settings
from app.main import create_app
from app.money import canonicalize_decimal_value, sum_decimals
from app.services.plaid_client import sanitize_message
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
