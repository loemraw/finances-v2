"""Exercise Funds through the live API with a fresh ledger per scenario."""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from .conftest import LiveStack, run_live_stack
from .test_accounts import (
    _assert_new_commit,
    _create_account,
    _create_asset,
    _head_commit_id,
)
from .test_asset_rates import _create_rate, _set_base_asset

EVAL = "/api/funds/evaluation"
SETTINGS = "/api/funds/settings/accounts"
EDGES = "/api/allocation-edges"
POOLS = "/api/allocation-pools"
FUNDS = "/api/funds"
EARLY = "2024-01-01T00:00:00Z"
LATE = "2024-02-01T00:00:00Z"


@pytest.fixture
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[httpx.Client]:
    with (
        run_live_stack(
            tmp_path_factory, seed_profile="empty", log_filename="funds.log"
        ) as stack,
        httpx.Client(base_url=stack.app_url, timeout=10) as api,
    ):
        yield api


def _get(client: httpx.Client, path: str, **params: Any) -> Any:
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _node(client: httpx.Client, path: str, name: str) -> int:
    before = _head_commit_id(client)
    response = client.post(path, json={"name": name})
    assert response.status_code == 201, response.text
    _assert_new_commit(client, before)
    return int(response.json()["id"])


def _account(client: httpx.Client, name: str, quantities: dict[int, str]) -> int:
    holdings = [
        {"asset_id": key, "quantity": qty, "as_of": EARLY}
        for key, qty in quantities.items()
    ]
    return int(_create_account(client, name=name, initial_holdings=holdings)["id"])


def _rules(
    client: httpx.Client, path: str, *rules: dict[str, Any]
) -> list[dict[str, Any]]:
    before = _head_commit_id(client)
    response = client.put(path, json={"rules": rules, "reason": "Route savings"})
    assert response.status_code == 200, response.text
    _assert_new_commit(client, before, expected_reason="Route savings")
    edges = response.json()
    assert isinstance(edges, list) and len(edges) == len(rules)
    return edges


