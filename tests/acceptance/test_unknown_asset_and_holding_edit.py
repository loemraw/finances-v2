"""Black-box acceptance tests for the system unknown asset placeholder and holding asset editing."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import httpx
import pytest

from .conftest import LiveStack, run_live_stack
from .test_accounts import (
    ASSET_KEYS,
    ASSET_TABLES,
    HOLDING_TABLES,
    _assert_asset_shape,
    _assert_holding_shape,
    _assert_new_commit,
    _assert_snapshot_shape,
    _create_account,
    _create_asset,
    _has_patch,
    _head_commit_id,
)
from .test_asset_rates import _create_rate, _set_base_asset

INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1

BASKET_KEYS = {
    "holdings",
    "valued_total",
    "is_valuation_complete",
    "missing_rate_asset_ids",
    "unknown_asset_ids",
}
EVALUATED_NODE_KEYS = BASKET_KEYS | {"id"}
EVALUATED_EDGE_KEYS = EVALUATED_NODE_KEYS | {"shortfall_quantity"}
UNALLOCATED_KEYS = BASKET_KEYS | {"sources"}

EARLY = "2026-01-01T00:00:00Z"
MID = "2026-02-01T00:00:00Z"
LATE = "2026-03-01T00:00:00Z"


@contextmanager
def _fresh_empty_client(
    tmp_path_factory: pytest.TempPathFactory,
    *,
    log_filename: str,
) -> Iterator[httpx.Client]:
    with (
        run_live_stack(
            tmp_path_factory,
            seed_profile="empty",
            log_filename=log_filename,
        ) as stack,
        httpx.Client(base_url=stack.app_url, timeout=10.0) as client,
    ):
        yield client


def _nonzero_holdings(row: dict[str, Any]) -> dict[str, str]:
    return {key: value for key, value in row["holdings"].items() if value != "0"}


def _by_id(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    mapping = {int(row["id"]): row for row in rows}
    assert len(mapping) == len(rows)
    return mapping


def _assert_basket_shape(row: dict[str, Any], expected_keys: set[str]) -> None:
    assert set(row.keys()) == expected_keys
    assert isinstance(row["holdings"], dict)
    assert isinstance(row["valued_total"], str)
    assert isinstance(row["is_valuation_complete"], bool)
    for key in ("missing_rate_asset_ids", "unknown_asset_ids"):
        ids = row[key]
        assert isinstance(ids, list)
        assert all(isinstance(v, int) and not isinstance(v, bool) for v in ids)
        assert ids == sorted(set(ids)), (
            f"{key} must be sorted ascending and deduplicated"
        )
    assert row["is_valuation_complete"] == (
        not row["missing_rate_asset_ids"] and not row["unknown_asset_ids"]
    )
    assert set(row["missing_rate_asset_ids"]).isdisjoint(set(row["unknown_asset_ids"]))


def _assert_evaluation_shape(graph: dict[str, Any]) -> None:
    for node in graph["accounts"]:
        _assert_basket_shape(node, EVALUATED_NODE_KEYS)
    for node in graph["pools"]:
        _assert_basket_shape(node, EVALUATED_NODE_KEYS)
    for node in graph["funds"]:
        _assert_basket_shape(node, EVALUATED_NODE_KEYS)
    for edge in graph["edges"]:
        _assert_basket_shape(edge, EVALUATED_EDGE_KEYS)
    _assert_basket_shape(graph["unallocated"], UNALLOCATED_KEYS)


def _create_node(client: httpx.Client, path: str, name: str) -> int:
    resp = client.post(path, json={"name": name})
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def _ensure_unknown_asset(
    client: httpx.Client,
    *,
    expected_status: int = 201,
) -> dict[str, Any]:
    resp = client.post("/api/assets/unknown")
    assert resp.status_code == expected_status, resp.text
    asset = resp.json()
    assert isinstance(asset, dict)
    _assert_asset_shape(asset)
    assert asset["is_unknown"] is True
    return asset


def _replace_rules(
    client: httpx.Client, path: str, *rules: dict[str, Any]
) -> list[dict[str, Any]]:
    resp = client.put(path, json={"rules": list(rules), "reason": "Set rules"})
    assert resp.status_code == 200, resp.text
    edges = resp.json()
    assert isinstance(edges, list)
    return edges


# ---------------------------------------------------------------------------
# 1. Seed profiles & OpenAPI contract
# ---------------------------------------------------------------------------


def test_seed_profiles_unchanged_and_contain_no_unknown_asset(
    empty_live_stack: LiveStack,
    live_stack: LiveStack,
) -> None:
    with httpx.Client(base_url=empty_live_stack.app_url, timeout=10.0) as empty_client:
        health = empty_client.get("/api/health").json()
        assert health["status"] == "ok"
        assert health["head_commit_id"] is None
        assert health["commit_count"] == 0

        for params in ({}, {"include_unknown": "false"}, {"include_unknown": "true"}):
            resp = empty_client.get("/api/assets", params=params)
            assert resp.status_code == 200, resp.text
            assert resp.json() == []

    with httpx.Client(base_url=live_stack.app_url, timeout=10.0) as seed_client:
        health = seed_client.get("/api/health").json()
        assert health["status"] == "ok"
        assert health["head_commit_id"] == 1
        assert health["commit_count"] == 1

        default_assets = seed_client.get("/api/assets").json()
        all_assets = seed_client.get(
            "/api/assets", params={"include_unknown": "true"}
        ).json()
        assert default_assets == all_assets
        assert len(default_assets) >= 4
        for asset in default_assets:
            _assert_asset_shape(asset)
            assert asset["is_unknown"] is False
        assert any(a["symbol"] == "EUR" and a["name"] == "Euro" for a in default_assets)

        accounts = seed_client.get(
            "/api/accounts", params={"include_archived": "true"}
        ).json()
        assert len(accounts) >= 4
        for account in accounts:
            for holding in account["holdings"]:
                _assert_holding_shape(holding)
                assert holding["asset"]["is_unknown"] is False

        for view in ("leaf", "top_level"):
            tx_page = seed_client.get(
                "/api/transactions", params={"view": view, "limit": 200}
            ).json()
            assert len(tx_page["items"]) >= 1
            for tx in tx_page["items"]:
                _assert_asset_shape(tx["asset"])
                assert tx["asset"]["is_unknown"] is False
                if tx["transfer_counterpart"] is not None:
                    _assert_asset_shape(tx["transfer_counterpart"]["asset"])
                    assert tx["transfer_counterpart"]["asset"]["is_unknown"] is False
                for split in tx["splits"]:
                    _assert_asset_shape(split["asset"])
                    assert split["asset"]["is_unknown"] is False
            for total in tx_page["totals_by_asset"]:
                _assert_asset_shape(total["asset"])
                assert total["asset"]["is_unknown"] is False

        eval_resp = seed_client.get("/api/funds/evaluation")
        assert eval_resp.status_code == 200, eval_resp.text
        graph = eval_resp.json()
        _assert_evaluation_shape(graph)
        for key in ("accounts", "pools", "funds", "edges"):
            for row in graph[key]:
                assert row["unknown_asset_ids"] == []
        assert graph["unallocated"]["unknown_asset_ids"] == []


def test_openapi_contract_exposes_unknown_asset_and_holding_edit_surface(
    live_stack: LiveStack,
) -> None:
    resp = httpx.get(f"{live_stack.app_url}/openapi.json", timeout=10.0)
    assert resp.status_code == 200, resp.text
    doc = resp.json()

    assert "/api/assets/unknown" in doc["paths"]
    assert "post" in doc["paths"]["/api/assets/unknown"]

    list_assets_params = {
        p["name"]
        for p in doc["paths"]["/api/assets"]["get"].get("parameters", [])
        if p["in"] == "query"
    }
    assert "include_unknown" in list_assets_params

    schemas = doc["components"]["schemas"]
    assert set(schemas["AssetOut"]["properties"]) == ASSET_KEYS
    assert "is_unknown" not in schemas["AssetCreateIn"]["properties"]
    assert "is_unknown" not in schemas["AssetUpdateIn"]["properties"]
    assert {"asset_id", "notes", "reason"} <= set(
        schemas["HoldingUpdateIn"]["properties"]
    )
    for model_name in ("EvaluatedNodeOut", "EvaluatedEdgeOut", "UnallocatedOut"):
        assert "unknown_asset_ids" in schemas[model_name]["properties"]


# ---------------------------------------------------------------------------
# 2. Unknown placeholder asset lifecycle, listing, and immutability
# ---------------------------------------------------------------------------


def test_ensure_unknown_asset_omitted_body_idempotency_and_listing(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _fresh_empty_client(
        tmp_path_factory, log_filename="unknown-asset-lifecycle.log"
    ) as client:
        assert _head_commit_id(client) is None

        # First call with omitted body -> 201 Created and 1 ledger commit with default reason.
        first_resp = client.post("/api/assets/unknown")
        assert first_resp.status_code == 201, first_resp.text
        unknown = first_resp.json()
        _assert_asset_shape(unknown)
        assert unknown["name"] == "Unknown Currency"
        assert unknown["symbol"] is None
        assert unknown["is_unknown"] is True
        assert unknown["notes"] is None
        assert unknown["created_at"] == unknown["updated_at"]

        commit = _assert_new_commit(
            client,
            None,
            expected_reason="Ensure unknown currency asset",
        )
        assert _has_patch(
            commit, tables=ASSET_TABLES, op="insert", row_pk=unknown["id"]
        )

        # Repeated calls across a second boundary -> 200 OK, exact same row, 0 new commits.
        time.sleep(1.1)
        prev_head = _head_commit_id(client)
        for repeat_resp in (
            client.post("/api/assets/unknown"),
            client.post("/api/assets/unknown", json={}),
            client.post(
                "/api/assets/unknown",
                json={"reason": "Second ensure should be a no-op"},
            ),
        ):
            assert repeat_resp.status_code == 200, repeat_resp.text
            assert repeat_resp.json() == unknown
        assert _head_commit_id(client) == prev_head

        # GET /api/assets/{id} returns the unknown asset and rejects missing / out-of-int64 IDs.
        get_unknown = client.get(f"/api/assets/{unknown['id']}")
        assert get_unknown.status_code == 200, get_unknown.text
        assert get_unknown.json() == unknown
        for missing_id in (99999999, INT64_MAX + 1, INT64_MIN - 1):
            assert client.get(f"/api/assets/{missing_id}").status_code == 404

        # Add regular 0-holding assets before, matching, and after "Unknown Currency".
        euro = _create_asset(client, name="Euro", symbol="EUR")
        same_name_regular = _create_asset(client, name="Unknown Currency")
        vti = _create_asset(client, name="Vanguard VTI", symbol="VTI")
        assert euro["is_unknown"] is False
        assert same_name_regular["is_unknown"] is False
        assert vti["is_unknown"] is False
        assert unknown["id"] < same_name_regular["id"]

        # Default GET /api/assets and include_unknown=false hide the placeholder but keep 0-holding regular assets.
        for params in ({}, {"include_unknown": "false"}):
            list_resp = client.get("/api/assets", params=params)
            assert list_resp.status_code == 200, list_resp.text
            listed = list_resp.json()
            assert [a["id"] for a in listed] == [
                euro["id"],
                same_name_regular["id"],
                vti["id"],
            ]
            assert all(a["is_unknown"] is False for a in listed)

        # include_unknown=true includes the placeholder in standard (name ASC, id ASC) order.
        with_unknown_resp = client.get(
            "/api/assets", params={"include_unknown": "true"}
        )
        assert with_unknown_resp.status_code == 200, with_unknown_resp.text
        with_unknown = with_unknown_resp.json()
        assert [a["id"] for a in with_unknown] == [
            euro["id"],
            unknown["id"],
            same_name_regular["id"],
            vti["id"],
        ]
        assert [a["is_unknown"] for a in with_unknown] == [False, True, False, False]

        # Invalid boolean query value -> 422.
        assert (
            client.get("/api/assets", params={"include_unknown": "maybe"}).status_code
            == 422
        )


def test_ensure_unknown_asset_empty_object_custom_reason_and_validation(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    # Stack 1: validation failures before creation + first creation via {}.
    with _fresh_empty_client(
        tmp_path_factory, log_filename="unknown-asset-empty-body.log"
    ) as client:
        invalid_payloads: list[dict[str, Any]] = [
            {"reason": ""},
            {"reason": "   "},
            {"reason": "R" * 201},
            {"reason": 123},
            {"reason": None},
            {"reason": True},
            {"extra": "bad"},
            {"is_unknown": True},
            {"name": "Custom Unknown"},
            {"reason": "Valid reason", "extra": 1},
        ]
        for payload in invalid_payloads:
            resp = client.post("/api/assets/unknown", json=payload)
            assert resp.status_code == 422, (payload, resp.text)
        assert _head_commit_id(client) is None
        assert (
            client.get("/api/assets", params={"include_unknown": "true"}).json() == []
        )

        created_resp = client.post("/api/assets/unknown", json={})
        assert created_resp.status_code == 201, created_resp.text
        created = created_resp.json()
        _assert_asset_shape(created)
        assert created["is_unknown"] is True
        assert created["name"] == "Unknown Currency"
        assert created["symbol"] is None
        assert created["notes"] is None
        _assert_new_commit(
            client,
            None,
            expected_reason="Ensure unknown currency asset",
        )

        # Validation still rejects invalid bodies even when unknown asset already exists.
        prev_head = _head_commit_id(client)
        for payload in ({"reason": "   "}, {"unknown_key": 1}):
            resp = client.post("/api/assets/unknown", json=payload)
            assert resp.status_code == 422, (payload, resp.text)
        assert _head_commit_id(client) == prev_head

    # Stack 2: first creation with explicit padded custom reason.
    with _fresh_empty_client(
        tmp_path_factory, log_filename="unknown-asset-custom-reason.log"
    ) as client:
        created_resp = client.post(
            "/api/assets/unknown",
            json={"reason": "  Prepare placeholder for CSV import  "},
        )
        assert created_resp.status_code == 201, created_resp.text
        created = created_resp.json()
        _assert_asset_shape(created)
        assert created["is_unknown"] is True
        _assert_new_commit(
            client,
            None,
            expected_reason="Prepare placeholder for CSV import",
        )

        prev_head = _head_commit_id(client)
        again = client.post(
            "/api/assets/unknown",
            json={"reason": "Repeated ensure"},
        )
        assert again.status_code == 200, again.text
        assert again.json() == created
        assert _head_commit_id(client) == prev_head


def test_unknown_asset_immutability_and_asset_schema_rejects_is_unknown(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _fresh_empty_client(
        tmp_path_factory, log_filename="unknown-asset-immutability.log"
    ) as client:
        unknown = _ensure_unknown_asset(client)
        regular = _create_asset(client, name="US Dollar", symbol="USD")
        assert unknown["is_unknown"] is True
        assert regular["is_unknown"] is False

        prev_head = _head_commit_id(client)

        # POST /api/assets rejects is_unknown with 422.
        for val in (True, False, None):
            resp = client.post(
                "/api/assets",
                json={"name": "Disallowed Field", "is_unknown": val},
            )
            assert resp.status_code == 422, (val, resp.text)

        # PATCH /api/assets/{id} rejects is_unknown with 422 on both regular and unknown assets.
        for target_id in (regular["id"], unknown["id"]):
            for val in (True, False, None):
                resp = client.patch(
                    f"/api/assets/{target_id}",
                    json={"is_unknown": val},
                )
                assert resp.status_code == 422, (target_id, val, resp.text)

        # Valid AssetUpdateIn payloads targeting the unknown asset return 409 Conflict with no commit.
        for patch_body in (
            {"name": "Renamed Placeholder"},
            {"symbol": "UNK"},
            {"notes": "Should not be editable"},
            {"name": "Unknown Currency"},
            {"notes": None},
            {},
            {"name": "Renamed", "reason": "Try editing unknown asset"},
        ):
            resp = client.patch(f"/api/assets/{unknown['id']}", json=patch_body)
            assert resp.status_code == 409, (patch_body, resp.text)

        assert _head_commit_id(client) == prev_head
        assert client.get(f"/api/assets/{unknown['id']}").json() == unknown


# ---------------------------------------------------------------------------
# 3. Guards against invalid unknown-asset usage (422)
# ---------------------------------------------------------------------------


def test_unknown_asset_guards_across_settings_rates_and_allocation_rules(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _fresh_empty_client(
        tmp_path_factory, log_filename="unknown-asset-guards.log"
    ) as client:
        usd = _create_asset(client, name="US Dollar", symbol="USD")
        eur = _create_asset(client, name="Euro", symbol="EUR")
        unknown = _ensure_unknown_asset(client)
        unknown_id = unknown["id"]

        # Before base_asset_id is configured:
        # - PUT /api/settings/base_asset_id rejects unknown asset -> 422, no commit.
        # - GET /api/funds/evaluation?quote_asset_id=unknown -> 422.
        # - GET /api/asset-rates/latest?quote_asset_id=unknown -> 422.
        prev_head = _head_commit_id(client)
        assert (
            client.put(
                "/api/settings/base_asset_id",
                json={"value": str(unknown_id), "reason": "Invalid base asset"},
            ).status_code
            == 422
        )
        assert client.get("/api/settings").json() == []
        assert (
            client.get(
                "/api/funds/evaluation",
                params={"quote_asset_id": unknown_id},
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/asset-rates/latest",
                params={"quote_asset_id": unknown_id},
            ).status_code
            == 422
        )
        assert _head_commit_id(client) == prev_head

        # Configure valid base_asset_id = USD and record EUR -> USD rate.
        _set_base_asset(client, usd["id"])
        _create_rate(client, eur["id"], "1.1", as_of=EARLY)

        # Overwriting an existing valid base_asset_id with unknown asset -> 422, unchanged.
        prev_head = _head_commit_id(client)
        assert (
            client.put(
                "/api/settings/base_asset_id",
                json={"value": str(unknown_id), "reason": "Overwrite with unknown"},
            ).status_code
            == 422
        )
        settings_by_key = {
            s["key"]: s["value"] for s in client.get("/api/settings").json()
        }
        assert settings_by_key["base_asset_id"] == str(usd["id"])

        # POST /api/assets/{asset_id}/rates rejects unknown as either base or quote asset.
        for path, payload in (
            (f"/api/assets/{unknown_id}/rates", {"rate": "1.5"}),
            (
                f"/api/assets/{unknown_id}/rates",
                {"rate": "1.5", "quote_asset_id": eur["id"]},
            ),
            (
                f"/api/assets/{unknown_id}/rates",
                {"rate": "1", "quote_asset_id": unknown_id},
            ),
            (
                f"/api/assets/{eur['id']}/rates",
                {"rate": "1.5", "quote_asset_id": unknown_id},
            ),
            (
                f"/api/assets/{usd['id']}/rates",
                {"rate": "1.5", "quote_asset_id": unknown_id},
            ),
        ):
            resp = client.post(path, json=payload)
            assert resp.status_code == 422, (path, payload, resp.text)

        # GET /api/asset-rates/latest excludes the unknown asset and rejects unknown quote_asset_id.
        for params in (
            {},
            {"quote_asset_id": eur["id"]},
            {"quote_asset_id": eur["id"], "as_of": LATE},
        ):
            latest_resp = client.get("/api/asset-rates/latest", params=params)
            assert latest_resp.status_code == 200, (params, latest_resp.text)
            asset_ids = [row["asset_id"] for row in latest_resp.json()]
            assert unknown_id not in asset_ids
            assert set(asset_ids) == {usd["id"], eur["id"]}

        for params in (
            {"quote_asset_id": unknown_id},
            {"quote_asset_id": unknown_id, "as_of": LATE},
        ):
            assert (
                client.get("/api/asset-rates/latest", params=params).status_code == 422
            )
            assert client.get("/api/funds/evaluation", params=params).status_code == 422

        assert _head_commit_id(client) == prev_head

        # Allocation rules: asset and fixed rules referencing unknown asset -> 422 atomically.
        acct = _create_account(
            client,
            name="Guard Checking",
            initial_holdings=[
                {"asset_id": usd["id"], "quantity": "100", "as_of": EARLY},
                {"asset_id": unknown_id, "quantity": "20", "as_of": EARLY},
            ],
        )
        pool_id = _create_node(client, "/api/allocation-pools", "Guard Pool")
        fund_one = _create_node(client, "/api/funds", "Guard Fund One")
        fund_two = _create_node(client, "/api/funds", "Guard Fund Two")

        acct_rules_url = f"/api/accounts/{acct['id']}/allocation-rules"
        pool_rules_url = f"/api/allocation-pools/{pool_id}/allocation-rules"

        # Valid percent/remainder rules on accounts/pools holding unknown asset succeed.
        _replace_rules(
            client,
            acct_rules_url,
            {"rule_kind": "remainder", "target_pool_id": pool_id},
        )
        _replace_rules(
            client,
            pool_rules_url,
            {"rule_kind": "remainder", "target_fund_id": fund_one},
        )

        saved_edges = client.get("/api/allocation-edges").json()
        prev_head = _head_commit_id(client)

        invalid_rule_sets: list[list[dict[str, Any]]] = [
            [
                {
                    "rule_kind": "asset",
                    "asset_id": unknown_id,
                    "target_fund_id": fund_one,
                }
            ],
            [
                {
                    "rule_kind": "asset",
                    "asset_id": usd["id"],
                    "target_fund_id": fund_one,
                },
                {
                    "rule_kind": "asset",
                    "asset_id": unknown_id,
                    "target_fund_id": fund_two,
                },
            ],
            [
                {
                    "rule_kind": "fixed",
                    "asset_id": unknown_id,
                    "quantity": "5",
                    "target_fund_id": fund_one,
                }
            ],
            [
                {
                    "rule_kind": "fixed",
                    "asset_id": usd["id"],
                    "quantity": "25",
                    "target_fund_id": fund_one,
                },
                {
                    "rule_kind": "fixed",
                    "asset_id": unknown_id,
                    "quantity": "5",
                    "target_fund_id": fund_two,
                },
                {"rule_kind": "remainder", "target_fund_id": fund_two},
            ],
        ]

        for url in (acct_rules_url, pool_rules_url):
            for rules in invalid_rule_sets:
                resp = client.put(url, json={"rules": rules})
                assert resp.status_code == 422, (url, rules, resp.text)

        # Also test account -> pool targeting for asset and fixed rules referencing unknown_id.
        for rule in (
            {
                "rule_kind": "asset",
                "asset_id": unknown_id,
                "target_pool_id": pool_id,
            },
            {
                "rule_kind": "fixed",
                "asset_id": unknown_id,
                "quantity": "5",
                "target_pool_id": pool_id,
            },
        ):
            resp = client.put(acct_rules_url, json={"rules": [rule]})
            assert resp.status_code == 422, (rule, resp.text)

        assert _head_commit_id(client) == prev_head
        assert client.get("/api/allocation-edges").json() == saved_edges


# ---------------------------------------------------------------------------
# 4. Holdings & Transactions accepting unknown asset and surfacing is_unknown
# ---------------------------------------------------------------------------


def test_unknown_asset_accepted_across_holdings_transactions_splits_and_transfers(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _fresh_empty_client(
        tmp_path_factory, log_filename="unknown-asset-holdings-txs.log"
    ) as client:
        usd = _create_asset(client, name="US Dollar", symbol="USD")
        eur = _create_asset(client, name="Euro", symbol="EUR")
        unknown = _ensure_unknown_asset(client)
        unknown_id = unknown["id"]
        _set_base_asset(client, usd["id"])

        # 1) POST /api/accounts with initial_holdings referencing unknown_id.
        acct1 = _create_account(
            client,
            name="Imported Checking",
            initial_holdings=[
                {"asset_id": unknown_id, "quantity": "42.5", "as_of": EARLY}
            ],
        )
        assert len(acct1["holdings"]) == 1
        assert acct1["holdings"][0]["asset"] == unknown
        assert acct1["holdings"][0]["asset"]["is_unknown"] is True

        # GET /api/accounts and GET /api/accounts/{id} surface is_unknown=True.
        assert client.get(f"/api/accounts/{acct1['id']}").json() == acct1
        listed_accts = _by_id(client.get("/api/accounts").json())
        assert listed_accts[acct1["id"]]["holdings"][0]["asset"]["is_unknown"] is True

        # 2) POST /api/accounts/{id}/holdings referencing unknown_id.
        acct2 = _create_account(
            client,
            name="Secondary Brokerage",
            initial_holdings=[
                {"asset_id": usd["id"], "quantity": "500", "as_of": EARLY}
            ],
        )
        added_holding_resp = client.post(
            f"/api/accounts/{acct2['id']}/holdings",
            json={"asset_id": unknown_id, "quantity": "10", "as_of": EARLY},
        )
        assert added_holding_resp.status_code == 201, added_holding_resp.text
        added_holding = added_holding_resp.json()
        _assert_holding_shape(added_holding)
        assert added_holding["asset"] == unknown

        # 3) PATCH /api/accounts/{id}/holdings/{hid} setting asset_id to unknown_id.
        acct3 = _create_account(
            client,
            name="Reassign Account",
            initial_holdings=[{"asset_id": eur["id"], "quantity": "8", "as_of": EARLY}],
        )
        h3_id = acct3["holdings"][0]["id"]
        patched_h3 = client.patch(
            f"/api/accounts/{acct3['id']}/holdings/{h3_id}",
            json={"asset_id": unknown_id, "reason": "Mark currency unknown"},
        )
        assert patched_h3.status_code == 200, patched_h3.text
        assert patched_h3.json()["asset"] == unknown

        # 4) POST /api/transactions with asset_id=unknown_id.
        tx_resp = client.post(
            "/api/transactions",
            json={
                "account_id": acct1["id"],
                "date": "2026-05-02",
                "asset_id": unknown_id,
                "amount": "-15.25",
                "payee": "Mystery Merchant",
            },
        )
        assert tx_resp.status_code == 201, tx_resp.text
        tx = tx_resp.json()
        _assert_asset_shape(tx["asset"])
        assert tx["asset"] == unknown
        assert client.get(f"/api/transactions/{tx['id']}").json()["asset"] == unknown

        # 5) PATCH /api/transactions/{id} between regular and unknown assets.
        to_usd = client.patch(
            f"/api/transactions/{tx['id']}",
            json={"asset_id": usd["id"]},
        )
        assert to_usd.status_code == 200, to_usd.text
        assert to_usd.json()["asset"] == usd
        assert to_usd.json()["asset"]["is_unknown"] is False

        back_to_unknown = client.patch(
            f"/api/transactions/{tx['id']}",
            json={"asset_id": unknown_id},
        )
        assert back_to_unknown.status_code == 200, back_to_unknown.text
        assert back_to_unknown.json()["asset"] == unknown

        # 6) Splits on an unknown-asset transaction inherit asset.is_unknown=True.
        split_resp = client.put(
            f"/api/transactions/{tx['id']}/splits",
            json={
                "splits": [
                    {"amount": "-10"},
                    {"amount": "-5.25"},
                ]
            },
        )
        assert split_resp.status_code == 200, split_resp.text
        split_parent = split_resp.json()
        assert split_parent["asset"] == unknown
        assert len(split_parent["splits"]) == 2
        for child in split_parent["splits"]:
            _assert_asset_shape(child["asset"])
            assert child["asset"] == unknown

        # 7) Same-asset and cross-asset paired transfers surface TransferCounterpartOut.asset.is_unknown.
        same_xfer_resp = client.post(
            "/api/transactions",
            json={
                "account_id": acct1["id"],
                "date": "2026-05-03",
                "asset_id": unknown_id,
                "amount": "-30",
                "transfer_account_id": acct2["id"],
            },
        )
        assert same_xfer_resp.status_code == 201, same_xfer_resp.text
        same_xfer = same_xfer_resp.json()
        assert same_xfer["asset"] == unknown
        assert same_xfer["transfer_counterpart"] is not None
        _assert_asset_shape(same_xfer["transfer_counterpart"]["asset"])
        assert same_xfer["transfer_counterpart"]["asset"] == unknown

        cross_xfer_resp = client.post(
            "/api/transactions",
            json={
                "account_id": acct1["id"],
                "date": "2026-05-04",
                "asset_id": usd["id"],
                "amount": "-100",
                "transfer_account_id": acct2["id"],
                "counterpart_asset_id": unknown_id,
                "counterpart_amount": "85",
            },
        )
        assert cross_xfer_resp.status_code == 201, cross_xfer_resp.text
        cross_xfer = cross_xfer_resp.json()
        assert cross_xfer["asset"] == usd
        assert cross_xfer["transfer_counterpart"] is not None
        assert cross_xfer["transfer_counterpart"]["asset"] == unknown

        cp_id = cross_xfer["transfer_counterpart"]["transaction_id"]
        cp_tx = client.get(f"/api/transactions/{cp_id}").json()
        assert cp_tx["asset"] == unknown
        assert cp_tx["transfer_counterpart"]["asset"] == usd

        # 8) GET /api/transactions exposes AssetTotalsOut.asset.is_unknown accurately.
        all_txs = client.get("/api/transactions").json()
        totals_by_id = {t["asset_id"]: t for t in all_txs["totals_by_asset"]}
        assert set(totals_by_id) == {usd["id"], unknown_id}
        _assert_asset_shape(totals_by_id[usd["id"]]["asset"])
        _assert_asset_shape(totals_by_id[unknown_id]["asset"])
        assert totals_by_id[usd["id"]]["asset"]["is_unknown"] is False
        assert totals_by_id[unknown_id]["asset"]["is_unknown"] is True

        unknown_only = client.get(
            "/api/transactions", params={"asset_id": unknown_id}
        ).json()
        assert len(unknown_only["items"]) >= 3
        assert all(
            item["asset"]["is_unknown"] is True for item in unknown_only["items"]
        )
        assert [t["asset_id"] for t in unknown_only["totals_by_asset"]] == [unknown_id]
        assert unknown_only["totals_by_asset"][0]["asset"]["is_unknown"] is True


# ---------------------------------------------------------------------------
# 5. Funds evaluation routing unknown_asset_ids vs missing_rate_asset_ids
# ---------------------------------------------------------------------------


def test_funds_evaluation_routes_unknown_asset_separately_from_missing_rates(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _fresh_empty_client(
        tmp_path_factory, log_filename="unknown-asset-funds-eval.log"
    ) as client:
        usd = _create_asset(client, name="US Dollar", symbol="USD")
        eur = _create_asset(client, name="Euro", symbol="EUR")
        gold = _create_asset(client, name="Gold Bar")
        silver = _create_asset(client, name="Silver Coin")
        unknown = _ensure_unknown_asset(client)
        usd_id, eur_id, gold_id, silver_id, unk_id = (
            usd["id"],
            eur["id"],
            gold["id"],
            silver["id"],
            unknown["id"],
        )

        _set_base_asset(client, usd_id)
        _create_rate(client, eur_id, "2", quote_asset_id=usd_id, as_of=EARLY)

        # Clean baseline with no unknown or unrated holdings.
        acct_clean = _create_account(
            client,
            name="Clean Cash",
            initial_holdings=[{"asset_id": usd_id, "quantity": "50", "as_of": EARLY}],
        )
        baseline = client.get("/api/funds/evaluation").json()
        _assert_evaluation_shape(baseline)
        assert _by_id(baseline["accounts"])[acct_clean["id"]]["unknown_asset_ids"] == []
        assert baseline["unallocated"]["unknown_asset_ids"] == []
        assert baseline["unallocated"]["missing_rate_asset_ids"] == []
        assert baseline["unallocated"]["is_valuation_complete"] is True
        assert baseline["unallocated"]["valued_total"] == "50"

        # Exclude clean account so subsequent assertions focus sharply on the unknown/unrated graph.
        assert (
            client.put(
                f"/api/funds/settings/accounts/{acct_clean['id']}",
                json={"included": False},
            ).status_code
            == 200
        )

        # Build multi-account graph covering rated, unrated, positive unknown, negative unknown,
        # deduplication across accounts, percent/remainder/asset/fixed edges, and unallocated.
        acct_mix = _create_account(
            client,
            name="Mixed Brokerage",
            initial_holdings=[
                {"asset_id": usd_id, "quantity": "100", "as_of": EARLY},
                {"asset_id": eur_id, "quantity": "10", "as_of": EARLY},
                {"asset_id": gold_id, "quantity": "4", "as_of": EARLY},
                {"asset_id": unk_id, "quantity": "20", "as_of": EARLY},
            ],
        )
        acct_extra = _create_account(
            client,
            name="Extra Unallocated",
            initial_holdings=[
                {"asset_id": unk_id, "quantity": "7", "as_of": EARLY},
                {"asset_id": silver_id, "quantity": "3", "as_of": EARLY},
            ],
        )
        acct_debt = _create_account(
            client,
            name="Unknown Credit Line",
            initial_holdings=[{"asset_id": unk_id, "quantity": "-4", "as_of": EARLY}],
        )
        acct_fixed = _create_account(
            client,
            name="Fixed Plus Remainder",
            initial_holdings=[
                {"asset_id": usd_id, "quantity": "60", "as_of": EARLY},
                {"asset_id": unk_id, "quantity": "9", "as_of": EARLY},
            ],
        )

        pool_hub = _create_node(client, "/api/allocation-pools", "Hub Pool")
        fund_mixed = _create_node(client, "/api/funds", "Mixed Fund")
        fund_usd_only = _create_node(client, "/api/funds", "USD Only Fund")
        fund_unrated_only = _create_node(client, "/api/funds", "Gold Only Fund")
        fund_eur_unk = _create_node(client, "/api/funds", "EUR + Unknown Fund")
        fund_neg_unk = _create_node(client, "/api/funds", "Negative Unknown Fund")
        fund_fixed_usd = _create_node(client, "/api/funds", "Fixed Claim Fund")
        fund_fixed_rem = _create_node(client, "/api/funds", "Fixed Remainder Fund")

        mix_edges = _replace_rules(
            client,
            f"/api/accounts/{acct_mix['id']}/allocation-rules",
            {"rule_kind": "percent", "percent": "25", "target_fund_id": fund_mixed},
            {"rule_kind": "percent", "percent": "50", "target_pool_id": pool_hub},
        )
        hub_edges = _replace_rules(
            client,
            f"/api/allocation-pools/{pool_hub}/allocation-rules",
            {
                "rule_kind": "asset",
                "asset_id": usd_id,
                "target_fund_id": fund_usd_only,
            },
            {
                "rule_kind": "asset",
                "asset_id": gold_id,
                "target_fund_id": fund_unrated_only,
            },
            {"rule_kind": "remainder", "target_fund_id": fund_eur_unk},
        )
        debt_edges = _replace_rules(
            client,
            f"/api/accounts/{acct_debt['id']}/allocation-rules",
            {"rule_kind": "remainder", "target_fund_id": fund_neg_unk},
        )
        fixed_edges = _replace_rules(
            client,
            f"/api/accounts/{acct_fixed['id']}/allocation-rules",
            {
                "rule_kind": "fixed",
                "asset_id": usd_id,
                "quantity": "40",
                "target_fund_id": fund_fixed_usd,
            },
            {"rule_kind": "remainder", "target_fund_id": fund_fixed_rem},
        )

        prev_head = _head_commit_id(client)
        eval_resp = client.get("/api/funds/evaluation")
        assert eval_resp.status_code == 200, eval_resp.text
        graph = eval_resp.json()
        _assert_evaluation_shape(graph)

        accounts = _by_id(graph["accounts"])
        pools = _by_id(graph["pools"])
        funds = _by_id(graph["funds"])
        edges = _by_id(graph["edges"])
        unallocated = graph["unallocated"]

        # Account acct_mix: USD 100 + EUR 10*2 = 120; gold -> missing_rate; unknown -> unknown_asset_ids.
        row_mix = accounts[acct_mix["id"]]
        assert _nonzero_holdings(row_mix) == {
            str(usd_id): "100",
            str(eur_id): "10",
            str(gold_id): "4",
            str(unk_id): "20",
        }
        assert row_mix["valued_total"] == "120"
        assert row_mix["missing_rate_asset_ids"] == [gold_id]
        assert row_mix["unknown_asset_ids"] == [unk_id]
        assert row_mix["is_valuation_complete"] is False

        # Pool hub (50% of acct_mix).
        row_hub = pools[pool_hub]
        assert _nonzero_holdings(row_hub) == {
            str(usd_id): "50",
            str(eur_id): "5",
            str(gold_id): "2",
            str(unk_id): "10",
        }
        assert row_hub["valued_total"] == "60"
        assert row_hub["missing_rate_asset_ids"] == [gold_id]
        assert row_hub["unknown_asset_ids"] == [unk_id]
        assert row_hub["is_valuation_complete"] is False

        # Fund with ONLY rated USD -> complete valuation!
        assert _nonzero_holdings(funds[fund_usd_only]) == {str(usd_id): "50"}
        assert funds[fund_usd_only]["valued_total"] == "50"
        assert funds[fund_usd_only]["missing_rate_asset_ids"] == []
        assert funds[fund_usd_only]["unknown_asset_ids"] == []
        assert funds[fund_usd_only]["is_valuation_complete"] is True

        # Fund with ONLY unrated real asset (gold) -> missing_rate only, unknown empty.
        assert _nonzero_holdings(funds[fund_unrated_only]) == {str(gold_id): "2"}
        assert funds[fund_unrated_only]["valued_total"] == "0"
        assert funds[fund_unrated_only]["missing_rate_asset_ids"] == [gold_id]
        assert funds[fund_unrated_only]["unknown_asset_ids"] == []
        assert funds[fund_unrated_only]["is_valuation_complete"] is False

        # Fund with rated EUR + unknown -> valued_total counts EUR only, missing_rate EMPTY, unknown populated, incomplete!
        assert _nonzero_holdings(funds[fund_eur_unk]) == {
            str(eur_id): "5",
            str(unk_id): "10",
        }
        assert funds[fund_eur_unk]["valued_total"] == "10"
        assert funds[fund_eur_unk]["missing_rate_asset_ids"] == []
        assert funds[fund_eur_unk]["unknown_asset_ids"] == [unk_id]
        assert funds[fund_eur_unk]["is_valuation_complete"] is False

        # Fund with 25% mixed slice -> both missing_rate and unknown populated.
        assert _nonzero_holdings(funds[fund_mixed]) == {
            str(usd_id): "25",
            str(eur_id): "2.5",
            str(gold_id): "1",
            str(unk_id): "5",
        }
        assert funds[fund_mixed]["valued_total"] == "30"
        assert funds[fund_mixed]["missing_rate_asset_ids"] == [gold_id]
        assert funds[fund_mixed]["unknown_asset_ids"] == [unk_id]
        assert funds[fund_mixed]["is_valuation_complete"] is False

        # Negative unknown balance propagates through remainder edge cleanly.
        assert _nonzero_holdings(funds[fund_neg_unk]) == {str(unk_id): "-4"}
        assert funds[fund_neg_unk]["valued_total"] == "0"
        assert funds[fund_neg_unk]["missing_rate_asset_ids"] == []
        assert funds[fund_neg_unk]["unknown_asset_ids"] == [unk_id]
        assert funds[fund_neg_unk]["is_valuation_complete"] is False

        # Fixed USD claim gets clean complete USD; remainder gets leftover USD + full unknown.
        assert _nonzero_holdings(funds[fund_fixed_usd]) == {str(usd_id): "40"}
        assert funds[fund_fixed_usd]["valued_total"] == "40"
        assert funds[fund_fixed_usd]["missing_rate_asset_ids"] == []
        assert funds[fund_fixed_usd]["unknown_asset_ids"] == []
        assert funds[fund_fixed_usd]["is_valuation_complete"] is True

        assert _nonzero_holdings(funds[fund_fixed_rem]) == {
            str(usd_id): "20",
            str(unk_id): "9",
        }
        assert funds[fund_fixed_rem]["valued_total"] == "20"
        assert funds[fund_fixed_rem]["missing_rate_asset_ids"] == []
        assert funds[fund_fixed_rem]["unknown_asset_ids"] == [unk_id]
        assert funds[fund_fixed_rem]["is_valuation_complete"] is False

        # EvaluatedEdgeOut rows match their routed baskets.
        edge_to_eur_unk = next(
            e["id"] for e in hub_edges if e["target_fund_id"] == fund_eur_unk
        )
        assert edges[edge_to_eur_unk]["valued_total"] == "10"
        assert edges[edge_to_eur_unk]["missing_rate_asset_ids"] == []
        assert edges[edge_to_eur_unk]["unknown_asset_ids"] == [unk_id]
        assert edges[edge_to_eur_unk]["is_valuation_complete"] is False

        edge_to_usd_only = next(
            e["id"] for e in hub_edges if e["target_fund_id"] == fund_usd_only
        )
        assert edges[edge_to_usd_only]["unknown_asset_ids"] == []
        assert edges[edge_to_usd_only]["is_valuation_complete"] is True

        edge_to_mixed = next(
            e["id"] for e in mix_edges if e["target_fund_id"] == fund_mixed
        )
        assert edges[edge_to_mixed]["missing_rate_asset_ids"] == [gold_id]
        assert edges[edge_to_mixed]["unknown_asset_ids"] == [unk_id]

        assert edges[debt_edges[0]["id"]]["unknown_asset_ids"] == [unk_id]
        assert edges[debt_edges[0]["id"]]["missing_rate_asset_ids"] == []

        edge_fixed_rem = next(
            e["id"] for e in fixed_edges if e["target_fund_id"] == fund_fixed_rem
        )
        assert edges[edge_fixed_rem]["unknown_asset_ids"] == [unk_id]
        assert edges[edge_fixed_rem]["missing_rate_asset_ids"] == []

        # Unallocated combines remaining 25% of acct_mix + all of acct_extra (deduplicating unk_id!).
        assert _nonzero_holdings(unallocated) == {
            str(usd_id): "25",
            str(eur_id): "2.5",
            str(gold_id): "1",
            str(silver_id): "3",
            str(unk_id): "12",
        }
        assert unallocated["valued_total"] == "30"
        assert unallocated["missing_rate_asset_ids"] == sorted([gold_id, silver_id])
        assert unallocated["unknown_asset_ids"] == [unk_id]
        assert unallocated["is_valuation_complete"] is False
        sources_by_account = {
            s["source_account_id"]: _nonzero_holdings(s)
            for s in unallocated["sources"]
            if s.get("source_account_id") is not None
        }
        assert sources_by_account[acct_mix["id"]] == {
            str(usd_id): "25",
            str(eur_id): "2.5",
            str(gold_id): "1",
            str(unk_id): "5",
        }
        assert sources_by_account[acct_extra["id"]] == {
            str(unk_id): "7",
            str(silver_id): "3",
        }

        # Per-asset conservation across all terminal baskets (funds + unallocated).
        terminal_baskets = [*graph["funds"], unallocated]
        for asset_id, expected_total in (
            (usd_id, Decimal(160)),
            (eur_id, Decimal(10)),
            (gold_id, Decimal(4)),
            (silver_id, Decimal(3)),
            (unk_id, Decimal(32)),
        ):
            conserved = sum(
                (
                    Decimal(basket["holdings"].get(str(asset_id), "0"))
                    for basket in terminal_baskets
                ),
                Decimal(0),
            )
            assert conserved == expected_total, (asset_id, conserved, expected_total)

        # Explicit valid non-base quote_asset_id (EUR): EUR valued at 1, USD inverted to 0.5, unknown still in unknown_asset_ids.
        eur_eval = client.get(
            "/api/funds/evaluation", params={"quote_asset_id": eur_id}
        ).json()
        _assert_evaluation_shape(eur_eval)
        eur_fund_row = _by_id(eur_eval["funds"])[fund_eur_unk]
        assert eur_fund_row["valued_total"] == "5"
        assert eur_fund_row["missing_rate_asset_ids"] == []
        assert eur_fund_row["unknown_asset_ids"] == [unk_id]
        assert eur_fund_row["is_valuation_complete"] is False

        # Historical as_of before any snapshot -> all empty, unknown_asset_ids=[], complete=True.
        pre_history = client.get(
            "/api/funds/evaluation", params={"as_of": "2025-12-31T23:59:59Z"}
        ).json()
        _assert_evaluation_shape(pre_history)
        assert pre_history["unallocated"]["unknown_asset_ids"] == []
        assert pre_history["unallocated"]["is_valuation_complete"] is True
        assert all(row["unknown_asset_ids"] == [] for row in pre_history["funds"])
        assert all(row["is_valuation_complete"] is True for row in pre_history["funds"])

        assert _head_commit_id(client) == prev_head

        # Zeroing out an unknown holding via snapshot removes it from unknown_asset_ids at/after LATE,
        # while historical as_of=EARLY still reports it.
        debt_holding_id = acct_debt["holdings"][0]["id"]
        zero_snap = client.post(
            f"/api/accounts/{acct_debt['id']}/holdings/{debt_holding_id}/snapshots",
            json={"quantity": "0", "as_of": LATE},
        )
        assert zero_snap.status_code == 201, zero_snap.text

        latest_eval = client.get("/api/funds/evaluation").json()
        _assert_evaluation_shape(latest_eval)
        debt_fund_latest = _by_id(latest_eval["funds"])[fund_neg_unk]
        assert _nonzero_holdings(debt_fund_latest) == {}
        assert debt_fund_latest["unknown_asset_ids"] == []
        assert debt_fund_latest["missing_rate_asset_ids"] == []
        assert debt_fund_latest["is_valuation_complete"] is True

        early_eval = client.get("/api/funds/evaluation", params={"as_of": EARLY}).json()
        debt_fund_early = _by_id(early_eval["funds"])[fund_neg_unk]
        assert _nonzero_holdings(debt_fund_early) == {str(unk_id): "-4"}
        assert debt_fund_early["unknown_asset_ids"] == [unk_id]
        assert debt_fund_early["is_valuation_complete"] is False


# ---------------------------------------------------------------------------
# 6. In-place holding asset editing (PATCH /api/accounts/{id}/holdings/{hid})
# ---------------------------------------------------------------------------


def test_holding_asset_edit_preserves_snapshots_updates_ledger_and_funds_evaluation(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _fresh_empty_client(
        tmp_path_factory, log_filename="holding-asset-edit-happy.log"
    ) as client:
        usd = _create_asset(client, name="US Dollar", symbol="USD")
        eur = _create_asset(client, name="Euro", symbol="EUR")
        unrated = _create_asset(client, name="Private Equity")
        unknown = _ensure_unknown_asset(client)

        _set_base_asset(client, usd["id"])
        _create_rate(client, eur["id"], "2", quote_asset_id=usd["id"], as_of=EARLY)

        acct = _create_account(
            client,
            name="Imported Vault",
            initial_holdings=[
                {
                    "asset_id": unknown["id"],
                    "quantity": "10",
                    "as_of": EARLY,
                    "notes": "Imported balance",
                    "note": "Initial import",
                }
            ],
        )
        acct_id = acct["id"]
        holding = acct["holdings"][0]
        holding_id = holding["id"]

        # Record two additional snapshots so we can verify full snapshot history stays attached.
        for qty, ts, snap_note in (
            ("15", MID, "Mid-period sync"),
            ("25.5", LATE, "Latest sync"),
        ):
            snap_resp = client.post(
                f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
                json={"quantity": qty, "as_of": ts, "note": snap_note},
            )
            assert snap_resp.status_code == 201, snap_resp.text

        holding_before = client.get(f"/api/accounts/{acct_id}").json()["holdings"][0]
        snaps_before = client.get(
            f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots"
        ).json()
        assert len(snaps_before) == 3
        for snap in snaps_before:
            _assert_snapshot_shape(snap)
            assert snap["holding_id"] == holding_id

        # Funds evaluation initially flags unknown_asset_ids=[unknown["id"]].
        eval_unknown = client.get("/api/funds/evaluation").json()
        _assert_evaluation_shape(eval_unknown)
        assert eval_unknown["unallocated"]["unknown_asset_ids"] == [unknown["id"]]
        assert eval_unknown["unallocated"]["missing_rate_asset_ids"] == []
        assert eval_unknown["unallocated"]["valued_total"] == "0"
        assert eval_unknown["unallocated"]["is_valuation_complete"] is False

        # No-op PATCHes across a second boundary record 0 commits and keep updated_at unchanged.
        time.sleep(1.1)
        prev_head = _head_commit_id(client)
        for noop_payload in (
            {"asset_id": unknown["id"]},
            {
                "asset_id": unknown["id"],
                "notes": "Imported balance",
                "reason": "Idempotent patch",
            },
            {},
        ):
            noop_resp = client.patch(
                f"/api/accounts/{acct_id}/holdings/{holding_id}",
                json=noop_payload,
            )
            assert noop_resp.status_code == 200, (noop_payload, noop_resp.text)
            assert noop_resp.json() == holding_before
        assert _head_commit_id(client) == prev_head

        # 1) Edit asset_id alone (unknown -> unrated) with custom reason.
        prev_head = _head_commit_id(client)
        patch_asset_resp = client.patch(
            f"/api/accounts/{acct_id}/holdings/{holding_id}",
            json={
                "asset_id": unrated["id"],
                "reason": "  Identify imported asset  ",
            },
        )
        assert patch_asset_resp.status_code == 200, patch_asset_resp.text
        after_unrated = patch_asset_resp.json()
        _assert_holding_shape(after_unrated)
        assert after_unrated["id"] == holding_id
        assert after_unrated["account_id"] == acct_id
        assert after_unrated["asset"] == unrated
        assert after_unrated["quantity"] == "25.5"
        assert after_unrated["as_of"] == LATE
        assert after_unrated["notes"] == "Imported balance"
        assert after_unrated["created_at"] == holding_before["created_at"]
        assert after_unrated["updated_at"] > holding_before["updated_at"]

        commit_unrated = _assert_new_commit(
            client, prev_head, expected_reason="Identify imported asset"
        )
        patch_row = next(
            p
            for p in commit_unrated["patches"]
            if p["table_name"] in HOLDING_TABLES
            and p["op"] == "update"
            and str(p["row_pk"]) == str(holding_id)
        )
        assert patch_row["diff"]["asset_id"] == {
            "old": unknown["id"],
            "new": unrated["id"],
        }
        assert "updated_at" in patch_row["diff"]

        # Snapshots remain completely intact on holding_id.
        assert (
            client.get(
                f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots"
            ).json()
            == snaps_before
        )
        assert (
            client.get(f"/api/accounts/{acct_id}").json()["holdings"][0]
            == after_unrated
        )

        # Funds evaluation flips from unknown_asset_ids to missing_rate_asset_ids.
        eval_unrated = client.get("/api/funds/evaluation").json()
        _assert_evaluation_shape(eval_unrated)
        assert eval_unrated["unallocated"]["unknown_asset_ids"] == []
        assert eval_unrated["unallocated"]["missing_rate_asset_ids"] == [unrated["id"]]
        assert eval_unrated["unallocated"]["valued_total"] == "0"
        assert eval_unrated["unallocated"]["is_valuation_complete"] is False

        # 2) Edit asset_id and notes together (unrated -> eur) with default reason.
        time.sleep(1.1)
        prev_head = _head_commit_id(client)
        patch_both_resp = client.patch(
            f"/api/accounts/{acct_id}/holdings/{holding_id}",
            json={
                "asset_id": eur["id"],
                "notes": "  Confirmed Euro position  ",
            },
        )
        assert patch_both_resp.status_code == 200, patch_both_resp.text
        after_eur = patch_both_resp.json()
        _assert_holding_shape(after_eur)
        assert after_eur["asset"] == eur
        assert after_eur["notes"] == "Confirmed Euro position"
        assert after_eur["quantity"] == "25.5"
        assert after_eur["as_of"] == LATE
        assert after_eur["created_at"] == holding_before["created_at"]
        assert after_eur["updated_at"] > after_unrated["updated_at"]

        commit_eur = _assert_new_commit(
            client, prev_head, expected_reason="Update holding"
        )
        eur_patch = next(
            p
            for p in commit_eur["patches"]
            if p["table_name"] in HOLDING_TABLES
            and p["op"] == "update"
            and str(p["row_pk"]) == str(holding_id)
        )
        assert eur_patch["diff"]["asset_id"] == {
            "old": unrated["id"],
            "new": eur["id"],
        }
        assert eur_patch["diff"]["notes"] == {
            "old": "Imported balance",
            "new": "Confirmed Euro position",
        }
        assert (
            client.get(
                f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots"
            ).json()
            == snaps_before
        )

        # Funds evaluation is now completely valued: 25.5 EUR * 2 USD/EUR = 51 USD!
        eval_eur = client.get("/api/funds/evaluation").json()
        _assert_evaluation_shape(eval_eur)
        assert eval_eur["unallocated"]["unknown_asset_ids"] == []
        assert eval_eur["unallocated"]["missing_rate_asset_ids"] == []
        assert eval_eur["unallocated"]["valued_total"] == "51"
        assert eval_eur["unallocated"]["is_valuation_complete"] is True

        # 3) Same asset_id + changed notes IS a real change (1 commit).
        prev_head = _head_commit_id(client)
        clear_notes_resp = client.patch(
            f"/api/accounts/{acct_id}/holdings/{holding_id}",
            json={
                "asset_id": eur["id"],
                "notes": None,
                "reason": "Clear holding notes",
            },
        )
        assert clear_notes_resp.status_code == 200, clear_notes_resp.text
        assert clear_notes_resp.json()["asset"] == eur
        assert clear_notes_resp.json()["notes"] is None
        _assert_new_commit(client, prev_head, expected_reason="Clear holding notes")

        # 4) Changed asset_id + unchanged notes (None) IS a real change (1 commit).
        prev_head = _head_commit_id(client)
        to_usd_resp = client.patch(
            f"/api/accounts/{acct_id}/holdings/{holding_id}",
            json={
                "asset_id": usd["id"],
                "notes": None,
                "reason": "Switch holding to USD",
            },
        )
        assert to_usd_resp.status_code == 200, to_usd_resp.text
        assert to_usd_resp.json()["asset"] == usd
        assert to_usd_resp.json()["notes"] is None
        _assert_new_commit(client, prev_head, expected_reason="Switch holding to USD")
        assert (
            client.get(
                f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots"
            ).json()
            == snaps_before
        )

        # 5) Previous asset slot (unknown_id) is now freed on this account and can be added fresh.
        readd_unknown = client.post(
            f"/api/accounts/{acct_id}/holdings",
            json={"asset_id": unknown["id"], "quantity": "5", "as_of": LATE},
        )
        assert readd_unknown.status_code == 201, readd_unknown.text
        assert readd_unknown.json()["asset"] == unknown


def test_holding_asset_edit_validation_not_found_and_conflict_guards(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with _fresh_empty_client(
        tmp_path_factory, log_filename="holding-asset-edit-guards.log"
    ) as client:
        usd = _create_asset(client, name="US Dollar", symbol="USD")
        eur = _create_asset(client, name="Euro", symbol="EUR")
        vti = _create_asset(client, name="Vanguard VTI", symbol="VTI")
        unknown = _ensure_unknown_asset(client)

        acct1 = _create_account(
            client,
            name="Primary Account",
            initial_holdings=[
                {
                    "asset_id": usd["id"],
                    "quantity": "100",
                    "as_of": EARLY,
                    "notes": "USD cash",
                },
                {
                    "asset_id": eur["id"],
                    "quantity": "50",
                    "as_of": EARLY,
                },
            ],
        )
        acct2 = _create_account(
            client,
            name="Other Account",
            initial_holdings=[
                {"asset_id": vti["id"], "quantity": "10", "as_of": EARLY}
            ],
        )

        h_usd = next(h for h in acct1["holdings"] if h["asset"]["id"] == usd["id"])
        h_vti_other = acct2["holdings"][0]
        h_usd_url = f"/api/accounts/{acct1['id']}/holdings/{h_usd['id']}"

        prev_head = _head_commit_id(client)

        # 422 validation errors: explicit null asset_id, non-strict-int types, extra keys, bad reason.
        invalid_bodies: list[dict[str, Any]] = [
            {"asset_id": None},
            {"asset_id": None, "notes": "still rejected"},
            {"asset_id": str(vti["id"])},
            {"asset_id": True},
            {"asset_id": False},
            {"asset_id": 1.5},
            {"asset_id": [vti["id"]]},
            {"asset_id": vti["id"], "extra": 1},
            {"asset_id": vti["id"], "quantity": "999"},
            {"asset_id": vti["id"], "reason": ""},
            {"asset_id": vti["id"], "reason": "   "},
            {"asset_id": vti["id"], "reason": "R" * 201},
        ]
        for body in invalid_bodies:
            resp = client.patch(h_usd_url, json=body)
            assert resp.status_code == 422, (body, resp.text)

        # 404 for unknown or out-of-int64 account_id, holding_id, mismatched pair, or asset_id.
        for bad_account_id in (99999999, INT64_MAX + 1, INT64_MIN - 1):
            resp = client.patch(
                f"/api/accounts/{bad_account_id}/holdings/{h_usd['id']}",
                json={"asset_id": vti["id"]},
            )
            assert resp.status_code == 404, (bad_account_id, resp.text)

        for bad_holding_id in (99999999, INT64_MAX + 1, INT64_MIN - 1):
            resp = client.patch(
                f"/api/accounts/{acct1['id']}/holdings/{bad_holding_id}",
                json={"asset_id": vti["id"]},
            )
            assert resp.status_code == 404, (bad_holding_id, resp.text)

        # Holding belongs to acct2, not acct1 -> 404.
        assert (
            client.patch(
                f"/api/accounts/{acct1['id']}/holdings/{h_vti_other['id']}",
                json={"asset_id": unknown["id"]},
            ).status_code
            == 404
        )

        for bad_asset_id in (
            99999999,
            0,
            -1,
            INT64_MAX + 1,
            INT64_MIN - 1,
            999999999999999999999999,
        ):
            resp = client.patch(h_usd_url, json={"asset_id": bad_asset_id})
            assert resp.status_code == 404, (bad_asset_id, resp.text)

        # 409 Conflict when target asset is already held by the same account (uq_holding_account_asset).
        for dup_body in (
            {"asset_id": eur["id"]},
            {"asset_id": eur["id"], "notes": "should not apply"},
        ):
            resp = client.patch(h_usd_url, json=dup_body)
            assert resp.status_code == 409, (dup_body, resp.text)

        assert _head_commit_id(client) == prev_head
        refreshed_acct1 = client.get(f"/api/accounts/{acct1['id']}").json()
        refreshed_h_usd = next(
            h for h in refreshed_acct1["holdings"] if h["id"] == h_usd["id"]
        )
        assert refreshed_h_usd == h_usd

        # Changing to an asset held by a DIFFERENT account (acct2 holds VTI) succeeds.
        cross_acct_resp = client.patch(h_usd_url, json={"asset_id": vti["id"]})
        assert cross_acct_resp.status_code == 200, cross_acct_resp.text
        assert cross_acct_resp.json()["asset"] == vti

        # Archived account blocks asset_id edits with 409 and records no commit.
        assert (
            client.patch(
                f"/api/accounts/{acct1['id']}", json={"status": "archived"}
            ).status_code
            == 200
        )
        archived_head = _head_commit_id(client)
        for blocked_body in (
            {"asset_id": usd["id"]},
            {"asset_id": vti["id"]},
            {"asset_id": unknown["id"], "notes": "blocked"},
        ):
            resp = client.patch(h_usd_url, json=blocked_body)
            assert resp.status_code == 409, (blocked_body, resp.text)
        assert _head_commit_id(client) == archived_head

        # Unarchiving re-enables editing holding.asset_id (including to the unknown placeholder).
        assert (
            client.patch(
                f"/api/accounts/{acct1['id']}", json={"status": "active"}
            ).status_code
            == 200
        )
        reopened = client.patch(
            h_usd_url,
            json={
                "asset_id": unknown["id"],
                "reason": "Assign unknown after unarchive",
            },
        )
        assert reopened.status_code == 200, reopened.text
        assert reopened.json()["asset"] == unknown
