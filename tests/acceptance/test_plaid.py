"""Black-box acceptance tests for the Plaid backend integration (/api/plaid/*)."""

from __future__ import annotations

import copy
import json
import re
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, TypeGuard

import httpx
import pytest

from .conftest import LiveStack, run_live_stack

ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1
OUT_OF_INT64_IDS = (INT64_MAX + 1, INT64_MIN - 1, 999_999_999_999_999_999_999_999)

PLAID_STATUS_KEYS = {
    "configured",
    "environment_url",
    "redirect_uri_configured",
    "item_count",
    "active_item_count",
    "login_required_count",
    "error_count",
    "disconnected_count",
}
PLAID_LINK_TOKEN_KEYS = {
    "link_token",
    "expiration",
    "request_id",
    "mode",
    "item_id",
}
PLAID_ITEM_KEYS = {
    "id",
    "external_item_id",
    "institution_id",
    "institution_name",
    "status",
    "products",
    "available_products",
    "error_code",
    "error_message",
    "last_synced_at",
    "last_sync_error_at",
    "disconnected_at",
    "created_at",
    "updated_at",
    "accounts",
}
PLAID_LINKED_ACCOUNT_KEYS = {
    "account_id",
    "external_account_id",
    "plaid_name",
    "official_name",
    "plaid_type",
    "plaid_subtype",
    "account_name",
    "account_status",
}
PLAID_SYNC_RESULT_KEYS = {
    "item_id",
    "external_item_id",
    "status",
    "synced_at",
    "accounts_created",
    "accounts_updated",
    "holdings_updated",
    "snapshots_created",
    "rates_created",
    "transactions_added",
    "transactions_modified",
    "transactions_removed",
    "transactions_skipped_pending",
    "warnings",
    "error_code",
    "error_message",
}
PLAID_EXCHANGE_KEYS = {"item", "sync"}
PLAID_COMPLETE_UPDATE_KEYS = {"item", "sync"}
PLAID_BATCH_SYNC_KEYS = {
    "synced_count",
    "failed_count",
    "skipped_count",
    "results",
}


# ---------------------------------------------------------------------------
# Helpers: strict shape assertions, ledger inspection, and fake controller
# ---------------------------------------------------------------------------


def _is_strict_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _assert_utc_timestamp(value: object) -> None:
    assert isinstance(value, str), f"Expected UTC ISO string, got {value!r}"
    assert ISO_UTC_RE.match(value), (
        f"Timestamp {value!r} does not match YYYY-MM-DDTHH:MM:SSZ"
    )
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None


def _assert_canonical_decimal(value: object) -> None:
    assert isinstance(value, str), f"Expected decimal string, got {value!r}"
    assert value == value.strip() and value != ""
    assert "e" not in value.lower(), f"Scientific notation not allowed: {value!r}"
    dec = Decimal(value)
    assert dec.is_finite()
    if dec == 0:
        assert value == "0", f"Zero must be canonical '0', got {value!r}"
    elif "." in value:
        assert not value.endswith("0"), f"Trailing fractional zero: {value!r}"


def _assert_plaid_status_shape(
    data: dict[str, Any], *, expected_env_url: str | None = None
) -> None:
    assert set(data.keys()) == PLAID_STATUS_KEYS
    assert isinstance(data["configured"], bool)
    assert isinstance(data["environment_url"], str) and data["environment_url"] != ""
    if expected_env_url is not None:
        assert data["environment_url"].rstrip("/") == expected_env_url.rstrip("/")
    assert isinstance(data["redirect_uri_configured"], bool)
    for key in (
        "item_count",
        "active_item_count",
        "login_required_count",
        "error_count",
        "disconnected_count",
    ):
        assert _is_strict_int(data[key]) and data[key] >= 0
    assert data["item_count"] == (
        data["active_item_count"]
        + data["login_required_count"]
        + data["error_count"]
        + data["disconnected_count"]
    )


def _assert_link_token_shape(
    data: dict[str, Any], *, expected_mode: str, expected_item_id: int | None
) -> None:
    assert set(data.keys()) == PLAID_LINK_TOKEN_KEYS
    assert isinstance(data["link_token"], str) and data["link_token"] != ""
    assert isinstance(data["expiration"], str) and data["expiration"] != ""
    assert isinstance(data["request_id"], str) and data["request_id"] != ""
    assert data["mode"] == expected_mode
    assert data["item_id"] == expected_item_id


def _assert_linked_account_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == PLAID_LINKED_ACCOUNT_KEYS
    assert _is_strict_int(data["account_id"])
    assert isinstance(data["external_account_id"], str) and data["external_account_id"]
    assert isinstance(data["plaid_name"], str) and data["plaid_name"]
    assert data["official_name"] is None or isinstance(data["official_name"], str)
    assert isinstance(data["plaid_type"], str) and data["plaid_type"]
    assert data["plaid_subtype"] is None or isinstance(data["plaid_subtype"], str)
    assert isinstance(data["account_name"], str) and data["account_name"]
    assert data["account_status"] in {"active", "archived"}


def _assert_plaid_item_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == PLAID_ITEM_KEYS
    assert "access_token" not in data
    assert "access_token_encrypted" not in data
    assert _is_strict_int(data["id"])
    assert isinstance(data["external_item_id"], str) and data["external_item_id"]
    assert data["institution_id"] is None or isinstance(data["institution_id"], str)
    assert data["institution_name"] is None or isinstance(data["institution_name"], str)
    assert data["status"] in {"active", "login_required", "error", "disconnected"}
    assert isinstance(data["products"], list)
    assert all(isinstance(p, str) for p in data["products"])
    assert isinstance(data["available_products"], list)
    assert all(isinstance(p, str) for p in data["available_products"])
    assert data["error_code"] is None or isinstance(data["error_code"], str)
    assert data["error_message"] is None or isinstance(data["error_message"], str)
    for ts_field in ("last_synced_at", "last_sync_error_at", "disconnected_at"):
        if data[ts_field] is not None:
            _assert_utc_timestamp(data[ts_field])
    if data["status"] == "disconnected":
        assert data["disconnected_at"] is not None
    else:
        assert data["disconnected_at"] is None
    _assert_utc_timestamp(data["created_at"])
    _assert_utc_timestamp(data["updated_at"])
    accounts = data["accounts"]
    assert isinstance(accounts, list)
    for acct in accounts:
        _assert_linked_account_shape(acct)
    acct_sort_keys = [(a["account_name"], a["account_id"]) for a in accounts]
    assert acct_sort_keys == sorted(acct_sort_keys)


def _assert_sync_result_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == PLAID_SYNC_RESULT_KEYS
    assert _is_strict_int(data["item_id"])
    assert isinstance(data["external_item_id"], str) and data["external_item_id"]
    assert data["status"] in {"ok", "login_required", "error", "skipped"}
    if data["status"] == "ok":
        _assert_utc_timestamp(data["synced_at"])
        assert data["error_code"] is None
        assert data["error_message"] is None
    else:
        assert data["synced_at"] is None
    for count_field in (
        "accounts_created",
        "accounts_updated",
        "holdings_updated",
        "snapshots_created",
        "rates_created",
        "transactions_added",
        "transactions_modified",
        "transactions_removed",
        "transactions_skipped_pending",
    ):
        assert _is_strict_int(data[count_field]) and data[count_field] >= 0
    assert isinstance(data["warnings"], list)
    assert all(isinstance(w, str) and w.strip() != "" for w in data["warnings"])
    assert data["error_code"] is None or isinstance(data["error_code"], str)
    assert data["error_message"] is None or isinstance(data["error_message"], str)


def _assert_batch_sync_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == PLAID_BATCH_SYNC_KEYS
    for key in ("synced_count", "failed_count", "skipped_count"):
        assert _is_strict_int(data[key]) and data[key] >= 0
    results = data["results"]
    assert isinstance(results, list)
    for entry in results:
        _assert_sync_result_shape(entry)
    assert data["synced_count"] + data["failed_count"] + data["skipped_count"] == len(
        results
    )
    item_ids = [r["item_id"] for r in results]
    assert item_ids == sorted(item_ids)


def _assert_no_secrets_in_text(text: str, secrets: list[str]) -> None:
    assert "gAAAAA" not in text, "Fernet ciphertext prefix leaked in output"
    assert "plaid_client_id" not in text, "Secret file name leaked in output"
    assert "plaid_secret" not in text, "Secret file name leaked in output"
    for secret in secrets:
        assert secret != ""
        assert secret not in text, f"Secret value {secret!r} leaked in output"


def _head_commit_id(client: httpx.Client) -> int | None:
    resp = client.get("/api/health")
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["status"] == "ok"
    head_id = payload["head_commit_id"]
    assert head_id is None or _is_strict_int(head_id)
    return head_id


def _assert_new_commit(
    client: httpx.Client,
    prev_head_id: int | None,
    *,
    expected_actor: str | None = None,
    expected_reason: str | None = None,
) -> dict[str, Any]:
    expected_id = 1 if prev_head_id is None else prev_head_id + 1
    assert _head_commit_id(client) == expected_id
    commits_resp = client.get("/api/history/commits", params={"limit": 5})
    assert commits_resp.status_code == 200, commits_resp.text
    commits = commits_resp.json()
    assert len(commits) >= 1
    latest = commits[0]
    assert latest["id"] == expected_id
    assert latest["parent_id"] == prev_head_id
    if expected_actor is not None:
        assert latest["actor"] == expected_actor
    if expected_reason is not None:
        assert latest["reason"] == expected_reason
    else:
        assert isinstance(latest["reason"], str) and latest["reason"].strip() != ""
    assert isinstance(latest["patches"], list) and len(latest["patches"]) >= 1
    return latest


def _has_patch(
    commit: dict[str, Any],
    *,
    table: str,
    op: str,
    row_pk: int | str | None = None,
) -> bool:
    for patch in commit["patches"]:
        if patch["table_name"] != table or patch["op"] != op:
            continue
        if row_pk is None or str(patch["row_pk"]) == str(row_pk):
            return True
    return False


