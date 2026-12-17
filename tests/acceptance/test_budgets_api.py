"""Monthly expense budgets through the public API and ledger history."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from .conftest import run_live_stack


def _ok(response: httpx.Response) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def _create(client: httpx.Client, path: str, **fields: Any) -> int:
    response = client.post(f"/api/{path}", json=fields)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _group(
    client: httpx.Client, name: str, kind: str = "expense", order: int = 0
) -> int:
    return _create(client, "category-groups", name=name, kind=kind, sort_order=order)


def _category(client: httpx.Client, group: int, name: str, order: int = 0) -> int:
    return _create(client, "categories", group_id=group, name=name, sort_order=order)


def _tx(
    client: httpx.Client,
    account: int,
    date: str,
    amount: str,
    category: int | None = None,
    **fields: Any,
) -> int:
    return _create(
        client,
        "transactions",
        account_id=account,
        date=date,
        amount=amount,
        category_id=category,
        **fields,
    )


def _rate(client: httpx.Client, asset: int, quote: int, as_of: str, rate: str) -> None:
    _create(
        client, f"assets/{asset}/rates", quote_asset_id=quote, as_of=as_of, rate=rate
    )


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[httpx.Client]:
    # Scenarios that assert whole-month totals use separate months before 2040.
    # Persistent onward targets in the mutation tests start in 2040 or later.
    with (
        run_live_stack(
            tmp_path_factory,
            seed_profile="empty",
            log_filename="acceptance-backend-budgets.log",
        ) as stack,
        httpx.Client(base_url=stack.app_url, timeout=10) as c,
    ):
        usd = _create(c, "assets", name="US Dollar", symbol="USD")
        _ok(c.put("/api/settings/base_asset_id", json={"value": str(usd)}))
        yield c


@pytest.fixture(scope="module")
def base(client: httpx.Client) -> int:
    settings = _ok(client.get("/api/settings"))
    return int(
        next(item["value"] for item in settings if item["key"] == "base_asset_id")
    )


def _head(client: httpx.Client) -> int:
    return _ok(client.get("/api/health"))["head_commit_id"]


def _patches(
    client: httpx.Client, previous: int, reason: str, table: str = "budget_amount"
) -> list[dict[str, Any]]:
    (commit,) = _ok(client.get("/api/history/commits", params={"limit": 1}))
    assert commit["id"] == _head(client) == previous + 1
    assert commit["parent_id"] == previous
    assert commit["reason"] == reason
    assert {p["table_name"] for p in commit["patches"]} == {table}
    return commit["patches"]


def _month(
    client: httpx.Client, month: str, quote: int | None = None
) -> dict[str, Any]:
    params = {} if quote is None else {"quote_asset_id": quote}
    report = _ok(client.get(f"/api/budgets/{month}", params=params))
    assert report["month"] == month
    if quote is not None:
        assert report["quote_asset_id"] == quote
    return report


def _rows(report: dict[str, Any]) -> dict[int, dict[str, Any]]:
    rows = {row["category_id"]: row for row in report["categories"]}
    assert len(rows) == len(report["categories"])
    return rows


def _put(
    client: httpx.Client,
    month: str,
    category: int,
    amount: str,
    applies: str,
    **fields: Any,
) -> dict[str, Any]:
    return _ok(
        client.put(
            f"/api/budgets/{month}/categories/{category}",
            json={"amount": amount, "applies": applies, **fields},
        )
    )


def _target(
    amount: str, asset: int | None, source: str, baseline: str | None = None
) -> dict[str, Any]:
    return {
        "target_amount": amount,
        "target_asset_id": asset,
        "target_source": source,
        "baseline_effective_from": baseline,
    }


def _assert_target(
    client: httpx.Client, month: str, category: int, expected: dict[str, Any]
) -> None:
    row = _rows(_month(client, month))[category]
    assert {key: row[key] for key in expected} == expected


def test_explicit_quote_and_target_when_base_unset(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    with (
        run_live_stack(
            tmp_path_factory,
            seed_profile="empty",
            log_filename="acceptance-backend-budgets-unset.log",
        ) as stack,
        httpx.Client(base_url=stack.app_url, timeout=10) as client,
    ):
        asset = _create(client, "assets", name="Euro")
        category = _category(client, _group(client, "Housing"), "Rent")
        path = "/api/budgets/2025-12"
        before = _head(client)
        assert client.get(path).status_code == 422
        missing = client.put(
            f"{path}/categories/{category}", json={"amount": "700", "applies": "onward"}
        )
        assert missing.status_code == 422
        assert _head(client) == before
        _put(client, "2025-12", category, "700", "onward", asset_id=asset)
        report = _month(client, "2025-12", asset)
        assert report["summary"]["planned_expense"] == "700"
        assert report["summary"]["is_valuation_complete"] is True


def test_active_expenses_in_group_and_category_order_with_default_zeros(
    client: httpx.Client, base: int
) -> None:
    later = _group(client, "Zoology", order=20)
    first = _group(client, "Utilities", order=10)
    middle = _group(client, "animals", order=20)
    income = _category(client, _group(client, "Wages", "income"), "Payroll")
    last = _category(client, later, "Zoo")
    food = _category(client, middle, "Food")
    water = _category(client, first, "Water", order=5)
    electricity = _category(client, first, "electricity", order=5)
    waste = _category(client, first, "Waste", order=1)
    before = _head(client)
    report = _month(client, "2023-01")
    assert report["quote_asset_id"] == base
    expected = [waste, electricity, water, food, last]
    visible = [
        row["category_id"]
        for row in report["categories"]
        if row["group_id"] in {later, first, middle}
    ]
    assert visible == expected
    by_id = _rows(report)
    assert income not in by_id
    assert by_id[water] == {
        "category_id": water,
        "category_name": "Water",
        "group_id": first,
        "group_name": "Utilities",
        **_target("0", None, "default_zero"),
        "planned": "0",
        "spent": "0",
        "remaining": "0",
        "is_valuation_complete": True,
        "missing_rate_asset_ids": [],
    }
    assert report["summary"] == {
        "planned_expense": "0",
        "actual_expense": "0",
        "remaining_expense": "0",
        "actual_income_categorized": "0",
        "uncategorized_outflow": "0",
        "uncategorized_inflow": "0",
        "actual_income": "0",
        "actual_net_cash_flow": "0",
        "is_valuation_complete": True,
        "missing_rate_asset_ids": [],
    }
    assert _head(client) == before


def test_override_replaces_asset_and_reverts_to_baseline_or_zero(
    client: httpx.Client, base: int
) -> None:
    cat = _category(client, _group(client, "Travel"), "Flights")
    miles = _create(client, "assets", name="Air miles")
    account = _create(client, "accounts", name="Travel card")
    _tx(client, account, "2040-06-01", "-125", cat)
    before = _head(client)
    result = _put(client, "2040-06", cat, "450", "onward", reason="Summer flights")
    baseline = _target("450", base, "onward", "2040-06")
    assert result == {"category_id": cat, "month": "2040-06", **baseline}
    (patch,) = _patches(client, before, "Summer flights")
    assert patch["op"] == "insert"
    assert patch["diff"]["amount"]["new"] == "450"

    _put(client, "2040-07", cat, "200", "this_month")
    override = _put(client, "2040-07", cat, "12000.00", "this_month", asset_id=miles)
    expected = _target("12000", miles, "this_month", "2040-06")
    assert override == {"month": "2040-07", "category_id": cat, **expected}
    _assert_target(client, "2040-06", cat, baseline)
    _assert_target(client, "2040-07", cat, expected)
    _assert_target(client, "2040-08", cat, baseline)
    before = _head(client)
    assert (
        _put(client, "2040-07", cat, "12000", "this_month", asset_id=miles) == override
    )
    assert _head(client) == before

    path = f"/api/budgets/2040-07/categories/{cat}/override"
    deleted = client.delete(path, params={"reason": "Cancel trip"})
    assert deleted.status_code == 204 and deleted.content == b""
    (patch,) = _patches(client, before, "Cancel trip")
    assert patch["op"] == "delete"
    assert patch["diff"]["asset_id"]["old"] == miles
    before = _head(client)
    assert client.delete(path).status_code == 204
    _assert_target(client, "2040-07", cat, baseline)
    assert _rows(_month(client, "2040-06"))[cat]["remaining"] == "325"
    # Unspent June money does not roll over after removing the July override.
    assert _rows(_month(client, "2040-07"))[cat]["remaining"] == "450"
    assert _head(client) == before

    _put(client, "2040-05", cat, "12", "this_month")
    _assert_target(client, "2040-05", cat, _target("12", base, "this_month"))
    assert (
        client.delete(f"/api/budgets/2040-05/categories/{cat}/override").status_code
        == 204
    )
    _assert_target(client, "2040-05", cat, _target("0", None, "default_zero"))


def test_onward_preserves_future_by_default_and_clears_only_its_category(
    client: httpx.Client, base: int
) -> None:
    group = _group(client, "Commute")
    rail = _category(client, group, "Rail")
    taxi = _category(client, group, "Taxi")
    points = _create(client, "assets", name="Rail points")
    _put(client, "2041-01", rail, "10", "onward")
    _put(client, "2041-06", rail, "50", "onward", asset_id=points)
    _put(client, "2041-06", rail, "60", "this_month")
    _put(client, "2041-08", rail, "80", "onward")
    _put(client, "2041-09", rail, "0", "this_month")
    _put(client, "2041-09", taxi, "8", "this_month")
    before = _head(client)
    _put(client, "2041-06", rail, "70", "onward", reason="Change rail pass")
    patches = _patches(client, before, "Change rail pass")
    assert any(
        p["op"] == "delete" and p["diff"]["applies"]["old"] == "this_month"
        for p in patches
    )
    june = _target("70", base, "onward", "2041-06")
    _assert_target(client, "2041-05", rail, _target("10", base, "onward", "2041-01"))
    _assert_target(client, "2041-06", rail, june)
    _assert_target(client, "2041-07", rail, june)
    _assert_target(client, "2041-08", rail, _target("80", base, "onward", "2041-08"))
    _assert_target(client, "2041-09", rail, _target("0", base, "this_month", "2041-08"))
    _assert_target(client, "2041-10", rail, _target("80", base, "onward", "2041-08"))

    before = _head(client)
    _put(client, "2041-06", rail, "70", "onward")
    assert _head(client) == before
    _put(
        client, "2041-06", rail, "70", "onward", clear_future=True, reason="Reset rail"
    )
    patches = _patches(client, before, "Reset rail")
    assert sorted(
        p["diff"]["month"]["old"] for p in patches if p["op"] == "delete"
    ) == ["2041-08", "2041-09"]
    _assert_target(client, "2041-08", rail, june)
    _assert_target(client, "2041-09", rail, june)
    _assert_target(client, "2041-09", taxi, _target("8", base, "this_month"))
    before = _head(client)
    _put(client, "2041-06", rail, "70", "onward", clear_future=True)
    assert _head(client) == before


def test_month_bounds_and_strict_format(client: httpx.Client) -> None:
    cat = _category(client, _group(client, "Calendar"), "Annual fee")
    target = {"amount": "17", "applies": "this_month"}
    before = _head(client)
    for invalid in [
        "1899-12",
        "10000-01",
        "2025-00",
        "2025-13",
        "2025-1",
        "25-01",
        "2025-01-01",
        "2025-01 ",
    ]:
        prefix = f"/api/budgets/{invalid}"
        assert client.get(prefix).status_code == 422, invalid
        assert (
            client.put(f"{prefix}/categories/{cat}", json=target).status_code == 422
        ), invalid
        bulk = client.put(
            f"{prefix}/targets", json={"targets": [{"category_id": cat, **target}]}
        )
        assert bulk.status_code == 422, invalid
        assert (
            client.delete(f"{prefix}/categories/{cat}/override").status_code == 422
        ), invalid
    assert _head(client) == before
    for boundary in ["1900-01", "9999-12"]:
        _put(client, boundary, cat, "17", "this_month")
        assert _rows(_month(client, boundary))[cat]["planned"] == "17"


def test_invalid_target_fields_and_unknown_assets_leave_history_unchanged(
    client: httpx.Client,
) -> None:
    cat = _category(client, _group(client, "Maintenance"), "Repairs")
    prefix = "/api/budgets/2042-01"
    path = f"{prefix}/categories/{cat}"
    before = _head(client)
    for amount in [
        -1,
        0,
        2.5,
        True,
        None,
        "",
        " ",
        "-0.01",
        "NaN",
        "Infinity",
        "1_000",
        "1e-19",
        "9" * 39,
    ]:
        response = client.put(path, json={"amount": amount, "applies": "onward"})
        assert response.status_code == 422, amount
    for payload in [
        {"applies": "this_month"},
        {"amount": "30"},
        {"amount": "30", "applies": "yearly"},
        {"amount": "30", "applies": "this_month", "clear_future": True},
    ]:
        assert client.put(path, json=payload).status_code == 422, payload
    valid = {"amount": "1", "applies": "onward"}
    assert client.put(path, json={**valid, "asset_id": 999999}).status_code == 404
    assert client.put(f"{prefix}/categories/999999", json=valid).status_code == 404
    assert client.get(prefix, params={"quote_asset_id": 999999}).status_code == 404
    _assert_target(client, "2042-01", cat, _target("0", None, "default_zero"))
    assert _head(client) == before


def test_income_archived_category_and_archived_group_cannot_be_budgeted(
    client: httpx.Client,
) -> None:
    income = _category(client, _group(client, "Employment", "income"), "Salary")
    archived = _category(client, _group(client, "Pets"), "Grooming")
    group = _group(client, "Books")
    in_archived_group = _category(client, group, "Textbooks")
    _ok(client.patch(f"/api/categories/{archived}", json={"status": "archived"}))
    _ok(client.patch(f"/api/category-groups/{group}", json={"status": "archived"}))
    before = _head(client)
    for category, status in [(income, 422), (archived, 409), (in_archived_group, 409)]:
        result = client.put(
            f"/api/budgets/2043-02/categories/{category}",
            json={"amount": "19", "applies": "this_month"},
        )
        assert result.status_code == status, result.text
    assert _head(client) == before


def test_group_kind_change_blocked_until_last_target_removed(
    client: httpx.Client, base: int
) -> None:
    group = _group(client, "Side business")
    _category(client, group, "Supplies")
    cat = _category(client, group, "Equipment")
    account = _create(client, "accounts", name="Business checking")
    _tx(client, account, "2020-05-01", "-25", cat)
    _put(client, "2044-01", cat, "0", "this_month")
    path = f"/api/category-groups/{group}"
    before = _head(client)
    assert client.patch(path, json={"kind": "income"}).status_code == 409
    assert _ok(client.get(path))["kind"] == "expense"
    _assert_target(client, "2044-01", cat, _target("0", base, "this_month"))
    assert _head(client) == before
    assert (
        client.delete(f"/api/budgets/2044-01/categories/{cat}/override").status_code
        == 204
    )
    assert _ok(client.patch(path, json={"kind": "income"}))["kind"] == "income"


@pytest.mark.parametrize(
    ("month", "amount", "applies"),
    [("2001-04", "0", "this_month"), ("2099-12", "120", "onward")],
)
def test_income_group_move_blocked_only_for_category_with_saved_target(
    client: httpx.Client, base: int, month: str, amount: str, applies: str
) -> None:
    expenses = _group(client, f"Project costs {month}")
    income = _group(client, f"Project revenue {month}", "income")
    planned = _category(client, expenses, "Materials")
    unplanned = _category(client, expenses, "Reimbursements")
    account = _create(client, "accounts", name=f"Project account {month}")
    _tx(client, account, "2020-06-01", "30", unplanned)
    _put(client, month, planned, amount, applies)

    # A sibling's target and the category's own transaction allow the move.
    moved = _ok(client.patch(f"/api/categories/{unplanned}", json={"group_id": income}))
    assert moved["group_id"] == income
    assert moved["group_kind"] == "income"

    path = f"/api/categories/{planned}"
    before = _head(client)
    assert client.patch(path, json={"group_id": income}).status_code == 409
    assert _head(client) == before
    assert _ok(client.get(path))["group_id"] == expenses
    baseline = month if applies == "onward" else None
    _assert_target(client, month, planned, _target(amount, base, applies, baseline))


def test_bulk_request_order_single_commit_and_idempotence(
    client: httpx.Client, base: int
) -> None:
    group = _group(client, "Activities")
    art = _category(client, group, "Art")
    yoga = _category(client, group, "Yoga")
    token = _create(client, "assets", name="Studio credits")
    prefix = "/api/budgets/2045-01"
    payload = {
        "targets": [
            {
                "category_id": yoga,
                "amount": "14.5",
                "asset_id": token,
                "applies": "this_month",
            },
            {
                "category_id": art,
                "amount": "23",
                "applies": "onward",
                "clear_future": True,
            },
        ],
        "reason": "Monthly plan",
    }
    before = _head(client)
    results = _ok(client.put(f"{prefix}/targets", json=payload))
    assert results == [
        {
            "month": "2045-01",
            "category_id": yoga,
            **_target("14.5", token, "this_month"),
        },
        {
            "month": "2045-01",
            "category_id": art,
            **_target("23", base, "onward", "2045-01"),
        },
    ]
    patches = _patches(client, before, "Monthly plan")
    assert sorted((p["op"], p["diff"]["category_id"]["new"]) for p in patches) == [
        ("insert", art),
        ("insert", yoga),
    ]
    _assert_target(client, "2045-01", yoga, _target("14.5", token, "this_month"))
    _assert_target(client, "2045-02", art, _target("23", base, "onward", "2045-01"))
    before = _head(client)
    assert _ok(client.put(f"{prefix}/targets", json=payload)) == results
    assert _head(client) == before


def test_bulk_invalid_entries_roll_back_replacement_and_future_deletion(
    client: httpx.Client, base: int
) -> None:
    group = _group(client, "Seasonal")
    garden = _category(client, group, "Gardening")
    pay = _category(client, _group(client, "Freelance", "income"), "Fee")
    _put(client, "2046-03", garden, "25", "this_month")
    _put(client, "2046-04", garden, "75", "onward")
    replace = {
        "category_id": garden,
        "amount": "50",
        "applies": "onward",
        "clear_future": True,
    }
    before = _head(client)
    for targets, status in [
        ([], 422),
        (
            [replace, {"category_id": garden, "amount": "3", "applies": "this_month"}],
            422,
        ),
        (
            [replace, {"category_id": 999999, "amount": "3", "applies": "this_month"}],
            404,
        ),
        ([replace, {"category_id": pay, "amount": "3", "applies": "onward"}], 422),
    ]:
        response = client.put("/api/budgets/2046-03/targets", json={"targets": targets})
        assert response.status_code == status, response.text
        assert _head(client) == before
        _assert_target(client, "2046-03", garden, _target("25", base, "this_month"))
        _assert_target(
            client, "2046-04", garden, _target("75", base, "onward", "2046-04")
        )


def test_monthly_leaf_totals_refunds_income_and_uncategorized_signs(
    client: httpx.Client,
) -> None:
    account = _create(client, "accounts", name="Household checking")
    group = _group(client, "Shopping")
    food = _category(client, group, "Groceries")
    clothes = _category(client, group, "Clothing")
    pay = _category(client, _group(client, "Job", "income"), "Paycheck")
    _tx(client, account, "2024-01-31", "-888", food)
    _tx(client, account, "2024-02-01", "-100", food, status="pending")
    _tx(client, account, "2024-02-29", "15", food, status="reconciled")
    _tx(client, account, "2024-03-01", "-777", food)
    _tx(client, account, "2024-02-11", "19", clothes)
    _tx(client, account, "2024-02-11", "1000", pay)
    _tx(client, account, "2024-02-11", "-30", pay)
    _tx(client, account, "2024-02-11", "-17.5")
    _tx(client, account, "2024-02-11", "9.25")
    _tx(client, account, "2024-02-11", "400", is_transfer=True)
    deleted = _tx(client, account, "2024-02-11", "-999", food)
    assert client.delete(f"/api/transactions/{deleted}").status_code == 204
    parent = _tx(client, account, "2024-02-12", "-60")
    _ok(
        client.put(
            f"/api/transactions/{parent}/splits",
            json={
                "splits": [
                    {"amount": "-35", "category_id": food},
                    {"amount": "-10", "category_id": clothes},
                    {"amount": "-5"},
                    {"amount": "-10", "is_transfer": True},
                ]
            },
        )
    )
    _put(client, "2024-02", food, "100", "this_month")
    report = _month(client, "2024-02")
    rows = _rows(report)
    assert pay not in rows
    assert rows[food]["spent"] == "120"
    assert rows[food]["remaining"] == "-20"
    assert rows[clothes]["spent"] == "-9"
    assert rows[clothes]["remaining"] == "9"
    assert report["summary"] == {
        "planned_expense": "100",
        "actual_expense": "133.5",
        "remaining_expense": "-33.5",
        "actual_income_categorized": "970",
        "uncategorized_outflow": "22.5",
        "uncategorized_inflow": "9.25",
        "actual_income": "979.25",
        "actual_net_cash_flow": "845.75",
        "is_valuation_complete": True,
        "missing_rate_asset_ids": [],
    }


def test_archived_expenses_visible_only_for_counted_activity_or_positive_plan(
    client: httpx.Client,
) -> None:
    account = _create(client, "accounts", name="Old card")
    group = _group(client, "Former home")
    moving = _category(client, group, "Moving")
    tax = _category(client, group, "Tax")
    empty = _category(client, group, "Insurance")
    paint = _category(client, _group(client, "Hardware"), "Paint")
    _tx(client, account, "2025-03-02", "-25", paint)
    _tx(client, account, "2025-03-03", "25", paint)
    _tx(client, account, "2025-03-04", "-15", tax)
    removed = _tx(client, account, "2025-03-04", "-4", empty)
    assert client.delete(f"/api/transactions/{removed}").status_code == 204
    _put(client, "2025-03", moving, "90", "this_month")
    _put(client, "2025-03", empty, "0", "this_month")
    _ok(client.patch(f"/api/categories/{paint}", json={"status": "archived"}))
    _ok(client.patch(f"/api/category-groups/{group}", json={"status": "archived"}))
    march = _month(client, "2025-03")
    rows = _rows(march)
    assert rows[paint]["spent"] == "0"
    assert rows[moving]["planned"] == "90"
    assert rows[tax]["spent"] == "15"
    assert empty not in rows
    assert march["summary"]["planned_expense"] == "90"
    assert march["summary"]["actual_expense"] == "15"
    assert {paint, moving, tax, empty}.isdisjoint(_rows(_month(client, "2025-04")))


def test_account_settings_default_include_exclude_and_reinclude(
    client: httpx.Client,
) -> None:
    wallet = _create(client, "accounts", name="Wallet")
    business = _create(client, "accounts", name="Business card")
    cat = _category(client, _group(client, "Dining"), "Lunch")
    _tx(client, wallet, "2025-05-06", "-5", cat)
    _tx(client, business, "2025-05-06", "-12", cat)
    _tx(client, business, "2025-05-07", "45")
    path = "/api/budgets/settings/accounts"
    enabled = {
        "account_id": business,
        "account_name": "Business card",
        "included": True,
    }
    disabled = {**enabled, "included": False}
    settings = _ok(client.get(path))
    _put(client, "2025-05", cat, "20", "this_month")
    assert enabled in settings
    assert {
        "account_id": wallet,
        "account_name": "Wallet",
        "included": True,
    } in settings
    initial = _month(client, "2025-05")
    assert _rows(initial)[cat]["spent"] == "17"
    assert initial["summary"]["actual_net_cash_flow"] == "28"
    before = _head(client)
    url = f"{path}/{business}"
    assert _ok(client.put(url, json={"included": True})) == enabled
    assert _head(client) == before
    assert (
        _ok(client.put(url, json={"included": False, "reason": "Work only"}))
        == disabled
    )
    (patch,) = _patches(client, before, "Work only", "budget_excluded_account")
    assert patch["op"] == "insert" and patch["row_pk"] == str(business)
    assert disabled in _ok(client.get(path))
    report = _month(client, "2025-05")
    assert _rows(report)[cat]["spent"] == "5"
    assert _rows(report)[cat]["remaining"] == "15"
    assert report["summary"]["actual_income"] == "0"
    assert report["summary"]["actual_net_cash_flow"] == "-5"
    before = _head(client)
    assert _ok(client.put(url, json={"included": False})) == disabled
    assert _head(client) == before
    assert (
        _ok(client.put(url, json={"included": True, "reason": "Include work"}))
        == enabled
    )
    (patch,) = _patches(client, before, "Include work", "budget_excluded_account")
    assert patch["op"] == "delete" and patch["row_pk"] == str(business)
    assert enabled in _ok(client.get(path))
    assert _month(client, "2025-05") == initial


def test_valuation_by_transaction_day_and_month_end_with_quote_precedence(
    client: httpx.Client, base: int
) -> None:
    account = _create(client, "accounts", name="Foreign card")
    eur = _create(client, "assets", name="Euro")
    yen = _create(client, "assets", name="Yen")
    cat = _category(client, _group(client, "Abroad"), "Museums")
    _tx(client, account, "2026-04-01", "-10", cat, asset_id=eur)
    _tx(client, account, "2026-04-15", "-20", cat, asset_id=eur)
    _rate(client, eur, base, "2022-01-01T00:00:00Z", "1.5")
    _rate(client, eur, base, "2026-04-15T23:59:59Z", "2")
    _rate(client, eur, base, "2026-04-30T23:59:59Z", "4")
    _rate(client, base, yen, "2026-04-01T00:00:00Z", "10")
    _rate(client, base, yen, "2026-04-15T23:59:59Z", "20")
    _put(client, "2026-04", cat, "30", "this_month", asset_id=eur)

    report = _month(client, "2026-04")
    assert report["quote_asset_id"] == base
    assert report["summary"]["planned_expense"] == "120"
    assert report["summary"]["actual_expense"] == "55"
    assert report["summary"]["remaining_expense"] == "65"
    assert report["summary"]["actual_net_cash_flow"] == "-55"
    assert report["summary"]["is_valuation_complete"] is True
    _rate(client, eur, base, "2026-05-01T00:00:00Z", "100")
    assert _month(client, "2026-04") == report

    original = _rows(_month(client, "2026-04", eur))[cat]
    assert (original["planned"], original["spent"], original["remaining"]) == (
        "30",
        "30",
        "0",
    )
    # EUR -> base -> JPY, both legs effective on each valuation date.
    via_base = _rows(_month(client, "2026-04", yen))[cat]
    assert via_base["planned"] == "2400"
    assert via_base["spent"] == "950"  # 10 * 1.5 * 10 + 20 * 2 * 20
    assert via_base["is_valuation_complete"] is True
    # The older direct quote beats the end-of-month two-hop rate. The first
    # transaction still uses two hops, as no direct quote existed that day.
    _rate(client, eur, yen, "2026-04-15T00:00:00Z", "3")
    direct = _rows(_month(client, "2026-04", yen))[cat]
    assert direct["target_amount"] == "30" and direct["target_asset_id"] == eur
    assert direct["planned"] == "90"
    assert direct["spent"] == "210"
    assert direct["remaining"] == "-120"


def test_decimal_precision_and_half_up_at_eighteen_places(
    client: httpx.Client, base: int
) -> None:
    account = _create(client, "accounts", name="Exact units")
    token = _create(client, "assets", name="Fractional token")
    _rate(client, token, base, "2026-01-01T00:00:00Z", "0.5")
    group = _group(client, "Precision")
    small = _category(client, group, "Fractions")
    large = _category(client, group, "High value")
    _tx(client, account, "2026-06-01", "-0.000000000000000005", small, asset_id=token)
    _tx(
        client, account, "2026-06-02", "-12345678901234567890.123456789012345677", large
    )
    _put(client, "2026-06", small, "0.000000000000000009", "this_month", asset_id=token)
    _put(
        client,
        "2026-06",
        large,
        "12345678901234567890.123456789012345678",
        "this_month",
    )
    rows = _rows(_month(client, "2026-06"))
    assert rows[large]["remaining"] == "0.000000000000000001"
    assert rows[small]["planned"] == "0.000000000000000005"
    assert rows[small]["spent"] == "0.000000000000000003"
    assert rows[small]["remaining"] == "0.000000000000000002"


def test_missing_rates_keep_valued_amounts_and_distinct_sorted_source_ids(
    client: httpx.Client, base: int
) -> None:
    account = _create(client, "accounts", name="Multi-asset")
    first = _create(client, "assets", name="Missing expense rate")
    second = _create(client, "assets", name="Missing target rate")
    third = _create(client, "assets", name="Missing income rate")
    fourth = _create(client, "assets", name="Missing uncategorized rate")
    group = _group(client, "Subscriptions")
    partial = _category(client, group, "Films")
    complete = _category(client, group, "Games")
    wages = _category(client, _group(client, "Pay", "income"), "Wages")
    _tx(client, account, "2026-07-01", "-6", partial, asset_id=first)
    _tx(client, account, "2026-07-01", "-7", partial, asset_id=first)
    _tx(client, account, "2026-07-01", "-8", partial)
    _tx(client, account, "2026-07-01", "-9", complete)
    _tx(client, account, "2026-07-01", "100", wages, asset_id=third)
    _tx(client, account, "2026-07-01", "40", wages)
    _tx(client, account, "2026-07-01", "-15", asset_id=fourth)
    # These rates are too late for the affected transaction and target.
    _rate(client, first, base, "2026-07-02T00:00:00Z", "10")
    _rate(client, second, base, "2026-08-01T00:00:00Z", "10")
    _put(client, "2026-07", partial, "12", "this_month", asset_id=second)
    _put(client, "2026-07", complete, "25", "this_month")
    report = _month(client, "2026-07")
    rows = _rows(report)
    assert rows[partial]["target_amount"] == "12"
    assert rows[partial]["target_asset_id"] == second
    assert rows[partial]["spent"] == "8"
    assert rows[partial]["is_valuation_complete"] is False
    assert rows[partial]["missing_rate_asset_ids"] == [first, second]
    assert rows[complete]["is_valuation_complete"] is True
    assert rows[complete]["missing_rate_asset_ids"] == []
    summary = report["summary"]
    assert summary["is_valuation_complete"] is False
    assert summary["missing_rate_asset_ids"] == [first, second, third, fourth]
    assert summary["planned_expense"] == "25"
    assert summary["actual_expense"] == "17"
    assert summary["actual_income"] == "40"

    for asset in [first, second, third, fourth]:
        _rate(client, asset, base, "2026-07-01T23:59:59Z", "2")
    restored = _month(client, "2026-07")
    assert _rows(restored)[partial]["is_valuation_complete"] is True
    assert _rows(restored)[partial]["missing_rate_asset_ids"] == []
    assert restored["summary"]["is_valuation_complete"] is True
    assert restored["summary"]["missing_rate_asset_ids"] == []
    assert restored["summary"]["planned_expense"] == "49"
    assert restored["summary"]["actual_expense"] == "73"
    assert restored["summary"]["actual_income"] == "240"
    assert restored["summary"]["actual_net_cash_flow"] == "167"