def _by_id(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    result = {row["id"]: row for row in rows}
    assert len(result) == len(rows)
    return result


def _basket(row: dict[str, Any]) -> dict[str, str]:
    return {key: value for key, value in row["holdings"].items() if value != "0"}


@pytest.mark.parametrize("path", [FUNDS, POOLS])
def test_node_lifecycle(client: httpx.Client, path: str) -> None:
    assert _get(client, path) == []
    url = f"{path}/{_node(client, path, 'Reserve')}"
    node = _get(client, url)
    assert node["sort_order"] == 0 and node["status"] == "active"
    before = _head_commit_id(client)
    duplicate = client.post(path, json={"name": "RESERVE"})
    assert 400 <= duplicate.status_code < 500
    assert _head_commit_id(client) == before
    edits = {"name": "Emergency", "notes": "For repairs", "sort_order": 3}
    changed = client.patch(url, json=edits)
    assert changed.status_code == 200
    assert edits.items() <= changed.json().items()
    assert _get(client, path) == [changed.json()]
    _assert_new_commit(client, before)
    archived = client.patch(url, json={"status": "archived"})
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived" and archived.json()["archived_at"]
    assert _get(client, path) == []
    assert _get(client, path, include_archived=True) == [archived.json()]


def test_eligibility_and_archive_guards(client: httpx.Client) -> None:
    asset = _create_asset(client)["id"]
    acct = _account(client, "Cash", {asset: "13"})
    account = f"/api/accounts/{acct}"
    setting = f"{SETTINGS}/{acct}"
    expected = {"account_id": acct, "account_name": "Cash", "included": True}
    assert _get(client, SETTINGS) == [expected]
    assert client.get(EVAL).status_code == 422
    full = {str(asset): "13"}
    graph = _get(client, EVAL, quote_asset_id=asset)
    assert graph["funds"] == []
    assert _basket(graph["unallocated"]) == full
    assert graph["unallocated"]["valued_total"] == "13"
    pool = _node(client, POOLS, "Merge")
    fund = _node(client, FUNDS, "Bills")
    pool_url = f"{POOLS}/{pool}"
    fund_url = f"{FUNDS}/{fund}"
    incoming = {"rule_kind": "remainder", "target_pool_id": pool}
    outgoing = {"rule_kind": "remainder", "target_fund_id": fund}
    rules = f"{account}/allocation-rules"
    split = f"{pool_url}/allocation-rules"
    archive = {"status": "archived"}
    _rules(client, rules, incoming)
    before = _head_commit_id(client)
    assert client.patch(account, json=archive).status_code == 409
    assert client.patch(pool_url, json=archive).status_code == 409
    assert client.put(setting, json={"included": False}).status_code == 409
    assert _head_commit_id(client) == before
    assert _rules(client, rules) == []
    _rules(client, split, outgoing)
    assert client.patch(pool_url, json=archive).status_code == 409
    assert client.patch(fund_url, json=archive).status_code == 409
    _rules(client, split)
    for url, rule in [(pool_url, incoming), (fund_url, outgoing)]:
        assert client.patch(url, json=archive).status_code == 200
        assert client.put(rules, json={"rules": [rule]}).status_code == 409
    _set_base_asset(client, asset)
    for included in [False, True]:
        before = _head_commit_id(client)
        changed = client.put(
            setting, json={"included": included, "reason": "Adjust scope"}
        )
        assert changed.status_code == 200
        _assert_new_commit(client, before, expected_reason="Adjust scope")
        assert changed.json() == {**expected, "included": included}
        assert _get(client, SETTINGS) == [changed.json()]
        graph = _get(client, EVAL)
        assert (acct in _by_id(graph["accounts"])) == included
        assert _basket(graph["unallocated"]) == (full if included else {})
        if not included:
            assert client.put(rules, json={"rules": []}).status_code == 409
    assert client.patch(account, json=archive).status_code == 200
    assert client.put(rules, json={"rules": []}).status_code == 409
    assert _basket(_get(client, EVAL)["unallocated"]) == {}


def test_invalid_replacement_is_atomic(client: httpx.Client) -> None:
    asset = _create_asset(client)["id"]
    acct = _account(client, "Savings", {asset: "5"})
    fund = _node(client, FUNDS, "Home")
    a, b, c = [_node(client, POOLS, name) for name in ["A", "B", "C"]]
    for source, target in [(a, b), (b, c)]:
        _rules(
            client,
            f"{POOLS}/{source}/allocation-rules",
            {"rule_kind": "remainder", "target_pool_id": target},
        )
    path = f"{POOLS}/{c}/allocation-rules"
    rest = {"rule_kind": "remainder", "target_fund_id": fund}
    _rules(client, path, rest)
    account_path = f"/api/accounts/{acct}/allocation-rules"
    _rules(client, account_path, {"rule_kind": "remainder", "target_pool_id": a})
    before = _head_commit_id(client)
    saved = _get(client, EDGES)
    asset_rule = {**rest, "rule_kind": "asset", "asset_id": asset}
    fixed = {**asset_rule, "rule_kind": "fixed", "quantity": "1"}
    percent = {**rest, "rule_kind": "percent", "percent": "50"}
    for url in [path, account_path]:
        for invalid in [
            [asset_rule, fixed],
            [percent, fixed],
            [asset_rule, percent],
            [rest, rest],
            [asset_rule, asset_rule],
            [{**fixed, "quantity": "0"}],
            [{**fixed, "quantity": "-1"}],
            [{**percent, "percent": "0"}],
            [{**percent, "percent": "101"}],
            [percent, {**percent, "percent": "50.000000000000000001"}],
            [{**percent, "percent": "100"}, rest],
            [{**rest, "asset_id": asset}],
            [{**rest, "target_pool_id": a}],
            [{"rule_kind": "remainder"}],
        ]:
            response = client.put(url, json={"rules": invalid})
            assert response.status_code == 422, (invalid, response.text)
        for field in ["target_pool_id", "target_fund_id"]:
            missing = {"rule_kind": "remainder", field: 999999}
            assert client.put(url, json={"rules": [missing]}).status_code == 404
    for target in [a, c]:
        cycle = {"rule_kind": "remainder", "target_pool_id": target}
        assert client.put(path, json={"rules": [cycle]}).status_code == 422
    assert _head_commit_id(client) == before
    assert _by_id(_get(client, EDGES)) == _by_id(saved)


def test_merge_waterfall_and_unallocated_sources(client: httpx.Client) -> None:
    cash, debt, stock = [_create_asset(client)["id"] for _ in range(3)]
    _set_base_asset(client, cash)
    one = _account(client, "One", {cash: "10", debt: "-3", stock: "7"})
    two = _account(client, "Two", {cash: "6"})
    reserve = _node(client, FUNDS, "Reserve")
    savings = _node(client, FUNDS, "Savings")
    surplus = _node(client, POOLS, "Surplus")
    merge = _node(client, POOLS, "Merge")
    route = {"rule_kind": "asset", "target_pool_id": merge}
    first = _rules(
        client,
        f"/api/accounts/{one}/allocation-rules",
        {**route, "asset_id": cash},
        {**route, "asset_id": debt},
    )
    second = _rules(
        client,
        f"/api/accounts/{two}/allocation-rules",
        {"rule_kind": "remainder", "target_pool_id": merge},
    )
    fixed = {"rule_kind": "fixed", "target_fund_id": reserve, "asset_id": cash}
    path = f"{POOLS}/{merge}/allocation-rules"
    remainder = {"rule_kind": "remainder", "target_pool_id": surplus}
    split = _rules(
        client,
        f"{POOLS}/{surplus}/allocation-rules",
        {"rule_kind": "percent", "percent": "25", "target_fund_id": savings},
    )
    claims = _rules(
        client, path, {**fixed, "quantity": "11"}, remainder, {**fixed, "quantity": "9"}
    )
    for params, expected in [
        ({"source_account_id": one}, first),
        ({"target_pool_id": merge}, first + second),
        ({"source_pool_id": merge}, claims),
        ({"target_fund_id": savings}, split),
    ]:
        assert _by_id(_get(client, EDGES, **params)) == _by_id(expected)
    priority = {
        edge["priority"]: edge for edge in claims if edge["rule_kind"] == "fixed"
    }
    assert priority[1]["quantity"] == "11" and priority[2]["quantity"] == "9"
    graph = _get(client, EVAL)
    edges = _by_id(graph["edges"])
    short = priority[2]["id"]
    assert _basket(edges[short]) == {str(cash): "5"}
    assert edges[short]["shortfall_quantity"] == "4"
    assert any(
        w["code"] == "fixed_claim_shortfall" and w["edge_id"] == short
        for w in graph["warnings"]
    )
    pools = _by_id(graph["pools"])
    assert _basket(pools[merge]) == {str(cash): "16", str(debt): "-3"}
    assert _basket(pools[surplus]) == {str(debt): "-3"}
    funds = _by_id(graph["funds"])
    assert _basket(funds[reserve]) == {str(cash): "16"}
    assert funds[reserve]["valued_total"] == "16"
    assert _basket(funds[savings]) == {str(debt): "-0.75"}
    unallocated = graph["unallocated"]
    assert _basket(unallocated) == {str(stock): "7", str(debt): "-2.25"}
    assert unallocated["is_valuation_complete"] is False
    assert set(unallocated["missing_rate_asset_ids"]) == {stock, debt}
    sources = unallocated["sources"]
    assert [_basket(s) for s in sources if s.get("source_account_id") == one] == [
        {str(stock): "7"}
    ]
    assert [_basket(s) for s in sources if s.get("source_pool_id") == surplus] == [
        {str(debt): "-2.25"}
    ]


def test_percent_dust_and_remainder(client: httpx.Client) -> None:
    asset = _create_asset(client)["id"]
    tiny = "0.000000000000000001"
    acct = _account(client, "Tiny", {asset: tiny})
    first, last = [_node(client, FUNDS, name) for name in ["First", "Last"]]
    path = f"/api/accounts/{acct}/allocation-rules"
    half = {"rule_kind": "percent", "percent": "50"}
    _rules(
        client,
        path,
        {**half, "target_fund_id": first},
        {**half, "target_fund_id": last},
    )
    graph = _get(client, EVAL, quote_asset_id=asset)
    funds = _by_id(graph["funds"])
    assert _basket(funds[first]) == {str(asset): tiny}
    assert _basket(funds[last]) == {}
    assert _basket(graph["unallocated"]) == {}
    _rules(
        client,
        path,
        {**half, "percent": "25", "target_fund_id": first},
        {"rule_kind": "remainder", "target_fund_id": last},
    )
    graph = _get(client, EVAL, quote_asset_id=asset)
    assert _basket(_by_id(graph["funds"])[last]) == {str(asset): tiny}
    assert _basket(graph["unallocated"]) == {}


def test_historical_valuation_across_graph(client: httpx.Client) -> None:
    base, quote, asset = [_create_asset(client)["id"] for _ in range(3)]
    _set_base_asset(client, base)
    acct = _account(client, "Broker", {asset: "4"})
    holding = _get(client, f"/api/accounts/{acct}")["holdings"][0]["id"]
    response = client.post(
        f"/api/accounts/{acct}/holdings/{holding}/snapshots",
        json={"quantity": "5", "as_of": LATE},
    )
    assert response.status_code == 201, response.text
    _create_rate(client, asset, "3", quote_asset_id=base, as_of=EARLY)
    _create_rate(client, quote, "2", quote_asset_id=base, as_of=EARLY)
    _create_rate(client, asset, "9", quote_asset_id=quote, as_of=LATE)
    fund = _node(client, FUNDS, "Retirement")
    pool = _node(client, POOLS, "Investments")
    _rules(
        client,
        f"/api/accounts/{acct}/allocation-rules",
        {"rule_kind": "remainder", "target_pool_id": pool},
    )
    _rules(
        client,
        f"{POOLS}/{pool}/allocation-rules",
        {"rule_kind": "remainder", "target_fund_id": fund},
    )
    before = _head_commit_id(client)
    for params, quantity, total in [
        ({"quote_asset_id": quote, "as_of": EARLY}, "4", "6"),
        ({"quote_asset_id": quote}, "5", "45"),
        ({}, "5", "15"),
    ]:
        graph = _get(client, EVAL, **params)
        assert graph["quote_asset_id"] == params.get("quote_asset_id", base)
        for key, count in [("accounts", 1), ("pools", 1), ("funds", 1), ("edges", 2)]:
            assert len(graph[key]) == count
            for row in graph[key]:
                assert _basket(row) == {str(asset): quantity}
                assert row["valued_total"] == total
                assert row["is_valuation_complete"] is True
                assert row["missing_rate_asset_ids"] == []
    earlier = _get(client, EVAL, as_of="2023-12-31T23:59:59Z")
    assert all(not _basket(row) for row in earlier["funds"])
    assert not _basket(earlier["unallocated"])
    assert _head_commit_id(client) == before


def test_realistic_seed_covers_every_rule_type(live_stack: LiveStack) -> None:
    with httpx.Client(base_url=live_stack.app_url, timeout=10) as client:
        assets = _get(client, "/api/assets")
        usd, vti = [
            next(str(a["id"]) for a in assets if a["symbol"] == symbol)
            for symbol in ["USD", "VTI"]
        ]
        accounts, pools, funds = [
            {row["id"]: row["name"] for row in _get(client, path)}
            for path in ["/api/accounts", POOLS, FUNDS]
        ]
        settings = _get(client, SETTINGS)
        rules = _by_id(_get(client, EDGES))
        graph = _get(client, EVAL)

    flows = {}
    for edge in graph["edges"]:
        rule = rules[edge["id"]]
        source = (
            accounts.get(rule["source_account_id"]) or pools[rule["source_pool_id"]]
        )
        target = funds.get(rule["target_fund_id"]) or pools[rule["target_pool_id"]]
        size = rule["quantity"] or rule["percent"]
        flows[source, target] = (rule["rule_kind"], size, _basket(edge))
    pool = "Long-term investments"
    assert flows == {
        ("Main Checking", "Monthly Budget"): ("fixed", "3000", {usd: "3000"}),
        ("Main Checking", "Car"): ("fixed", "4000", {usd: "2420.5"}),
        ("Sapphire Reserve", "Monthly Budget"): ("remainder", None, {usd: "-450"}),
        ("Taxable Brokerage", pool): ("asset", None, {vti: "42.125"}),
        (pool, "Retirement"): ("percent", "70", {vti: "29.4875"}),
        (pool, "Down Payment"): ("remainder", None, {vti: "12.6375"}),
    }
    assert {funds[row["id"]]: _basket(row) for row in graph["funds"]} == {
        "Monthly Budget": {usd: "2550"},
        "Car": {usd: "2420.5"},
        "Retirement": {vti: "29.4875"},
        "Down Payment": {vti: "12.6375"},
    }
    assert {pools[row["id"]]: _basket(row) for row in graph["pools"]} == {
        pool: {vti: "42.125"}
    }

    (warning,) = graph["warnings"]
    short = warning["edge_id"]
    assert warning["code"] == "fixed_claim_shortfall"
    assert funds[rules[short]["target_fund_id"]] == "Car"
    assert _by_id(graph["edges"])[short]["shortfall_quantity"] == "1579.5"

    # Only the brokerage cash is unallocated, so the excluded home is not counted.
    assert _basket(graph["unallocated"]) == {usd: "1850.75"}
    excluded = [row["account_name"] for row in settings if not row["included"]]
    assert excluded == ["Primary Residence"]
