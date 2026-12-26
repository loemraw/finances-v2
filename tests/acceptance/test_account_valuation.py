"""Exercise GET /api/accounts/valuation through the live API."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

import httpx
import pytest

from .conftest import LiveStack, run_live_stack
from .test_accounts import _create_account, _create_asset, _head_commit_id
from .test_asset_rates import _create_rate, _set_base_asset

VALUATION = "/api/accounts/valuation"

NOTHING_MISSING: dict[str, Any] = {
    "is_valuation_complete": True,
    "missing_rate_asset_ids": [],
    "unknown_asset_ids": [],
}


@pytest.fixture
def unset_client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[httpx.Client]:
    """A new database: no assets and no main currency."""
    with (
        run_live_stack(
            tmp_path_factory,
            seed_profile="empty",
            log_filename="acceptance-backend-valuation.log",
        ) as stack,
        httpx.Client(base_url=stack.app_url, timeout=10.0) as http_client,
    ):
        yield http_client


@pytest.fixture
def client(unset_client: httpx.Client) -> httpx.Client:
    """A database holding only the main currency, US Dollar."""
    _set_base_asset(unset_client, _create_asset(unset_client, name="US Dollar")["id"])
    return unset_client


def _get(client: httpx.Client, path: str, **params: Any) -> Any:
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _usd(client: httpx.Client) -> int:
    settings = {s["key"]: s["value"] for s in _get(client, "/api/settings")}
    return int(settings["base_asset_id"])


def _account(
    client: httpx.Client,
    name: str,
    quantities: dict[int, str],
    *,
    bank: str | None = None,
    as_of: str = "2026-03-01T00:00:00Z",
) -> dict[str, Any]:
    return _create_account(
        client,
        name=name,
        institution_name=bank,
        initial_holdings=[
            {"asset_id": asset_id, "quantity": quantity, "as_of": as_of}
            for asset_id, quantity in quantities.items()
        ],
    )


def _archive(client: httpx.Client, account_id: int) -> None:
    response = client.patch(f"/api/accounts/{account_id}", json={"status": "archived"})
    assert response.status_code == 200, response.text


def _by_account(valuation: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {account["account_id"]: account for account in valuation["accounts"]}


def _product(left: str, right: str) -> Decimal:
    """The product of two decimals, rounded half up to 18 places."""
    with localcontext() as ctx:
        ctx.prec = 200
        exact = Decimal(left) * Decimal(right)
        return exact.quantize(Decimal("1e-18"), rounding=ROUND_HALF_UP)


def _canonical(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def test_realistic_totals_and_order(live_stack: LiveStack) -> None:
    with httpx.Client(base_url=live_stack.app_url, timeout=10.0) as client:
        valuation = _get(client, VALUATION)
        accounts = _get(client, "/api/accounts")
        effective = {
            rate["asset_id"]: (rate["rate"], rate["as_of"])
            for rate in _get(client, "/api/asset-rates/latest")
        }
        usd = _usd(client)

    # 5420.5 - 450 + (1850.75 + 42.125 * 295) + 650000, the last being the house,
    # which the seed leaves out of funds.
    assert {k: v for k, v in valuation.items() if k != "accounts"} == {
        "quote_asset_id": usd,
        "valued_total": "669248.125",
        **NOTHING_MISSING,
        "institutions": [
            {"institution_name": name, "valued_total": total, **NOTHING_MISSING}
            for name, total in [
                ("Chase", "-450"),
                ("Mercury", "5420.5"),
                ("Vanguard", "14277.625"),
                (None, "650000"),
            ]
        ],
    }

    values = {
        ("Main Checking", "US Dollar"): "5420.5",
        ("Primary Residence", "123 Main St"): "650000",
        ("Sapphire Reserve", "US Dollar"): "-450",
        ("Taxable Brokerage", "US Dollar"): "1850.75",
        ("Taxable Brokerage", "Vanguard Total Stock Market ETF"): "12426.875",
    }
    totals = {
        "Main Checking": "5420.5",
        "Primary Residence": "650000",
        "Sapphire Reserve": "-450",
        "Taxable Brokerage": "14277.625",
    }
    assert effective[usd] == ("1", None)
    assert valuation["accounts"] == [
        {
            "account_id": account["id"],
            "as_of": "2026-12-15T12:00:00Z",
            "valued_total": totals[account["name"]],
            **NOTHING_MISSING,
            "holdings": [
                {
                    "holding_id": holding["id"],
                    "asset_id": holding["asset"]["id"],
                    "rate": effective[holding["asset"]["id"]][0],
                    "rate_as_of": effective[holding["asset"]["id"]][1],
                    "value": values[account["name"], holding["asset"]["name"]],
                }
                for holding in account["holdings"]
            ],
        }
        for account in accounts
    ]


def test_banks_are_alphabetical_ignoring_case_with_no_bank_last(
    client: httpx.Client,
) -> None:
    usd = _usd(client)
    for name, bank, quantity in [
        ("A", "Zions", "1"),
        ("B", None, "2"),
        ("C", "ally", "4"),
        ("D", "Mercury", "8"),
        ("E", "ally", "16"),
        ("F", None, "32"),
    ]:
        _account(client, name, {usd: quantity}, bank=bank)

    institutions = _get(client, VALUATION)["institutions"]

    assert [(i["institution_name"], i["valued_total"]) for i in institutions] == [
        ("ally", "20"),
        ("Mercury", "8"),
        ("Zions", "1"),
        (None, "34"),
    ]


def test_what_cannot_be_valued_is_reported_and_the_rest_still_counts(
    client: httpx.Client,
) -> None:
    usd = _usd(client)
    painting = _create_asset(client, name="Painting")["id"]
    coin = _create_asset(client, name="Coin")["id"]
    sold = _create_asset(client, name="Sold bike")["id"]
    unknown_response = client.post("/api/assets/unknown")
    assert unknown_response.status_code == 201, unknown_response.text
    unknown = unknown_response.json()["id"]

    # "Coin" sorts before "Painting" but has the higher id.
    mixed = _account(
        client, "Mixed", {coin: "3", painting: "1", usd: "10"}, bank="Ally"
    )
    foreign = _account(client, "Foreign", {unknown: "7", usd: "5"}, bank="Ally")
    owed = _account(client, "Owed", {painting: "-2"}, bank="Chase")
    settled = _account(
        client, "Settled", {sold: "0", unknown: "0", usd: "100"}, bank="Zions"
    )

    valuation = _get(client, VALUATION)
    by_account = _by_account(valuation)

    def summary(node: dict[str, Any]) -> tuple[Any, ...]:
        return (
            node["valued_total"],
            node["is_valuation_complete"],
            node["missing_rate_asset_ids"],
            node["unknown_asset_ids"],
        )

    assert summary(valuation) == ("115", False, [painting, coin], [unknown])
    assert {i["institution_name"]: summary(i) for i in valuation["institutions"]} == {
        "Ally": ("15", False, [painting, coin], [unknown]),
        "Chase": ("0", False, [painting], []),
        "Zions": ("100", True, [], []),
    }
    assert summary(by_account[mixed["id"]]) == ("10", False, [painting, coin], [])
    assert summary(by_account[foreign["id"]]) == ("5", False, [], [unknown])
    assert summary(by_account[owed["id"]]) == ("0", False, [painting], [])
    assert summary(by_account[settled["id"]]) == ("100", True, [], [])

    def holdings(account: dict[str, Any]) -> dict[int, tuple[Any, ...]]:
        return {
            h["asset_id"]: (h["rate"], h["rate_as_of"], h["value"])
            for h in by_account[account["id"]]["holdings"]
        }

    assert holdings(mixed) == {
        coin: (None, None, None),
        painting: (None, None, None),
        usd: ("1", None, "10"),
    }
    assert holdings(foreign)[unknown] == (None, None, None)
    assert holdings(settled) == {
        sold: (None, None, "0"),
        unknown: (None, None, "0"),
        usd: ("1", None, "100"),
    }


def test_latest_price_values_every_account_that_holds_the_asset(
    client: httpx.Client,
) -> None:
    usd = _usd(client)
    euro = _create_asset(client, name="Euro")["id"]
    fund = _create_asset(client, name="Index fund")["id"]
    first = _account(client, "First", {fund: "2"}, bank="Ally")
    second = _account(client, "Second", {fund: "-3", usd: "1"}, bank="Chase")
    cash = _account(client, "Cash", {usd: "50"})

    def totals() -> dict[str, Any]:
        valuation = _get(client, VALUATION)
        by_account = _by_account(valuation)
        return {
            "all": valuation["valued_total"],
            "banks": [i["valued_total"] for i in valuation["institutions"]],
            "accounts": [
                by_account[account["id"]]["valued_total"]
                for account in (first, second, cash)
            ],
        }

    def valued_at(price: int) -> dict[str, Any]:
        parts = [2 * price, -3 * price + 1, 50]
        return {
            "all": str(sum(parts)),
            "banks": [str(part) for part in parts],
            "accounts": [str(part) for part in parts],
        }

    _create_rate(client, fund, "100", as_of="2026-01-10T00:00:00Z")
    assert totals() == valued_at(100)

    _create_rate(client, fund, "110", as_of="2026-02-10T00:00:00Z")
    assert totals() == valued_at(110)

    _create_rate(client, fund, "90", as_of="2026-02-09T00:00:00Z")
    assert totals() == valued_at(110)

    # A price in another currency is not a price in the main one.
    _create_rate(client, fund, "7", quote_asset_id=euro, as_of="2026-02-20T00:00:00Z")
    assert totals() == valued_at(110)

    # A correction keeps the date of the price it corrects, and replaces it.
    _create_rate(client, fund, "120", as_of="2026-02-10T00:00:00Z")
    assert totals() == valued_at(120)


def test_as_of_follows_the_newest_quantity_or_price(client: httpx.Client) -> None:
    usd = _usd(client)
    fund = _create_asset(client, name="Index fund")["id"]
    account = _account(
        client, "Fund", {fund: "2", usd: "1"}, as_of="2026-03-01T00:00:00Z"
    )
    empty = _account(client, "Empty", {})
    holding = next(h for h in account["holdings"] if h["asset"]["id"] == fund)

    def as_of() -> tuple[str, str | None]:
        valued = _by_account(_get(client, VALUATION))[account["id"]]
        rate_as_of = {h["asset_id"]: h["rate_as_of"] for h in valued["holdings"]}
        assert rate_as_of[usd] is None
        return valued["as_of"], rate_as_of[fund]

    assert as_of() == ("2026-03-01T00:00:00Z", None)

    _create_rate(client, fund, "10", as_of="2026-02-01T00:00:00Z")
    assert as_of() == ("2026-03-01T00:00:00Z", "2026-02-01T00:00:00Z")

    _create_rate(client, fund, "11", as_of="2026-04-01T00:00:00Z")
    assert as_of() == ("2026-04-01T00:00:00Z", "2026-04-01T00:00:00Z")

    recorded = client.post(
        f"/api/accounts/{account['id']}/holdings/{holding['id']}/snapshots",
        json={"quantity": "3", "as_of": "2026-05-01T00:00:00Z"},
    )
    assert recorded.status_code == 201, recorded.text
    assert as_of() == ("2026-05-01T00:00:00Z", "2026-04-01T00:00:00Z")

    assert _by_account(_get(client, VALUATION))[empty["id"]] == {
        "account_id": empty["id"],
        "as_of": None,
        "valued_total": "0",
        **NOTHING_MISSING,
        "holdings": [],
    }


def test_archived_accounts_are_listed_on_request_but_never_counted(
    client: httpx.Client,
) -> None:
    usd = _usd(client)
    painting = _create_asset(client, name="Painting")["id"]
    _account(client, "Checking", {usd: "10"}, bank="Ally")
    # One shares a bank with an active account, the other is alone at its bank.
    old = _account(client, "Attic", {usd: "1000", painting: "1"}, bank="Ally")
    closed = _account(client, "Zeta", {usd: "-300"}, bank="Closed Bank")
    _archive(client, old["id"])
    _archive(client, closed["id"])

    active = _get(client, VALUATION)
    everything = _get(client, VALUATION, include_archived="true")

    for valuation in (active, everything):
        assert {k: v for k, v in valuation.items() if k != "accounts"} == {
            "quote_asset_id": usd,
            "valued_total": "10",
            **NOTHING_MISSING,
            "institutions": [
                {"institution_name": "Ally", "valued_total": "10", **NOTHING_MISSING}
            ],
        }
    assert [a["account_id"] for a in active["accounts"]] == [
        a["id"] for a in _get(client, "/api/accounts")
    ]
    assert [a["account_id"] for a in everything["accounts"]] == [
        a["id"] for a in _get(client, "/api/accounts", include_archived="true")
    ]

    archived = _by_account(everything)
    assert archived[old["id"]]["valued_total"] == "1000"
    assert archived[old["id"]]["missing_rate_asset_ids"] == [painting]
    assert archived[closed["id"]]["valued_total"] == "-300"


def test_extreme_quantities_and_prices_are_valued_exactly(
    client: httpx.Client,
) -> None:
    usd = _usd(client)
    largest = "9" * 38
    widest = f"{'9' * 20}.{'9' * 18}"
    smallest = "0.000000000000000001"

    cases = [
        (largest, largest, None),
        (f"-{widest}", widest, None),
        (largest, smallest, None),
        (smallest, smallest, "0"),
        (smallest, "0.5", smallest),  # exactly half of the last place rounds up
        (smallest, "0.499999999999999999", "0"),
        ("12.5", "0", "0"),  # a price of zero is still a price
    ]
    accounts = []
    for index, (quantity, price, _) in enumerate(cases):
        asset = _create_asset(client, name=f"Asset {index}")["id"]
        _create_rate(client, asset, price)
        accounts.append(_account(client, f"Account {index}", {asset: quantity}))
    _account(client, "Cash", {usd: largest}, bank="Wide Bank")
    _account(client, "Coins", {usd: smallest}, bank="Wide Bank")

    valuation = _get(client, VALUATION)
    by_account = _by_account(valuation)

    for account, (quantity, price, written_out) in zip(accounts, cases, strict=True):
        expected = _canonical(_product(quantity, price))
        if written_out is not None:
            assert expected == written_out
        valued = by_account[account["id"]]
        assert valued["is_valuation_complete"] is True
        assert valued["holdings"][0]["value"] == expected
        assert valued["valued_total"] == expected

    # Adding up must be exact too, across values 56 digits apart.
    wide_bank = valuation["institutions"][0]
    assert wide_bank["institution_name"] == "Wide Bank"
    assert wide_bank["valued_total"] == f"{largest}.{'0' * 17}1"


def test_new_database_is_refused_then_empty_and_reading_records_nothing(
    unset_client: httpx.Client,
) -> None:
    before = _head_commit_id(unset_client)
    refused = unset_client.get(VALUATION)
    rates_refused = unset_client.get("/api/asset-rates/latest")
    assert refused.status_code == rates_refused.status_code == 422
    assert refused.json() == rates_refused.json()
    assert _head_commit_id(unset_client) == before

    usd = _create_asset(unset_client, name="US Dollar")["id"]
    _set_base_asset(unset_client, usd)
    before = _head_commit_id(unset_client)

    assert _get(unset_client, VALUATION) == {
        "quote_asset_id": usd,
        "valued_total": "0",
        **NOTHING_MISSING,
        "institutions": [],
        "accounts": [],
    }
    assert _head_commit_id(unset_client) == before