class PlaidFakeController:
    """State manager for dev/fakes/plaid.py immune to shallow vs deep merge details."""

    def __init__(self, plaid_url: str) -> None:
        self._client = httpx.Client(base_url=plaid_url, timeout=10.0)
        self.institutions: dict[str, dict[str, Any]] = {}
        self.public_tokens: dict[str, dict[str, str]] = {}
        self.items: dict[str, dict[str, Any]] = {}
        self.endpoint_errors: dict[str, dict[str, Any]] = {}

    def close(self) -> None:
        self._client.close()

    def reset(self) -> None:
        self.institutions = {}
        self.public_tokens = {}
        self.items = {}
        self.endpoint_errors = {}
        resp = self._client.post("/_control/reset")
        assert resp.status_code == 200, resp.text

    def clear_requests(self) -> None:
        resp = self._client.post("/_control/clear-requests")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"status": "cleared"}

    def requests(self) -> list[dict[str, Any]]:
        resp = self._client.get("/_control/requests")
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        assert "requests" in payload and isinstance(payload["requests"], list)
        return payload["requests"]

    def apply(self) -> None:
        resp = self._client.post(
            "/_control/set-state",
            json={
                "institutions": copy.deepcopy(self.institutions),
                "public_tokens": copy.deepcopy(self.public_tokens),
                "items": copy.deepcopy(self.items),
                "endpoint_errors": copy.deepcopy(self.endpoint_errors),
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"status": "updated"}

    def register_institution(self, institution_id: str, name: str) -> None:
        self.institutions[institution_id] = {
            "institution_id": institution_id,
            "name": name,
        }

    def register_item(
        self,
        *,
        public_token: str,
        access_token: str,
        external_item_id: str,
        institution_id: str | None = None,
        products: list[str] | None = None,
        available_products: list[str] | None = None,
        accounts: list[dict[str, Any]] | None = None,
        holdings: list[dict[str, Any]] | None = None,
        securities: list[dict[str, Any]] | None = None,
        transactions: list[dict[str, Any]] | None = None,
        sync_pages: dict[str, dict[str, Any]] | None = None,
        endpoint_errors: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        prods = list(products) if products is not None else ["transactions"]
        avail = (
            list(available_products)
            if available_products is not None
            else ["investments", "balance"]
        )
        self.public_tokens[public_token] = {
            "access_token": access_token,
            "item_id": external_item_id,
        }
        item_state: dict[str, Any] = {
            "item": {
                "item_id": external_item_id,
                "institution_id": institution_id,
                "products": prods,
                "billed_products": list(prods),
                "available_products": avail,
                "error": None,
            },
            "accounts": list(accounts or []),
            "holdings": list(holdings or []),
            "securities": list(securities or []),
            "transactions": list(transactions or []),
            "endpoint_errors": dict(endpoint_errors or {}),
            "revoked": False,
        }
        if sync_pages is not None:
            item_state["sync_pages"] = copy.deepcopy(sync_pages)
        self.items[access_token] = item_state
        return item_state


def _plaid_account(
    account_id: str,
    name: str,
    *,
    plaid_type: str = "depository",
    subtype: str | None = "checking",
    mask: str | None = "1234",
    official_name: str | None = None,
    current: float | None = 100.0,
    iso_currency_code: str | None = "USD",
    unofficial_currency_code: str | None = None,
) -> dict[str, Any]:
    return {
        "account_id": account_id,
        "name": name,
        "official_name": official_name,
        "mask": mask,
        "type": plaid_type,
        "subtype": subtype,
        "balances": {
            "current": current,
            "available": current,
            "limit": None,
            "iso_currency_code": iso_currency_code,
            "unofficial_currency_code": unofficial_currency_code,
        },
    }


def _plaid_tx(
    transaction_id: str,
    account_id: str,
    *,
    amount: float = 12.50,
    tx_date: str = "2026-12-10",
    authorized_date: str | None = "2026-12-09",
    name: str = "COFFEE SHOP #1",
    merchant_name: str | None = "Coffee Shop",
    pending: bool = False,
    iso_currency_code: str | None = "USD",
    unofficial_currency_code: str | None = None,
    payment_channel: str | None = "in store",
    pfc_primary: str | None = "FOOD_AND_DRINK",
    pfc_detailed: str | None = "FOOD_AND_DRINK_COFFEE",
) -> dict[str, Any]:
    tx: dict[str, Any] = {
        "transaction_id": transaction_id,
        "account_id": account_id,
        "amount": amount,
        "date": tx_date,
        "authorized_date": authorized_date,
        "name": name,
        "merchant_name": merchant_name,
        "pending": pending,
        "iso_currency_code": iso_currency_code,
        "unofficial_currency_code": unofficial_currency_code,
        "payment_channel": payment_channel,
    }
    if pfc_primary is not None or pfc_detailed is not None:
        tx["personal_finance_category"] = {
            "primary": pfc_primary,
            "detailed": pfc_detailed,
        }
    return tx


def _plaid_security(
    security_id: str,
    *,
    name: str | None = "Security Name",
    ticker_symbol: str | None = None,
    plaid_type: str | None = "etf",
    is_cash_equivalent: bool = False,
    close_price: float | None = None,
    close_price_as_of: str | None = None,
    iso_currency_code: str | None = "USD",
    unofficial_currency_code: str | None = None,
    cusip: str | None = None,
    isin: str | None = None,
) -> dict[str, Any]:
    return {
        "security_id": security_id,
        "name": name,
        "ticker_symbol": ticker_symbol,
        "type": plaid_type,
        "is_cash_equivalent": is_cash_equivalent,
        "close_price": close_price,
        "close_price_as_of": close_price_as_of,
        "iso_currency_code": iso_currency_code,
        "unofficial_currency_code": unofficial_currency_code,
        "cusip": cusip,
        "isin": isin,
    }


def _plaid_holding(
    account_id: str,
    security_id: str,
    *,
    quantity: float | None = 1.0,
    institution_price: float | None = None,
    institution_price_as_of: str | None = None,
    institution_price_datetime: str | None = None,
    iso_currency_code: str | None = "USD",
    unofficial_currency_code: str | None = None,
) -> dict[str, Any]:
    return {
        "account_id": account_id,
        "security_id": security_id,
        "quantity": quantity,
        "institution_price": institution_price,
        "institution_price_as_of": institution_price_as_of,
        "institution_price_datetime": institution_price_datetime,
        "iso_currency_code": iso_currency_code,
        "unofficial_currency_code": unofficial_currency_code,
    }


def _plaid_error(
    error_code: str,
    *,
    status: int = 400,
    error_type: str = "ITEM_ERROR",
    error_message: str = "Plaid error occurred",
    once: bool = False,
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "status": status,
        "error_type": error_type,
        "error_code": error_code,
        "error_message": error_message,
    }
    if once:
        spec["once"] = True
    return spec


@contextmanager
def _plaid_env(
    tmp_path_factory: pytest.TempPathFactory,
    *,
    seed_profile: str = "empty",
    log_filename: str,
    plaid_configured: bool = True,
    workdir: Path | None = None,
) -> Iterator[tuple[LiveStack, httpx.Client, PlaidFakeController]]:
    with (
        run_live_stack(
            tmp_path_factory,
            seed_profile=seed_profile,
            log_filename=log_filename,
            plaid_configured=plaid_configured,
            workdir=workdir,
        ) as stack,
        httpx.Client(base_url=stack.app_url, timeout=15.0) as api,
    ):
        fake = PlaidFakeController(stack.plaid_url)
        try:
            yield stack, api, fake
        finally:
            fake.close()


def _exchange(
    api: httpx.Client,
    public_token: str,
    *,
    initial_sync: bool = True,
    institution_id: str | None = None,
    institution_name: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "public_token": public_token,
        "initial_sync": initial_sync,
    }
    if institution_id is not None:
        body["institution_id"] = institution_id
    if institution_name is not None:
        body["institution_name"] = institution_name
    if reason is not None:
        body["reason"] = reason
    resp = api.post("/api/plaid/items/exchange", json=body)
    assert resp.status_code == 201, resp.text
    payload = resp.json()
    assert set(payload.keys()) == PLAID_EXCHANGE_KEYS
    _assert_plaid_item_shape(payload["item"])
    if initial_sync:
        assert payload["sync"] is not None
        _assert_sync_result_shape(payload["sync"])
    else:
        assert payload["sync"] is None
    return payload


def _get_account(api: httpx.Client, account_id: int) -> dict[str, Any]:
    resp = api.get(f"/api/accounts/{account_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _get_snapshots(
    api: httpx.Client, account_id: int, holding_id: int
) -> list[dict[str, Any]]:
    resp = api.get(f"/api/accounts/{account_id}/holdings/{holding_id}/snapshots")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _get_assets_by_symbol(
    api: httpx.Client, *, include_unknown: bool = True
) -> dict[str | None, list[dict[str, Any]]]:
    resp = api.get(
        "/api/assets",
        params={"include_unknown": "true" if include_unknown else "false"},
    )
    assert resp.status_code == 200, resp.text
    grouped: dict[str | None, list[dict[str, Any]]] = {}
    for asset in resp.json():
        grouped.setdefault(asset["symbol"], []).append(asset)
    return grouped


def _get_unknown_asset(api: httpx.Client) -> dict[str, Any]:
    resp = api.get("/api/assets", params={"include_unknown": "true"})
    assert resp.status_code == 200, resp.text
    unknowns = [a for a in resp.json() if a["is_unknown"]]
    assert len(unknowns) == 1, (
        f"Expected singleton Unknown Currency, found {unknowns!r}"
    )
    return unknowns[0]


def _list_txs(api: httpx.Client, **params: Any) -> list[dict[str, Any]]:
    query: dict[str, Any] = {"limit": 200, **params}
    resp = api.get("/api/transactions", params=query)
    assert resp.status_code == 200, resp.text
    return resp.json()["items"]


# ---------------------------------------------------------------------------
# 1. OpenAPI contract
# ---------------------------------------------------------------------------


def test_openapi_contract_exposes_plaid_surface(live_stack: LiveStack) -> None:
    resp = httpx.get(f"{live_stack.app_url}/openapi.json", timeout=10.0)
    assert resp.status_code == 200, resp.text
    paths = resp.json()["paths"]

    expected_methods = {
        "/api/plaid/status": {"get"},
        "/api/plaid/link-tokens": {"post"},
        "/api/plaid/items/exchange": {"post"},
        "/api/plaid/items": {"get"},
        "/api/plaid/items/{item_id}": {"get"},
        "/api/plaid/items/{item_id}/complete-update": {"post"},
        "/api/plaid/items/{item_id}/sync": {"post"},
        "/api/plaid/sync": {"post"},
        "/api/plaid/items/{item_id}/disconnect": {"post"},
    }
    for path, methods in expected_methods.items():
        assert path in paths, f"Missing OpenAPI path {path}"
        for method in methods:
            assert method in paths[path], f"Missing {method.upper()} on {path}"
    assert "delete" not in paths["/api/plaid/items/{item_id}"]


# ---------------------------------------------------------------------------
# 2. Unconfigured stack (plaid_configured=False) & 503 guards
# ---------------------------------------------------------------------------


def test_unconfigured_plaid_status_and_503_guards(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="plaid-unconfigured.log",
        plaid_configured=False,
    ) as (stack, api, fake):
        fake.clear_requests()

        status_resp = api.get("/api/plaid/status")
        assert status_resp.status_code == 200, status_resp.text
        status = status_resp.json()
        _assert_plaid_status_shape(status, expected_env_url=stack.plaid_url)
        assert status["configured"] is False
        assert status["redirect_uri_configured"] is False
        assert status["item_count"] == 0
        _assert_no_secrets_in_text(status_resp.text, [])

        assert api.get("/api/plaid/items").status_code == 200
        assert api.get("/api/plaid/items").json() == []
        assert api.get("/api/plaid/items/1").status_code == 404

        assert api.post("/api/plaid/link-tokens", json={}).status_code == 503
        assert (
            api.post(
                "/api/plaid/items/exchange",
                json={"public_token": "public-sandbox-unconfigured"},
            ).status_code
            == 503
        )
        assert api.post("/api/plaid/sync", json={}).status_code == 503

        # Zero upstream calls and zero DB commits when unconfigured.
        assert fake.requests() == []
        assert _head_commit_id(api) is None


def test_unconfigured_stack_with_existing_item_503_and_force_disconnect(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    shared_dir = tmp_path_factory.mktemp("plaid_reconfigure_shared")

    with _plaid_env(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="plaid-reconf-phase1.log",
        plaid_configured=True,
        workdir=shared_dir,
    ) as (_, api1, fake1):
        fake1.register_institution("ins_1", "First Bank")
        fake1.register_item(
            public_token="pub-reconf-1",
            access_token="access-sandbox-reconf-1",
            external_item_id="item-reconf-1",
            institution_id="ins_1",
        )
        fake1.apply()
        exchanged = _exchange(api1, "pub-reconf-1", initial_sync=False)
        item_id = exchanged["item"]["id"]

    # Restart backend against the same DB with Plaid credentials omitted.
    with _plaid_env(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="plaid-reconf-phase2.log",
        plaid_configured=False,
        workdir=shared_dir,
    ) as (stack2, api2, fake2):
        fake2.clear_requests()

        status = api2.get("/api/plaid/status").json()
        _assert_plaid_status_shape(status, expected_env_url=stack2.plaid_url)
        assert status["configured"] is False
        assert status["item_count"] == 1
        assert status["active_item_count"] == 1

        prev_head = _head_commit_id(api2)

        assert (
            api2.post("/api/plaid/link-tokens", json={"item_id": item_id}).status_code
            == 503
        )
        assert api2.post(f"/api/plaid/items/{item_id}/sync", json={}).status_code == 503
        assert (
            api2.post(
                f"/api/plaid/items/{item_id}/complete-update", json={"sync": True}
            ).status_code
            == 503
        )
        assert (
            api2.post(
                f"/api/plaid/items/{item_id}/disconnect", json={"force": False}
            ).status_code
            == 503
        )
        assert fake2.requests() == []
        assert _head_commit_id(api2) == prev_head
        assert api2.get(f"/api/plaid/items/{item_id}").json()["status"] == "active"

        # complete-update with sync=False does not require Plaid credentials.
        cu_nosync = api2.post(
            f"/api/plaid/items/{item_id}/complete-update", json={"sync": False}
        )
        assert cu_nosync.status_code == 200, cu_nosync.text
        assert cu_nosync.json()["sync"] is None
        assert cu_nosync.json()["item"]["status"] == "active"

        # disconnect with force=True succeeds locally without credentials.
        disc = api2.post(
            f"/api/plaid/items/{item_id}/disconnect",
            json={"force": True, "reason": "Force local disconnect"},
        )
        assert disc.status_code == 200, disc.text
        _assert_plaid_item_shape(disc.json())
        assert disc.json()["status"] == "disconnected"
        _assert_new_commit(
            api2,
            prev_head,
            expected_actor="user",
            expected_reason="Force local disconnect",
        )

        # Already-disconnected item is an idempotent no-op without credentials.
        after_disc_head = _head_commit_id(api2)
        repeat = api2.post(
            f"/api/plaid/items/{item_id}/disconnect", json={"force": False}
        )
        assert repeat.status_code == 200, repeat.text
        assert repeat.json()["status"] == "disconnected"
        assert _head_commit_id(api2) == after_disc_head
        assert fake2.requests() == []


# ---------------------------------------------------------------------------
# 3. Link tokens: create mode, update mode, validation, errors, inspection
# ---------------------------------------------------------------------------


def test_link_tokens_create_update_validation_and_errors(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="plaid-link-tokens.log",
    ) as (stack, api, fake):
        status = api.get("/api/plaid/status").json()
        _assert_plaid_status_shape(status, expected_env_url=stack.plaid_url)
        assert status["configured"] is True
        assert status["redirect_uri_configured"] is False

        # 1) Create-mode defaults: products=["transactions"], optional_products=["investments"].
        fake.clear_requests()
        resp_default = api.post("/api/plaid/link-tokens", json={})
        assert resp_default.status_code == 200, resp_default.text
        _assert_link_token_shape(
            resp_default.json(), expected_mode="create", expected_item_id=None
        )
        assert _head_commit_id(api) is None

        reqs = fake.requests()
        assert len(reqs) == 1
        assert reqs[0]["method"] == "POST"
        assert reqs[0]["path"] == "/link/token/create"
        body = reqs[0]["body"]
        client_id = body["client_id"]
        secret = body["secret"]
        assert isinstance(client_id, str) and client_id != ""
        assert isinstance(secret, str) and secret != ""
        assert body["products"] == ["transactions"]
        assert body["optional_products"] == ["investments"]
        assert body["country_codes"] == ["US"]
        assert body["language"] == "en"
        assert isinstance(body["client_name"], str) and body["client_name"] != ""
        assert isinstance(body["user"]["client_user_id"], str)
        assert "access_token" not in body
        assert "redirect_uri" not in body
        assert "update" not in body
        _assert_no_secrets_in_text(resp_default.text, [client_id, secret])

        # 2) Explicit products=["investments"] omits optional_products by default.
        fake.clear_requests()
        resp_inv = api.post(
            "/api/plaid/link-tokens", json={"products": ["investments"]}
        )
        assert resp_inv.status_code == 200, resp_inv.text
        inv_body = fake.requests()[0]["body"]
        assert inv_body["products"] == ["investments"]
        assert "optional_products" not in inv_body

        # 3) Deduplicated products preserving order + explicit optional_products=[] omits optional_products.
        fake.clear_requests()
        resp_dedup = api.post(
            "/api/plaid/link-tokens",
            json={
                "products": ["transactions", "auth", "transactions"],
                "optional_products": [],
            },
        )
        assert resp_dedup.status_code == 200, resp_dedup.text
        dedup_body = fake.requests()[0]["body"]
        assert dedup_body["products"] == ["transactions", "auth"]
        assert "optional_products" not in dedup_body

        # 4) Explicit optional_products + redirect_uri override.
        fake.clear_requests()
        resp_redir = api.post(
            "/api/plaid/link-tokens",
            json={
                "products": ["transactions"],
                "optional_products": ["liabilities"],
                "redirect_uri": "https://app.example.com/plaid/oauth",
            },
        )
        assert resp_redir.status_code == 200, resp_redir.text
        redir_body = fake.requests()[0]["body"]
        assert redir_body["products"] == ["transactions"]
        assert redir_body["optional_products"] == ["liabilities"]
        assert redir_body["redirect_uri"] == "https://app.example.com/plaid/oauth"

        # 5) Update mode on an existing item (default and with account_selection_enabled=True).
        access_tok = "access-sandbox-link-update-tok"
        fake.register_institution("ins_upd", "Update Bank")
        fake.register_item(
            public_token="pub-link-upd",
            access_token=access_tok,
            external_item_id="item-link-upd",
            institution_id="ins_upd",
        )
        fake.apply()
        item_id = _exchange(api, "pub-link-upd", initial_sync=False)["item"]["id"]
        head_after_exchange = _head_commit_id(api)

        fake.clear_requests()
        upd_resp = api.post("/api/plaid/link-tokens", json={"item_id": item_id})
        assert upd_resp.status_code == 200, upd_resp.text
        _assert_link_token_shape(
            upd_resp.json(), expected_mode="update", expected_item_id=item_id
        )
        _assert_no_secrets_in_text(upd_resp.text, [client_id, secret, access_tok])
        upd_body = fake.requests()[0]["body"]
        assert upd_body["access_token"] == access_tok
        assert "products" not in upd_body
        assert "optional_products" not in upd_body
        assert not (upd_body.get("update") or {}).get("account_selection_enabled")

        fake.clear_requests()
        acct_sel_resp = api.post(
            "/api/plaid/link-tokens",
            json={
                "item_id": item_id,
                "account_selection_enabled": True,
                "redirect_uri": "https://app.example.com/plaid/reauth",
            },
        )
        assert acct_sel_resp.status_code == 200, acct_sel_resp.text
        _assert_link_token_shape(
            acct_sel_resp.json(), expected_mode="update", expected_item_id=item_id
        )
        sel_body = fake.requests()[0]["body"]
        assert sel_body["access_token"] == access_tok
        assert sel_body["update"] == {"account_selection_enabled": True}
        assert sel_body["redirect_uri"] == "https://app.example.com/plaid/reauth"
        assert "products" not in sel_body
        assert "optional_products" not in sel_body
        assert _head_commit_id(api) == head_after_exchange

        # 6) Validation errors (422) make zero Plaid requests and zero commits.
        fake.clear_requests()
        invalid_bodies: list[dict[str, Any]] = [
            {"products": []},
            {"products": ["identity"]},
            {"optional_products": ["assets"]},
            {"products": ["transactions"], "optional_products": ["transactions"]},
            {
                "products": ["transactions", "investments"],
                "optional_products": ["investments"],
            },
            {"redirect_uri": ""},
            {"redirect_uri": "   "},
            {"account_selection_enabled": True},
            {"item_id": None, "account_selection_enabled": True},
            {"item_id": item_id, "products": ["transactions"]},
            {"item_id": item_id, "optional_products": ["investments"]},
            {"item_id": item_id, "optional_products": []},
            {"item_id": str(item_id)},
            {"item_id": True},
            {"account_selection_enabled": "true"},
            {"account_selection_enabled": 1},
            {"redirect_uri": 123},
            {"extra_unknown_key": "bad"},
        ]
        for payload in invalid_bodies:
            bad = api.post("/api/plaid/link-tokens", json=payload)
            assert bad.status_code == 422, (payload, bad.status_code, bad.text)
        assert fake.requests() == []

        # 7) Missing and out-of-int64 item_id -> 404.
        for missing_id in (99999999, *OUT_OF_INT64_IDS):
            miss = api.post("/api/plaid/link-tokens", json={"item_id": missing_id})
            assert miss.status_code == 404, (missing_id, miss.status_code, miss.text)
        assert fake.requests() == []

        # 8) Disconnected item -> 409 Conflict.
        assert (
            api.post(f"/api/plaid/items/{item_id}/disconnect", json={}).status_code
            == 200
        )
        fake.clear_requests()
        disc_resp = api.post("/api/plaid/link-tokens", json={"item_id": item_id})
        assert disc_resp.status_code == 409, disc_resp.text
        assert fake.requests() == []

        # 9) Upstream Plaid failure -> 502 Bad Gateway (HTTP error + network fault), no secret leak.
        fake.endpoint_errors["/link/token/create"] = _plaid_error(
            "INVALID_FIELD",
            status=400,
            error_type="INVALID_REQUEST",
            error_message=f"Rejected for {client_id} / {secret}",
        )
        fake.apply()
        fail_http = api.post("/api/plaid/link-tokens", json={})
        assert fail_http.status_code == 502, fail_http.text
        _assert_no_secrets_in_text(fail_http.text, [client_id, secret])

        fake.endpoint_errors["/link/token/create"] = {"mode": "network"}
        fake.apply()
        fail_net = api.post("/api/plaid/link-tokens", json={})
        assert fail_net.status_code == 502, fail_net.text
        _assert_no_secrets_in_text(fail_net.text, [client_id, secret])


# ---------------------------------------------------------------------------
# 4. Exchange, items listing, account ordering, best-effort metadata, status counts
# ---------------------------------------------------------------------------


def test_exchange_items_listing_ordering_best_effort_and_errors(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="plaid-exchange-listing.log",
    ) as (stack, api, fake):
        fake.register_institution("ins_chase", "Chase")
        fake.register_institution("ins_ally", "Ally Bank")
        fake.register_institution("ins_err", "Error Credit Union")
        fake.register_institution("ins_reauth", "Reauth Bank")

        # Item 1: initial_sync=False, best-effort /item/get + /institutions/get_by_id populate metadata.
        tok1 = "access-sandbox-ex-1"
        fake.register_item(
            public_token="pub-ex-1",
            access_token=tok1,
            external_item_id="item-ex-1",
            institution_id="ins_chase",
            products=["transactions"],
            available_products=["investments", "liabilities"],
        )

        # Item 2: initial_sync=True with 2 accounts (Zeta first, Alpha second to test sorting).
        tok2 = "access-sandbox-ex-2"
        fake.register_item(
            public_token="pub-ex-2",
            access_token=tok2,
            external_item_id="item-ex-2",
            institution_id="ins_ally",
            products=["transactions"],
            available_products=["balance"],
            accounts=[
                _plaid_account("ext-z", "Zeta Checking", current=100.0),
                _plaid_account(
                    "ext-a", "Alpha Savings", subtype="savings", current=50.0
                ),
            ],
        )

        # Item 3: initial_sync=True where initial sync hits ITEM_LOGIN_REQUIRED -> still 201!
        tok3 = "access-sandbox-ex-3"
        fake.register_item(
            public_token="pub-ex-3",
            access_token=tok3,
            external_item_id="item-ex-3",
            institution_id="ins_reauth",
            endpoint_errors={
                "/accounts/get": _plaid_error(
                    "ITEM_LOGIN_REQUIRED",
                    error_message="User credentials expired",
                )
            },
        )

        # Item 4: initial_sync=True where initial sync hits HTTP 500 -> still 201!
        tok4 = "access-sandbox-ex-4"
        fake.register_item(
            public_token="pub-ex-4",
            access_token=tok4,
            external_item_id="item-ex-4",
            institution_id="ins_err",
            endpoint_errors={
                "/accounts/get": _plaid_error(
                    "INTERNAL_SERVER_ERROR",
                    status=500,
                    error_type="API_ERROR",
                    error_message="Institution temporarily unavailable",
                )
            },
        )

        # Item 5: /item/get and /institutions/get_by_id fail -> best-effort still returns 201!
        tok5 = "access-sandbox-ex-5"
        fake.register_item(
            public_token="pub-ex-5",
            access_token=tok5,
            external_item_id="item-ex-5",
            institution_id="ins_missing_best_effort",
            endpoint_errors={
                "/item/get": _plaid_error(
                    "INTERNAL_SERVER_ERROR",
                    status=500,
                    error_type="API_ERROR",
                    error_message="Metadata lookup failed",
                )
            },
        )

        # Duplicate public token mapping to existing external_item_id "item-ex-1".
        fake.public_tokens["pub-ex-dup"] = {
            "access_token": "access-sandbox-ex-dup",
            "item_id": "item-ex-1",
        }
        fake.apply()

        # Exchange Item 1 with blank institution fields -> best-effort fetches ins_chase / Chase.
        prev_head = _head_commit_id(api)
        ex1 = _exchange(
            api,
            "  pub-ex-1  ",
            initial_sync=False,
            institution_id="   ",
            institution_name="   ",
            reason="  Connect Chase without initial sync  ",
        )
        item1 = ex1["item"]
        assert item1["external_item_id"] == "item-ex-1"
        assert item1["institution_id"] == "ins_chase"
        assert item1["institution_name"] == "Chase"
        assert item1["status"] == "active"
        assert item1["products"] == ["transactions"]
        assert item1["available_products"] == ["investments", "liabilities"]
        assert item1["last_synced_at"] is None
        assert item1["accounts"] == []
        # The token is saved first, then the metadata in a second commit.
        assert prev_head is None
        c1_meta = _assert_new_commit(
            api,
            1,
            expected_actor="user",
            expected_reason="Connect Chase without initial sync",
        )
        assert _has_patch(c1_meta, table="plaid_item", op="update", row_pk=item1["id"])
        c1 = api.get("/api/history/commits", params={"limit": 2}).json()[1]
        assert c1["actor"] == "user"
        assert c1["reason"] == "Connect Chase without initial sync"
        assert _has_patch(c1, table="plaid_item", op="insert", row_pk=item1["id"])

        # Exchange Item 2 with default initial_sync=True -> 3 commits (user, user, plaid_sync).
        prev_head = _head_commit_id(api)
        ex2 = _exchange(api, "pub-ex-2", initial_sync=True)
        item2 = ex2["item"]
        sync2 = ex2["sync"]
        assert item2["institution_name"] == "Ally Bank"
        assert item2["status"] == "active"
        assert sync2["status"] == "ok"
        assert sync2["accounts_created"] == 2
        assert item2["last_synced_at"] == sync2["synced_at"]
        assert [a["account_name"] for a in item2["accounts"]] == [
            "Alpha Savings",
            "Zeta Checking",
        ]
        assert _head_commit_id(api) == (prev_head or 0) + 3
        recent = api.get("/api/history/commits", params={"limit": 3}).json()
        assert [c["actor"] for c in recent] == ["plaid_sync", "user", "user"]

        # Rename "Alpha Savings" to "Zzz Savings" -> GET /api/plaid/items/{id} re-orders accounts!
        alpha_acct_id = item2["accounts"][0]["account_id"]
        rename_resp = api.patch(
            f"/api/accounts/{alpha_acct_id}", json={"name": "Zzz Savings"}
        )
        assert rename_resp.status_code == 200, rename_resp.text
        item2_reloaded = api.get(f"/api/plaid/items/{item2['id']}").json()
        _assert_plaid_item_shape(item2_reloaded)
        assert [a["account_name"] for a in item2_reloaded["accounts"]] == [
            "Zeta Checking",
            "Zzz Savings",
        ]

        # Exchange Item 3 (initial sync fails ITEM_LOGIN_REQUIRED) -> STILL 201 with persisted item!
        ex3 = _exchange(api, "pub-ex-3", initial_sync=True)
        item3 = ex3["item"]
        sync3 = ex3["sync"]
        assert item3["status"] == "login_required"
        assert item3["error_code"] == "ITEM_LOGIN_REQUIRED"
        assert item3["last_sync_error_at"] is not None
        assert item3["last_synced_at"] is None
        assert sync3["status"] == "login_required"
        assert sync3["synced_at"] is None
        assert sync3["error_code"] == "ITEM_LOGIN_REQUIRED"
        assert (
            api.get(f"/api/plaid/items/{item3['id']}").json()["status"]
            == "login_required"
        )

        # Exchange Item 4 (initial sync fails HTTP 500) -> STILL 201 with error status!
        ex4 = _exchange(api, "pub-ex-4", initial_sync=True)
        item4 = ex4["item"]
        sync4 = ex4["sync"]
        assert item4["status"] == "error"
        assert item4["last_sync_error_at"] is not None
        assert sync4["status"] == "error"
        assert sync4["synced_at"] is None

        # Exchange Item 5 (best-effort /item/get & /institutions/get_by_id fail) -> STILL 201!
        prev_head = _head_commit_id(api)
        ex5 = _exchange(
            api,
            "pub-ex-5",
            initial_sync=False,
            institution_id="ins_missing_best_effort",
        )
        _assert_new_commit(api, prev_head, expected_actor="user")
        item5 = ex5["item"]
        assert item5["status"] == "active"
        assert item5["institution_id"] == "ins_missing_best_effort"
        assert item5["institution_name"] is None

        # Duplicate external_item_id -> 409 Conflict, zero DB writes.
        prev_head = _head_commit_id(api)
        dup_resp = api.post(
            "/api/plaid/items/exchange", json={"public_token": "pub-ex-dup"}
        )
        assert dup_resp.status_code == 409, dup_resp.text
        assert _head_commit_id(api) == prev_head

        # Upstream /item/public_token/exchange failure -> 502 Bad Gateway, zero DB writes.
        fake.endpoint_errors["/item/public_token/exchange"] = _plaid_error(
            "INVALID_PUBLIC_TOKEN",
            status=400,
            error_type="INVALID_INPUT",
            error_message="Invalid public token",
        )
        fake.apply()
        bad_ex = api.post("/api/plaid/items/exchange", json={"public_token": "pub-bad"})
        assert bad_ex.status_code == 502, bad_ex.text
        assert _head_commit_id(api) == prev_head

        fake.endpoint_errors["/item/public_token/exchange"] = {"mode": "network"}
        fake.apply()
        net_ex = api.post(
            "/api/plaid/items/exchange", json={"public_token": "pub-net-fail"}
        )
        assert net_ex.status_code == 502, net_ex.text
        assert _head_commit_id(api) == prev_head
        fake.endpoint_errors.clear()
        fake.apply()

        # Validation errors -> 422, zero DB writes.
        invalid_exchanges: list[dict[str, Any]] = [
            {},
            {"public_token": ""},
            {"public_token": "   "},
            {"public_token": "x" * 513},
            {"public_token": 123},
            {"public_token": "pub-ok", "institution_id": "i" * 129},
            {"public_token": "pub-ok", "institution_name": "n" * 121},
            {"public_token": "pub-ok", "initial_sync": "true"},
            {"public_token": "pub-ok", "initial_sync": 1},
            {"public_token": "pub-ok", "reason": ""},
            {"public_token": "pub-ok", "reason": "   "},
            {"public_token": "pub-ok", "reason": "r" * 201},
            {"public_token": "pub-ok", "extra": "forbidden"},
        ]
        for payload in invalid_exchanges:
            resp = api.post("/api/plaid/items/exchange", json=payload)
            assert resp.status_code == 422, (payload, resp.status_code, resp.text)
        assert _head_commit_id(api) == prev_head

        # Disconnect Item 5 so we have all 4 statuses: active (2), login_required (1), error (1), disconnected (1).
        disc5 = api.post(f"/api/plaid/items/{item5['id']}/disconnect", json={})
        assert disc5.status_code == 200, disc5.text

        # GET /api/plaid/items ordering (created_at ASC, id ASC) and include_disconnected filter.
        active_list_resp = api.get("/api/plaid/items")
        assert active_list_resp.status_code == 200, active_list_resp.text
        active_list = active_list_resp.json()
        for item in active_list:
            _assert_plaid_item_shape(item)
        assert [i["id"] for i in active_list] == [
            item1["id"],
            item2["id"],
            item3["id"],
            item4["id"],
        ]

        all_list_resp = api.get(
            "/api/plaid/items", params={"include_disconnected": "true"}
        )
        assert all_list_resp.status_code == 200, all_list_resp.text
        all_list = all_list_resp.json()
        assert [i["id"] for i in all_list] == [
            item1["id"],
            item2["id"],
            item3["id"],
            item4["id"],
            item5["id"],
        ]
        assert (
            api.get(
                "/api/plaid/items", params={"include_disconnected": "maybe"}
            ).status_code
            == 422
        )

        # GET /api/plaid/items/{id} works for disconnected items and returns 404 for missing/out-of-int64.
        get5 = api.get(f"/api/plaid/items/{item5['id']}")
        assert get5.status_code == 200, get5.text
        assert get5.json()["status"] == "disconnected"
        for missing_id in (99999999, *OUT_OF_INT64_IDS):
            assert api.get(f"/api/plaid/items/{missing_id}").status_code == 404

        # GET /api/plaid/status accurately counts all 4 statuses.
        status = api.get("/api/plaid/status").json()
        _assert_plaid_status_shape(status, expected_env_url=stack.plaid_url)
        assert status["configured"] is True
        assert status["active_item_count"] == 2
        assert status["login_required_count"] == 1
        assert status["error_count"] == 1
        assert status["disconnected_count"] == 1
        assert status["item_count"] == 5


# ---------------------------------------------------------------------------
# 5. Balances, signs, refresh_balances, unofficial currencies, dedup, user account edits
# ---------------------------------------------------------------------------


def test_sync_balances_signs_refresh_decimals_dedup_and_account_preservation(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="realistic",
        log_filename="plaid-balances-signs.log",
    ) as (_, api, fake):
        seeded_assets = _get_assets_by_symbol(api)
        seeded_usd = seeded_assets["USD"][0]
        seeded_eur = seeded_assets["EUR"][0]

        tok = "access-sandbox-bal-1"
        fake.register_institution("ins_multi", "Multi Currency Bank")
        fake.register_item(
            public_token="pub-bal-1",
            access_token=tok,
            external_item_id="item-bal-1",
            institution_id="ins_multi",
            products=["transactions"],
            available_products=["balance"],
            accounts=[
                _plaid_account(
                    "a-dep-pos",
                    "Main Checking",
                    plaid_type="depository",
                    subtype="checking",
                    mask="1111",
                    current=5420.50,
                    iso_currency_code="USD",
                ),
                _plaid_account(
                    "a-dep-neg",
                    "Overdrawn Checking",
                    plaid_type="depository",
                    subtype="checking",
                    mask="1112",
                    current=-12.34,
                    iso_currency_code="EUR",
                ),
                _plaid_account(
                    "a-other",
                    "Other Cash Vault",
                    plaid_type="other",
                    subtype="other",
                    mask=None,
                    current=100.00,
                    iso_currency_code="GBP",
                ),
                _plaid_account(
                    "a-cc-owed",
                    "Rewards Visa",
                    plaid_type="credit",
                    subtype="credit card",
                    mask="2222",
                    current=450.00,
                    iso_currency_code="USD",
                    # ISO code must beat unofficial code when both are present.
                    unofficial_currency_code="BTC",
                ),
                _plaid_account(
                    "a-cc-overpay",
                    "Travel Card",
                    plaid_type="credit",
                    subtype="credit card",
                    mask="2223",
                    current=-25.00,
                    iso_currency_code="USD",
                ),
                _plaid_account(
                    "a-cc-zero",
                    "Zero Balance Card",
                    plaid_type="credit",
                    subtype="credit card",
                    mask="2224",
                    current=0.00,
                    iso_currency_code="USD",
                ),
                _plaid_account(
                    "a-loan",
                    "Home Mortgage",
                    plaid_type="loan",
                    subtype="mortgage",
                    mask="3333",
                    current=185000.75,
                    iso_currency_code="USD",
                ),
                _plaid_account(
                    "a-null-bal",
                    "Pending Balance Account",
                    plaid_type="depository",
                    subtype="savings",
                    mask="4444",
                    current=None,
                    iso_currency_code="USD",
                ),
                _plaid_account(
                    "a-btc",
                    "Crypto Wallet BTC",
                    plaid_type="depository",
                    subtype="cash management",
                    mask="5555",
                    current=0.00000005,
                    iso_currency_code=None,
                    unofficial_currency_code="btc",
                ),
                _plaid_account(
                    "a-usdc",
                    "Stablecoin Vault",
                    plaid_type="other",
                    subtype="wallet",
                    mask="5556",
                    current=250.25,
                    iso_currency_code=None,
                    unofficial_currency_code=" usdc ",
                ),
            ],
            sync_pages={
                "": {
                    "added": [],
                    "modified": [],
                    "removed": [],
                    "next_cursor": "cur-bal-1",
                    "has_more": False,
                },
                "cur-bal-1": {
                    "added": [],
                    "modified": [],
                    "removed": [],
                    "next_cursor": "cur-bal-2",
                    "has_more": False,
                },
            },
        )
        fake.apply()

        item_id = _exchange(api, "pub-bal-1", initial_sync=False)["item"]["id"]

        # Sync 1 (default refresh_balances=False): calls /accounts/get, NOT /accounts/balance/get or /investments/holdings/get.
        fake.clear_requests()
        sync1_resp = api.post(
            f"/api/plaid/items/{item_id}/sync",
            json={"reason": "Initial balances sync"},
        )
        assert sync1_resp.status_code == 200, sync1_resp.text
        sync1 = sync1_resp.json()
        _assert_sync_result_shape(sync1)
        assert sync1["status"] == "ok"
        assert sync1["accounts_created"] == 10
        assert sync1["accounts_updated"] == 0
        assert sync1["holdings_updated"] == 9
        assert sync1["snapshots_created"] == 9
        # Only the account without a balance is worth a warning.
        assert len(sync1["warnings"]) == 1
        assert "Pending Balance Account" in sync1["warnings"][0]

        paths_called = [r["path"] for r in fake.requests()]
        assert "/accounts/get" in paths_called
        assert "/accounts/balance/get" not in paths_called
        assert "/investments/holdings/get" not in paths_called

        item_after1 = api.get(f"/api/plaid/items/{item_id}").json()
        acct_by_ext = {
            a["external_account_id"]: _get_account(api, a["account_id"])
            for a in item_after1["accounts"]
        }

        # Verify exact quantities, sign conventions, asset reuse/creation, and source="plaid".
        expected_balances = {
            "a-dep-pos": (seeded_usd["id"], "USD", "5420.5"),
            "a-dep-neg": (seeded_eur["id"], "EUR", "-12.34"),
            "a-other": (None, "GBP", "100"),
            "a-cc-owed": (seeded_usd["id"], "USD", "-450"),
            "a-cc-overpay": (seeded_usd["id"], "USD", "25"),
            "a-cc-zero": (seeded_usd["id"], "USD", "0"),
            "a-loan": (seeded_usd["id"], "USD", "-185000.75"),
            "a-btc": (None, "BTC", "0.00000005"),
            "a-usdc": (None, "USDC", "250.25"),
        }
        for ext_id, (
            expected_asset_id,
            expected_sym,
            expected_qty,
        ) in expected_balances.items():
            acct = acct_by_ext[ext_id]
            assert acct["source"] == "plaid"
            assert acct["status"] == "active"
            assert acct["institution_name"] == "Multi Currency Bank"
            assert len(acct["holdings"]) == 1
            h = acct["holdings"][0]
            assert h["source"] == "plaid"
            assert h["asset"]["symbol"] == expected_sym
            assert h["asset"]["is_unknown"] is False
            if expected_asset_id is not None:
                assert h["asset"]["id"] == expected_asset_id
            _assert_canonical_decimal(h["quantity"])
            assert h["quantity"] == expected_qty
            assert h["as_of"] == sync1["synced_at"]
            snaps = _get_snapshots(api, acct["id"], h["id"])
            assert len(snaps) == 1
            assert snaps[0]["source"] == "plaid"
            assert snaps[0]["quantity"] == expected_qty

        # Null balances.current skipped (no fabricated 0 holding).
        assert acct_by_ext["a-null-bal"]["holdings"] == []

        # Seeded USD & EUR were reused (zero duplicate assets with symbol USD/EUR).
        assets_after = _get_assets_by_symbol(api)
        assert len(assets_after["USD"]) == 1
        assert len(assets_after["EUR"]) == 1
        assert len(assets_after["GBP"]) == 1
        assert len(assets_after["BTC"]) == 1
        assert len(assets_after["USDC"]) == 1

        # Sync 2 (refresh_balances=True, unchanged balances): calls /accounts/balance/get,
        # appends ZERO duplicate snapshots, and advances last_synced_at.
        time.sleep(1.1)
        fake.clear_requests()
        sync2_resp = api.post(
            f"/api/plaid/items/{item_id}/sync",
            json={"refresh_balances": True},
        )
        assert sync2_resp.status_code == 200, sync2_resp.text
        sync2 = sync2_resp.json()
        _assert_sync_result_shape(sync2)
        assert sync2["accounts_created"] == 0
        assert sync2["holdings_updated"] == 0
        assert sync2["snapshots_created"] == 0
        assert sync2["synced_at"] > sync1["synced_at"]
        assert (
            api.get(f"/api/plaid/items/{item_id}").json()["last_synced_at"]
            == sync2["synced_at"]
        )

        paths2 = [r["path"] for r in fake.requests()]
        assert "/accounts/balance/get" in paths2
        assert "/accounts/get" not in paths2

        dep_pos_acct = acct_by_ext["a-dep-pos"]
        assert (
            len(
                _get_snapshots(
                    api, dep_pos_acct["id"], dep_pos_acct["holdings"][0]["id"]
                )
            )
            == 1
        )

        # User edits account name/notes/institution_name, clears institution_name on another,
        # and archives a third account.
        other_acct = acct_by_ext["a-other"]
        cc_acct = acct_by_ext["a-cc-owed"]
        assert (
            api.patch(
                f"/api/accounts/{dep_pos_acct['id']}",
                json={
                    "name": "My Renamed Checking",
                    "notes": "Keep my custom note",
                    "institution_name": "My Custom Bank Label",
                },
            ).status_code
            == 200
        )
        assert (
            api.patch(
                f"/api/accounts/{other_acct['id']}",
                json={"institution_name": None},
            ).status_code
            == 200
        )
        arch_resp = api.patch(
            f"/api/accounts/{cc_acct['id']}", json={"status": "archived"}
        )
        assert arch_resp.status_code == 200, arch_resp.text
        original_archived_at = arch_resp.json()["archived_at"]
        assert original_archived_at is not None

        # Sync 3: Plaid changes account names/masks/balances + sends a tx for the archived account.
        for acct in fake.items[tok]["accounts"]:
            if acct["account_id"] == "a-dep-pos":
                acct["name"] = "Plaid Overwrite Attempt"
                acct["mask"] = "9999"
                acct["balances"]["current"] = 6000.00
            elif acct["account_id"] == "a-other":
                acct["mask"] = "7777"  # should backfill since currently None
            elif acct["account_id"] == "a-cc-owed":
                acct["balances"]["current"] = 999.00  # archived -> must be skipped
        fake.items[tok]["sync_pages"]["cur-bal-2"] = {
            "added": [
                _plaid_tx("tx-on-archived", "a-cc-owed", amount=55.00),
                _plaid_tx("tx-on-active", "a-dep-pos", amount=10.00),
            ],
            "modified": [],
            "removed": [],
            "next_cursor": "cur-bal-3",
            "has_more": False,
        }
        fake.apply()

        sync3_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync3_resp.status_code == 200, sync3_resp.text
        sync3 = sync3_resp.json()
        assert sync3["holdings_updated"] == 1
        assert sync3["snapshots_created"] == 1
        assert sync3["transactions_added"] == 1

        dep_after3 = _get_account(api, dep_pos_acct["id"])
        assert dep_after3["name"] == "My Renamed Checking"
        assert dep_after3["notes"] == "Keep my custom note"
        assert dep_after3["institution_name"] == "My Custom Bank Label"
        assert dep_after3["mask"] == "1111"  # existing mask not overwritten
        assert dep_after3["holdings"][0]["quantity"] == "6000"
        assert (
            len(_get_snapshots(api, dep_after3["id"], dep_after3["holdings"][0]["id"]))
            == 2
        )

        other_after3 = _get_account(api, other_acct["id"])
        assert other_after3["mask"] == "7777"  # backfilled from None
        assert (
            other_after3["institution_name"] == "Multi Currency Bank"
        )  # backfilled from None

        cc_after3 = _get_account(api, cc_acct["id"])
        assert cc_after3["status"] == "archived"
        assert cc_after3["archived_at"] == original_archived_at
        assert cc_after3["holdings"][0]["quantity"] == "-450"
        assert (
            len(_get_snapshots(api, cc_after3["id"], cc_after3["holdings"][0]["id"]))
            == 1
        )
        assert _list_txs(api, account_id=cc_acct["id"]) == []
        assert len(_list_txs(api, account_id=dep_pos_acct["id"])) == 1


# ---------------------------------------------------------------------------
# 6. Unknown Currency on empty seed, user holding edits, tx inheritance & auto-upgrade
# ---------------------------------------------------------------------------


def test_sync_unknown_currency_empty_seed_user_holding_edits_and_auto_upgrade(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="plaid-unknown-currency.log",
    ) as (_, api, fake):
        # Empty seed starts with zero settings (no base_asset_id) and zero assets.
        assert api.get("/api/settings").json() == []
        assert api.get("/api/assets", params={"include_unknown": "true"}).json() == []

        tok = "access-sandbox-unk-1"
        fake.register_institution("ins_unk", "Mystery Bank")
        fake.register_item(
            public_token="pub-unk-1",
            access_token=tok,
            external_item_id="item-unk-1",
            institution_id="ins_unk",
            products=["transactions", "investments"],
            accounts=[
                # A: missing currency -> user will PATCH holding to CAD.
                _plaid_account(
                    "acc-a",
                    "Account A Missing Currency",
                    current=125.50,
                    iso_currency_code=None,
                    unofficial_currency_code=None,
                ),
                # B: un-normalizable currency -> stays Unknown Currency.
                _plaid_account(
                    "acc-b",
                    "Account B Invalid Currency",
                    plaid_type="credit",
                    subtype="credit card",
                    current=40.00,
                    iso_currency_code=None,
                    unofficial_currency_code="BAD CODE",
                ),
                # C: missing currency -> untouched, later Plaid supplies EUR -> auto-upgrades in place!
                _plaid_account(
                    "acc-c",
                    "Account C Auto Upgrade",
                    current=300.00,
                    iso_currency_code=None,
                    unofficial_currency_code=None,
                ),
                # D: missing currency -> user creates GBP, later Plaid supplies GBP -> reuses that asset!
                _plaid_account(
                    "acc-d",
                    "Account D Asset Exists",
                    current=50.00,
                    iso_currency_code=None,
                    unofficial_currency_code=None,
                ),
                # E: valid USD account (for testing un-normalizable tx currency fallback).
                _plaid_account(
                    "acc-e",
                    "Account E USD",
                    current=10.00,
                    iso_currency_code="USD",
                ),
                # F: investment account with two cash-equivalent securities missing currency.
                _plaid_account(
                    "acc-inv",
                    "Investment Mystery Cash",
                    plaid_type="investment",
                    subtype="brokerage",
                    current=1000.00,
                    iso_currency_code=None,
                ),
            ],
            securities=[
                _plaid_security(
                    "sec-cash-user-fix",
                    name="Mystery Sweep 1",
                    ticker_symbol=None,
                    plaid_type="cash",
                    is_cash_equivalent=True,
                    iso_currency_code=None,
                    unofficial_currency_code=None,
                ),
            ],
            holdings=[
                _plaid_holding(
                    "acc-inv",
                    "sec-cash-user-fix",
                    quantity=500.00,
                    iso_currency_code=None,
                    unofficial_currency_code=None,
                ),
            ],
            sync_pages={
                "": {
                    "added": [
                        _plaid_tx(
                            "tx-b-unk",
                            "acc-b",
                            amount=15.00,
                            merchant_name="Unknown Currency Cafe",
                            iso_currency_code=None,
                            unofficial_currency_code=None,
                        ),
                        _plaid_tx(
                            "tx-e-badcurr",
                            "acc-e",
                            amount=20.00,
                            merchant_name="Bad Currency Shop",
                            iso_currency_code=None,
                            unofficial_currency_code="INVALID SPACE",
                        ),
                    ],
                    "modified": [],
                    "removed": [],
                    "next_cursor": "cur-unk-1",
                    "has_more": False,
                }
            },
        )
        fake.apply()

        ex = _exchange(api, "pub-unk-1", initial_sync=True)
        item = ex["item"]
        sync1 = ex["sync"]
        item_id = item["id"]
        assert sync1["status"] == "ok"
        assert len(sync1["warnings"]) >= 1

        # Sync never auto-sets base_asset_id or modifies app_setting!
        assert api.get("/api/settings").json() == []

        unknown_asset = _get_unknown_asset(api)
        assert unknown_asset["name"] == "Unknown Currency"
        assert unknown_asset["symbol"] is None
        assert unknown_asset["is_unknown"] is True

        acct_map = {a["external_account_id"]: a["account_id"] for a in item["accounts"]}

        acct_a = _get_account(api, acct_map["acc-a"])
        acct_b = _get_account(api, acct_map["acc-b"])
        acct_c = _get_account(api, acct_map["acc-c"])
        acct_d = _get_account(api, acct_map["acc-d"])
        acct_e = _get_account(api, acct_map["acc-e"])
        acct_inv = _get_account(api, acct_map["acc-inv"])

        assert acct_a["holdings"][0]["asset"]["id"] == unknown_asset["id"]
        assert acct_a["holdings"][0]["quantity"] == "125.5"
        assert acct_b["holdings"][0]["asset"]["id"] == unknown_asset["id"]
        assert acct_b["holdings"][0]["quantity"] == "-40"
        assert acct_c["holdings"][0]["asset"]["id"] == unknown_asset["id"]
        assert acct_d["holdings"][0]["asset"]["id"] == unknown_asset["id"]
        assert acct_e["holdings"][0]["asset"]["symbol"] == "USD"
        # A cash position never uses Unknown Currency: it gets its own asset.
        assert acct_inv["holdings"][0]["asset"]["name"] == "Mystery Sweep 1"
        assert acct_inv["holdings"][0]["asset"]["symbol"] is None
        assert acct_inv["holdings"][0]["asset"]["is_unknown"] is False
        assert acct_inv["holdings"][0]["quantity"] == "500"

        # Both currency-less / invalid-currency transactions resolved to Unknown Currency (never dropped).
        txs1 = _list_txs(api)
        tx_by_payee = {t["payee"]: t for t in txs1}
        assert (
            tx_by_payee["Unknown Currency Cafe"]["asset"]["id"] == unknown_asset["id"]
        )
        assert tx_by_payee["Unknown Currency Cafe"]["amount"] == "-15"
        assert tx_by_payee["Bad Currency Shop"]["asset"]["id"] == unknown_asset["id"]
        assert tx_by_payee["Bad Currency Shop"]["amount"] == "-20"

        # User creates CAD, GBP, and edits:
        # 1) Account A's holding -> CAD
        # 2) Investment account's cash holding -> USD (already created by Account E)
        cad = api.post(
            "/api/assets", json={"name": "Canadian Dollar", "symbol": "CAD"}
        ).json()
        gbp = api.post(
            "/api/assets", json={"name": "British Pound", "symbol": "GBP"}
        ).json()
        usd = _get_assets_by_symbol(api)["USD"][0]

        h_a_id = acct_a["holdings"][0]["id"]
        h_c_id = acct_c["holdings"][0]["id"]
        h_d_id = acct_d["holdings"][0]["id"]
        h_inv_id = acct_inv["holdings"][0]["id"]

        assert (
            api.patch(
                f"/api/accounts/{acct_a['id']}/holdings/{h_a_id}",
                json={"asset_id": cad["id"], "reason": "Resolve Account A to CAD"},
            ).status_code
            == 200
        )
        assert (
            api.patch(
                f"/api/accounts/{acct_inv['id']}/holdings/{h_inv_id}",
                json={"asset_id": usd["id"], "reason": "Resolve sweep cash to USD"},
            ).status_code
            == 200
        )

        # Sync 2:
        # - Account A: STILL missing currency, balance changes 125.5 -> 200.0 + currency-less tx arrives!
        #   Must preserve CAD on h_a_id with NO duplicate Unknown holding, and tx must inherit CAD!
        # - Account B: give it a real currency ("USD") so it doesn't emit warnings on this sync,
        #   letting us assert zero warnings for Account A and Investment!
        # - Account C: Plaid now supplies EUR + balance 350.0 -> auto-upgrades h_c_id in place!
        # - Account D: Plaid now supplies GBP + balance 75.0 -> h_d_id takes the user's GBP asset!
        # - Investment: sec-cash-user-fix STILL missing currency, quantity 500 -> 550 (must preserve USD, not close!),
        #   plus a new untouched cash security sec-cash-auto missing currency (will auto-upgrade in Sync 3).
        for acct in fake.items[tok]["accounts"]:
            if acct["account_id"] == "acc-a":
                acct["balances"]["current"] = 200.00
            elif acct["account_id"] == "acc-b":
                acct["balances"]["iso_currency_code"] = "USD"
                acct["balances"]["unofficial_currency_code"] = None
            elif acct["account_id"] == "acc-c":
                acct["balances"]["iso_currency_code"] = "EUR"
                acct["balances"]["current"] = 350.00
            elif acct["account_id"] == "acc-d":
                acct["balances"]["iso_currency_code"] = "GBP"
                acct["balances"]["current"] = 75.00
        fake.items[tok]["holdings"] = [
            _plaid_holding(
                "acc-inv",
                "sec-cash-user-fix",
                quantity=550.00,
                iso_currency_code=None,
                unofficial_currency_code=None,
            ),
        ]
        fake.items[tok]["sync_pages"]["cur-unk-1"] = {
            "added": [
                _plaid_tx(
                    "tx-a-inherit-cad",
                    "acc-a",
                    amount=33.25,
                    merchant_name="Toronto Bistro",
                    iso_currency_code=None,
                    unofficial_currency_code=None,
                ),
            ],
            "modified": [],
            "removed": [],
            "next_cursor": "cur-unk-2",
            "has_more": False,
        }
        fake.apply()

        sync2_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync2_resp.status_code == 200, sync2_resp.text
        sync2 = sync2_resp.json()
        assert sync2["status"] == "ok"
        assert sync2["warnings"] == []

        # Account A preserved CAD in place on the exact same holding_id with 2 snapshots.
        acct_a2 = _get_account(api, acct_a["id"])
        assert len(acct_a2["holdings"]) == 1
        assert acct_a2["holdings"][0]["id"] == h_a_id
        assert acct_a2["holdings"][0]["asset"]["id"] == cad["id"]
        assert acct_a2["holdings"][0]["quantity"] == "200"
        assert len(_get_snapshots(api, acct_a["id"], h_a_id)) == 2

        # Currency-less tx on Account A inherited user's CAD holding asset!
        tx_cad = next(
            t
            for t in _list_txs(api, account_id=acct_a["id"])
            if t["payee"] == "Toronto Bistro"
        )
        assert tx_cad["asset"]["id"] == cad["id"]
        assert tx_cad["amount"] == "-33.25"

        # Account C auto-upgraded h_c_id in place from Unknown Currency to EUR!
        acct_c2 = _get_account(api, acct_c["id"])
        assert len(acct_c2["holdings"]) == 1
        assert acct_c2["holdings"][0]["id"] == h_c_id
        assert acct_c2["holdings"][0]["asset"]["symbol"] == "EUR"
        assert acct_c2["holdings"][0]["asset"]["is_unknown"] is False
        assert acct_c2["holdings"][0]["quantity"] == "350"
        assert len(_get_snapshots(api, acct_c["id"], h_c_id)) == 2

        # Account D took the existing GBP asset in place.
        acct_d2 = _get_account(api, acct_d["id"])
        assert len(acct_d2["holdings"]) == 1
        gbp_holding = acct_d2["holdings"][0]
        assert gbp_holding["id"] == h_d_id
        assert gbp_holding["asset"]["id"] == gbp["id"]
        assert gbp_holding["quantity"] == "75"

        # Investment cash holding preserved USD in place, updated to 550, no duplicate Unknown, not closed!
        acct_inv2 = _get_account(api, acct_inv["id"])
        assert len(acct_inv2["holdings"]) == 1
        assert acct_inv2["holdings"][0]["id"] == h_inv_id
        assert acct_inv2["holdings"][0]["asset"]["id"] == usd["id"]
        assert acct_inv2["holdings"][0]["quantity"] == "550"

        # Sync 3: Plaid now supplies "USD" on Account A (user override CAD must STILL stay CAD!),
        # and adds a new investment cash security missing currency (sec-cash-auto).
        for acct in fake.items[tok]["accounts"]:
            if acct["account_id"] == "acc-a":
                acct["balances"]["iso_currency_code"] = "USD"
                acct["balances"]["current"] = 210.00
        fake.items[tok]["securities"].append(
            _plaid_security(
                "sec-cash-auto",
                name="Mystery Sweep 2",
                ticker_symbol=None,
                plaid_type="cash",
                is_cash_equivalent=True,
                iso_currency_code=None,
                unofficial_currency_code=None,
            )
        )
        fake.items[tok]["holdings"].append(
            _plaid_holding(
                "acc-inv",
                "sec-cash-auto",
                quantity=100.00,
                iso_currency_code=None,
                unofficial_currency_code=None,
            )
        )
        fake.items[tok]["sync_pages"]["cur-unk-2"] = {
            "added": [],
            "modified": [],
            "removed": [],
            "next_cursor": "cur-unk-3",
            "has_more": False,
        }
        fake.apply()

        sync3 = api.post(f"/api/plaid/items/{item_id}/sync", json={}).json()
        assert sync3["status"] == "ok"
        acct_a3 = _get_account(api, acct_a["id"])
        assert len(acct_a3["holdings"]) == 1
        assert acct_a3["holdings"][0]["id"] == h_a_id
        assert acct_a3["holdings"][0]["asset"]["id"] == cad["id"]
        assert acct_a3["holdings"][0]["quantity"] == "210"

        acct_inv3 = _get_account(api, acct_inv["id"])
        inv_unk_h = next(
            h for h in acct_inv3["holdings"] if h["asset"]["name"] == "Mystery Sweep 2"
        )
        assert inv_unk_h["asset"]["is_unknown"] is False
        assert inv_unk_h["quantity"] == "100"

        # Sync 4: Plaid now supplies EUR on sec-cash-auto -> auto-upgrades inv_unk_h in place to EUR!
        for sec in fake.items[tok]["securities"]:
            if sec["security_id"] == "sec-cash-auto":
                sec["iso_currency_code"] = "EUR"
        for h in fake.items[tok]["holdings"]:
            if h["security_id"] == "sec-cash-auto":
                h["iso_currency_code"] = "EUR"
                h["quantity"] = 120.00
        fake.items[tok]["sync_pages"]["cur-unk-3"] = {
            "added": [],
            "modified": [],
            "removed": [],
            "next_cursor": "cur-unk-4",
            "has_more": False,
        }
        fake.apply()

        sync4 = api.post(f"/api/plaid/items/{item_id}/sync", json={}).json()
        assert sync4["status"] == "ok"
        acct_inv4 = _get_account(api, acct_inv["id"])
        upgraded = next(h for h in acct_inv4["holdings"] if h["id"] == inv_unk_h["id"])
        assert upgraded["asset"]["symbol"] == "EUR"
        assert upgraded["asset"]["is_unknown"] is False
        assert upgraded["quantity"] == "120"
        assert api.get("/api/settings").json() == []


# ---------------------------------------------------------------------------
# 7. Investments: holdings, no double-counting, aggregation, rates, sold positions, fallbacks
# ---------------------------------------------------------------------------


def test_sync_investments_holdings_aggregation_rates_closed_positions_and_fallbacks(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="realistic",
        log_filename="plaid-investments.log",
    ) as (_, api, fake):
        seeded = _get_assets_by_symbol(api)
        seeded_usd = seeded["USD"][0]
        seeded_vti = seeded["VTI"][0]

        tok = "access-sandbox-inv-main"
        fake.register_institution("ins_vanguard", "Vanguard")
        fake.register_item(
            public_token="pub-inv-main",
            access_token=tok,
            external_item_id="item-inv-main",
            institution_id="ins_vanguard",
            products=["investments"],
            available_products=["investments"],
            accounts=[
                _plaid_account(
                    "inv-brok",
                    "Taxable Brokerage",
                    plaid_type="investment",
                    subtype="brokerage",
                    current=99999.00,  # Must NOT be double-counted alongside holdings!
                    iso_currency_code="USD",
                ),
                _plaid_account(
                    "inv-arch",
                    "Archived IRA",
                    plaid_type="investment",
                    subtype="ira",
                    current=5000.00,
                    iso_currency_code="USD",
                ),
            ],
            securities=[
                _plaid_security(
                    "sec-cur-usd",
                    name="U S Dollar",
                    ticker_symbol="CUR:USD",
                    plaid_type="cash",
                    is_cash_equivalent=True,
                    iso_currency_code="USD",
                ),
                _plaid_security(
                    "sec-cash-eq",
                    name="Brokerage Sweep",
                    ticker_symbol=None,
                    plaid_type="cash",
                    is_cash_equivalent=True,
                    iso_currency_code="USD",
                ),
                _plaid_security(
                    "sec-vmfxx",
                    name="Vanguard Federal Money Market",
                    ticker_symbol="VMFXX",
                    plaid_type="mutual fund",
                    is_cash_equivalent=True,
                    close_price=1.00,
                    close_price_as_of="2026-12-14",
                    iso_currency_code="USD",
                ),
                _plaid_security(
                    "sec-vti-1",
                    name="Vanguard Total Stock Market",
                    ticker_symbol="vti",  # reuses seeded VTI
                    plaid_type="etf",
                    close_price=296.00,
                    close_price_as_of="2026-12-15",
                    iso_currency_code="USD",
                ),
                _plaid_security(
                    "sec-vti-2",
                    name="Vanguard Total Stock Market Lot 2",
                    ticker_symbol="VTI",  # also resolves to seeded VTI -> aggregates!
                    plaid_type="etf",
                    iso_currency_code="USD",
                ),
                _plaid_security(
                    "sec-vxus",
                    name="Vanguard Total International ETF",
                    ticker_symbol="VXUS",
                    plaid_type="etf",
                    close_price=63.25,
                    close_price_as_of="2026-12-14",
                    iso_currency_code="USD",
                ),
                _plaid_security(
                    "sec-private",
                    name="Private Equity Fund LP",
                    ticker_symbol=None,
                    plaid_type="equity",
                    close_price=150.50,
                    close_price_as_of="2026-12-13",
                    iso_currency_code="USD",
                ),
                _plaid_security(
                    "sec-no-quote",
                    name="No Quote Equity",
                    ticker_symbol="NOQ",
                    plaid_type="equity",
                    iso_currency_code=None,
                    unofficial_currency_code=None,
                ),
                _plaid_security(
                    "sec-ira-only",
                    name="IRA Bond Fund",
                    ticker_symbol="BND",
                    plaid_type="etf",
                    iso_currency_code="USD",
                ),
            ],
            holdings=[
                # Two USD cash holdings: 0.1 + 0.2 -> exact decimal "0.3" (no binary float drift!),
                # and USD priced at 1.0 in USD must NOT create a self-rate!
                _plaid_holding(
                    "inv-brok",
                    "sec-cur-usd",
                    quantity=0.1,
                    institution_price=1.0,
                    institution_price_as_of="2026-12-16",
                    iso_currency_code="USD",
                ),
                _plaid_holding(
                    "inv-brok",
                    "sec-cash-eq",
                    quantity=0.2,
                    institution_price=1.0,
                    institution_price_as_of="2026-12-16",
                    iso_currency_code="USD",
                ),
                # Distinct cash-equivalent ticker VMFXX -> separate asset with institution_price_as_of rate.
                _plaid_holding(
                    "inv-brok",
                    "sec-vmfxx",
                    quantity=500.0,
                    institution_price=1.0001,
                    institution_price_as_of="2026-12-15",
                    iso_currency_code="USD",
                ),
                # Two VTI holdings with different institution_price_datetime -> aggregate qty 10.25 + 4.75 = "15",
                # and within-sync rate dedup keeps the LATER as_of (2026-12-16T20:30:00Z -> 298.45)!
                _plaid_holding(
                    "inv-brok",
                    "sec-vti-1",
                    quantity=10.25,
                    institution_price=297.10,
                    institution_price_datetime="2026-12-16T14:00:00Z",
                    iso_currency_code="USD",
                ),
                _plaid_holding(
                    "inv-brok",
                    "sec-vti-2",
                    quantity=4.75,
                    institution_price=298.45,
                    institution_price_datetime="2026-12-16T15:30:00-05:00",
                    iso_currency_code="USD",
                ),
                # VXUS: institution_price_as_of -> 2026-12-15T23:59:59Z.
                _plaid_holding(
                    "inv-brok",
                    "sec-vxus",
                    quantity=25.0,
                    institution_price=64.10,
                    institution_price_as_of="2026-12-15",
                    iso_currency_code="USD",
                ),
                # Private Equity: institution_price=None -> falls back to security.close_price 150.50 @ 2026-12-13T23:59:59Z.
                _plaid_holding(
                    "inv-brok",
                    "sec-private",
                    quantity=2.0,
                    institution_price=None,
                    iso_currency_code="USD",
                ),
                # NOQ: non-null price 42.00 without valid quote currency -> holding created, rate skipped + warning!
                _plaid_holding(
                    "inv-brok",
                    "sec-no-quote",
                    quantity=3.0,
                    institution_price=42.00,
                    iso_currency_code=None,
                    unofficial_currency_code=None,
                ),
                # Null quantity holding -> skipped cleanly!
                _plaid_holding(
                    "inv-brok",
                    "sec-vxus",
                    quantity=None,
                    institution_price=64.10,
                    iso_currency_code="USD",
                ),
                # Holding in second investment account (will be archived later).
                _plaid_holding(
                    "inv-arch",
                    "sec-ira-only",
                    quantity=10.0,
                    institution_price=72.50,
                    institution_price_as_of="2026-12-15",
                    iso_currency_code="USD",
                ),
            ],
        )
        fake.apply()

        fake.clear_requests()
        ex = _exchange(api, "pub-inv-main", initial_sync=True)
        item = ex["item"]
        sync1 = ex["sync"]
        item_id = item["id"]
        assert sync1["status"] == "ok"
        assert "/transactions/sync" not in [r["path"] for r in fake.requests()]
        assert "/investments/holdings/get" in [r["path"] for r in fake.requests()]
        # Rates inserted: VMFXX, VTI (deduped to 1), VXUS, Private Equity, BND = 5 (NOQ skipped, USD self-rate skipped).
        assert sync1["rates_created"] == 5
        assert len(sync1["warnings"]) >= 1  # NOQ missing quote currency warning

        acct_map = {a["external_account_id"]: a["account_id"] for a in item["accounts"]}
        brok = _get_account(api, acct_map["inv-brok"])
        ira = _get_account(api, acct_map["inv-arch"])

        by_sym = {h["asset"]["symbol"]: h for h in brok["holdings"]}
        assert (
            len(brok["holdings"]) == 6
        )  # USD, VMFXX, VTI, VXUS, NOQ, Private (symbol=None)
        assert by_sym["USD"]["asset"]["id"] == seeded_usd["id"]
        assert by_sym["USD"]["quantity"] == "0.3"  # NOT 99999!
        assert by_sym["VMFXX"]["quantity"] == "500"
        assert by_sym["VTI"]["asset"]["id"] == seeded_vti["id"]
        assert by_sym["VTI"]["quantity"] == "15"
        assert by_sym["VXUS"]["quantity"] == "25"
        assert by_sym["NOQ"]["quantity"] == "3"
        assert by_sym[None]["asset"]["name"] == "Private Equity Fund LP"
        assert by_sym[None]["quantity"] == "2"

        # Verify AssetRate rows created with source="plaid" and exact timestamps/rates.
        assert (
            api.get(f"/api/assets/{seeded_usd['id']}/rates").json() == []
        )  # no self-rate
        vti_rates = api.get(f"/api/assets/{seeded_vti['id']}/rates").json()
        assert vti_rates[0]["source"] == "plaid"
        assert vti_rates[0]["rate"] == "298.45"
        assert vti_rates[0]["as_of"] == "2026-12-16T20:30:00Z"
        assert vti_rates[0]["quote_asset_id"] == seeded_usd["id"]
        assert vti_rates[0]["note"] is None

        vxus_id = by_sym["VXUS"]["asset"]["id"]
        vxus_rates = api.get(f"/api/assets/{vxus_id}/rates").json()
        assert len(vxus_rates) == 1
        assert vxus_rates[0]["source"] == "plaid"
        assert vxus_rates[0]["rate"] == "64.1"
        assert vxus_rates[0]["as_of"] == "2026-12-15T23:59:59Z"

        priv_id = by_sym[None]["asset"]["id"]
        priv_rates = api.get(f"/api/assets/{priv_id}/rates").json()
        assert len(priv_rates) == 1
        assert priv_rates[0]["source"] == "plaid"
        assert priv_rates[0]["rate"] == "150.5"
        assert priv_rates[0]["as_of"] == "2026-12-13T23:59:59Z"

        noq_id = by_sym["NOQ"]["asset"]["id"]
        assert api.get(f"/api/assets/{noq_id}/rates").json() == []

        latest_rates = {
            r["asset_id"]: r for r in api.get("/api/asset-rates/latest").json()
        }
        assert latest_rates[seeded_vti["id"]]["rate"] == "298.45"
        assert latest_rates[seeded_vti["id"]]["source"] == "plaid"
        assert latest_rates[vxus_id]["rate"] == "64.1"
        assert latest_rates[vxus_id]["source"] == "plaid"

        # Archive the IRA account (must skip snapshots & AssetRate extraction!).
        assert (
            api.patch(
                f"/api/accounts/{ira['id']}", json={"status": "archived"}
            ).status_code
            == 200
        )
        bnd_asset_id = ira["holdings"][0]["asset"]["id"]

        # Sync 2:
        # - Keep VTI same rate 298.45 at a NEWER timestamp -> deduped (NOT inserted!).
        # - Change VMFXX rate to 1.0002 -> 1 new rate inserted!
        # - Sell VXUS (omit from holdings) -> closing "0" snapshot with note="Position closed in Plaid sync"!
        # - Update security name of sec-private -> existing plaid_security reused (no duplicate asset!).
        # - Change IRA's BND quantity & rate -> skipped because IRA is archived!
        for sec in fake.items[tok]["securities"]:
            if sec["security_id"] == "sec-private":
                sec["name"] = "Private Equity Fund LP Renamed"
        fake.items[tok]["holdings"] = [
            _plaid_holding(
                "inv-brok", "sec-cur-usd", quantity=0.1, institution_price=1.0
            ),
            _plaid_holding(
                "inv-brok", "sec-cash-eq", quantity=0.2, institution_price=1.0
            ),
            _plaid_holding(
                "inv-brok",
                "sec-vmfxx",
                quantity=500.0,
                institution_price=1.0002,
                institution_price_as_of="2026-12-16",
            ),
            _plaid_holding(
                "inv-brok",
                "sec-vti-1",
                quantity=10.25,
                institution_price=298.45,
                institution_price_datetime="2026-12-17T15:00:00Z",
            ),
            _plaid_holding(
                "inv-brok",
                "sec-vti-2",
                quantity=4.75,
                institution_price=298.45,
                institution_price_datetime="2026-12-17T15:00:00Z",
            ),
            _plaid_holding(
                "inv-brok", "sec-private", quantity=2.0, institution_price=None
            ),
            _plaid_holding(
                "inv-brok",
                "sec-no-quote",
                quantity=3.0,
                institution_price=None,
                iso_currency_code=None,
            ),
            # Archived IRA changes (must be ignored!):
            _plaid_holding(
                "inv-arch",
                "sec-ira-only",
                quantity=99.0,
                institution_price=88.00,
                institution_price_as_of="2026-12-16",
            ),
        ]
        fake.apply()

        sync2 = api.post(f"/api/plaid/items/{item_id}/sync", json={}).json()
        _assert_sync_result_shape(sync2)
        assert sync2["status"] == "ok"
        assert sync2["holdings_updated"] == 1  # VXUS closed
        assert sync2["snapshots_created"] == 1
        assert (
            sync2["rates_created"] == 1
        )  # Only VMFXX changed; VTI deduped; BND archived skipped

        brok2 = _get_account(api, brok["id"])
        by_sym2 = {h["asset"]["symbol"]: h for h in brok2["holdings"]}
        assert by_sym2["VXUS"]["quantity"] == "0"
        assert by_sym2["VXUS"]["as_of"] == sync2["synced_at"]
        vxus_snaps = _get_snapshots(api, brok["id"], by_sym2["VXUS"]["id"])
        assert len(vxus_snaps) == 2
        assert vxus_snaps[0]["quantity"] == "0"
        assert vxus_snaps[0]["source"] == "plaid"
        assert vxus_snaps[0]["note"] == "Position closed in Plaid sync"
        assert vxus_snaps[0]["as_of"] == sync2["synced_at"]
        # Private security reused existing asset!
        assert by_sym2[None]["asset"]["id"] == priv_id
        # Archived IRA untouched (still 10 shares, still 1 BND rate at 72.5)!
        ira2 = _get_account(api, ira["id"])
        assert ira2["holdings"][0]["quantity"] == "10"
        bnd_rates = api.get(f"/api/assets/{bnd_asset_id}/rates").json()
        assert len(bnd_rates) == 1
        assert bnd_rates[0]["rate"] == "72.5"

        # Sync 3 with VXUS still absent -> zero duplicate "0" closing snapshots and zero rates!
        sync3 = api.post(f"/api/plaid/items/{item_id}/sync", json={}).json()
        assert sync3["holdings_updated"] == 0
        assert sync3["snapshots_created"] == 0
        assert sync3["rates_created"] == 0
        assert len(_get_snapshots(api, brok["id"], by_sym2["VXUS"]["id"])) == 2

        # Graceful fallback on /investments/holdings/get for all 3 non-fatal codes.
        for idx, err_code in enumerate(
            ("PRODUCTS_NOT_SUPPORTED", "NO_INVESTMENT_ACCOUNTS", "PRODUCT_NOT_READY"),
            start=1,
        ):
            fb_tok = f"access-sandbox-inv-fb-{idx}"
            fake.register_item(
                public_token=f"pub-inv-fb-{idx}",
                access_token=fb_tok,
                external_item_id=f"item-inv-fb-{idx}",
                products=["investments"],
                accounts=[
                    _plaid_account(
                        f"fb-inv-acct-{idx}",
                        f"Fallback Investment {idx}",
                        plaid_type="investment",
                        subtype="brokerage",
                        current=1234.50,
                        iso_currency_code="USD",
                    )
                ],
                endpoint_errors={
                    "/investments/holdings/get": _plaid_error(
                        err_code,
                        error_type="ITEM_ERROR",
                        error_message=f"Fallback test: {err_code}",
                    )
                },
            )
            fake.apply()
            fb_ex = _exchange(api, f"pub-inv-fb-{idx}", initial_sync=True)
            assert fb_ex["item"]["status"] == "active"
            assert fb_ex["sync"]["status"] == "ok"
            assert len(fb_ex["sync"]["warnings"]) >= 1
            fb_acct = _get_account(api, fb_ex["item"]["accounts"][0]["account_id"])
            assert len(fb_acct["holdings"]) == 1
            assert fb_acct["holdings"][0]["asset"]["id"] == seeded_usd["id"]
            assert fb_acct["holdings"][0]["quantity"] == "1234.5"


# ---------------------------------------------------------------------------
# 8. Cleared-only /transactions/sync: pagination, mutation retry, fallbacks, import
# ---------------------------------------------------------------------------


def test_sync_transactions_pagination_mutation_retry_fallbacks_and_basic_import(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="realistic",
        log_filename="plaid-tx-sync-basic.log",
    ) as (_, api, fake):
        tok = "access-sandbox-tx-basic"
        fake.register_institution("ins_tx", "Tx Bank")
        fake.register_item(
            public_token="pub-tx-basic",
            access_token=tok,
            external_item_id="item-tx-basic",
            institution_id="ins_tx",
            products=["transactions"],
            accounts=[
                _plaid_account(
                    "chk-1",
                    "Tx Checking",
                    plaid_type="depository",
                    current=2000.00,
                    iso_currency_code="USD",
                ),
                _plaid_account(
                    "cc-1",
                    "Tx Credit Card",
                    plaid_type="credit",
                    subtype="credit card",
                    current=300.00,
                    iso_currency_code="EUR",
                ),
            ],
            sync_pages={
                "": {
                    "added": [
                        _plaid_tx(
                            "tx-outflow",
                            "chk-1",
                            amount=48.50,
                            tx_date="2026-12-01",
                            name="BLUE BOTTLE #9",
                            merchant_name="  Blue Bottle Coffee  ",
                        ),
                        _plaid_tx(
                            "tx-inflow",
                            "chk-1",
                            amount=-25.00,
                            tx_date="2026-12-02",
                            name="  PAYROLL REFUND  ",
                            merchant_name=None,
                        ),
                        _plaid_tx(
                            "tx-pending-add",
                            "chk-1",
                            amount=19.99,
                            tx_date="2026-12-03",
                            pending=True,
                        ),
                    ],
                    "modified": [],
                    "removed": [],
                    "next_cursor": "cur-p2",
                    "has_more": True,
                },
                "cur-p2": {
                    "added": [
                        _plaid_tx(
                            "tx-cc-zero",
                            "cc-1",
                            amount=0,
                            tx_date="2026-12-04",
                            merchant_name="Zero Auth",
                            iso_currency_code=None,  # inherits EUR from cc-1
                            unofficial_currency_code=None,
                        ),
                        _plaid_tx(
                            "tx-cc-spend",
                            "cc-1",
                            amount=75.25,
                            tx_date="2026-12-05",
                            merchant_name="Paris Bistro",
                            iso_currency_code=None,  # inherits EUR from cc-1
                        ),
                        _plaid_tx(
                            "tx-btc",
                            "chk-1",
                            amount=0.005,
                            tx_date="2026-12-06",
                            merchant_name="Crypto Exchange",
                            iso_currency_code=None,
                            unofficial_currency_code="BTC",
                        ),
                    ],
                    "modified": [
                        # Unmapped non-pending modified -> imported as added!
                        _plaid_tx(
                            "tx-unmapped-mod",
                            "chk-1",
                            amount=12.00,
                            tx_date="2026-12-07",
                            merchant_name="Settled From Pending",
                            pending=False,
                        ),
                        # Pending modified -> skipped!
                        _plaid_tx(
                            "tx-pending-mod",
                            "chk-1",
                            amount=8.00,
                            tx_date="2026-12-08",
                            pending=True,
                        ),
                    ],
                    "removed": [
                        {"transaction_id": "unknown-removed-id", "account_id": "chk-1"}
                    ],
                    "next_cursor": "cur-p3",
                    "has_more": False,
                },
            },
        )
        fake.apply()

        item_id = _exchange(api, "pub-tx-basic", initial_sync=False)["item"]["id"]
        fake.clear_requests()
        prev_head = _head_commit_id(api)
        sync1 = api.post(f"/api/plaid/items/{item_id}/sync", json={}).json()
        _assert_sync_result_shape(sync1)
        assert sync1["status"] == "ok"
        assert sync1["transactions_added"] == 6
        assert sync1["transactions_modified"] == 0
        assert sync1["transactions_removed"] == 0
        assert sync1["transactions_skipped_pending"] == 2
        assert sync1["warnings"] == []
        _assert_new_commit(api, prev_head, expected_actor="plaid_sync")

        # Verify count=500 and cursor progression across pages.
        tx_reqs = [r for r in fake.requests() if r["path"] == "/transactions/sync"]
        assert len(tx_reqs) == 2
        assert tx_reqs[0]["body"]["count"] == 500
        assert not tx_reqs[0]["body"].get("cursor")
        assert tx_reqs[1]["body"]["count"] == 500
        assert tx_reqs[1]["body"]["cursor"] == "cur-p2"

        item_after = api.get(f"/api/plaid/items/{item_id}").json()
        acct_ids = {
            a["external_account_id"]: a["account_id"] for a in item_after["accounts"]
        }
        chk_txs = {t["payee"]: t for t in _list_txs(api, account_id=acct_ids["chk-1"])}
        cc_txs = {t["payee"]: t for t in _list_txs(api, account_id=acct_ids["cc-1"])}

        assert chk_txs["Blue Bottle Coffee"]["amount"] == "-48.5"
        assert chk_txs["Blue Bottle Coffee"]["source"] == "plaid"
        assert chk_txs["Blue Bottle Coffee"]["status"] == "cleared"
        assert chk_txs["Blue Bottle Coffee"]["reviewed"] is False
        assert chk_txs["Blue Bottle Coffee"]["category_id"] is None
        assert chk_txs["Blue Bottle Coffee"]["note"] is None
        assert chk_txs["Blue Bottle Coffee"]["tags"] == []
        assert chk_txs["PAYROLL REFUND"]["amount"] == "25"
        assert chk_txs["Settled From Pending"]["amount"] == "-12"
        assert chk_txs["Crypto Exchange"]["amount"] == "-0.005"
        assert chk_txs["Crypto Exchange"]["asset"]["symbol"] == "BTC"

        assert cc_txs["Zero Auth"]["amount"] == "0"
        assert cc_txs["Zero Auth"]["asset"]["symbol"] == "EUR"
        assert cc_txs["Paris Bistro"]["amount"] == "-75.25"
        assert cc_txs["Paris Bistro"]["asset"]["symbol"] == "EUR"
        assert len(chk_txs) == 4
        assert len(cc_txs) == 2

        # TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION: fail 2 times on page 2 -> succeeds on attempt 3!
        fake.items[tok]["sync_pages"]["cur-p3"] = {
            "added": [
                _plaid_tx(
                    "tx-mut-p1", "chk-1", amount=11.00, merchant_name="Retry Page 1"
                )
            ],
            "modified": [],
            "removed": [],
            "next_cursor": "cur-mut-p2",
            "has_more": True,
        }
        fake.items[tok]["sync_pages"]["cur-mut-p2"] = {
            "added": [
                _plaid_tx(
                    "tx-mut-p2", "chk-1", amount=22.00, merchant_name="Retry Page 2"
                )
            ],
            "modified": [],
            "removed": [],
            "next_cursor": "cur-after-mut-ok",
            "has_more": False,
            "mutation_fail_times": 2,
        }
        fake.apply()

        fake.clear_requests()
        sync2_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync2_resp.status_code == 200, sync2_resp.text
        sync2 = sync2_resp.json()
        assert sync2["status"] == "ok"
        assert sync2["transactions_added"] == 2
        retry_reqs = [r for r in fake.requests() if r["path"] == "/transactions/sync"]
        assert [r["body"].get("cursor") for r in retry_reqs] == [
            "cur-p3",
            "cur-mut-p2",
            "cur-p3",
            "cur-mut-p2",
            "cur-p3",
            "cur-mut-p2",
        ]
        payees_after2 = [
            t["payee"] for t in _list_txs(api, account_id=acct_ids["chk-1"])
        ]
        assert payees_after2.count("Retry Page 1") == 1
        assert payees_after2.count("Retry Page 2") == 1

        # TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION: fail 3 times -> fails 502, discards partial page 1,
        # leaves cursor unchanged at "cur-after-mut-ok"!
        fake.items[tok]["sync_pages"]["cur-after-mut-ok"] = {
            "added": [
                _plaid_tx(
                    "tx-never-committed",
                    "chk-1",
                    amount=99.00,
                    merchant_name="Must Discard",
                )
            ],
            "modified": [],
            "removed": [],
            "next_cursor": "cur-mut-exhaust-p2",
            "has_more": True,
        }
        fake.items[tok]["sync_pages"]["cur-mut-exhaust-p2"] = {
            "added": [],
            "modified": [],
            "removed": [],
            "next_cursor": "cur-should-not-reach",
            "has_more": False,
            "mutation_fail_times": 3,
        }
        fake.apply()

        sync3_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync3_resp.status_code == 502, sync3_resp.text
        item_err = api.get(f"/api/plaid/items/{item_id}").json()
        assert item_err["status"] == "error"
        assert item_err["error_code"] == "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
        assert all(
            t["payee"] != "Must Discard"
            for t in _list_txs(api, account_id=acct_ids["chk-1"])
        )

        # Clear fault and sync again -> cursor is STILL "cur-after-mut-ok"!
        fake.items[tok]["sync_pages"]["cur-mut-exhaust-p2"]["mutation_fail_times"] = 0
        fake.apply()
        fake.clear_requests()
        sync4_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync4_resp.status_code == 200, sync4_resp.text
        tx_reqs4 = [r for r in fake.requests() if r["path"] == "/transactions/sync"]
        assert tx_reqs4[0]["body"]["cursor"] == "cur-after-mut-ok"
        assert any(
            t["payee"] == "Must Discard"
            for t in _list_txs(api, account_id=acct_ids["chk-1"])
        )

        # Graceful fallback on /transactions/sync for PRODUCTS_NOT_SUPPORTED & PRODUCT_NOT_READY.
        for idx, err_code in enumerate(
            ("PRODUCTS_NOT_SUPPORTED", "PRODUCT_NOT_READY"), start=1
        ):
            fb_tok = f"access-sandbox-tx-fb-{idx}"
            fake.register_item(
                public_token=f"pub-tx-fb-{idx}",
                access_token=fb_tok,
                external_item_id=f"item-tx-fb-{idx}",
                products=["transactions"],
                accounts=[
                    _plaid_account(
                        f"tx-fb-acct-{idx}",
                        f"Tx Fallback {idx}",
                        current=777.00,
                        iso_currency_code="USD",
                    )
                ],
                endpoint_errors={
                    "/transactions/sync": _plaid_error(
                        err_code,
                        error_type="ITEM_ERROR",
                        error_message=f"Fallback tx error {err_code}",
                    )
                },
            )
            fake.apply()
            fb_ex = _exchange(api, f"pub-tx-fb-{idx}", initial_sync=True)
            assert fb_ex["item"]["status"] == "active"
            assert fb_ex["sync"]["status"] == "ok"
            assert len(fb_ex["sync"]["warnings"]) >= 1
            fb_acct = _get_account(api, fb_ex["item"]["accounts"][0]["account_id"])
            assert fb_acct["holdings"][0]["quantity"] == "777"


# ---------------------------------------------------------------------------
# 9. Transaction modified & removed: user edits, reconciled, splits, transfers, soft-delete
# ---------------------------------------------------------------------------


def test_sync_transactions_modified_and_removed_user_edits_reconciled_splits_transfers(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="realistic",
        log_filename="plaid-tx-modified-removed.log",
    ) as (_, api, fake):
        assets = _get_assets_by_symbol(api)
        usd = assets["USD"][0]
        eur = assets["EUR"][0]

        grp = api.post("/api/category-groups", json={"name": "Plaid Test Exp"}).json()
        cat_food = api.post(
            "/api/categories", json={"group_id": grp["id"], "name": "Plaid Food"}
        ).json()
        cat_shop = api.post(
            "/api/categories", json={"group_id": grp["id"], "name": "Plaid Shop"}
        ).json()
        tag_keep = api.post("/api/tags", json={"name": "keep-me"}).json()

        tok = "access-sandbox-tx-inv"
        fake.register_institution("ins_inv_tx", "Invariant Bank")
        fake.register_item(
            public_token="pub-tx-inv",
            access_token=tok,
            external_item_id="item-tx-inv",
            institution_id="ins_inv_tx",
            products=["transactions"],
            accounts=[
                _plaid_account(
                    "acct-chk",
                    "Invariant Checking",
                    current=5000.00,
                    iso_currency_code="USD",
                ),
                _plaid_account(
                    "acct-sav",
                    "Invariant Savings",
                    subtype="savings",
                    current=3000.00,
                    iso_currency_code="USD",
                ),
                _plaid_account(
                    "acct-unk",
                    "Invariant Mystery",
                    current=100.00,
                    iso_currency_code=None,
                ),
            ],
            sync_pages={
                "": {
                    "added": [
                        _plaid_tx(
                            "ext-edited",
                            "acct-chk",
                            amount=50.00,
                            tx_date="2026-12-01",
                            merchant_name="Orig Edited",
                        ),
                        _plaid_tx(
                            "ext-auto-payee",
                            "acct-chk",
                            amount=30.00,
                            tx_date="2026-12-01",
                            merchant_name="Orig Auto Payee",
                        ),
                        _plaid_tx(
                            "ext-unlinked-xfer",
                            "acct-chk",
                            amount=80.00,
                            tx_date="2026-12-01",
                            merchant_name="Orig Unlinked Xfer",
                        ),
                        _plaid_tx(
                            "ext-unk-upgrade",
                            "acct-unk",
                            amount=15.00,
                            tx_date="2026-12-01",
                            merchant_name="Mystery Upgrade",
                            iso_currency_code=None,
                        ),
                        _plaid_tx(
                            "ext-no-downgrade",
                            "acct-chk",
                            amount=25.00,
                            tx_date="2026-12-01",
                            merchant_name="Real USD Keep",
                            iso_currency_code="USD",
                        ),
                        _plaid_tx(
                            "ext-user-del",
                            "acct-chk",
                            amount=40.00,
                            tx_date="2026-12-01",
                            merchant_name="User Deleted",
                        ),
                        _plaid_tx(
                            "ext-reconciled",
                            "acct-chk",
                            amount=60.00,
                            tx_date="2026-12-01",
                            merchant_name="Reconciled Row",
                        ),
                        _plaid_tx(
                            "ext-split-mod",
                            "acct-chk",
                            amount=100.00,
                            tx_date="2026-12-01",
                            merchant_name="Split Mod Parent",
                        ),
                        _plaid_tx(
                            "ext-pair-mod",
                            "acct-chk",
                            amount=200.00,
                            tx_date="2026-12-01",
                            merchant_name="Paired Mod Out",
                        ),
                        _plaid_tx(
                            "ext-pair-mod-cp",
                            "acct-sav",
                            amount=-200.00,
                            tx_date="2026-12-01",
                            merchant_name="Paired Mod In",
                        ),
                        _plaid_tx(
                            "ext-rem-reg",
                            "acct-chk",
                            amount=12.00,
                            tx_date="2026-12-02",
                            merchant_name="Remove Regular",
                        ),
                        _plaid_tx(
                            "ext-rem-rec",
                            "acct-chk",
                            amount=18.00,
                            tx_date="2026-12-02",
                            merchant_name="Remove Reconciled",
                        ),
                        _plaid_tx(
                            "ext-rem-pair",
                            "acct-chk",
                            amount=150.00,
                            tx_date="2026-12-02",
                            merchant_name="Remove Paired Out",
                        ),
                        _plaid_tx(
                            "ext-rem-pair-cp",
                            "acct-sav",
                            amount=-150.00,
                            tx_date="2026-12-02",
                            merchant_name="Remove Paired In",
                        ),
                        _plaid_tx(
                            "ext-rem-split",
                            "acct-chk",
                            amount=90.00,
                            tx_date="2026-12-02",
                            merchant_name="Remove Split Parent",
                        ),
                        _plaid_tx(
                            "ext-rem-split-cp",
                            "acct-sav",
                            amount=-40.00,
                            tx_date="2026-12-02",
                            merchant_name="Remove Split Child CP",
                        ),
                    ],
                    "modified": [],
                    "removed": [],
                    "next_cursor": "cur-inv-1",
                    "has_more": False,
                }
            },
        )
        fake.apply()

        ex = _exchange(api, "pub-tx-inv", initial_sync=True)
        item_id = ex["item"]["id"]
        assert ex["sync"]["transactions_added"] == 16

        tx_by_payee = {t["payee"]: t for t in _list_txs(api)}

        # Set up user edits across all rows.
        tx_edited = tx_by_payee["Orig Edited"]
        assert (
            api.patch(
                f"/api/transactions/{tx_edited['id']}",
                json={
                    "category_id": cat_food["id"],
                    "note": "User private note",
                    "tag_ids": [tag_keep["id"]],
                    "reviewed": True,
                    "payee": "My Custom Payee",
                    "asset_id": eur["id"],
                },
            ).status_code
            == 200
        )

        tx_auto = tx_by_payee["Orig Auto Payee"]
        assert (
            api.patch(
                f"/api/transactions/{tx_auto['id']}",
                json={"category_id": cat_shop["id"], "reviewed": True},
            ).status_code
            == 200
        )

        tx_unlinked = tx_by_payee["Orig Unlinked Xfer"]
        assert (
            api.patch(
                f"/api/transactions/{tx_unlinked['id']}",
                json={"is_transfer": True},
            ).status_code
            == 200
        )

        tx_unk = tx_by_payee["Mystery Upgrade"]
        assert tx_unk["asset"]["is_unknown"] is True

        tx_nodown = tx_by_payee["Real USD Keep"]
        assert tx_nodown["asset_id"] == usd["id"]

        tx_user_del = tx_by_payee["User Deleted"]
        assert api.delete(f"/api/transactions/{tx_user_del['id']}").status_code == 204
        user_del_ts = api.get(f"/api/transactions/{tx_user_del['id']}").json()[
            "deleted_at"
        ]
        assert user_del_ts is not None

        tx_rec = tx_by_payee["Reconciled Row"]
        assert (
            api.patch(
                f"/api/transactions/{tx_rec['id']}", json={"status": "reconciled"}
            ).status_code
            == 200
        )

        tx_split_mod = tx_by_payee["Split Mod Parent"]
        split_mod_resp = api.put(
            f"/api/transactions/{tx_split_mod['id']}/splits",
            json={
                "splits": [
                    {"amount": "-60", "category_id": cat_food["id"]},
                    {"amount": "-40", "category_id": cat_shop["id"]},
                ]
            },
        )
        assert split_mod_resp.status_code == 200, split_mod_resp.text

        tx_pair_mod = tx_by_payee["Paired Mod Out"]
        tx_pair_mod_cp = tx_by_payee["Paired Mod In"]
        assert (
            api.post(
                f"/api/transactions/{tx_pair_mod['id']}/transfer-link",
                json={"counterpart_transaction_id": tx_pair_mod_cp["id"]},
            ).status_code
            == 200
        )

        tx_rem_reg = tx_by_payee["Remove Regular"]
        tx_rem_rec = tx_by_payee["Remove Reconciled"]
        assert (
            api.patch(
                f"/api/transactions/{tx_rem_rec['id']}", json={"status": "reconciled"}
            ).status_code
            == 200
        )

        tx_rem_pair = tx_by_payee["Remove Paired Out"]
        tx_rem_pair_cp = tx_by_payee["Remove Paired In"]
        assert (
            api.post(
                f"/api/transactions/{tx_rem_pair['id']}/transfer-link",
                json={"counterpart_transaction_id": tx_rem_pair_cp["id"]},
            ).status_code
            == 200
        )

        tx_rem_split = tx_by_payee["Remove Split Parent"]
        tx_rem_split_cp = tx_by_payee["Remove Split Child CP"]
        rem_split_resp = api.put(
            f"/api/transactions/{tx_rem_split['id']}/splits",
            json={
                "splits": [
                    {"amount": "-50", "category_id": cat_food["id"]},
                    {"amount": "-40", "is_transfer": True},
                ]
            },
        )
        assert rem_split_resp.status_code == 200, rem_split_resp.text
        rem_child_food, rem_child_xfer = rem_split_resp.json()["splits"]
        assert (
            api.post(
                f"/api/transactions/{rem_child_xfer['id']}/transfer-link",
                json={"counterpart_transaction_id": tx_rem_split_cp["id"]},
            ).status_code
            == 200
        )

        # Sync 2: targeted `modified` events (plus an `added` retry for user-deleted row!).
        fake.items[tok]["sync_pages"]["cur-inv-1"] = {
            "added": [
                _plaid_tx(
                    "ext-user-del",
                    "acct-chk",
                    amount=45.00,
                    tx_date="2026-12-09",
                    merchant_name="Resurrect Attempt",
                ),
            ],
            "modified": [
                _plaid_tx(
                    "ext-edited",
                    "acct-chk",
                    amount=55.00,
                    tx_date="2026-12-03",
                    merchant_name="Plaid New Edited",
                    iso_currency_code="USD",
                ),
                _plaid_tx(
                    "ext-auto-payee",
                    "acct-chk",
                    amount=32.50,
                    tx_date="2026-12-03",
                    merchant_name="Plaid Updated Payee",
                    iso_currency_code="USD",
                ),
                _plaid_tx(
                    "ext-unlinked-xfer",
                    "acct-chk",
                    amount=85.00,
                    tx_date="2026-12-03",
                    merchant_name="Updated Unlinked Xfer",
                    iso_currency_code="USD",
                ),
                _plaid_tx(
                    "ext-unk-upgrade",
                    "acct-unk",
                    amount=15.00,
                    tx_date="2026-12-01",
                    merchant_name="Mystery Upgrade",
                    iso_currency_code="EUR",
                ),
                _plaid_tx(
                    "ext-no-downgrade",
                    "acct-chk",
                    amount=25.00,
                    tx_date="2026-12-01",
                    merchant_name="Real USD Keep",
                    iso_currency_code=None,
                    unofficial_currency_code="BAD CURR",
                ),
                _plaid_tx(
                    "ext-user-del",
                    "acct-chk",
                    amount=42.00,
                    tx_date="2026-12-04",
                    merchant_name="Modified Deleted",
                ),
                _plaid_tx(
                    "ext-reconciled",
                    "acct-chk",
                    amount=70.00,
                    tx_date="2026-12-05",
                    merchant_name="Drifted Reconciled",
                    iso_currency_code="EUR",
                ),
                _plaid_tx(
                    "ext-split-mod",
                    "acct-chk",
                    amount=120.00,
                    tx_date="2026-12-06",
                    merchant_name="Split New Payee",
                    iso_currency_code="EUR",
                ),
                _plaid_tx(
                    "ext-pair-mod",
                    "acct-chk",
                    amount=250.00,
                    tx_date="2026-12-07",
                    merchant_name="Paired New Payee",
                    iso_currency_code="EUR",
                ),
            ],
            "removed": [],
            "next_cursor": "cur-inv-2",
            "has_more": False,
        }
        fake.apply()

        sync2 = api.post(f"/api/plaid/items/{item_id}/sync", json={}).json()
        _assert_sync_result_shape(sync2)
        assert sync2["status"] == "ok"
        assert sync2["transactions_added"] == 0
        assert sync2["transactions_modified"] >= 6
        # Warnings emitted for: real->unknown downgrade refusal, reconciled drift,
        # split parent amount/asset protection, paired transfer amount/asset protection.
        assert len(sync2["warnings"]) >= 4

        # Verify every modified invariant!
        edited_after = api.get(f"/api/transactions/{tx_edited['id']}").json()
        assert edited_after["amount"] == "-55"
        assert edited_after["date"] == "2026-12-03"
        assert edited_after["payee"] == "My Custom Payee"  # preserved!
        assert edited_after["asset_id"] == eur["id"]  # preserved!
        assert edited_after["category_id"] == cat_food["id"]
        assert edited_after["note"] == "User private note"
        assert [t["id"] for t in edited_after["tags"]] == [tag_keep["id"]]
        assert edited_after["reviewed"] is True

        auto_after = api.get(f"/api/transactions/{tx_auto['id']}").json()
        assert auto_after["amount"] == "-32.5"
        assert auto_after["date"] == "2026-12-03"
        assert auto_after["payee"] == "Plaid Updated Payee"  # uncustomized -> updated!
        assert auto_after["category_id"] == cat_shop["id"]
        assert auto_after["reviewed"] is True

        unlinked_after = api.get(f"/api/transactions/{tx_unlinked['id']}").json()
        assert unlinked_after["is_transfer"] is True
        assert unlinked_after["amount"] == "-85"
        assert unlinked_after["date"] == "2026-12-03"

        unk_after = api.get(f"/api/transactions/{tx_unk['id']}").json()
        assert unk_after["asset_id"] == eur["id"]  # auto-upgraded from Unknown -> EUR!

        nodown_after = api.get(f"/api/transactions/{tx_nodown['id']}").json()
        assert nodown_after["asset_id"] == usd["id"]  # refused downgrade to Unknown!

        user_del_after = api.get(f"/api/transactions/{tx_user_del['id']}").json()
        assert user_del_after["deleted_at"] == user_del_ts  # never un-deleted!
        # Its unedited fields follow Plaid, ready for a restore.
        assert user_del_after["amount"] == "-42"
        assert user_del_after["payee"] == "Modified Deleted"

        rec_after = api.get(f"/api/transactions/{tx_rec['id']}").json()
        assert rec_after["status"] == "reconciled"
        assert rec_after["amount"] == "-60"
        assert rec_after["date"] == "2026-12-01"
        assert rec_after["asset_id"] == usd["id"]
        assert rec_after["payee"] == "Reconciled Row"

        split_after = api.get(f"/api/transactions/{tx_split_mod['id']}").json()
        assert split_after["amount"] == "-100"  # protected!
        assert split_after["asset_id"] == usd["id"]  # protected!
        assert split_after["date"] == "2026-12-06"  # updated!
        assert split_after["payee"] == "Split New Payee"  # uncustomized -> updated!
        assert len(split_after["splits"]) == 2
        assert all(
            c["date"] == "2026-12-06" for c in split_after["splits"]
        )  # propagated!

        pair_after = api.get(f"/api/transactions/{tx_pair_mod['id']}").json()
        assert pair_after["amount"] == "-200"  # protected!
        assert pair_after["asset_id"] == usd["id"]  # protected!
        assert pair_after["date"] == "2026-12-07"  # updated!
        assert pair_after["payee"] == "Paired New Payee"
        assert pair_after["transfer_transaction_id"] == tx_pair_mod_cp["id"]

        # Sync 3: `removed` events (regular, reconciled, paired transfer, split parent with paired child, already-deleted).
        fake.items[tok]["sync_pages"]["cur-inv-2"] = {
            "added": [],
            "modified": [],
            "removed": [
                {"transaction_id": "ext-rem-reg", "account_id": "acct-chk"},
                {"transaction_id": "ext-rem-rec", "account_id": "acct-chk"},
                {"transaction_id": "ext-rem-pair", "account_id": "acct-chk"},
                {"transaction_id": "ext-rem-split", "account_id": "acct-chk"},
                {"transaction_id": "ext-user-del", "account_id": "acct-chk"},
            ],
            "next_cursor": "cur-inv-3",
            "has_more": False,
        }
        fake.apply()

        prev_head = _head_commit_id(api)
        sync3 = api.post(f"/api/plaid/items/{item_id}/sync", json={}).json()
        _assert_sync_result_shape(sync3)
        assert sync3["status"] == "ok"
        assert (
            sync3["transactions_removed"] == 3
        )  # reg, pair, split parent (reconciled skipped, user-del already deleted)
        assert len(sync3["warnings"]) >= 1  # reconciled removal refused

        # Regular row soft-deleted.
        rem_reg_after = api.get(f"/api/transactions/{tx_rem_reg['id']}").json()
        assert rem_reg_after["deleted_at"] == sync3["synced_at"]
        assert all(t["id"] != tx_rem_reg["id"] for t in _list_txs(api))
        assert any(
            t["id"] == tx_rem_reg["id"] for t in _list_txs(api, include_deleted="true")
        )

        # Reconciled row NOT soft-deleted.
        rem_rec_after = api.get(f"/api/transactions/{tx_rem_rec['id']}").json()
        assert rem_rec_after["deleted_at"] is None
        assert rem_rec_after["status"] == "reconciled"

        # Paired transfer soft-deleted & counterpart unlinked!
        rem_pair_after = api.get(f"/api/transactions/{tx_rem_pair['id']}").json()
        rem_pair_cp_after = api.get(f"/api/transactions/{tx_rem_pair_cp['id']}").json()
        assert rem_pair_after["deleted_at"] == sync3["synced_at"]
        assert rem_pair_after["transfer_transaction_id"] is None
        assert rem_pair_cp_after["deleted_at"] is None
        assert rem_pair_cp_after["transfer_transaction_id"] is None

        # Split parent soft-deleted, active children cascaded with deleted_with_parent=True,
        # AND child's paired transfer counterpart unlinked!
        rem_split_after = api.get(f"/api/transactions/{tx_rem_split['id']}").json()
        child_food_after = api.get(f"/api/transactions/{rem_child_food['id']}").json()
        child_xfer_after = api.get(f"/api/transactions/{rem_child_xfer['id']}").json()
        split_cp_after = api.get(f"/api/transactions/{tx_rem_split_cp['id']}").json()
        assert rem_split_after["deleted_at"] == sync3["synced_at"]
        assert child_food_after["deleted_at"] == sync3["synced_at"]
        assert child_xfer_after["deleted_at"] == sync3["synced_at"]
        assert child_xfer_after["transfer_transaction_id"] is None
        assert split_cp_after["deleted_at"] is None
        assert split_cp_after["transfer_transaction_id"] is None

        # Verify deleted_with_parent=True on cascaded split children in the ledger commit!
        sync3_commit = _assert_new_commit(api, prev_head, expected_actor="plaid_sync")
        for child_id in (rem_child_food["id"], rem_child_xfer["id"]):
            child_patch = next(
                p
                for p in sync3_commit["patches"]
                if p["table_name"] == "transaction"
                and p["op"] == "update"
                and str(p["row_pk"]) == str(child_id)
            )
            assert bool(child_patch["diff"]["deleted_with_parent"]["new"]) is True

        # Already soft-deleted row untouched.
        assert (
            api.get(f"/api/transactions/{tx_user_del['id']}").json()["deleted_at"]
            == user_del_ts
        )


# ---------------------------------------------------------------------------
# 10. Sync errors, recovery, complete-update, and batch sync
# ---------------------------------------------------------------------------


def test_sync_errors_recovery_complete_update_and_batch_sync(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="plaid-errors-batch.log",
    ) as (_, api, fake):
        # Register 5 items in known order to test all error codes, recovery, complete-update, and batch sync.
        for i in range(1, 6):
            fake.register_institution(f"ins_b{i}", f"Batch Bank {i}")
            fake.register_item(
                public_token=f"pub-b{i}",
                access_token=f"access-sandbox-b{i}",
                external_item_id=f"item-b{i}",
                institution_id=f"ins_b{i}",
                accounts=[
                    _plaid_account(
                        f"b{i}-acct", f"Bank {i} Checking", current=float(i * 100)
                    )
                ],
                transactions=[
                    _plaid_tx(
                        f"b{i}-tx1",
                        f"b{i}-acct",
                        amount=float(i * 10),
                        merchant_name=f"Merchant {i}",
                    )
                ],
            )
        fake.apply()

        items = [
            _exchange(api, f"pub-b{i}", initial_sync=True)["item"] for i in range(1, 6)
        ]
        i1, i2, i3, i4, i5 = [it["id"] for it in items]

        # Test all 3 login_required error codes on Item 2 (and verify prior synced data stays intact!).
        i2_acct_id = items[1]["accounts"][0]["account_id"]
        for err_code in (
            "ITEM_LOGIN_REQUIRED",
            "USER_PERMISSION_REVOKED",
            "ITEM_LOCKED",
        ):
            fake.items["access-sandbox-b2"]["endpoint_errors"] = {
                "/accounts/get": _plaid_error(
                    err_code, error_message=f"Auth fault: {err_code}"
                )
            }
            fake.apply()
            prev_head = _head_commit_id(api)
            fail_resp = api.post(f"/api/plaid/items/{i2}/sync", json={})
            assert fail_resp.status_code == 502, (err_code, fail_resp.text)
            _assert_new_commit(api, prev_head, expected_actor="plaid_sync")
            i2_state = api.get(f"/api/plaid/items/{i2}").json()
            assert i2_state["status"] == "login_required"
            assert i2_state["error_code"] == err_code
            assert i2_state["last_sync_error_at"] is not None
            # Prior synced account/holding/tx remain intact!
            assert _get_account(api, i2_acct_id)["holdings"][0]["quantity"] == "200"
            assert len(_list_txs(api, account_id=i2_acct_id)) == 1

        # Test HTTP 500 AND network fault -> status="error" + 502 on Item 3.
        for err_spec in (
            _plaid_error(
                "API_DOWN", status=500, error_type="API_ERROR", error_message="Down"
            ),
            {"mode": "network"},
        ):
            fake.items["access-sandbox-b3"]["endpoint_errors"] = {
                "/accounts/get": err_spec
            }
            fake.apply()
            assert api.post(f"/api/plaid/items/{i3}/sync", json={}).status_code == 502
            assert api.get(f"/api/plaid/items/{i3}").json()["status"] == "error"

        # Test direct recovery back to active on Item 3, then put it back in error for batch sync.
        fake.items["access-sandbox-b3"]["endpoint_errors"] = {}
        fake.apply()
        rec_resp = api.post(f"/api/plaid/items/{i3}/sync", json={})
        assert rec_resp.status_code == 200, rec_resp.text
        i3_recovered = api.get(f"/api/plaid/items/{i3}").json()
        assert i3_recovered["status"] == "active"
        assert i3_recovered["error_code"] is None
        assert i3_recovered["error_message"] is None

        # Test complete-update on Item 2:
        # 1) sync=False resets login_required -> active with 1 actor="user" commit.
        prev_head = _head_commit_id(api)
        cu_nosync = api.post(
            f"/api/plaid/items/{i2}/complete-update",
            json={"sync": False, "reason": "User finished Link update"},
        )
        assert cu_nosync.status_code == 200, cu_nosync.text
        assert set(cu_nosync.json().keys()) == PLAID_COMPLETE_UPDATE_KEYS
        assert cu_nosync.json()["sync"] is None
        assert cu_nosync.json()["item"]["status"] == "active"
        assert cu_nosync.json()["item"]["error_code"] is None
        _assert_new_commit(
            api,
            prev_head,
            expected_actor="user",
            expected_reason="User finished Link update",
        )

        # 2) Repeat sync=False when already clean active -> zero new commits!
        clean_head = _head_commit_id(api)
        cu_noop = api.post(
            f"/api/plaid/items/{i2}/complete-update", json={"sync": False}
        )
        assert cu_noop.status_code == 200, cu_noop.text
        assert _head_commit_id(api) == clean_head

        # 3) sync=True when Plaid STILL returns ITEM_LOCKED -> returns 200 OK (not 502!)
        #    with item and sync both reflecting login_required!
        cu_still_bad = api.post(
            f"/api/plaid/items/{i2}/complete-update", json={"sync": True}
        )
        assert cu_still_bad.status_code == 200, cu_still_bad.text
        cu_bad_body = cu_still_bad.json()
        _assert_plaid_item_shape(cu_bad_body["item"])
        _assert_sync_result_shape(cu_bad_body["sync"])
        assert cu_bad_body["item"]["status"] == "login_required"
        assert cu_bad_body["item"]["error_code"] == "ITEM_LOCKED"
        assert cu_bad_body["sync"]["status"] == "login_required"
        assert cu_bad_body["sync"]["synced_at"] is None

        # 4) Fix Plaid for Item 2, call complete-update with sync=True & refresh_balances=True -> recovers!
        fake.items["access-sandbox-b2"]["endpoint_errors"] = {}
        fake.apply()
        fake.clear_requests()
        cu_ok = api.post(
            f"/api/plaid/items/{i2}/complete-update",
            json={"sync": True, "refresh_balances": True},
        )
        assert cu_ok.status_code == 200, cu_ok.text
        assert cu_ok.json()["item"]["status"] == "active"
        assert cu_ok.json()["sync"]["status"] == "ok"
        assert any(r["path"] == "/accounts/balance/get" for r in fake.requests())

        # Prepare exact 5-item state for batch sync (POST /api/plaid/sync):
        # - i1: active (healthy) -> ok
        # - i2: login_required -> skipped (Plaid MUST NOT be called for i2!)
        # - i3: error (now healthy!) -> synced & recovers to active!
        # - i4: active (Plaid fails 500) -> failed (isolated!)
        # - i5: disconnected -> omitted from results and skipped_count!
        fake.items["access-sandbox-b2"]["endpoint_errors"] = {
            "/accounts/get": _plaid_error(
                "ITEM_LOGIN_REQUIRED", error_message="Needs reauth"
            )
        }
        fake.items["access-sandbox-b3"]["endpoint_errors"] = {
            "/accounts/get": _plaid_error(
                "TEMP_ERR",
                status=500,
                error_type="API_ERROR",
                error_message="Temporary",
            )
        }
        fake.apply()
        assert api.post(f"/api/plaid/items/{i2}/sync", json={}).status_code == 502
        assert api.post(f"/api/plaid/items/{i3}/sync", json={}).status_code == 502
        assert api.post(f"/api/plaid/items/{i5}/disconnect", json={}).status_code == 200
        fake.items["access-sandbox-b5"]["revoked"] = True

        # Now clear i3's error (so error item recovers in batch), break i4, keep i2 in login_required.
        fake.items["access-sandbox-b3"]["endpoint_errors"] = {}
        fake.items["access-sandbox-b4"]["endpoint_errors"] = {
            "/accounts/get": _plaid_error(
                "INSTITUTION_DOWN",
                status=500,
                error_type="API_ERROR",
                error_message="Down",
            ),
            "/accounts/balance/get": _plaid_error(
                "INSTITUTION_DOWN",
                status=500,
                error_type="API_ERROR",
                error_message="Down",
            ),
        }
        fake.apply()
        fake.clear_requests()

        batch_resp = api.post(
            "/api/plaid/sync",
            json={"refresh_balances": True, "reason": "Nightly batch sync"},
        )
        assert batch_resp.status_code == 200, batch_resp.text
        batch = batch_resp.json()
        _assert_batch_sync_shape(batch)
        assert batch["synced_count"] == 2
        assert batch["failed_count"] == 1
        assert batch["skipped_count"] == 1
        assert [r["item_id"] for r in batch["results"]] == [i1, i2, i3, i4]

        r1, r2, r3, r4 = batch["results"]
        assert r1["status"] == "ok"
        assert r2["status"] == "skipped"
        assert r2["synced_at"] is None
        assert r2["error_code"] == "ITEM_LOGIN_REQUIRED"
        assert r3["status"] == "ok"
        assert r4["status"] == "error"
        assert r4["synced_at"] is None

        # Verify Plaid was called with /accounts/balance/get for i1, i3, i4, and NEVER for i2 or i5!
        tokens_called = {r["body"].get("access_token") for r in fake.requests()}
        assert "access-sandbox-b1" in tokens_called
        assert "access-sandbox-b3" in tokens_called
        assert "access-sandbox-b4" in tokens_called
        assert "access-sandbox-b2" not in tokens_called
        assert "access-sandbox-b5" not in tokens_called
        assert any(r["path"] == "/accounts/balance/get" for r in fake.requests())
        assert api.get(f"/api/plaid/items/{i3}").json()["status"] == "active"

        # 404 / 409 / 422 checks for sync, complete-update, and batch sync.
        for missing_id in (99999999, *OUT_OF_INT64_IDS):
            assert (
                api.post(f"/api/plaid/items/{missing_id}/sync", json={}).status_code
                == 404
            )
            assert (
                api.post(
                    f"/api/plaid/items/{missing_id}/complete-update", json={}
                ).status_code
                == 404
            )
        assert api.post(f"/api/plaid/items/{i5}/sync", json={}).status_code == 409
        assert (
            api.post(f"/api/plaid/items/{i5}/complete-update", json={}).status_code
            == 409
        )
        assert (
            api.post(f"/api/plaid/items/{i1}/sync", json={"extra": 1}).status_code
            == 422
        )
        assert (
            api.post(
                f"/api/plaid/items/{i1}/complete-update", json={"sync": "yes"}
            ).status_code
            == 422
        )
        assert api.post("/api/plaid/sync", json={"reason": "   "}).status_code == 422


# ---------------------------------------------------------------------------
# 11. Disconnect, Funds allocation_edge guard, idempotency, force, 405
# ---------------------------------------------------------------------------


def test_disconnect_funds_allocation_guard_idempotency_force_and_405(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="plaid-disconnect.log",
    ) as (_, api, fake):
        fake.register_institution("ins_disc", "Disconnect Bank")
        for idx in (1, 2, 3):
            fake.register_item(
                public_token=f"pub-disc-{idx}",
                access_token=f"access-sandbox-disc-{idx}",
                external_item_id=f"item-disc-{idx}",
                institution_id="ins_disc",
                accounts=[
                    _plaid_account(
                        f"disc-acct-{idx}", f"Disconnect Checking {idx}", current=500.00
                    )
                ],
                transactions=[
                    _plaid_tx(
                        f"disc-tx-{idx}",
                        f"disc-acct-{idx}",
                        amount=20.00,
                        merchant_name=f"Keep History {idx}",
                    )
                ],
            )
        fake.apply()

        ex1 = _exchange(api, "pub-disc-1", initial_sync=True)
        ex2 = _exchange(api, "pub-disc-2", initial_sync=True)
        ex3 = _exchange(api, "pub-disc-3", initial_sync=True)
        i1, i2, i3 = ex1["item"]["id"], ex2["item"]["id"], ex3["item"]["id"]
        acct1_id = ex1["item"]["accounts"][0]["account_id"]
        acct2_id = ex2["item"]["accounts"][0]["account_id"]

        # DELETE /api/plaid/items/{id} is NOT supported -> 405 Method Not Allowed!
        assert api.delete(f"/api/plaid/items/{i1}").status_code == 405

        # Create a Fund allocation rule on acct1 -> blocks archive_accounts=True BEFORE /item/remove!
        fund = api.post("/api/funds", json={"name": "Emergency Fund"}).json()
        rules_resp = api.put(
            f"/api/accounts/{acct1_id}/allocation-rules",
            json={
                "rules": [{"rule_kind": "remainder", "target_fund_id": fund["id"]}],
                "reason": "Route Plaid checking to Emergency Fund",
            },
        )
        assert rules_resp.status_code == 200, rules_resp.text

        prev_head = _head_commit_id(api)
        for force_flag in (False, True):
            fake.clear_requests()
            blocked = api.post(
                f"/api/plaid/items/{i1}/disconnect",
                json={"archive_accounts": True, "force": force_flag},
            )
            assert blocked.status_code == 409, (force_flag, blocked.text)
            # CRITICAL: /item/remove must NOT have been called!
            assert fake.requests() == []
        assert _head_commit_id(api) == prev_head
        assert api.get(f"/api/plaid/items/{i1}").json()["status"] == "active"

        # Disconnecting with archive_accounts=False succeeds, calls /item/remove, keeps account active & history intact.
        fake.clear_requests()
        disc1 = api.post(
            f"/api/plaid/items/{i1}/disconnect",
            json={"archive_accounts": False, "reason": "Disconnect keeping accounts"},
        )
        assert disc1.status_code == 200, disc1.text
        _assert_plaid_item_shape(disc1.json())
        assert disc1.json()["status"] == "disconnected"
        assert disc1.json()["disconnected_at"] is not None
        assert [r["path"] for r in fake.requests()] == ["/item/remove"]
        assert fake.requests()[0]["body"]["access_token"] == "access-sandbox-disc-1"
        _assert_new_commit(
            api,
            prev_head,
            expected_actor="user",
            expected_reason="Disconnect keeping accounts",
        )
        assert _get_account(api, acct1_id)["status"] == "active"
        assert len(_list_txs(api, account_id=acct1_id)) == 1

        # Idempotent repeat on already-disconnected item (archive_accounts=False): 0 Plaid calls, 0 commits!
        head_disc1 = _head_commit_id(api)
        fake.clear_requests()
        repeat1 = api.post(
            f"/api/plaid/items/{i1}/disconnect", json={"archive_accounts": False}
        )
        assert repeat1.status_code == 200, repeat1.text
        assert repeat1.json()["status"] == "disconnected"
        assert fake.requests() == []
        assert _head_commit_id(api) == head_disc1

        # Repeat with archive_accounts=True while allocation rule still exists -> 409, 0 Plaid calls, 0 commits.
        assert (
            api.post(
                f"/api/plaid/items/{i1}/disconnect", json={"archive_accounts": True}
            ).status_code
            == 409
        )
        assert fake.requests() == []
        assert _head_commit_id(api) == head_disc1

        # Clear allocation rule, then repeat disconnect with archive_accounts=True -> archives acct1 with 0 Plaid calls!
        assert (
            api.put(
                f"/api/accounts/{acct1_id}/allocation-rules", json={"rules": []}
            ).status_code
            == 200
        )
        head_before_arch = _head_commit_id(api)
        fake.clear_requests()
        arch_after_disc = api.post(
            f"/api/plaid/items/{i1}/disconnect",
            json={"archive_accounts": True, "reason": "Archive disconnected accounts"},
        )
        assert arch_after_disc.status_code == 200, arch_after_disc.text
        assert fake.requests() == []
        _assert_new_commit(
            api,
            head_before_arch,
            expected_actor="user",
            expected_reason="Archive disconnected accounts",
        )
        assert _get_account(api, acct1_id)["status"] == "archived"

        # Repeating archive_accounts=True once accounts are already archived -> 0 commits, 0 Plaid calls!
        head_after_arch = _head_commit_id(api)
        assert (
            api.post(
                f"/api/plaid/items/{i1}/disconnect", json={"archive_accounts": True}
            ).status_code
            == 200
        )
        assert _head_commit_id(api) == head_after_arch
        assert fake.requests() == []

        # Item 2: disconnect directly with archive_accounts=True -> revokes token AND archives acct2 atomically in 1 commit!
        head_i2 = _head_commit_id(api)
        fake.clear_requests()
        disc2 = api.post(
            f"/api/plaid/items/{i2}/disconnect",
            json={"archive_accounts": True, "reason": "Disconnect and archive"},
        )
        assert disc2.status_code == 200, disc2.text
        assert disc2.json()["status"] == "disconnected"
        assert [r["path"] for r in fake.requests()] == ["/item/remove"]
        c_disc2 = _assert_new_commit(
            api,
            head_i2,
            expected_actor="user",
            expected_reason="Disconnect and archive",
        )
        assert _has_patch(c_disc2, table="plaid_item", op="update", row_pk=i2)
        assert _has_patch(c_disc2, table="account", op="update", row_pk=acct2_id)
        assert _get_account(api, acct2_id)["status"] == "archived"
        assert len(_list_txs(api, account_id=acct2_id)) == 1

        # Item 3: /item/remove fails upstream -> force=False returns 502 leaving item active & token intact;
        # force=True succeeds locally!
        fake.items["access-sandbox-disc-3"]["endpoint_errors"] = {
            "/item/remove": _plaid_error(
                "INTERNAL_SERVER_ERROR",
                status=500,
                error_type="API_ERROR",
                error_message="Revoke failed",
            )
        }
        fake.apply()
        head_i3 = _head_commit_id(api)
        fail_disc3 = api.post(
            f"/api/plaid/items/{i3}/disconnect", json={"force": False}
        )
        assert fail_disc3.status_code == 502, fail_disc3.text
        assert _head_commit_id(api) == head_i3
        assert api.get(f"/api/plaid/items/{i3}").json()["status"] == "active"
        # Token is still intact and syncable!
        assert api.post(f"/api/plaid/items/{i3}/sync", json={}).status_code == 200

        force_disc3 = api.post(
            f"/api/plaid/items/{i3}/disconnect",
            json={"force": True, "reason": "Force disconnect after revoke failure"},
        )
        assert force_disc3.status_code == 200, force_disc3.text
        assert force_disc3.json()["status"] == "disconnected"

        # 404 & 422 on disconnect.
        for missing_id in (99999999, *OUT_OF_INT64_IDS):
            assert (
                api.post(
                    f"/api/plaid/items/{missing_id}/disconnect", json={}
                ).status_code
                == 404
            )
        assert (
            api.post(
                f"/api/plaid/items/{i1}/disconnect", json={"force": "yes"}
            ).status_code
            == 422
        )
        assert (
            api.post(
                f"/api/plaid/items/{i1}/disconnect", json={"extra": True}
            ).status_code
            == 422
        )


# ---------------------------------------------------------------------------
# 12. Ledger coverage across all 5 Plaid tables & strict secret redaction
# ---------------------------------------------------------------------------


def test_ledger_coverage_and_secret_redaction_across_all_surfaces(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="plaid-ledger-security.log",
    ) as (_, api, fake):
        # Capture actual client_id & secret sent by backend via link-token request inspection.
        fake.clear_requests()
        lt_resp = api.post("/api/plaid/link-tokens", json={})
        assert lt_resp.status_code == 200, lt_resp.text
        lt_req_body = fake.requests()[0]["body"]
        client_id = lt_req_body["client_id"]
        secret = lt_req_body["secret"]

        access_tok = "access-sandbox-ultra-secret-token-98765"
        fake.register_institution("ins_sec", "Security Bank")
        fake.register_item(
            public_token="pub-sec-1",
            access_token=access_tok,
            external_item_id="item-sec-1",
            institution_id="ins_sec",
            products=["transactions", "investments"],
            accounts=[
                _plaid_account("sec-chk", "Secret Checking", current=1000.00),
                _plaid_account(
                    "sec-inv",
                    "Secret Brokerage",
                    plaid_type="investment",
                    subtype="brokerage",
                    current=2000.00,
                ),
            ],
            securities=[
                _plaid_security(
                    "sec-etf",
                    name="Secret ETF",
                    ticker_symbol="SETF",
                    plaid_type="etf",
                    iso_currency_code="USD",
                )
            ],
            holdings=[
                _plaid_holding(
                    "sec-inv",
                    "sec-etf",
                    quantity=10.0,
                    institution_price=200.0,
                    institution_price_as_of="2026-12-16",
                    iso_currency_code="USD",
                )
            ],
            transactions=[
                _plaid_tx(
                    "sec-tx-1", "sec-chk", amount=15.00, merchant_name="Secret Cafe"
                )
            ],
        )
        fake.apply()

        ex = _exchange(api, "pub-sec-1", initial_sync=True)
        item_id = ex["item"]["id"]
        assert ex["sync"]["status"] == "ok"

        secrets = [access_tok, client_id, secret]

        # Trigger upstream sync error whose message tries to echo secrets back!
        fake.items[access_tok]["endpoint_errors"] = {
            "/accounts/get": _plaid_error(
                "ITEM_LOGIN_REQUIRED",
                error_message=(
                    f"Auth failed for token={access_tok} "
                    f"client={client_id} secret={secret}"
                ),
            )
        }
        fake.apply()
        err_sync_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert err_sync_resp.status_code == 502, err_sync_resp.text
        _assert_no_secrets_in_text(err_sync_resp.text, secrets)

        # Complete update (sync=False) and disconnect.
        assert (
            api.post(
                f"/api/plaid/items/{item_id}/complete-update", json={"sync": False}
            ).status_code
            == 200
        )
        assert (
            api.post(
                f"/api/plaid/items/{item_id}/disconnect",
                json={"archive_accounts": True},
            ).status_code
            == 200
        )

        # Verify all API read surfaces contain ZERO secrets or Fernet ciphertext.
        for resp in (
            api.get("/api/plaid/status"),
            api.get("/api/plaid/items", params={"include_disconnected": "true"}),
            api.get(f"/api/plaid/items/{item_id}"),
        ):
            assert resp.status_code == 200, resp.text
            _assert_no_secrets_in_text(resp.text, secrets)

        # Verify ledger history: linear parent_id chain, all 5 Plaid tables captured, ZERO secrets/ciphertext!
        commits_resp = api.get("/api/history/commits", params={"limit": 50})
        assert commits_resp.status_code == 200, commits_resp.text
        _assert_no_secrets_in_text(commits_resp.text, secrets)

        commits = commits_resp.json()
        assert len(commits) >= 4
        # Commits returned newest-first; verify strict linear parent_id chain.
        expected_head = _head_commit_id(api)
        assert commits[0]["id"] == expected_head
        for idx, commit in enumerate(commits):
            if idx + 1 < len(commits):
                assert commit["parent_id"] == commits[idx + 1]["id"]
            else:
                assert commit["parent_id"] is None

        patched_tables = {
            patch["table_name"] for commit in commits for patch in commit["patches"]
        }
        for required_table in (
            "plaid_item",
            "plaid_account",
            "plaid_security",
            "plaid_holding",
            "plaid_transaction",
        ):
            assert required_table in patched_tables, (
                f"Expected ledger patches for table {required_table!r}, got {sorted(patched_tables)!r}"
            )

        # Also double-check serialized commit patches never contain raw secrets or ciphertext.
        _assert_no_secrets_in_text(json.dumps(commits), secrets)


# ---------------------------------------------------------------------------
# 12. Investments: a null quantity is not a sale
# ---------------------------------------------------------------------------


def _holdings_by_id(acct: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {h["id"]: h for h in acct["holdings"]}


def test_sync_null_quantity_keeps_existing_position_and_contributes_nothing(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="realistic",
        log_filename="plaid-null-quantity.log",
    ) as (_, api, fake):
        tok = "access-sandbox-nullq"
        fake.register_item(
            public_token="pub-nullq",
            access_token=tok,
            external_item_id="item-nullq",
            products=["investments"],
            available_products=["investments"],
            accounts=[
                _plaid_account(
                    "nq-brok",
                    "Null Quantity Brokerage",
                    plaid_type="investment",
                    subtype="brokerage",
                    current=50000.00,
                    iso_currency_code="USD",
                )
            ],
            securities=[
                _plaid_security("sec-nq-aaa", name="Alpha Fund", ticker_symbol="NQAAA"),
                _plaid_security(
                    "sec-nq-bbb-1", name="Bravo Fund Lot 1", ticker_symbol="NQBBB"
                ),
                _plaid_security(
                    "sec-nq-bbb-2", name="Bravo Fund Lot 2", ticker_symbol="NQBBB"
                ),
                _plaid_security(
                    "sec-nq-ccc", name="Charlie Fund", ticker_symbol="NQCCC"
                ),
            ],
            holdings=[
                _plaid_holding(
                    "nq-brok",
                    "sec-nq-aaa",
                    quantity=10.0,
                    institution_price=50.00,
                    institution_price_as_of="2026-12-14",
                ),
                _plaid_holding(
                    "nq-brok",
                    "sec-nq-bbb-1",
                    quantity=4.0,
                    institution_price=20.00,
                    institution_price_as_of="2026-12-14",
                ),
                # Null quantity with a different, later price: contributes neither
                # quantity nor a rate to the shared NQBBB holding.
                _plaid_holding(
                    "nq-brok",
                    "sec-nq-bbb-2",
                    quantity=None,
                    institution_price=99.00,
                    institution_price_as_of="2026-12-15",
                ),
                # The only entry for NQCCC has a null quantity: no holding at all.
                _plaid_holding(
                    "nq-brok",
                    "sec-nq-ccc",
                    quantity=None,
                    institution_price=7.00,
                    institution_price_as_of="2026-12-15",
                ),
            ],
        )
        fake.apply()

        ex = _exchange(api, "pub-nullq", initial_sync=True)
        item_id = ex["item"]["id"]
        sync1 = ex["sync"]
        assert sync1["status"] == "ok"
        acct_id = ex["item"]["accounts"][0]["account_id"]

        brok1 = _get_account(api, acct_id)
        by_sym1 = {h["asset"]["symbol"]: h for h in brok1["holdings"]}
        assert set(by_sym1) == {"NQAAA", "NQBBB"}
        assert by_sym1["NQAAA"]["quantity"] == "10"
        assert by_sym1["NQBBB"]["quantity"] == "4"
        aaa = by_sym1["NQAAA"]
        bbb = by_sym1["NQBBB"]

        aaa_rates1 = api.get(f"/api/assets/{aaa['asset']['id']}/rates").json()
        assert [r["rate"] for r in aaa_rates1] == ["50"]
        bbb_rates1 = api.get(f"/api/assets/{bbb['asset']['id']}/rates").json()
        assert [r["rate"] for r in bbb_rates1] == ["20"]
        assert bbb_rates1[0]["as_of"] == "2026-12-14T23:59:59Z"
        assert len(_get_snapshots(api, acct_id, aaa["id"])) == 1

        # Sync 2: NQAAA's only entry now has a null quantity (and a new, later price).
        # It is not a sale: the holding keeps "10", gets no snapshot, and no new rate.
        fake.items[tok]["holdings"] = [
            _plaid_holding(
                "nq-brok",
                "sec-nq-aaa",
                quantity=None,
                institution_price=75.00,
                institution_price_as_of="2026-12-16",
            ),
            _plaid_holding(
                "nq-brok",
                "sec-nq-bbb-1",
                quantity=4.0,
                institution_price=20.00,
                institution_price_as_of="2026-12-14",
            ),
            _plaid_holding(
                "nq-brok",
                "sec-nq-bbb-2",
                quantity=None,
                institution_price=99.00,
                institution_price_as_of="2026-12-16",
            ),
        ]
        fake.apply()

        time.sleep(1.1)
        sync2_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync2_resp.status_code == 200, sync2_resp.text
        sync2 = sync2_resp.json()
        _assert_sync_result_shape(sync2)
        assert sync2["status"] == "ok"
        assert sync2["holdings_updated"] == 0
        assert sync2["snapshots_created"] == 0
        assert sync2["rates_created"] == 0

        brok2 = _get_account(api, acct_id)
        assert set(_holdings_by_id(brok2)) == {aaa["id"], bbb["id"]}
        aaa2 = _holdings_by_id(brok2)[aaa["id"]]
        assert aaa2["quantity"] == "10"
        assert aaa2["as_of"] == aaa["as_of"] == sync1["synced_at"]
        aaa_snaps2 = _get_snapshots(api, acct_id, aaa["id"])
        assert len(aaa_snaps2) == 1
        assert aaa_snaps2[0]["quantity"] == "10"
        assert _holdings_by_id(brok2)[bbb["id"]]["quantity"] == "4"
        assert len(_get_snapshots(api, acct_id, bbb["id"])) == 1
        assert [
            r["rate"] for r in api.get(f"/api/assets/{aaa['asset']['id']}/rates").json()
        ] == ["50"]
        assert [
            r["rate"] for r in api.get(f"/api/assets/{bbb['asset']['id']}/rates").json()
        ] == ["20"]

        # Sync 3: NQAAA reports a quantity again -> normal update resumes on the same holding.
        fake.items[tok]["holdings"][0] = _plaid_holding(
            "nq-brok",
            "sec-nq-aaa",
            quantity=12.0,
            institution_price=50.00,
            institution_price_as_of="2026-12-14",
        )
        fake.apply()

        sync3 = api.post(f"/api/plaid/items/{item_id}/sync", json={}).json()
        _assert_sync_result_shape(sync3)
        assert sync3["status"] == "ok"
        assert sync3["holdings_updated"] == 1
        assert sync3["snapshots_created"] == 1
        aaa3 = _holdings_by_id(_get_account(api, acct_id))[aaa["id"]]
        assert aaa3["quantity"] == "12"
        aaa_snaps3 = _get_snapshots(api, acct_id, aaa["id"])
        assert [s["quantity"] for s in aaa_snaps3] == ["12", "10"]


# ---------------------------------------------------------------------------
# 13. Investments: fallback errors never touch an account with synced positions
# ---------------------------------------------------------------------------


def test_sync_investment_fallback_keeps_existing_positions_unchanged(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="realistic",
        log_filename="plaid-fallback-positions.log",
    ) as (_, api, fake):
        seeded_usd = _get_assets_by_symbol(api)["USD"][0]

        tok = "access-sandbox-fbpos"
        fake.register_item(
            public_token="pub-fbpos",
            access_token=tok,
            external_item_id="item-fbpos",
            products=["investments"],
            available_products=["investments"],
            accounts=[
                _plaid_account(
                    "fbpos-brok",
                    "Positions Brokerage",
                    plaid_type="investment",
                    subtype="brokerage",
                    current=99999.00,
                    iso_currency_code="USD",
                )
            ],
            securities=[
                _plaid_security(
                    "sec-fbpos-cur-usd",
                    name="U S Dollar",
                    ticker_symbol="CUR:USD",
                    plaid_type="cash",
                    is_cash_equivalent=True,
                ),
                _plaid_security(
                    "sec-fbpos-fund", name="Fallback Fund", ticker_symbol="FBPOS"
                ),
            ],
            holdings=[
                # USD cash position shares the asset a fallback balance would use.
                _plaid_holding(
                    "fbpos-brok",
                    "sec-fbpos-cur-usd",
                    quantity=100.0,
                    institution_price=1.0,
                    institution_price_as_of="2026-12-14",
                ),
                _plaid_holding(
                    "fbpos-brok",
                    "sec-fbpos-fund",
                    quantity=10.0,
                    institution_price=50.00,
                    institution_price_as_of="2026-12-14",
                ),
            ],
        )
        fake.apply()

        ex = _exchange(api, "pub-fbpos", initial_sync=True)
        item_id = ex["item"]["id"]
        assert ex["sync"]["status"] == "ok"
        assert ex["sync"]["warnings"] == []
        acct_id = ex["item"]["accounts"][0]["account_id"]

        acct1 = _get_account(api, acct_id)
        by_sym1 = {h["asset"]["symbol"]: h for h in acct1["holdings"]}
        assert set(by_sym1) == {"USD", "FBPOS"}
        assert by_sym1["USD"]["asset"]["id"] == seeded_usd["id"]
        assert by_sym1["USD"]["quantity"] == "100"
        assert by_sym1["FBPOS"]["quantity"] == "10"
        fund_holding_id = by_sym1["FBPOS"]["id"]
        holding_ids = set(_holdings_by_id(acct1))

        for idx, err_code in enumerate(
            ("PRODUCTS_NOT_SUPPORTED", "NO_INVESTMENT_ACCOUNTS", "PRODUCT_NOT_READY"),
            start=1,
        ):
            before = _get_account(api, acct_id)
            snap_counts_before = {
                h["id"]: len(_get_snapshots(api, acct_id, h["id"]))
                for h in before["holdings"]
            }

            # Fallback sync: a changed balance must not land on top of the positions.
            fake.items[tok]["accounts"][0]["balances"]["current"] = 90000.00 + idx
            fake.items[tok]["endpoint_errors"] = {
                "/investments/holdings/get": _plaid_error(
                    err_code,
                    error_type="ITEM_ERROR",
                    error_message=f"Fallback test: {err_code}",
                )
            }
            fake.apply()

            time.sleep(1.1)
            fb_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
            assert fb_resp.status_code == 200, (err_code, fb_resp.text)
            fb_sync = fb_resp.json()
            _assert_sync_result_shape(fb_sync)
            assert fb_sync["status"] == "ok", err_code
            assert len(fb_sync["warnings"]) >= 1, err_code
            assert fb_sync["holdings_updated"] == 0, err_code
            assert fb_sync["snapshots_created"] == 0, err_code
            assert fb_sync["rates_created"] == 0, err_code

            item_state = api.get(f"/api/plaid/items/{item_id}").json()
            assert item_state["status"] == "active"
            assert item_state["error_code"] is None

            after = _get_account(api, acct_id)
            assert _holdings_by_id(after) == _holdings_by_id(before), err_code
            assert set(_holdings_by_id(after)) == holding_ids
            for holding_id, count in snap_counts_before.items():
                assert len(_get_snapshots(api, acct_id, holding_id)) == count, err_code

            # Next successful holdings sync carries on normally.
            fake.items[tok]["endpoint_errors"] = {}
            fake.items[tok]["holdings"][1]["quantity"] = 10.0 + idx
            fake.apply()

            ok_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
            assert ok_resp.status_code == 200, (err_code, ok_resp.text)
            ok_sync = ok_resp.json()
            _assert_sync_result_shape(ok_sync)
            assert ok_sync["status"] == "ok", err_code
            assert ok_sync["warnings"] == [], err_code
            assert ok_sync["holdings_updated"] == 1, err_code
            assert ok_sync["snapshots_created"] == 1, err_code

            resumed = _get_account(api, acct_id)
            assert set(_holdings_by_id(resumed)) == holding_ids
            resumed_by_sym = {h["asset"]["symbol"]: h for h in resumed["holdings"]}
            assert resumed_by_sym["USD"]["quantity"] == "100"
            assert resumed_by_sym["FBPOS"]["quantity"] == str(10 + idx)
            assert resumed_by_sym["FBPOS"]["as_of"] == ok_sync["synced_at"]
            fund_snaps = _get_snapshots(api, acct_id, fund_holding_id)
            assert len(fund_snaps) == snap_counts_before[fund_holding_id] + 1
            assert fund_snaps[0]["quantity"] == str(10 + idx)


# ---------------------------------------------------------------------------
# 14. Currency loss never downgrades an already-mapped real asset
# ---------------------------------------------------------------------------


def test_sync_lost_currency_keeps_real_asset_with_warning(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="realistic",
        log_filename="plaid-currency-loss.log",
    ) as (_, api, fake):
        seeded = _get_assets_by_symbol(api)
        seeded_usd = seeded["USD"][0]
        seeded_eur = seeded["EUR"][0]

        # --- Balances ---
        bal_tok = "access-sandbox-keep-bal"
        fake.register_item(
            public_token="pub-keep-bal",
            access_token=bal_tok,
            external_item_id="item-keep-bal",
            products=["transactions"],
            available_products=["balance"],
            accounts=[
                _plaid_account(
                    "keep-null",
                    "Keep Checking",
                    current=100.00,
                    iso_currency_code="USD",
                ),
                _plaid_account(
                    "keep-bad",
                    "Keep Euro Card",
                    plaid_type="credit",
                    subtype="credit card",
                    current=40.00,
                    iso_currency_code="EUR",
                ),
            ],
        )
        fake.apply()

        bal_ex = _exchange(api, "pub-keep-bal", initial_sync=True)
        bal_item_id = bal_ex["item"]["id"]
        assert bal_ex["sync"]["status"] == "ok"
        assert bal_ex["sync"]["warnings"] == []
        bal_accts = {
            a["external_account_id"]: a["account_id"]
            for a in bal_ex["item"]["accounts"]
        }
        null_acct1 = _get_account(api, bal_accts["keep-null"])
        bad_acct1 = _get_account(api, bal_accts["keep-bad"])
        assert len(null_acct1["holdings"]) == 1
        assert null_acct1["holdings"][0]["asset"]["id"] == seeded_usd["id"]
        assert null_acct1["holdings"][0]["quantity"] == "100"
        assert len(bad_acct1["holdings"]) == 1
        assert bad_acct1["holdings"][0]["asset"]["id"] == seeded_eur["id"]
        assert bad_acct1["holdings"][0]["quantity"] == "-40"
        null_h_id = null_acct1["holdings"][0]["id"]
        bad_h_id = bad_acct1["holdings"][0]["id"]

        # Balance sync 2: keep-null stops reporting any currency.
        for acct in fake.items[bal_tok]["accounts"]:
            if acct["account_id"] == "keep-null":
                acct["balances"]["iso_currency_code"] = None
                acct["balances"]["unofficial_currency_code"] = None
                acct["balances"]["current"] = 150.00
        fake.apply()

        bal_sync2 = api.post(f"/api/plaid/items/{bal_item_id}/sync", json={}).json()
        _assert_sync_result_shape(bal_sync2)
        assert bal_sync2["status"] == "ok"
        assert len(bal_sync2["warnings"]) >= 1
        null_acct2 = _get_account(api, null_acct1["id"])
        assert len(null_acct2["holdings"]) == 1
        assert null_acct2["holdings"][0]["id"] == null_h_id
        assert null_acct2["holdings"][0]["asset"]["id"] == seeded_usd["id"]
        assert null_acct2["holdings"][0]["asset"]["is_unknown"] is False
        assert null_acct2["holdings"][0]["quantity"] == "150"
        assert len(_get_snapshots(api, null_acct1["id"], null_h_id)) == 2

        # Balance sync 3: keep-null reports USD again, keep-bad switches to an
        # un-normalizable currency code.
        for acct in fake.items[bal_tok]["accounts"]:
            if acct["account_id"] == "keep-null":
                acct["balances"]["iso_currency_code"] = "USD"
            elif acct["account_id"] == "keep-bad":
                acct["balances"]["iso_currency_code"] = None
                acct["balances"]["unofficial_currency_code"] = "BAD CODE"
                acct["balances"]["current"] = 60.00
        fake.apply()

        bal_sync3 = api.post(f"/api/plaid/items/{bal_item_id}/sync", json={}).json()
        _assert_sync_result_shape(bal_sync3)
        assert bal_sync3["status"] == "ok"
        assert len(bal_sync3["warnings"]) >= 1
        bad_acct3 = _get_account(api, bad_acct1["id"])
        assert len(bad_acct3["holdings"]) == 1
        assert bad_acct3["holdings"][0]["id"] == bad_h_id
        assert bad_acct3["holdings"][0]["asset"]["id"] == seeded_eur["id"]
        assert bad_acct3["holdings"][0]["asset"]["is_unknown"] is False
        assert bad_acct3["holdings"][0]["quantity"] == "-60"
        null_acct3 = _get_account(api, null_acct1["id"])
        assert [h["id"] for h in null_acct3["holdings"]] == [null_h_id]
        assert null_acct3["holdings"][0]["asset"]["id"] == seeded_usd["id"]
        assert null_acct3["holdings"][0]["quantity"] == "150"

        # --- Cash securities ---
        sec_tok = "access-sandbox-keep-sec"
        fake.register_item(
            public_token="pub-keep-sec",
            access_token=sec_tok,
            external_item_id="item-keep-sec",
            products=["investments"],
            available_products=["investments"],
            accounts=[
                _plaid_account(
                    "keep-inv",
                    "Keep Brokerage",
                    plaid_type="investment",
                    subtype="brokerage",
                    current=5000.00,
                    iso_currency_code="USD",
                )
            ],
            securities=[
                _plaid_security(
                    "sec-keep-eur",
                    name="Euro Sweep",
                    ticker_symbol=None,
                    plaid_type="cash",
                    is_cash_equivalent=True,
                    iso_currency_code="EUR",
                ),
                _plaid_security(
                    "sec-keep-usd",
                    name="Dollar Sweep",
                    ticker_symbol=None,
                    plaid_type="cash",
                    is_cash_equivalent=True,
                    iso_currency_code="USD",
                ),
            ],
            holdings=[
                _plaid_holding(
                    "keep-inv", "sec-keep-eur", quantity=500.0, iso_currency_code="EUR"
                ),
                _plaid_holding(
                    "keep-inv", "sec-keep-usd", quantity=200.0, iso_currency_code="USD"
                ),
            ],
        )
        fake.apply()

        sec_ex = _exchange(api, "pub-keep-sec", initial_sync=True)
        sec_item_id = sec_ex["item"]["id"]
        assert sec_ex["sync"]["status"] == "ok"
        assert sec_ex["sync"]["warnings"] == []
        inv_id = sec_ex["item"]["accounts"][0]["account_id"]
        inv1 = _get_account(api, inv_id)
        inv1_by_sym = {h["asset"]["symbol"]: h for h in inv1["holdings"]}
        assert set(inv1_by_sym) == {"EUR", "USD"}
        assert inv1_by_sym["EUR"]["asset"]["id"] == seeded_eur["id"]
        assert inv1_by_sym["EUR"]["quantity"] == "500"
        assert inv1_by_sym["USD"]["asset"]["id"] == seeded_usd["id"]
        assert inv1_by_sym["USD"]["quantity"] == "200"
        eur_h_id = inv1_by_sym["EUR"]["id"]
        usd_h_id = inv1_by_sym["USD"]["id"]

        # Securities sync 2: the euro sweep stops reporting any currency.
        for sec in fake.items[sec_tok]["securities"]:
            if sec["security_id"] == "sec-keep-eur":
                sec["iso_currency_code"] = None
                sec["unofficial_currency_code"] = None
        fake.items[sec_tok]["holdings"][0] = _plaid_holding(
            "keep-inv",
            "sec-keep-eur",
            quantity=600.0,
            iso_currency_code=None,
            unofficial_currency_code=None,
        )
        fake.apply()

        sec_sync2 = api.post(f"/api/plaid/items/{sec_item_id}/sync", json={}).json()
        _assert_sync_result_shape(sec_sync2)
        assert sec_sync2["status"] == "ok"
        assert len(sec_sync2["warnings"]) >= 1
        inv2 = _get_account(api, inv_id)
        assert set(_holdings_by_id(inv2)) == {eur_h_id, usd_h_id}
        eur2 = _holdings_by_id(inv2)[eur_h_id]
        assert eur2["asset"]["id"] == seeded_eur["id"]
        assert eur2["asset"]["is_unknown"] is False
        assert eur2["quantity"] == "600"
        assert _holdings_by_id(inv2)[usd_h_id]["quantity"] == "200"

        # Securities sync 3: the euro sweep reports EUR again, the dollar sweep
        # switches to an un-normalizable currency code.
        for sec in fake.items[sec_tok]["securities"]:
            if sec["security_id"] == "sec-keep-eur":
                sec["iso_currency_code"] = "EUR"
            elif sec["security_id"] == "sec-keep-usd":
                sec["iso_currency_code"] = None
                sec["unofficial_currency_code"] = "BAD CODE"
        fake.items[sec_tok]["holdings"] = [
            _plaid_holding(
                "keep-inv", "sec-keep-eur", quantity=600.0, iso_currency_code="EUR"
            ),
            _plaid_holding(
                "keep-inv",
                "sec-keep-usd",
                quantity=250.0,
                iso_currency_code=None,
                unofficial_currency_code="BAD CODE",
            ),
        ]
        fake.apply()

        sec_sync3 = api.post(f"/api/plaid/items/{sec_item_id}/sync", json={}).json()
        _assert_sync_result_shape(sec_sync3)
        assert sec_sync3["status"] == "ok"
        assert len(sec_sync3["warnings"]) >= 1
        inv3 = _get_account(api, inv_id)
        assert set(_holdings_by_id(inv3)) == {eur_h_id, usd_h_id}
        usd3 = _holdings_by_id(inv3)[usd_h_id]
        assert usd3["asset"]["id"] == seeded_usd["id"]
        assert usd3["asset"]["is_unknown"] is False
        assert usd3["quantity"] == "250"
        assert _holdings_by_id(inv3)[eur_h_id]["quantity"] == "600"


# ---------------------------------------------------------------------------
# 15. A Plaid link that moves to another holding closes the old Plaid holding
# ---------------------------------------------------------------------------


def _assert_closed_by_plaid(
    api: httpx.Client,
    account_id: int,
    holding: dict[str, Any],
    *,
    synced_at: str,
    prior_snapshots: int,
) -> None:
    assert holding["source"] == "plaid"
    assert holding["quantity"] == "0"
    assert holding["as_of"] == synced_at
    snaps = _get_snapshots(api, account_id, holding["id"])
    assert len(snaps) == prior_snapshots + 1
    assert snaps[0]["quantity"] == "0"
    assert snaps[0]["source"] == "plaid"
    assert snaps[0]["note"] == "Position closed in Plaid sync"
    assert snaps[0]["as_of"] == synced_at


def test_sync_moved_plaid_link_closes_old_plaid_holding(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="realistic",
        log_filename="plaid-moved-link.log",
    ) as (_, api, fake):
        seeded = _get_assets_by_symbol(api)
        seeded_usd = seeded["USD"][0]
        seeded_eur = seeded["EUR"][0]

        tok = "access-sandbox-move"
        fake.register_item(
            public_token="pub-move",
            access_token=tok,
            external_item_id="item-move",
            products=["transactions", "investments"],
            available_products=["investments", "balance"],
            accounts=[
                # Balance switches from one real currency to another.
                _plaid_account(
                    "mv-real",
                    "Move Real Currency",
                    current=100.00,
                    iso_currency_code="USD",
                ),
                # Unidentified cash security later resolves to an asset already held
                # by another security on the same account.
                _plaid_account(
                    "mv-inv",
                    "Move Brokerage",
                    plaid_type="investment",
                    subtype="brokerage",
                    current=9999.00,
                    iso_currency_code="USD",
                ),
            ],
            securities=[
                _plaid_security(
                    "sec-mv-cur-usd",
                    name="U S Dollar",
                    ticker_symbol="CUR:USD",
                    plaid_type="cash",
                    is_cash_equivalent=True,
                    iso_currency_code="USD",
                ),
                _plaid_security(
                    "sec-mv-sweep",
                    name="Mystery Sweep",
                    ticker_symbol=None,
                    plaid_type="cash",
                    is_cash_equivalent=True,
                    iso_currency_code=None,
                    unofficial_currency_code=None,
                ),
            ],
            holdings=[
                _plaid_holding(
                    "mv-inv", "sec-mv-cur-usd", quantity=100.0, iso_currency_code="USD"
                ),
                _plaid_holding(
                    "mv-inv",
                    "sec-mv-sweep",
                    quantity=50.0,
                    iso_currency_code=None,
                    unofficial_currency_code=None,
                ),
            ],
        )
        fake.apply()

        ex = _exchange(api, "pub-move", initial_sync=True)
        item_id = ex["item"]["id"]
        assert ex["sync"]["status"] == "ok"
        accts = {
            a["external_account_id"]: a["account_id"] for a in ex["item"]["accounts"]
        }

        real1 = _get_account(api, accts["mv-real"])
        assert len(real1["holdings"]) == 1
        old_real = real1["holdings"][0]
        assert old_real["asset"]["id"] == seeded_usd["id"]
        assert old_real["quantity"] == "100"

        inv1 = _get_account(api, accts["mv-inv"])
        assert len(inv1["holdings"]) == 2
        inv_usd = next(h for h in inv1["holdings"] if h["asset"]["symbol"] == "USD")
        old_sweep = next(h for h in inv1["holdings"] if h["asset"]["symbol"] is None)
        assert old_sweep["asset"]["name"] == "Mystery Sweep"
        assert inv_usd["quantity"] == "100"
        assert old_sweep["quantity"] == "50"

        # Sync 2: every link moves to a different holding.
        for acct in fake.items[tok]["accounts"]:
            if acct["account_id"] == "mv-real":
                acct["balances"]["iso_currency_code"] = "EUR"
                acct["balances"]["current"] = 90.00
        for sec in fake.items[tok]["securities"]:
            if sec["security_id"] == "sec-mv-sweep":
                sec["iso_currency_code"] = "USD"
        fake.items[tok]["holdings"][1] = _plaid_holding(
            "mv-inv", "sec-mv-sweep", quantity=50.0, iso_currency_code="USD"
        )
        fake.apply()

        time.sleep(1.1)
        sync2_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync2_resp.status_code == 200, sync2_resp.text
        sync2 = sync2_resp.json()
        _assert_sync_result_shape(sync2)
        assert sync2["status"] == "ok"
        synced_at = sync2["synced_at"]

        # Real -> real: a new EUR Plaid holding, and the old USD holding is closed.
        real2 = _get_account(api, real1["id"])
        assert len(real2["holdings"]) == 2
        real2_by_id = _holdings_by_id(real2)
        _assert_closed_by_plaid(
            api,
            real1["id"],
            real2_by_id[old_real["id"]],
            synced_at=synced_at,
            prior_snapshots=1,
        )
        new_real = next(h for h in real2["holdings"] if h["id"] != old_real["id"])
        assert new_real["asset"]["id"] == seeded_eur["id"]
        assert new_real["source"] == "plaid"
        assert new_real["quantity"] == "90"
        new_real_snaps = _get_snapshots(api, real1["id"], new_real["id"])
        assert [s["quantity"] for s in new_real_snaps] == ["90"]

        # Unidentified cash security -> USD already held: quantities sum, old holding closed.
        inv2 = _get_account(api, inv1["id"])
        assert set(_holdings_by_id(inv2)) == {inv_usd["id"], old_sweep["id"]}
        inv2_by_id = _holdings_by_id(inv2)
        assert inv2_by_id[inv_usd["id"]]["asset"]["id"] == seeded_usd["id"]
        assert inv2_by_id[inv_usd["id"]]["quantity"] == "150"
        _assert_closed_by_plaid(
            api,
            inv1["id"],
            inv2_by_id[old_sweep["id"]],
            synced_at=synced_at,
            prior_snapshots=1,
        )

        # A further unchanged sync does not close anything twice.
        sync3 = api.post(f"/api/plaid/items/{item_id}/sync", json={}).json()
        _assert_sync_result_shape(sync3)
        assert sync3["status"] == "ok"
        assert sync3["holdings_updated"] == 0
        assert sync3["snapshots_created"] == 0
        for account_id, holding_id in (
            (real1["id"], old_real["id"]),
            (inv1["id"], old_sweep["id"]),
        ):
            assert len(_get_snapshots(api, account_id, holding_id)) == 2

        # Back to USD: the closed USD holding is reused, and the EUR one is closed.
        fake.items[tok]["accounts"][0]["balances"]["iso_currency_code"] = "USD"
        fake.items[tok]["accounts"][0]["balances"]["current"] = 80.00
        fake.apply()
        sync4 = api.post(f"/api/plaid/items/{item_id}/sync", json={}).json()
        assert sync4["status"] == "ok"
        real4 = _holdings_by_id(_get_account(api, real1["id"]))
        assert set(real4) == {old_real["id"], new_real["id"]}
        assert real4[old_real["id"]]["quantity"] == "80"
        _assert_closed_by_plaid(
            api,
            real1["id"],
            real4[new_real["id"]],
            synced_at=sync4["synced_at"],
            prior_snapshots=1,
        )


# ---------------------------------------------------------------------------
# 16. Transactions not ready yet: empty first page with an empty next_cursor
# ---------------------------------------------------------------------------


def test_sync_transactions_not_ready_yet_keeps_cursor_and_imports_later(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="realistic",
        log_filename="plaid-tx-not-ready.log",
    ) as (_, api, fake):
        seeded_usd = _get_assets_by_symbol(api)["USD"][0]

        def page(
            added: list[dict[str, Any]], next_cursor: str, has_more: bool = False
        ) -> dict[str, Any]:
            return {
                "added": added,
                "modified": [],
                "removed": [],
                "next_cursor": next_cursor,
                "has_more": has_more,
            }

        def tx_request_cursors() -> list[Any]:
            return [
                r["body"].get("cursor")
                for r in fake.requests()
                if r["path"] == "/transactions/sync"
            ]

        tok = "access-sandbox-not-ready"
        fake.register_item(
            public_token="pub-not-ready",
            access_token=tok,
            external_item_id="item-not-ready",
            products=["transactions"],
            available_products=["balance"],
            accounts=[
                _plaid_account(
                    "nr-chk",
                    "Not Ready Checking",
                    current=500.00,
                    iso_currency_code="USD",
                )
            ],
            sync_pages={"": page([], "")},
        )
        fake.apply()

        # First connect with the default initial sync: Plaid has no transactions yet.
        fake.clear_requests()
        ex_resp = api.post(
            "/api/plaid/items/exchange", json={"public_token": "pub-not-ready"}
        )
        assert ex_resp.status_code == 201, ex_resp.text
        ex = ex_resp.json()
        assert set(ex.keys()) == PLAID_EXCHANGE_KEYS
        _assert_plaid_item_shape(ex["item"])
        assert ex["item"]["status"] == "active"
        assert ex["item"]["error_code"] is None
        sync1 = ex["sync"]
        assert sync1 is not None
        _assert_sync_result_shape(sync1)
        assert sync1["status"] == "ok"
        assert len(sync1["warnings"]) >= 1
        assert sync1["accounts_created"] == 1
        assert sync1["transactions_added"] == 0
        cursors1 = tx_request_cursors()
        assert len(cursors1) == 1
        assert not cursors1[0]

        item_id = ex["item"]["id"]
        item1 = api.get(f"/api/plaid/items/{item_id}").json()
        assert item1["status"] == "active"
        assert item1["last_synced_at"] == sync1["synced_at"]
        acct_id = item1["accounts"][0]["account_id"]
        acct1 = _get_account(api, acct_id)
        assert len(acct1["holdings"]) == 1
        assert acct1["holdings"][0]["asset"]["id"] == seeded_usd["id"]
        assert acct1["holdings"][0]["quantity"] == "500"
        assert len(_get_snapshots(api, acct_id, acct1["holdings"][0]["id"])) == 1
        assert _list_txs(api, account_id=acct_id) == []

        # Sync 2: Plaid now has transactions. No cursor was saved, so the sync
        # starts from the beginning again and imports them.
        fake.items[tok]["sync_pages"] = {
            "": page(
                [
                    _plaid_tx(
                        "tx-nr-1", "nr-chk", amount=12.50, merchant_name="Ready Cafe"
                    ),
                    _plaid_tx(
                        "tx-nr-2", "nr-chk", amount=40.00, merchant_name="Ready Market"
                    ),
                ],
                "cur-ready-1",
            )
        }
        fake.apply()
        fake.clear_requests()

        sync2_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync2_resp.status_code == 200, sync2_resp.text
        sync2 = sync2_resp.json()
        _assert_sync_result_shape(sync2)
        assert sync2["status"] == "ok"
        assert sync2["warnings"] == []
        assert sync2["transactions_added"] == 2
        cursors2 = tx_request_cursors()
        assert len(cursors2) == 1
        assert not cursors2[0]
        assert sorted(t["payee"] for t in _list_txs(api, account_id=acct_id)) == [
            "Ready Cafe",
            "Ready Market",
        ]

        # Sync 3: the same empty answer on an item with a saved cursor is
        # non-fatal and leaves "cur-ready-1" in use.
        fake.items[tok]["sync_pages"]["cur-ready-1"] = page([], "")
        fake.apply()
        fake.clear_requests()

        sync3_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync3_resp.status_code == 200, sync3_resp.text
        sync3 = sync3_resp.json()
        _assert_sync_result_shape(sync3)
        assert sync3["status"] == "ok"
        assert len(sync3["warnings"]) >= 1
        assert sync3["transactions_added"] == 0
        assert tx_request_cursors() == ["cur-ready-1"]
        assert api.get(f"/api/plaid/items/{item_id}").json()["status"] == "active"
        assert len(_list_txs(api, account_id=acct_id)) == 2

        # Sync 4: the next sync still starts from "cur-ready-1" and imports new data.
        fake.items[tok]["sync_pages"]["cur-ready-1"] = page(
            [_plaid_tx("tx-nr-3", "nr-chk", amount=7.25, merchant_name="Later Deli")],
            "cur-ready-2",
        )
        fake.apply()
        fake.clear_requests()

        sync4_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync4_resp.status_code == 200, sync4_resp.text
        sync4 = sync4_resp.json()
        assert sync4["status"] == "ok"
        assert sync4["transactions_added"] == 1
        assert tx_request_cursors() == ["cur-ready-1"]
        later = [
            t for t in _list_txs(api, account_id=acct_id) if t["payee"] == "Later Deli"
        ]
        assert len(later) == 1
        assert later[0]["amount"] == "-7.25"
        assert len(_list_txs(api, account_id=acct_id)) == 3

        # Sync 5: an empty next_cursor with has_more=true is malformed -> 502,
        # nothing from that page is imported and the cursor does not move.
        fake.items[tok]["sync_pages"]["cur-ready-2"] = page(
            [
                _plaid_tx(
                    "tx-nr-4", "nr-chk", amount=3.00, merchant_name="Malformed Page"
                )
            ],
            "",
            has_more=True,
        )
        fake.apply()
        fake.clear_requests()

        sync5_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync5_resp.status_code == 502, sync5_resp.text
        assert tx_request_cursors()[0] == "cur-ready-2"
        assert all(
            t["payee"] != "Malformed Page" for t in _list_txs(api, account_id=acct_id)
        )

        # Once Plaid answers correctly, the sync resumes from "cur-ready-2".
        fake.items[tok]["sync_pages"]["cur-ready-2"] = page(
            [
                _plaid_tx(
                    "tx-nr-4", "nr-chk", amount=3.00, merchant_name="Malformed Page"
                )
            ],
            "cur-ready-3",
        )
        fake.apply()
        fake.clear_requests()

        sync6_resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert sync6_resp.status_code == 200, sync6_resp.text
        assert sync6_resp.json()["transactions_added"] == 1
        assert tx_request_cursors() == ["cur-ready-2"]
        assert len(_list_txs(api, account_id=acct_id)) == 4


# ---------------------------------------------------------------------------
# 17. Revision of 2026-12-24: tests that share one running stack
# ---------------------------------------------------------------------------

# Long enough to disconnect while Plaid "thinks", even on a busy machine.
OVERLAP_DELAY = 1.5

PlaidEnv = tuple[httpx.Client, PlaidFakeController]


@pytest.fixture(scope="module")
def revision_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[PlaidEnv]:
    with _plaid_env(
        tmp_path_factory,
        seed_profile="realistic",
        log_filename="plaid-revision.log",
    ) as (_, api, fake):
        yield api, fake


@pytest.fixture
def shared_plaid(revision_stack: PlaidEnv) -> Iterator[PlaidEnv]:
    """The shared stack, with no connected item left over from another test."""
    api, fake = revision_stack
    fake.reset()
    yield api, fake
    fake.reset()
    for item in api.get("/api/plaid/items").json():
        resp = api.post(
            f"/api/plaid/items/{item['id']}/disconnect", json={"force": True}
        )
        assert resp.status_code == 200, resp.text


def _wait_for_request(
    fake: PlaidFakeController, path: str, access_token: str, timeout: float = 10.0
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path in _paths_for(fake, access_token):
            return
        time.sleep(0.02)
    raise AssertionError(f"Plaid was never asked for {path} with {access_token}")


def _paths_for(fake: PlaidFakeController, access_token: str) -> list[str]:
    return [
        r["path"]
        for r in fake.requests()
        if r["body"].get("access_token") == access_token
    ]


def _disconnect(api: httpx.Client, item_id: int, **body: Any) -> dict[str, Any]:
    resp = api.post(f"/api/plaid/items/{item_id}/disconnect", json=body)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "disconnected"
    return resp.json()


def _get_item(api: httpx.Client, item_id: int) -> dict[str, Any]:
    resp = api.get(f"/api/plaid/items/{item_id}")
    assert resp.status_code == 200, resp.text
    _assert_plaid_item_shape(resp.json())
    return resp.json()


def _sync_ok(api: httpx.Client, item_id: int) -> dict[str, Any]:
    resp = api.post(f"/api/plaid/items/{item_id}/sync", json={})
    assert resp.status_code == 200, resp.text
    _assert_sync_result_shape(resp.json())
    assert resp.json()["status"] == "ok"
    return resp.json()


def _account_ids(item: dict[str, Any]) -> dict[str, int]:
    return {a["external_account_id"]: a["account_id"] for a in item["accounts"]}


def _get_tx(api: httpx.Client, transaction_id: int) -> dict[str, Any]:
    resp = api.get(f"/api/transactions/{transaction_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _tx_page(cursor: str, **events: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "added": [],
        "modified": [],
        "removed": [],
        "next_cursor": cursor,
        "has_more": False,
        **events,
    }


def _register_bank(
    fake: PlaidFakeController, name: str, **state: Any
) -> tuple[str, str]:
    """One checking account with one transaction. Returns (public, access) tokens."""
    public_token, access_token = f"pub-{name}", f"access-sandbox-{name}"
    fake.register_item(
        public_token=public_token,
        access_token=access_token,
        external_item_id=f"item-{name}",
        accounts=[_plaid_account(f"{name}-chk", f"{name} Checking", current=100.0)],
        transactions=[_plaid_tx(f"{name}-tx", f"{name}-chk")],
        **state,
    )
    return public_token, access_token


# --- A disconnect always wins ----------------------------------------------


def test_disconnect_while_a_sync_waits_on_plaid_wins(shared_plaid: PlaidEnv) -> None:
    api, fake = shared_plaid
    pub_ok, tok_ok = _register_bank(
        fake,
        "race-ok",
        # The token keeps working at Plaid, so this sync gets a successful answer.
        endpoint_errors={"/item/remove": _plaid_error("INTERNAL", status=500)},
    )
    pub_err, tok_err = _register_bank(
        fake,
        "race-err",
        endpoint_errors={"/accounts/get": _plaid_error("ITEM_LOGIN_REQUIRED")},
    )
    pub_other, _ = _register_bank(fake, "race-other")
    fake.items[tok_ok]["endpoint_delays"] = {"/transactions/sync": OVERLAP_DELAY}
    fake.items[tok_err]["endpoint_delays"] = {"/accounts/get": OVERLAP_DELAY}
    fake.apply()
    ok_id, err_id, other_id = (
        _exchange(api, pub, initial_sync=False)["item"]["id"]
        for pub in (pub_ok, pub_err, pub_other)
    )

    with ThreadPoolExecutor() as pool:
        syncs = [
            pool.submit(api.post, f"/api/plaid/items/{item_id}/sync", json={})
            for item_id in (ok_id, err_id)
        ]
        _wait_for_request(fake, "/transactions/sync", tok_ok)
        _wait_for_request(fake, "/accounts/get", tok_err)
        disconnected = [
            _disconnect(api, item_id, force=True) for item_id in (ok_id, err_id)
        ]
        assert not any(sync.done() for sync in syncs), "A sync ended before its overlap"
        head = _head_commit_id(api)
        assert [sync.result().status_code for sync in syncs] == [409, 409]

    assert _head_commit_id(api) == head
    assert [_get_item(api, item_id) for item_id in (ok_id, err_id)] == disconnected
    for item in disconnected:
        assert item["accounts"] == []
        assert item["last_synced_at"] is None
        assert item["last_sync_error_at"] is None

    batch = api.post("/api/plaid/sync", json={})
    assert batch.status_code == 200, batch.text
    _assert_batch_sync_shape(batch.json())
    assert [(r["item_id"], r["status"]) for r in batch.json()["results"]] == [
        (other_id, "ok")
    ]


def test_disconnect_during_exchange_and_complete_update_wins(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    fake.register_institution("ins_race", "Race Bank")
    pub_new, tok_new = _register_bank(fake, "race-new", institution_id="ins_race")
    pub_upd, tok_upd = _register_bank(fake, "race-upd")
    fake.items[tok_new]["endpoint_delays"] = {"/item/get": OVERLAP_DELAY}
    fake.items[tok_upd]["endpoint_delays"] = {"/accounts/get": OVERLAP_DELAY}
    fake.apply()
    upd_id = _exchange(api, pub_upd, initial_sync=False)["item"]["id"]

    with ThreadPoolExecutor() as pool:
        exchange = pool.submit(
            api.post, "/api/plaid/items/exchange", json={"public_token": pub_new}
        )
        update = pool.submit(
            api.post, f"/api/plaid/items/{upd_id}/complete-update", json={}
        )
        _wait_for_request(fake, "/item/get", tok_new)
        _wait_for_request(fake, "/accounts/get", tok_upd)
        items = {i["external_item_id"]: i for i in api.get("/api/plaid/items").json()}
        assert "item-race-new" in items, "The item was not saved before /item/get"
        disconnected = [
            _disconnect(api, item_id)
            for item_id in (items["item-race-new"]["id"], upd_id)
        ]
        assert not (exchange.done() or update.done()), "A call ended before its overlap"
        head = _head_commit_id(api)
        responses = [exchange.result(), update.result()]

    assert [r.status_code for r in responses] == [201, 200]
    assert _head_commit_id(api) == head
    for resp, item in zip(responses, disconnected, strict=True):
        _assert_sync_result_shape(resp.json()["sync"])
        assert resp.json()["sync"]["status"] == "skipped"
        assert resp.json()["item"] == item
        assert _get_item(api, item["id"]) == item
        assert item["accounts"] == []


def test_batch_omits_items_disconnected_after_it_started(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    tokens = [_register_bank(fake, f"batch-{n}") for n in ("first", "second", "third")]
    first_tok, second_tok = tokens[0][1], tokens[1][1]
    fake.items[first_tok]["endpoint_delays"] = {"/accounts/get": OVERLAP_DELAY}
    fake.apply()
    first_id, second_id, third_id = (
        _exchange(api, pub, initial_sync=False)["item"]["id"] for pub, _ in tokens
    )

    with ThreadPoolExecutor() as pool:
        batch = pool.submit(api.post, "/api/plaid/sync", json={})
        _wait_for_request(fake, "/accounts/get", first_tok)
        for item_id in (first_id, second_id):
            _disconnect(api, item_id)
        assert not batch.done(), "The batch ended before its overlap"
        head = _head_commit_id(api)
        resp = batch.result()

    assert resp.status_code == 200, resp.text
    _assert_batch_sync_shape(resp.json())
    assert [(r["item_id"], r["status"]) for r in resp.json()["results"]] == [
        (third_id, "ok")
    ]
    assert resp.json()["skipped_count"] == 0
    assert "/accounts/get" not in _paths_for(fake, second_tok)
    _assert_new_commit(api, head, expected_actor="plaid_sync")
    for item_id in (first_id, second_id):
        assert _get_item(api, item_id)["status"] == "disconnected"
        assert _get_item(api, item_id)["accounts"] == []


# --- Adding a bank again after a disconnect --------------------------------


def test_bank_added_again_with_the_same_ids_leaves_the_old_copy_alone(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid

    def tx(name: str, amount: float) -> dict[str, Any]:
        return _plaid_tx(
            f"again-{name}", "again-chk", amount=amount, merchant_name=f"Again {name}"
        )

    def register(connection: str, balance: float) -> str:
        """The same bank, account and transaction IDs under a new item and token."""
        access_token = f"access-sandbox-again-{connection}"
        fake.register_item(
            public_token=f"pub-again-{connection}",
            access_token=access_token,
            external_item_id=f"item-again-{connection}",
            accounts=[_plaid_account("again-chk", "Again Checking", current=balance)],
            sync_pages={
                "": _tx_page(
                    "again-1",
                    added=[tx("edited", 10.0), tx("kept", 20.0), tx("gone", 30.0)],
                )
            },
        )
        fake.apply()
        return access_token

    def copy_of(account_id: int) -> tuple[Any, ...]:
        """Everything the app holds for one account."""
        account = _get_account(api, account_id)
        return (
            account,
            [_get_snapshots(api, account_id, h["id"]) for h in account["holdings"]],
            _list_txs(api, account_id=account_id, include_deleted="true"),
        )

    def amounts(account_id: int) -> dict[str, str]:
        return {t["payee"]: t["amount"] for t in _list_txs(api, account_id=account_id)}

    register("old", 100.0)
    old_item = _exchange(api, "pub-again-old")["item"]
    old_account_id = _account_ids(old_item)["again-chk"]
    edited_id = next(
        t["id"]
        for t in _list_txs(api, account_id=old_account_id)
        if t["payee"] == "Again edited"
    )
    edit = api.patch(
        f"/api/transactions/{edited_id}",
        json={"payee": "My payee", "amount": "-11", "note": "My note"},
    )
    assert edit.status_code == 200, edit.text
    old_item = _disconnect(api, old_item["id"])
    old_copy = copy_of(old_account_id)
    assert amounts(old_account_id) == {
        "My payee": "-11",
        "Again kept": "-20",
        "Again gone": "-30",
    }

    new_token = register("new", 150.0)
    result = _exchange(api, "pub-again-new")
    assert result["sync"]["status"] == "ok", result["sync"]
    assert result["sync"]["accounts_created"] == 1
    assert result["sync"]["transactions_added"] == 3
    new_id = result["item"]["id"]
    new_account_id = _account_ids(result["item"])["again-chk"]
    assert new_id != old_item["id"]
    assert new_account_id != old_account_id
    new_account = _get_account(api, new_account_id)
    assert [h["quantity"] for h in new_account["holdings"]] == ["150"]
    assert amounts(new_account_id) == {
        "Again edited": "-10",
        "Again kept": "-20",
        "Again gone": "-30",
    }
    assert copy_of(old_account_id) == old_copy
    assert _get_item(api, old_item["id"]) == old_item

    # Later events for those same IDs reach the new copies only.
    fake.items[new_token]["accounts"][0]["balances"]["current"] = 175.0
    fake.items[new_token]["sync_pages"]["again-1"] = _tx_page(
        "again-2",
        modified=[tx("edited", 12.0)],
        removed=[{"transaction_id": "again-gone", "account_id": "again-chk"}],
    )
    fake.apply()
    sync = _sync_ok(api, new_id)
    assert sync["warnings"] == []
    assert sync["transactions_modified"] == 1
    assert sync["transactions_removed"] == 1
    new_account = _get_account(api, new_account_id)
    assert [h["quantity"] for h in new_account["holdings"]] == ["175"]
    assert amounts(new_account_id) == {"Again edited": "-12", "Again kept": "-20"}
    assert copy_of(old_account_id) == old_copy
    assert _get_item(api, old_item["id"]) == old_item


# --- The access token is saved before anything else can go wrong -----------


def test_exchange_saves_the_item_before_a_slow_failing_metadata_call(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    public_token, access_token = _register_bank(
        fake,
        "slow-meta",
        endpoint_errors={"/item/get": _plaid_error("INTERNAL", status=500)},
    )
    fake.items[access_token]["endpoint_delays"] = {"/item/get": OVERLAP_DELAY}
    fake.apply()

    with ThreadPoolExecutor() as pool:
        exchange = pool.submit(
            _exchange,
            api,
            public_token,
            initial_sync=False,
            institution_name="Slow Bank",
        )
        _wait_for_request(fake, "/item/get", access_token)
        listed = api.get("/api/plaid/items").json()
        assert not exchange.done(), "The exchange ended before its overlap"
        item_id = exchange.result()["item"]["id"]

    assert [(i["id"], i["institution_name"], i["status"]) for i in listed] == [
        (item_id, "Slow Bank", "active")
    ]
    assert _sync_ok(api, item_id)["transactions_added"] == 1


def test_batch_with_an_unreadable_token_still_syncs_the_other_bank(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    shared_dir = tmp_path_factory.mktemp("plaid_changed_key")
    with _plaid_env(
        tmp_path_factory, log_filename="plaid-key-before.log", workdir=shared_dir
    ) as (_, api, fake):
        public_token, _tok = _register_bank(fake, "old-key")
        fake.apply()
        old_id = _exchange(api, public_token, initial_sync=False)["item"]["id"]

    # The next stack writes a new encryption key, so the first token is unreadable.
    (shared_dir / "fernet.key").unlink()
    with _plaid_env(
        tmp_path_factory, log_filename="plaid-key-after.log", workdir=shared_dir
    ) as (_, api, fake):
        fake.reset()
        public_token, _tok = _register_bank(fake, "new-key")
        fake.apply()
        new_id = _exchange(api, public_token, initial_sync=False)["item"]["id"]
        old_item = _get_item(api, old_id)
        head = _head_commit_id(api)

        resp = api.post("/api/plaid/sync", json={})
        assert resp.status_code == 200, resp.text
        _assert_batch_sync_shape(resp.json())
        assert [
            (r["item_id"], r["status"], r["error_code"]) for r in resp.json()["results"]
        ] == [(old_id, "error", "TOKEN_UNREADABLE"), (new_id, "ok", None)]
        assert resp.json()["failed_count"] == 1
        assert _get_item(api, old_id) == old_item
        _assert_new_commit(api, head, expected_actor="plaid_sync")


# --- Products and link tokens: what Plaid bills for ------------------------


def test_sync_only_calls_products_the_item_has(shared_plaid: PlaidEnv) -> None:
    api, fake = shared_plaid

    def register(name: str, products: list[str]) -> tuple[str, str]:
        """Every item could return positions and a transaction, if it were asked."""
        public_token, access_token = f"pub-{name}", f"access-sandbox-{name}"
        fake.register_item(
            public_token=public_token,
            access_token=access_token,
            external_item_id=f"item-{name}",
            products=products,
            accounts=[
                _plaid_account(f"{name}-chk", f"{name} Checking", current=100.0),
                _plaid_account(
                    f"{name}-inv",
                    f"{name} Brokerage",
                    plaid_type="investment",
                    subtype="brokerage",
                    current=5000.0,
                ),
            ],
            securities=[_plaid_security(f"{name}-sec", ticker_symbol="PRDX")],
            holdings=[_plaid_holding(f"{name}-inv", f"{name}-sec", quantity=8.0)],
            transactions=[_plaid_tx(f"{name}-tx", f"{name}-chk")],
        )
        return public_token, access_token

    def positions(account_id: int) -> list[tuple[str | None, str]]:
        holdings = _get_account(api, account_id)["holdings"]
        return [(h["asset"]["symbol"], h["quantity"]) for h in holdings]

    tx_only = register("only-tx", ["transactions"])
    inv_only = register("only-inv", ["investments"])
    # Billed and added products both count.
    split = register("split-products", ["investments"])
    fake.items[split[1]]["item"]["billed_products"] = ["transactions"]
    fake.apply()

    synced = {}
    for name, (public_token, access_token), called, expected, added in (
        ("only-tx", tx_only, {"/transactions/sync"}, ("USD", "5000"), 1),
        ("only-inv", inv_only, {"/investments/holdings/get"}, ("PRDX", "8"), 0),
        (
            "split-products",
            split,
            {"/transactions/sync", "/investments/holdings/get"},
            ("PRDX", "8"),
            1,
        ),
    ):
        result = _exchange(api, public_token)
        assert result["sync"]["status"] == "ok", name
        assert result["sync"]["warnings"] == [], name
        assert result["sync"]["transactions_added"] == added, name
        product_calls = {"/transactions/sync", "/investments/holdings/get"}
        assert product_calls & set(_paths_for(fake, access_token)) == called, name
        accounts = _account_ids(result["item"])
        assert positions(accounts[f"{name}-chk"]) == [("USD", "100")], name
        assert positions(accounts[f"{name}-inv"]) == [expected], name
        synced[name] = result["item"]

    # An item that loses Investments keeps its positions, without its balance on top.
    inv_state = fake.items[inv_only[1]]
    inv_state["item"]["products"] = inv_state["item"]["billed_products"] = []
    inv_state["accounts"][0]["balances"]["current"] = 120.0
    inv_state["accounts"][1]["balances"]["current"] = 6000.0
    fake.apply()
    fake.clear_requests()
    assert _sync_ok(api, synced["only-inv"]["id"])["warnings"] == []
    assert _paths_for(fake, inv_only[1]) == ["/accounts/get"]
    accounts = _account_ids(synced["only-inv"])
    assert positions(accounts["only-inv-chk"]) == [("USD", "120")]
    assert positions(accounts["only-inv-inv"]) == [("PRDX", "8")]


@pytest.mark.parametrize(
    "error_code", ["ADDITIONAL_CONSENT_REQUIRED", "INVALID_PRODUCT"]
)
@pytest.mark.parametrize("path", ["/investments/holdings/get", "/transactions/sync"])
def test_refused_product_warns_and_imports_the_rest(
    shared_plaid: PlaidEnv, path: str, error_code: str
) -> None:
    api, fake = shared_plaid
    name = f"refused-{path.split('/')[1]}-{error_code}"
    fake.register_item(
        public_token=f"pub-{name}",
        access_token=f"access-sandbox-{name}",
        external_item_id=f"item-{name}",
        products=["transactions", "investments"],
        accounts=[
            _plaid_account(
                f"{name}-inv",
                "Refused Brokerage",
                plaid_type="investment",
                subtype="brokerage",
                current=5000.0,
            )
        ],
        securities=[_plaid_security(f"{name}-sec", ticker_symbol="RFSD")],
        holdings=[_plaid_holding(f"{name}-inv", f"{name}-sec", quantity=8.0)],
        transactions=[_plaid_tx(f"{name}-tx", f"{name}-inv")],
        endpoint_errors={path: _plaid_error(error_code)},
    )
    fake.apply()

    result = _exchange(api, f"pub-{name}")
    assert result["item"]["status"] == "active"
    assert result["sync"]["status"] == "ok"
    assert len(result["sync"]["warnings"]) >= 1
    holdings_refused = path == "/investments/holdings/get"
    assert result["sync"]["transactions_added"] == (1 if holdings_refused else 0)
    account = _get_account(api, result["item"]["accounts"][0]["account_id"])
    assert [(h["asset"]["symbol"], h["quantity"]) for h in account["holdings"]] == [
        ("USD", "5000") if holdings_refused else ("RFSD", "8")
    ]


def test_link_tokens_ask_for_two_years_of_transactions(shared_plaid: PlaidEnv) -> None:
    api, fake = shared_plaid
    public_token, _ = _register_bank(fake, "history")
    fake.apply()
    item_id = _exchange(api, public_token, initial_sync=False)["item"]["id"]
    two_years = {"days_requested": 730}
    for body, expected in (
        ({}, two_years),
        (
            {"products": ["investments"], "optional_products": ["transactions"]},
            two_years,
        ),
        ({"products": ["investments"]}, None),
        ({"item_id": item_id}, None),
    ):
        fake.clear_requests()
        resp = api.post("/api/plaid/link-tokens", json=body)
        assert resp.status_code == 200, resp.text
        assert fake.requests()[0]["body"].get("transactions") == expected, body


# --- User edits survive later events ---------------------------------------


def test_modified_events_keep_amounts_and_dates_the_user_edited(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    access_token = "access-sandbox-edits"

    def tx(name: str, amount: float, day: int = 1, **kwargs: Any) -> dict[str, Any]:
        account = "edits-sav" if name == "pair-in" else "edits-chk"
        kwargs.setdefault("merchant_name", f"Edits {name}")
        date = f"2026-12-{day:02}"
        return _plaid_tx(
            f"edits-{name}", account, amount=amount, tx_date=date, **kwargs
        )

    fake.register_item(
        public_token="pub-edits",
        access_token=access_token,
        external_item_id="item-edits",
        accounts=[
            _plaid_account("edits-chk", "Edits Checking"),
            _plaid_account("edits-sav", "Edits Savings"),
        ],
        sync_pages={
            "": _tx_page(
                "edits-1",
                added=[
                    tx("amount", 50.0),
                    tx("date", 30.0),
                    tx("quiet", 20.0),
                    tx("reconciled", 60.0),
                    tx("split", 100.0),
                    tx("pair-out", 200.0),
                    tx("pair-in", -200.0),
                ],
            ),
            # Leaves the amount and date as Plaid last sent them.
            "edits-1": _tx_page(
                "edits-2", modified=[tx("quiet", 20.0, merchant_name="Quiet Renamed")]
            ),
            # Changes a field the user edited, or one that is kept, in five of them.
            "edits-2": _tx_page(
                "edits-3",
                modified=[
                    tx("amount", 55.0, 3),
                    tx("date", 33.0, 4),
                    tx("reconciled", 70.0),
                    tx("split", 100.0, 5),
                    tx("pair-out", 200.0, 6),
                ],
            ),
            # Repeats those values, next to changes in fields the user left alone.
            "edits-3": _tx_page(
                "edits-4",
                modified=[
                    tx("amount", 55.0, 7),
                    tx("date", 34.0, 4),
                    tx("reconciled", 70.0, merchant_name="Reconciled Renamed"),
                ],
            ),
        },
    )
    fake.apply()
    item_id = _exchange(api, "pub-edits")["item"]["id"]
    ids = {
        t["payee"].removeprefix("Edits "): t["id"]
        for t in _list_txs(api)
        if (t["payee"] or "").startswith("Edits ")
    }

    def edit(name: str, **changes: Any) -> None:
        resp = api.patch(f"/api/transactions/{ids[name]}", json=changes)
        assert resp.status_code == 200, resp.text

    def state(name: str) -> tuple[str, str, str]:
        row = _get_tx(api, ids[name])
        return row["amount"], row["date"], row["payee"]

    edit("amount", amount="-45")
    edit("date", date="2026-11-28")
    edit("quiet", amount="-21", date="2026-11-29")
    edit("reconciled", status="reconciled")
    split = api.put(
        f"/api/transactions/{ids['split']}/splits",
        json={"splits": [{"amount": "-60"}, {"amount": "-40"}]},
    )
    assert split.status_code == 200, split.text
    edit("split", date="2026-11-27")
    edit("pair-out", date="2026-11-26")
    link = api.post(
        f"/api/transactions/{ids['pair-out']}/transfer-link",
        json={"counterpart_transaction_id": ids["pair-in"]},
    )
    assert link.status_code == 200, link.text

    assert _sync_ok(api, item_id)["warnings"] == []
    assert state("quiet") == ("-21", "2026-11-29", "Quiet Renamed")

    assert len(_sync_ok(api, item_id)["warnings"]) == 5
    assert state("amount") == ("-45", "2026-12-03", "Edits amount")
    assert state("date") == ("-33", "2026-11-28", "Edits date")
    assert state("reconciled") == ("-60", "2026-12-01", "Edits reconciled")
    assert state("split") == ("-100", "2026-11-27", "Edits split")
    children = _get_tx(api, ids["split"])["splits"]
    assert [c["date"] for c in children] == ["2026-11-27"] * 2
    assert state("pair-out") == ("-200", "2026-11-26", "Edits pair-out")

    # A kept value counts as the user's, even once nothing else protects it.
    edit("reconciled", status="cleared")
    assert _sync_ok(api, item_id)["warnings"] == []
    assert state("amount") == ("-45", "2026-12-07", "Edits amount")
    assert state("date") == ("-34", "2026-11-28", "Edits date")
    assert state("reconciled") == ("-60", "2026-12-01", "Reconciled Renamed")


# --- Securities and unidentified holdings ----------------------------------


def test_securities_without_a_ticker_or_currency_stay_separate(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    assets = _get_assets_by_symbol(api)
    usd, eur = assets["USD"][0], assets["EUR"][0]

    def sweep(security_id: str, currency: str | None = None) -> dict[str, Any]:
        return _plaid_security(
            security_id,
            name="Cash Sweep",
            plaid_type="cash",
            is_cash_equivalent=True,
            iso_currency_code=currency,
        )

    def held(
        account_id: str, security_id: str, quantity: float, **kwargs: Any
    ) -> dict[str, Any]:
        return _plaid_holding(account_id, security_id, quantity=quantity, **kwargs)

    access_token = "access-sandbox-secs"
    known_holdings = [
        held(
            "secs-1",
            "secs-fund",
            400.0,
            institution_price=25.30,
            institution_price_as_of="2026-12-15",
        ),
        held("secs-1", "secs-mm", 7.0),
        held("secs-1", "secs-chf", 9.0, iso_currency_code="CHF"),
    ]
    fake.register_item(
        public_token="pub-secs",
        access_token=access_token,
        external_item_id="item-secs",
        products=["investments"],
        accounts=[
            _plaid_account(
                account_id,
                f"Securities {account_id}",
                plaid_type="investment",
                subtype="brokerage",
            )
            for account_id in ("secs-1", "secs-2")
        ],
        securities=[
            _plaid_security(
                "secs-fund",
                name="Stable Value Fund",
                plaid_type="mutual fund",
                is_cash_equivalent=True,
            ),
            _plaid_security(
                "secs-mm",
                name="Money Market Fund",
                ticker_symbol="SWVXX",
                plaid_type="cash",
                is_cash_equivalent=True,
            ),
            _plaid_security(
                "secs-chf",
                name="Swiss Cash Position",
                ticker_symbol="CUR:CHF",
                plaid_type="cash",
                iso_currency_code="CHF",
            ),
            sweep("secs-a"),
            sweep("secs-b"),
        ],
        holdings=[
            *known_holdings,
            held("secs-1", "secs-a", 30.0, iso_currency_code=None),
            held("secs-1", "secs-b", 70.0, iso_currency_code=None),
            held("secs-2", "secs-a", 5.0, iso_currency_code=None),
        ],
    )
    fake.apply()
    result = _exchange(api, "pub-secs")
    assert result["sync"]["status"] == "ok"
    assert len(result["sync"]["warnings"]) >= 1
    item_id = result["item"]["id"]
    account_ids = _account_ids(result["item"])

    account = _get_account(api, account_ids["secs-1"])
    by_quantity = {h["quantity"]: h for h in account["holdings"]}
    assert {
        quantity: (h["asset"]["name"], h["asset"]["symbol"])
        for quantity, h in by_quantity.items()
    } == {
        "400": ("Stable Value Fund", None),
        "7": ("Money Market Fund", "SWVXX"),
        "9": ("CHF", "CHF"),
        "30": ("Cash Sweep", None),
        "70": ("Cash Sweep", None),
    }
    assert not any(h["asset"]["is_unknown"] for h in account["holdings"])
    sweep_a, sweep_b = by_quantity["30"], by_quantity["70"]
    assert sweep_a["asset"]["id"] != sweep_b["asset"]["id"]

    fund_id = by_quantity["400"]["asset"]["id"]
    fund_rates = api.get(f"/api/assets/{fund_id}/rates").json()
    assert [r["quote_asset_id"] for r in fund_rates] == [usd["id"]]
    assert 400 * Decimal(fund_rates[0]["rate"]) == 10120

    # Setting one position leaves the other one, and the other account, alone.
    other_account = _get_account(api, account_ids["secs-2"])
    resp = api.patch(
        f"/api/accounts/{account['id']}/holdings/{sweep_a['id']}",
        json={"asset_id": usd["id"]},
    )
    assert resp.status_code == 200, resp.text
    after = _holdings_by_id(_get_account(api, account["id"]))
    assert after.pop(sweep_a["id"])["asset"]["id"] == usd["id"]
    assert after == {
        h["id"]: h for h in account["holdings"] if h["id"] != sweep_a["id"]
    }
    assert _get_account(api, account_ids["secs-2"]) == other_account

    # Later syncs keep the user's choice, and identify the other one in place.
    fake.items[access_token]["securities"][-1] = sweep("secs-b", "EUR")
    fake.items[access_token]["holdings"] = [
        *known_holdings,
        held("secs-1", "secs-a", 35.0, iso_currency_code=None),
        held("secs-1", "secs-b", 75.0, iso_currency_code="EUR"),
        held("secs-2", "secs-a", 5.0, iso_currency_code=None),
    ]
    fake.apply()
    _sync_ok(api, item_id)
    synced = _holdings_by_id(_get_account(api, account["id"]))
    assert len(synced) == 5
    for holding, asset, quantity in ((sweep_a, usd, "35"), (sweep_b, eur, "75")):
        assert synced[holding["id"]]["asset"]["id"] == asset["id"]
        assert synced[holding["id"]]["quantity"] == quantity
    assert (
        _get_account(api, account_ids["secs-2"])["holdings"]
        == other_account["holdings"]
    )


def test_unknown_balance_and_its_earlier_transactions_change_together(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    assets = _get_assets_by_symbol(api)
    usd, eur = assets["USD"][0], assets["EUR"][0]
    created = api.post("/api/assets", json={"name": "Canadian Dollar", "symbol": "CAD"})
    assert created.status_code == 201, created.text
    cad = created.json()

    def tx(
        name: str, amount: float, account: str = "follow-1", iso: str | None = None
    ) -> dict[str, Any]:
        return _plaid_tx(
            f"follow-{name}",
            account,
            amount=amount,
            merchant_name=f"Follow {name}",
            iso_currency_code=iso,
        )

    access_token = "access-sandbox-follow"
    fake.register_item(
        public_token="pub-follow",
        access_token=access_token,
        external_item_id="item-follow",
        accounts=[
            _plaid_account(account_id, f"Follow {account_id}", iso_currency_code=None)
            for account_id in ("follow-1", "follow-2")
        ],
        transactions=[
            tx("plain", 10.0),
            tx("custom", 11.0),
            tx("dated-eur", 12.0, iso="EUR"),
            # An unusable code is not a missing one: this keeps its own asset.
            tx("unusable-code", 17.0, iso="BAD CODE"),
            tx("reconciled", 13.0),
            tx("split", 14.0),
            tx("paired", 15.0),
            tx("paired-split", 16.0),
            tx("other-plain", 20.0, "follow-2"),
            tx("other-reconciled", 21.0, "follow-2"),
            tx("other-paired", -15.0, "follow-2"),
            tx("other-child-pair", -9.0, "follow-2"),
        ],
    )
    fake.apply()
    item = _exchange(api, "pub-follow")["item"]
    account_ids = _account_ids(item)
    unknown_id = _get_unknown_asset(api)["id"]
    ids = {
        t["payee"].removeprefix("Follow "): t["id"]
        for t in _list_txs(api)
        if (t["payee"] or "").startswith("Follow ")
    }

    def ok(resp: httpx.Response) -> dict[str, Any]:
        assert resp.status_code == 200, resp.text
        return resp.json()

    def link(transaction_id: int, counterpart_id: int) -> None:
        ok(
            api.post(
                f"/api/transactions/{transaction_id}/transfer-link",
                json={"counterpart_transaction_id": counterpart_id},
            )
        )

    ok(api.patch(f"/api/transactions/{ids['custom']}", json={"asset_id": usd["id"]}))
    for name in ("reconciled", "other-reconciled"):
        ok(api.patch(f"/api/transactions/{ids[name]}", json={"status": "reconciled"}))
    for name, amounts in (("split", ("-6", "-8")), ("paired-split", ("-7", "-9"))):
        children = ok(
            api.put(
                f"/api/transactions/{ids[name]}/splits",
                json={
                    "splits": [
                        {"amount": amounts[0]},
                        {"amount": amounts[1], "is_transfer": name == "paired-split"},
                    ]
                },
            )
        )["splits"]
        ids[f"{name}-child-1"], ids[f"{name}-child-2"] = (c["id"] for c in children)
    link(ids["paired"], ids["other-paired"])
    link(ids["paired-split-child-2"], ids["other-child-pair"])

    def asset_ids() -> dict[str, int]:
        return {name: _get_tx(api, tx_id)["asset_id"] for name, tx_id in ids.items()}

    followers = (
        "plain",
        "reconciled",
        "split",
        "split-child-1",
        "split-child-2",
    )
    expected = dict.fromkeys(ids, unknown_id)
    expected |= {"custom": usd["id"], "dated-eur": eur["id"]}
    assert asset_ids() == expected

    # The user's choice, and then the correction of a wrong choice.
    first = _get_account(api, account_ids["follow-1"])["holdings"][0]
    second_account = _get_account(api, account_ids["follow-2"])
    for asset in (eur, cad):
        head = _head_commit_id(api)
        ok(
            api.patch(
                f"/api/accounts/{account_ids['follow-1']}/holdings/{first['id']}",
                json={"asset_id": asset["id"]},
            )
        )
        _assert_new_commit(api, head, expected_actor="user")
        expected |= dict.fromkeys(followers, asset["id"])
        assert asset_ids() == expected
        assert _get_account(api, account_ids["follow-2"]) == second_account

    # Plaid now sends a currency for the second account: the same, except that a
    # sync leaves reconciled transactions alone.
    fake.items[access_token]["transactions"] = []
    fake.items[access_token]["accounts"][1]["balances"]["iso_currency_code"] = "EUR"
    fake.apply()
    head = _head_commit_id(api)
    _sync_ok(api, item["id"])
    _assert_new_commit(api, head, expected_actor="plaid_sync")
    expected["other-plain"] = eur["id"]
    assert asset_ids() == expected
    for account_id, asset in (("follow-1", cad), ("follow-2", eur)):
        holdings = _get_account(api, account_ids[account_id])["holdings"]
        assert [h["asset"]["id"] for h in holdings] == [asset["id"]]


# --- One owner per holding -------------------------------------------------


def test_plaid_owns_the_holdings_of_a_connected_account(shared_plaid: PlaidEnv) -> None:
    api, fake = shared_plaid
    assets = _get_assets_by_symbol(api)
    eur, vti = assets["EUR"][0], assets["VTI"][0]
    access_token = "access-sandbox-owner"
    fake.register_item(
        public_token="pub-owner",
        access_token=access_token,
        external_item_id="item-owner",
        products=["investments"],
        accounts=[
            _plaid_account("owner-chk", "Owner Checking", current=100.0),
            _plaid_account(
                "owner-inv",
                "Owner Brokerage",
                plaid_type="investment",
                subtype="brokerage",
            ),
        ],
        securities=[_plaid_security("owner-sec", ticker_symbol="OWNR")],
        holdings=[_plaid_holding("owner-inv", "owner-sec", quantity=3.0)],
    )
    fake.apply()
    item = _exchange(api, "pub-owner")["item"]
    # A second snapshot of each holding, so that one can be deleted.
    fake.items[access_token]["accounts"][0]["balances"]["current"] = 110.0
    fake.items[access_token]["holdings"][0]["quantity"] = 4.0
    fake.apply()
    _sync_ok(api, item["id"])
    account_ids = list(_account_ids(item).values())

    def state() -> list[Any]:
        accounts = [_get_account(api, account_id) for account_id in account_ids]
        return [
            (a, [_get_snapshots(api, a["id"], h["id"]) for h in a["holdings"]])
            for a in accounts
        ]

    def attempt_all(account_id: int) -> list[httpx.Response]:
        """Every change that is the user's only once Plaid lets go of the account."""
        holding = _get_account(api, account_id)["holdings"][0]
        url = f"/api/accounts/{account_id}/holdings"
        snapshots = f"{url}/{holding['id']}/snapshots"
        oldest = _get_snapshots(api, account_id, holding["id"])[-1]
        return [
            api.post(url, json={"asset_id": eur["id"], "quantity": "1"}),
            api.post(snapshots, json={"quantity": "999"}),
            api.delete(f"{snapshots}/{oldest['id']}"),
            api.patch(f"{url}/{holding['id']}", json={"asset_id": vti["id"]}),
        ]

    def assert_all_refused() -> None:
        before, head = state(), _head_commit_id(api)
        for account_id in account_ids:
            codes = [resp.status_code for resp in attempt_all(account_id)]
            assert codes == [409, 409, 409, 409]
        assert state() == before
        assert _head_commit_id(api) == head

    assert_all_refused()

    # An account that needs a new login is still connected.
    fake.items[access_token]["endpoint_errors"] = {
        "/accounts/get": _plaid_error("ITEM_LOGIN_REQUIRED")
    }
    fake.apply()
    assert api.post(f"/api/plaid/items/{item['id']}/sync", json={}).status_code == 502
    assert _get_item(api, item["id"])["status"] == "login_required"
    assert_all_refused()

    # Notes and the account itself stay editable.
    for account_id in account_ids:
        holding = _get_account(api, account_id)["holdings"][0]
        noted = api.patch(
            f"/api/accounts/{account_id}/holdings/{holding['id']}",
            json={"notes": "My note"},
        )
        assert noted.status_code == 200, noted.text
        assert noted.json()["notes"] == "My note"
        renamed = api.patch(f"/api/accounts/{account_id}", json={"notes": "Mine"})
        assert renamed.status_code == 200, renamed.text

    _disconnect(api, item["id"])
    for account_id in account_ids:
        for resp in attempt_all(account_id):
            assert resp.is_success, (resp.request.method, resp.request.url, resp.text)
        by_asset = {
            h["asset"]["id"]: h["quantity"]
            for h in _get_account(api, account_id)["holdings"]
        }
        assert by_asset == {eur["id"]: "1", vti["id"]: "999"}


# ---------------------------------------------------------------------------
# 18. Follow-up fixes of 2026-12-25, on the same shared stack
# ---------------------------------------------------------------------------


def _ok(resp: httpx.Response) -> dict[str, Any]:
    assert resp.is_success, (resp.request.method, resp.request.url, resp.text)
    return resp.json() if resp.content else {}


def _naming(warnings: list[str], *names: str) -> list[str]:
    return [w for w in warnings if any(name in w for name in names)]


def _set_asset(
    api: httpx.Client, account_id: int, holding_id: int, asset_id: int
) -> httpx.Response:
    return api.patch(
        f"/api/accounts/{account_id}/holdings/{holding_id}", json={"asset_id": asset_id}
    )


def _link(api: httpx.Client, transaction_id: int, counterpart_id: int) -> None:
    _ok(
        api.post(
            f"/api/transactions/{transaction_id}/transfer-link",
            json={"counterpart_transaction_id": counterpart_id},
        )
    )


def _ids_by_payee(api: httpx.Client, *account_ids: int) -> dict[str, int]:
    return {
        t["payee"]: t["id"]
        for account_id in account_ids
        for t in _list_txs(api, account_id=account_id)
    }


def _brokerage(account_id: str, name: str, **kwargs: Any) -> dict[str, Any]:
    return _plaid_account(
        account_id, name, plaid_type="investment", subtype="brokerage", **kwargs
    )


def test_unknown_transactions_get_their_currency_once_nothing_blocks_it(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    assets = _get_assets_by_symbol(api)
    usd, eur = assets["USD"][0]["id"], assets["EUR"][0]["id"]

    def tx(
        name: str, amount: float, account: str = "late-1", iso: str | None = None
    ) -> dict[str, Any]:
        return _plaid_tx(
            f"late-tx-{name}",
            account,
            amount=amount,
            merchant_name=name,
            iso_currency_code=iso,
        )

    access_token = "access-sandbox-late"
    fake.register_item(
        public_token="pub-late",
        access_token=access_token,
        external_item_id="item-late",
        accounts=[
            _plaid_account(f"late-{n}", f"Mystery {n}", iso_currency_code=None)
            for n in (1, 2, 3)
        ],
        sync_pages={
            "": _tx_page(
                "late-c1",
                added=[
                    tx("paired", 10.0),
                    tx("in-paired", -10.0, "late-2"),
                    tx("reconciled", 11.0),
                    tx("split", 12.0),
                    tx("set-unknown", 13.0, iso="USD"),
                    tx("no-code-paired", 14.0, "late-3"),
                    tx("in-no-code-paired", -14.0, "late-2"),
                    tx("no-code-reconciled", 15.0, "late-3"),
                ],
            ),
            # Plaid sends these currencies while something holds the asset in place.
            "late-c1": _tx_page(
                "late-c2",
                modified=[
                    tx("paired", 10.0, iso="USD"),
                    tx("reconciled", 11.0, iso="EUR"),
                    tx("split", 12.0, iso="USD"),
                ],
            ),
        },
    )
    fake.apply()
    item = _exchange(api, "pub-late")["item"]
    ids = _ids_by_payee(api, *_account_ids(item).values())
    unknown = _get_unknown_asset(api)["id"]
    _ok(
        api.patch(f"/api/transactions/{ids['set-unknown']}", json={"asset_id": unknown})
    )
    for name in ("reconciled", "no-code-reconciled"):
        _ok(api.patch(f"/api/transactions/{ids[name]}", json={"status": "reconciled"}))
    for name in ("paired", "no-code-paired"):
        _link(api, ids[name], ids[f"in-{name}"])
    split = _ok(
        api.put(
            f"/api/transactions/{ids['split']}/splits",
            json={"splits": [{"amount": "-5"}, {"amount": "-7"}]},
        )
    )
    ids["child-1"], ids["child-2"] = (c["id"] for c in split["splits"])

    def asset_ids() -> dict[str, int]:
        return {name: _get_tx(api, tx_id)["asset_id"] for name, tx_id in ids.items()}

    expected = dict.fromkeys(ids, unknown)
    assert asset_ids() == expected

    fake.items[access_token]["accounts"][2]["balances"]["iso_currency_code"] = "EUR"
    fake.apply()
    warnings = _sync_ok(api, item["id"])["warnings"]
    assert _naming(warnings, "late-tx-split", "late-tx-set-unknown") == []
    expected |= dict.fromkeys(("split", "child-1", "child-2", "set-unknown"), usd)
    assert asset_ids() == expected

    # Nothing holds the others back any more, and the next sync has no events.
    for name in ("paired", "no-code-paired"):
        _ok(api.delete(f"/api/transactions/{ids[name]}/transfer-link"))
    for name in ("reconciled", "no-code-reconciled"):
        _ok(api.patch(f"/api/transactions/{ids[name]}", json={"status": "cleared"}))
    assert asset_ids() == expected
    warnings = _sync_ok(api, item["id"])["warnings"]
    expected |= {
        "paired": usd,
        "reconciled": eur,
        "no-code-paired": eur,
        "no-code-reconciled": eur,
    }
    assert asset_ids() == expected
    changed = ("paired", "reconciled", "no-code-paired", "no-code-reconciled")
    assert _naming(warnings, *(f"late-tx-{name}" for name in changed)) == []


def test_cash_position_uses_the_currency_on_its_holding(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    assets = _get_assets_by_symbol(api)
    usd, eur, vti = (assets[symbol][0]["id"] for symbol in ("USD", "EUR", "VTI"))

    def held(account: str, security: str, quantity: float, iso: str | None) -> Any:
        return _plaid_holding(
            account, security, quantity=quantity, iso_currency_code=iso
        )

    access_token = "access-sandbox-heldcur"
    known = [
        held("heldcur-usd", "heldcur-shared", 40.0, "USD"),
        held("heldcur-eur", "heldcur-shared", 60.0, "EUR"),
        held("heldcur-fund", "heldcur-ticker", 50.0, "USD"),
    ]
    fake.register_item(
        public_token="pub-heldcur",
        access_token=access_token,
        external_item_id="item-heldcur",
        products=["investments"],
        accounts=[
            _brokerage(f"heldcur-{name}", f"Heldcur {name}")
            for name in ("usd", "eur", "fund", "late", "chosen")
        ],
        securities=[
            _plaid_security(
                f"heldcur-{name}",
                name=f"Sweep {name}",
                ticker_symbol=ticker,
                plaid_type="cash",
                iso_currency_code=None,
            )
            for name, ticker in (("shared", None), ("bare", None), ("ticker", "HMMF"))
        ],
        holdings=[
            *known,
            held("heldcur-late", "heldcur-bare", 7.0, None),
            held("heldcur-chosen", "heldcur-bare", 8.0, None),
        ],
    )
    fake.apply()
    result = _exchange(api, "pub-heldcur")
    account_ids = _account_ids(result["item"])

    def only_holding(name: str) -> dict[str, Any]:
        holdings = _get_account(api, account_ids[f"heldcur-{name}"])["holdings"]
        assert len(holdings) == 1, holdings
        return holdings[0]

    def change(name: str, asset_id: int) -> int:
        account_id = account_ids[f"heldcur-{name}"]
        return _set_asset(
            api, account_id, only_holding(name)["id"], asset_id
        ).status_code

    warnings = result["sync"]["warnings"]
    assert _naming(warnings, "Sweep bare", "heldcur-bare") != []
    assert _naming(warnings, "Sweep shared", "heldcur-shared") == []
    for name, asset_id, quantity in (("usd", usd, "40"), ("eur", eur, "60")):
        holding = only_holding(name)
        assert (holding["asset"]["id"], holding["quantity"]) == (asset_id, quantity)
        assert change(name, vti) == 409
        assert only_holding(name) == holding

    fund = only_holding("fund")
    assert (fund["asset"]["symbol"], fund["quantity"]) == ("HMMF", "50")

    # The unidentified position's holdings now have a currency.
    late = only_holding("late")
    assert late["asset"]["name"] == "Sweep bare"
    assert change("chosen", vti) == 200
    fake.items[access_token]["holdings"] = [
        *known,
        held("heldcur-late", "heldcur-bare", 9.0, "EUR"),
        held("heldcur-chosen", "heldcur-bare", 10.0, "EUR"),
    ]
    fake.apply()
    assert _sync_ok(api, result["item"]["id"])["warnings"] == []
    after = only_holding("late")
    assert (after["id"], after["asset"]["id"], after["quantity"]) == (
        late["id"],
        eur,
        "9",
    )
    assert change("late", vti) == 409
    chosen = only_holding("chosen")
    assert (chosen["asset"]["id"], chosen["quantity"]) == (vti, "10")

    # Units of a fund don't become dollars when Plaid stops sending its ticker.
    fake.items[access_token]["securities"][2]["ticker_symbol"] = None
    fake.apply()
    warnings = _sync_ok(api, result["item"]["id"])["warnings"]
    assert len(warnings) == len(_naming(warnings, "Sweep ticker")) == 1
    assert only_holding("fund") == fund


def test_cash_position_when_the_currency_on_its_holding_changes(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    assets = _get_assets_by_symbol(api)
    usd, eur = assets["USD"][0]["id"], assets["EUR"][0]["id"]

    def held(name: str, quantity: float, iso: str | None) -> dict[str, Any]:
        return _plaid_holding(
            f"newcur-{name}",
            f"newcur-{name}",
            quantity=quantity,
            iso_currency_code=iso,
        )

    names = ("lost", "switched")
    access_token = "access-sandbox-newcur"
    fake.register_item(
        public_token="pub-newcur",
        access_token=access_token,
        external_item_id="item-newcur",
        products=["investments"],
        accounts=[_brokerage(f"newcur-{name}", f"Newcur {name}") for name in names],
        securities=[
            _plaid_security(
                f"newcur-{name}",
                name=f"Sweep {name}",
                plaid_type="cash",
                iso_currency_code=None,
            )
            for name in names
        ],
        holdings=[held("lost", 40.0, "USD"), held("switched", 60.0, "USD")],
    )
    fake.apply()
    item = _exchange(api, "pub-newcur")["item"]
    lost_id, switched_id = (_account_ids(item)[f"newcur-{name}"] for name in names)
    [lost] = _get_account(api, lost_id)["holdings"]
    assert (lost["asset"]["id"], lost["quantity"]) == (usd, "40")
    [dollars] = _get_account(api, switched_id)["holdings"]
    assert (dollars["asset"]["id"], dollars["quantity"]) == (usd, "60")
    history = _get_snapshots(api, switched_id, dollars["id"])
    assert [s["quantity"] for s in history] == ["60"]

    fake.items[access_token]["holdings"] = [
        held("lost", 40.0, None),
        held("switched", 55.0, "EUR"),
    ]
    fake.apply()
    warnings = _sync_ok(api, item["id"])["warnings"]

    # Without a currency, the position stays in the one it had.
    assert len(warnings) == len(_naming(warnings, "Sweep lost")) == 1
    assert _get_account(api, lost_id)["holdings"] == [lost]

    # In a new currency, it is a new holding, and the old one keeps its history.
    switched = _holdings_by_id(_get_account(api, switched_id))
    closed = switched.pop(dollars["id"])
    assert (closed["asset"]["id"], closed["quantity"]) == (usd, "0")
    snapshots = _get_snapshots(api, switched_id, dollars["id"])
    assert sorted(s["quantity"] for s in snapshots) == ["0", "60"]
    assert history[0] in snapshots
    [euros] = switched.values()
    assert (euros["asset"]["id"], euros["quantity"]) == (eur, "55")


def test_restored_transactions_have_what_plaid_sent_while_they_were_deleted(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    eur = _get_assets_by_symbol(api)["EUR"][0]["id"]

    def tx(name: str, amount: float, day: int = 1, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("merchant_name", name)
        return _plaid_tx(
            f"trash-{name}",
            "trash-chk",
            amount=amount,
            tx_date=f"2026-12-{day:02}",
            **kwargs,
        )

    fake.register_item(
        public_token="pub-trash",
        access_token="access-sandbox-trash",
        external_item_id="item-trash",
        accounts=[_plaid_account("trash-chk", "Trash Checking")],
        sync_pages={
            "": _tx_page(
                "trash-1",
                added=[
                    tx("plain", 10.0),
                    tx("edited", 20.0),
                    tx("split", 30.0),
                    tx("currency", 40.0, iso_currency_code="BAD CODE"),
                ],
            ),
            "trash-1": _tx_page(
                "trash-2",
                modified=[
                    tx("plain", 15.0, 5, merchant_name="Renamed"),
                    tx("edited", 25.0, 6),
                    tx("split", 30.0, 7),
                    tx("currency", 40.0, iso_currency_code="EUR"),
                ],
            ),
            # One new value, and one event that repeats what Plaid last sent.
            "trash-2": _tx_page(
                "trash-3",
                modified=[
                    tx("plain", 17.0, 5, merchant_name="Renamed"),
                    tx("edited", 25.0, 6),
                ],
            ),
        },
    )
    fake.apply()
    item = _exchange(api, "pub-trash")["item"]
    ids = _ids_by_payee(api, *_account_ids(item).values())
    _ok(api.patch(f"/api/transactions/{ids['edited']}", json={"amount": "-21"}))
    _ok(
        api.put(
            f"/api/transactions/{ids['split']}/splits",
            json={"splits": [{"amount": "-12"}, {"amount": "-18"}]},
        )
    )
    for transaction_id in ids.values():
        _ok(api.delete(f"/api/transactions/{transaction_id}"))

    result = _sync_ok(api, item["id"])
    assert result["warnings"] == []
    assert result["transactions_modified"] == 0
    for transaction_id in ids.values():
        assert _get_tx(api, transaction_id)["deleted_at"] is not None
        _ok(api.post(f"/api/transactions/{transaction_id}/restore"))

    def state(name: str) -> tuple[str, str, str]:
        row = _get_tx(api, ids[name])
        assert row["deleted_at"] is None
        return row["amount"], row["date"], row["payee"]

    assert state("plain") == ("-15", "2026-12-05", "Renamed")
    assert state("edited") == ("-21", "2026-12-06", "edited")
    assert state("split") == ("-30", "2026-12-07", "split")
    children = _get_tx(api, ids["split"])["splits"]
    assert [(c["amount"], c["date"], c["deleted_at"]) for c in children] == [
        ("-12", "2026-12-07", None),
        ("-18", "2026-12-07", None),
    ]
    assert _get_tx(api, ids["currency"])["asset_id"] == eur

    assert _sync_ok(api, item["id"])["warnings"] == []
    assert state("plain") == ("-17", "2026-12-05", "Renamed")
    assert state("edited") == ("-21", "2026-12-06", "edited")


def test_allocation_rule_added_during_a_disconnect_stops_the_archiving(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    access_token = "access-sandbox-latrule"
    fake.register_item(
        public_token="pub-latrule",
        access_token=access_token,
        external_item_id="item-latrule",
        accounts=[
            _plaid_account("latrule-1", "Late Rule One"),
            _plaid_account("latrule-2", "Late Rule Two"),
        ],
    )
    fake.items[access_token]["endpoint_delays"] = {"/item/remove": OVERLAP_DELAY}
    fake.apply()
    item = _exchange(api, "pub-latrule")["item"]
    account_ids = _account_ids(item)
    fund = _ok(api.post("/api/funds", json={"name": "Late Rule Fund"}))
    rules_url = f"/api/accounts/{account_ids['latrule-1']}/allocation-rules"
    rule = {"rule_kind": "remainder", "target_fund_id": fund["id"]}
    disconnect_url = f"/api/plaid/items/{item['id']}/disconnect"

    def account_statuses() -> list[str]:
        return [_get_account(api, a)["status"] for a in account_ids.values()]

    with ThreadPoolExecutor() as pool:
        disconnect = pool.submit(
            api.post, disconnect_url, json={"archive_accounts": True}
        )
        _wait_for_request(fake, "/item/remove", access_token)
        _ok(api.put(rules_url, json={"rules": [rule]}))
        assert not disconnect.done(), "The disconnect ended before its overlap"
        resp = disconnect.result()

    assert resp.status_code == 409, resp.text
    assert _get_item(api, item["id"])["status"] == "disconnected"
    assert account_statuses() == ["active", "active"]

    _ok(api.put(rules_url, json={"rules": []}))
    repeated = _disconnect(api, item["id"], archive_accounts=True)
    assert {a["account_status"] for a in repeated["accounts"]} == {"archived"}
    assert account_statuses() == ["archived", "archived"]
    assert _paths_for(fake, access_token).count("/item/remove") == 1


def test_fund_without_a_ticker_can_be_changed_while_connected(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    vti = _get_assets_by_symbol(api)["VTI"][0]["id"]
    twin = _ok(api.post("/api/assets", json={"name": "Public Twin"}))["id"]
    access_token = "access-sandbox-trust"

    def holdings(quantity: float, price: float, day: int) -> list[dict[str, Any]]:
        priced = {
            "institution_price": price,
            "institution_price_as_of": f"2026-12-{day}",
        }
        return [
            _plaid_holding("trust-1", "trust-fund", quantity=quantity, **priced),
            _plaid_holding("trust-1", "trust-ticker", quantity=3.0),
        ]

    fake.register_item(
        public_token="pub-trust",
        access_token=access_token,
        external_item_id="item-trust",
        products=["investments"],
        accounts=[_brokerage("trust-1", "Trust Account")],
        securities=[
            _plaid_security("trust-fund", name="Index Trust", plaid_type="mutual fund"),
            _plaid_security("trust-ticker", name="Ticker Fund", ticker_symbol="TKRF"),
        ],
        holdings=holdings(400.0, 25.30, 10),
    )
    fake.apply()
    item = _exchange(api, "pub-trust")["item"]
    account_id = _account_ids(item)["trust-1"]
    first = {h["asset"]["name"]: h for h in _get_account(api, account_id)["holdings"]}
    fund, ticker = first["Index Trust"], first["Ticker Fund"]
    own = fund["asset"]["id"]

    def rates(asset_id: int) -> list[dict[str, Any]]:
        resp = api.get(f"/api/assets/{asset_id}/rates")
        assert resp.status_code == 200, resp.text
        return resp.json()

    def assert_held(asset_id: int, quantity: str) -> None:
        now = _holdings_by_id(_get_account(api, account_id))
        assert set(now) == {fund["id"], ticker["id"]}
        assert now[fund["id"]]["asset"]["id"] == asset_id
        assert now[fund["id"]]["quantity"] == quantity
        assert now[ticker["id"]] == ticker

    vti_rates = rates(vti)
    assert _set_asset(api, account_id, ticker["id"], vti).status_code == 409
    taken = _set_asset(api, account_id, fund["id"], ticker["asset"]["id"])
    assert taken.status_code == 409
    assert_held(own, "400")

    # Each choice, the original asset included, survives the next sync. Plaid's
    # price stays with the fund's own asset.
    for day, (asset_id, quantity, price) in enumerate(
        ((vti, 410.0, 26.0), (twin, 420.0, 27.0), (own, 430.0, 28.0)), start=11
    ):
        _ok(_set_asset(api, account_id, fund["id"], asset_id))
        fake.items[access_token]["holdings"] = holdings(quantity, price, day)
        fake.apply()
        _sync_ok(api, item["id"])
        assert_held(asset_id, str(int(quantity)))
        assert rates(own)[0]["rate"] == str(int(price))
        assert rates(vti) == vti_rates
        assert rates(twin) == []

    # A ticker that arrives later changes neither the asset nor the user's choice.
    fake.items[access_token]["securities"][0]["ticker_symbol"] = "TRSTX"
    fake.apply()
    _sync_ok(api, item["id"])
    assert_held(own, "430")
    _ok(_set_asset(api, account_id, fund["id"], vti))
    _sync_ok(api, item["id"])
    assert_held(vti, "430")
    assert rates(vti) == vti_rates


def test_missing_balance_warns_on_each_sync(shared_plaid: PlaidEnv) -> None:
    api, fake = shared_plaid
    access_token = "access-sandbox-nobal"
    fake.register_item(
        public_token="pub-nobal",
        access_token=access_token,
        external_item_id="item-nobal",
        products=["transactions", "investments"],
        accounts=[
            _plaid_account("nobal-never", "Nobal Never", current=None),
            _plaid_account("nobal-earlier", "Nobal Earlier", current=80.0),
            _plaid_account("nobal-archived", "Nobal Archived", current=90.0),
            _brokerage("nobal-positions", "Nobal Positions", current=None),
        ],
        securities=[_plaid_security("nobal-sec", ticker_symbol="NOBL")],
        holdings=[_plaid_holding("nobal-positions", "nobal-sec", quantity=3.0)],
        sync_pages={"": _tx_page("nobal-1")},
    )
    fake.apply()
    result = _exchange(api, "pub-nobal")
    warnings = result["sync"]["warnings"]
    assert len(warnings) == len(_naming(warnings, "Nobal Never")) == 1

    account_ids = _account_ids(result["item"])
    archived = account_ids["nobal-archived"]
    _ok(api.patch(f"/api/accounts/{archived}", json={"status": "archived"}))
    for account in fake.items[access_token]["accounts"]:
        account["balances"]["current"] = None
    fake.apply()
    earlier = _get_account(api, account_ids["nobal-earlier"])
    for _ in range(2):
        warnings = _sync_ok(api, result["item"]["id"])["warnings"]
        assert len(warnings) == 2
        assert len(_naming(warnings, "Nobal Never")) == 1
        assert len(_naming(warnings, "Nobal Earlier")) == 1
    assert _get_account(api, account_ids["nobal-never"])["holdings"] == []
    assert _get_account(api, earlier["id"])["holdings"] == earlier["holdings"]
    assert [h["quantity"] for h in earlier["holdings"]] == ["80"]


# --- Gaps in the tests of the revision of 2026-12-24 -----------------------


def test_holding_shared_with_identified_cash_cannot_be_changed(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    assets = _get_assets_by_symbol(api)
    usd, eur = assets["USD"][0]["id"], assets["EUR"][0]["id"]
    access_token = "access-sandbox-joined"
    unidentified = _plaid_holding(
        "joined-1", "joined-bare", quantity=30.0, iso_currency_code=None
    )
    fake.register_item(
        public_token="pub-joined",
        access_token=access_token,
        external_item_id="item-joined",
        products=["investments"],
        accounts=[_brokerage("joined-1", "Joined Brokerage")],
        securities=[
            _plaid_security(
                "joined-bare",
                name="Joined Sweep",
                plaid_type="cash",
                iso_currency_code=None,
            ),
            _plaid_security("joined-usd", ticker_symbol="CUR:USD", plaid_type="cash"),
        ],
        holdings=[unidentified],
    )
    fake.apply()
    item = _exchange(api, "pub-joined")["item"]
    account_id = _account_ids(item)["joined-1"]
    holding = _get_account(api, account_id)["holdings"][0]
    _ok(_set_asset(api, account_id, holding["id"], usd))

    # Dollars that Plaid does identify now share the holding the user set to USD.
    fake.items[access_token]["holdings"] = [
        unidentified,
        _plaid_holding("joined-1", "joined-usd", quantity=70.0),
    ]
    fake.apply()
    _sync_ok(api, item["id"])
    shared = _get_account(api, account_id)
    assert [(h["id"], h["quantity"]) for h in shared["holdings"]] == [
        (holding["id"], "100")
    ]
    assert _set_asset(api, account_id, holding["id"], eur).status_code == 409
    assert _get_account(api, account_id) == shared


def test_moved_transaction_keeps_its_asset_when_a_balance_changes(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    assets = _get_assets_by_symbol(api)
    usd, eur = assets["USD"][0]["id"], assets["EUR"][0]["id"]

    def tx(name: str, account: str) -> dict[str, Any]:
        return _plaid_tx(
            f"moved-{name}", account, merchant_name=name, iso_currency_code=None
        )

    access_token = "access-sandbox-moved"
    fake.register_item(
        public_token="pub-moved",
        access_token=access_token,
        external_item_id="item-moved",
        accounts=[
            _plaid_account(f"moved-{n}", f"Moved {n}", iso_currency_code=None)
            for n in (1, 2)
        ],
        sync_pages={
            "": _tx_page(
                "moved-c1",
                added=[
                    tx("to-second", "moved-1"),
                    tx("to-first", "moved-2"),
                    tx("first", "moved-1"),
                    tx("second", "moved-2"),
                ],
            )
        },
    )
    fake.apply()
    item = _exchange(api, "pub-moved")["item"]
    first, second = (_account_ids(item)[f"moved-{n}"] for n in (1, 2))
    ids = _ids_by_payee(api, first, second)
    unknown = _get_unknown_asset(api)["id"]
    for name, account_id in (("to-second", second), ("to-first", first)):
        _ok(
            api.patch(f"/api/transactions/{ids[name]}", json={"account_id": account_id})
        )

    def asset_ids() -> dict[str, int]:
        return {name: _get_tx(api, tx_id)["asset_id"] for name, tx_id in ids.items()}

    # The user picks one balance's asset, and Plaid then identifies the other.
    holding = _get_account(api, first)["holdings"][0]
    _ok(_set_asset(api, first, holding["id"], usd))
    expected = {"to-second": unknown, "to-first": unknown, "second": unknown}
    assert asset_ids() == expected | {"first": usd}
    fake.items[access_token]["accounts"][1]["balances"]["iso_currency_code"] = "EUR"
    fake.apply()
    _sync_ok(api, item["id"])
    assert asset_ids() == expected | {"first": usd, "second": eur}


def test_security_keeps_its_asset_when_its_ticker_changes(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    access_token = "access-sandbox-renamed"
    fake.register_item(
        public_token="pub-renamed",
        access_token=access_token,
        external_item_id="item-renamed",
        products=["investments"],
        accounts=[_brokerage("renamed-1", "Renamed Brokerage")],
        securities=[_plaid_security("renamed-sec", ticker_symbol="OLDT")],
        holdings=[_plaid_holding("renamed-1", "renamed-sec", quantity=5.0)],
    )
    fake.apply()
    item = _exchange(api, "pub-renamed")["item"]
    account_id = _account_ids(item)["renamed-1"]
    before = _get_account(api, account_id)["holdings"]
    assert [(h["asset"]["symbol"], h["quantity"]) for h in before] == [("OLDT", "5")]

    fake.items[access_token]["securities"][0]["ticker_symbol"] = "NEWT"
    fake.apply()
    _sync_ok(api, item["id"])
    assert _get_account(api, account_id)["holdings"] == before


def test_failed_sync_during_a_disconnect_leaves_no_error_behind(
    shared_plaid: PlaidEnv,
) -> None:
    api, fake = shared_plaid
    public_token, access_token = _register_bank(
        fake,
        "late-error",
        endpoint_errors={"/accounts/get": _plaid_error("INTERNAL", status=500)},
    )
    fake.items[access_token]["endpoint_delays"] = {"/item/remove": OVERLAP_DELAY}
    fake.apply()
    item_id = _exchange(api, public_token, initial_sync=False)["item"]["id"]

    with ThreadPoolExecutor() as pool:
        disconnect = pool.submit(_disconnect, api, item_id)
        _wait_for_request(fake, "/item/remove", access_token)
        failed = api.post(f"/api/plaid/items/{item_id}/sync", json={})
        assert failed.status_code == 502, failed.text
        assert _get_item(api, item_id)["status"] == "error"
        assert not disconnect.done(), "The disconnect ended before its overlap"
        disconnect.result()

    item = _get_item(api, item_id)
    assert item["status"] == "disconnected"
    assert (item["error_code"], item["error_message"]) == (None, None)
