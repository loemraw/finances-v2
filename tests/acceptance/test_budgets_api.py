"""Monthly Budgets through the public API and ledger history."""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from .conftest import LiveStack, run_live_stack

SETTINGS = "/api/budgets/settings/accounts"
MISSING_ID = 99999999
SUMMARY_AMOUNTS = [
    "planned_inflow",
    "planned_outflow",
    "planned_net",
    "inflow",
    "outflow",
    "net",
    "outflow_difference",
    "uncategorized_inflow",
    "uncategorized_outflow",
]


def _ok(response: httpx.Response) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def _create(client: httpx.Client, path: str, **fields: Any) -> int:
    response = client.post(f"/api/{path}", json=fields)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _group(client: httpx.Client, name: str, order: int = 0) -> int:
    return _create(client, "category-groups", name=name, sort_order=order)


def _category(client: httpx.Client, group: int, name: str, order: int = 0) -> int:
    return _create(client, "categories", group_id=group, name=name, sort_order=order)


def _account(client: httpx.Client, name: str, **fields: Any) -> int:
    return _create(client, "accounts", name=name, **fields)


def _asset(client: httpx.Client, name: str) -> int:
    return _create(client, "assets", name=name)


def _unknown_asset(client: httpx.Client) -> int:
    response = client.post("/api/assets/unknown")
    assert response.status_code in {200, 201}, response.text
    return response.json()["id"]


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


def _split(client: httpx.Client, transaction: int, *splits: dict[str, Any]) -> None:
    _ok(
        client.put(
            f"/api/transactions/{transaction}/splits", json={"splits": list(splits)}
        )
    )


def _delete_tx(client: httpx.Client, transaction: int) -> None:
    assert client.delete(f"/api/transactions/{transaction}").status_code == 204


def _rate(client: httpx.Client, asset: int, quote: int, as_of: str, rate: str) -> None:
    _create(
        client, f"assets/{asset}/rates", quote_asset_id=quote, as_of=as_of, rate=rate
    )


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[httpx.Client]:
    # Scenarios share one ledger, so their months must not overlap:
    # - whole-month totals use their own months before 2026 and `this_month` targets
    # - archiving uses the current UTC month and its neighbors
    # - other `onward` targets start in 2040 or later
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


@pytest.fixture
def this_month() -> str:
    """The current UTC month, waiting out a month end that could split a scenario."""
    margin = timedelta(seconds=30)
    now = datetime.now(UTC)
    if (now + margin).month != now.month:
        time.sleep(margin.total_seconds())
    return datetime.now(UTC).strftime("%Y-%m")


def _shift(month: str, offset: int) -> str:
    year, number = map(int, month.split("-"))
    index = year * 12 + number - 1 + offset
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def _head(client: httpx.Client) -> int:
    return _ok(client.get("/api/health"))["head_commit_id"]


def _patches(
    client: httpx.Client, previous: int, reason: str | None = None
) -> list[dict[str, Any]]:
    """Return the row changes of the one commit recorded since `previous`."""
    (commit,) = _ok(client.get("/api/history/commits", params={"limit": 1}))
    assert commit["id"] == _head(client) == previous + 1
    assert commit["parent_id"] == previous
    if reason is not None:
        assert commit["reason"] == reason
    return commit["patches"]


def _changes(
    patches: list[dict[str, Any]], category: int
) -> list[tuple[str, str, str, str | None]]:
    """Inserted and deleted targets as (op, month, applies, amount)."""
    changes = []
    for patch in patches:
        if patch["table_name"] != "budget_amount" or patch["op"] == "update":
            continue
        side = "new" if patch["op"] == "insert" else "old"
        row = {column: diff[side] for column, diff in patch["diff"].items()}
        if row["category_id"] == category:
            # The ledger leaves null columns out of inserted and deleted rows.
            changes.append(
                (patch["op"], row["month"], row["applies"], row.get("amount"))
            )
    return sorted(changes, key=lambda change: change[:3])


def _month(
    client: httpx.Client, month: str, quote: int | None = None
) -> dict[str, Any]:
    params = {} if quote is None else {"quote_asset_id": quote}
    report = _ok(client.get(f"/api/budgets/{month}", params=params))
    assert set(report) == {"month", "quote_asset_id", "summary", "categories"}
    assert report["month"] == month
    if quote is not None:
        assert report["quote_asset_id"] == quote
    return report


def _rows(report: dict[str, Any]) -> dict[int, dict[str, Any]]:
    rows = {row["category_id"]: row for row in report["categories"]}
    assert len(rows) == len(report["categories"])
    return rows


def _amounts(row: dict[str, Any]) -> tuple[str, str, str]:
    return row["planned"], row["actual"], row["difference"]


def _valuation(row: dict[str, Any]) -> tuple[bool, list[int], list[int]]:
    return (
        row["is_valuation_complete"],
        row["missing_rate_asset_ids"],
        row["unknown_asset_ids"],
    )


def _summary(**changes: Any) -> dict[str, Any]:
    return {
        **dict.fromkeys(SUMMARY_AMOUNTS, "0"),
        "is_valuation_complete": True,
        "missing_rate_asset_ids": [],
        "unknown_asset_ids": [],
        **changes,
    }


def _put(
    client: httpx.Client,
    month: str,
    category: int,
    amount: str | None,
    applies: str,
    **fields: Any,
) -> dict[str, Any]:
    return _ok(
        client.put(
            f"/api/budgets/{month}/categories/{category}",
            json={"amount": amount, "applies": applies, **fields},
        )
    )


def _revert(
    client: httpx.Client, month: str, category: int, reason: str | None = None
) -> None:
    response = client.delete(
        f"/api/budgets/{month}/categories/{category}/override",
        params={} if reason is None else {"reason": reason},
    )
    assert response.status_code == 204, response.text
    assert response.content == b""


def _target(
    amount: str | None, asset: int | None, source: str, baseline: str | None = None
) -> dict[str, Any]:
    return {
        "target_amount": amount,
        "target_asset_id": asset,
        "target_source": source,
        "baseline_effective_from": baseline,
    }


NO_TARGET = _target(None, None, "none")


def _assert_targets(
    client: httpx.Client, category: int, expected: dict[str, dict[str, Any]]
) -> None:
    for month, target in expected.items():
        row = _rows(_month(client, month))[category]
        assert {key: row[key] for key in target} == target, month


def _set_status(
    client: httpx.Client, path: str, item: int, status: str
) -> list[dict[str, Any]]:
    """Archive or unarchive in one commit, and return that commit's row changes."""
    before = _head(client)
    reason = f"Set {path} {item} {status}"
    body = {"status": status, "reason": reason}
    assert _ok(client.patch(f"/api/{path}/{item}", json=body))["status"] == status
    patches = _patches(client, before, reason)
    table = {"categories": "category", "category-groups": "category_group"}[path]
    assert [p["row_pk"] for p in patches if p["table_name"] == table] == [str(item)]
    assert {p["table_name"] for p in patches} <= {table, "budget_amount"}
    return patches


# ---------------------------------------------------------------------------
# Setting targets
# ---------------------------------------------------------------------------


def test_targets_and_report_without_a_base_asset(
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
        euro = _asset(client, "Euro")
        yen = _asset(client, "Yen")
        group = _group(client, "Housing")
        rent = _category(client, group, "Rent")
        repairs = _category(client, group, "Repairs")
        path = "/api/budgets/2025-12"
        no_asset = {"asset_id": None}
        before = _head(client)
        assert client.get(path).status_code == 422
        for target in [
            {"amount": "-700"},
            {"amount": "0"},
            {"amount": "0", **no_asset},
        ]:
            response = client.put(
                f"{path}/categories/{rent}", json={**target, "applies": "onward"}
            )
            assert response.status_code == 422, target
        assert _head(client) == before

        # Marking a category as not budgeted needs no asset.
        unset = _put(client, "2025-12", repairs, None, "onward", **no_asset)
        assert unset == {
            "month": "2025-12",
            "category_id": repairs,
            **_target(None, None, "onward", "2025-12"),
        }
        _put(client, "2025-12", rent, "-700", "onward", asset_id=euro)
        report = _month(client, "2025-12", euro)
        assert _amounts(_rows(report)[rent]) == ("-700", "0", "700")
        assert report["summary"] == _summary(
            planned_outflow="-700", planned_net="-700", outflow_difference="700"
        )

        # Without a base asset, only a direct rate can convert.
        unrated = _rows(_month(client, "2025-12", yen))[rent]
        assert _valuation(unrated) == (False, [euro], [])
        _rate(client, euro, yen, "2025-12-31T23:59:59Z", "160")
        rated = _rows(_month(client, "2025-12", yen))[rent]
        assert _amounts(rated) == ("-112000", "0", "112000")


def test_zero_is_a_target_and_null_is_not_budgeted(
    client: httpx.Client, base: int
) -> None:
    group = _group(client, "Hobbies")
    cat = _category(client, group, "Pottery")
    _put(client, "2040-01", cat, "-100", "onward")
    _put(client, "2040-02", cat, "0", "this_month")
    _put(client, "2040-03", cat, None, "this_month")
    _put(client, "2040-05", cat, "0", "onward")
    _put(client, "2040-07", cat, None, "onward")
    _put(client, "2040-09", cat, "-50", "this_month")
    _assert_targets(
        client,
        cat,
        {
            "2039-12": NO_TARGET,
            "2040-01": _target("-100", base, "onward", "2040-01"),
            "2040-02": _target("0", base, "this_month", "2040-01"),
            "2040-03": _target(None, None, "this_month", "2040-01"),
            "2040-04": _target("-100", base, "onward", "2040-01"),
            "2040-05": _target("0", base, "onward", "2040-05"),
            "2040-06": _target("0", base, "onward", "2040-05"),
            "2040-07": _target(None, None, "onward", "2040-07"),
            "2040-08": _target(None, None, "onward", "2040-07"),
            "2040-09": _target("-50", base, "this_month", "2040-07"),
            "2041-01": _target(None, None, "onward", "2040-07"),
        },
    )
    for month in ["2039-12", "2040-02", "2040-03", "2040-06", "2040-08"]:
        row = _rows(_month(client, month))[cat]
        assert _amounts(row) == ("0", "0", "0"), month
        assert _valuation(row) == (True, [], []), month

    # Null is saved as a row, even where nothing was budgeted.
    other = _category(client, group, "Painting")
    for applies, baseline in [("this_month", None), ("onward", "2040-01")]:
        before = _head(client)
        expected = _target(None, None, applies, baseline)
        saved = _put(client, "2040-01", other, None, applies, reason="No painting")
        assert saved == {"month": "2040-01", "category_id": other, **expected}
        patches = _patches(client, before, "No painting")
        assert ("insert", "2040-01", applies, None) in _changes(patches, other)
        before = _head(client)
        assert _put(client, "2040-01", other, None, applies) == saved
        assert _head(client) == before

    # A saved target and null replace each other in the same scope.
    saved = _put(client, "2040-01", other, "20", "onward")
    assert saved["target_amount"] == "20" and saved["target_asset_id"] == base
    saved = _put(client, "2040-01", other, None, "onward")
    assert saved["target_amount"] is None and saved["target_asset_id"] is None


def test_target_amounts_are_signed_and_canonical(
    client: httpx.Client, base: int
) -> None:
    cat = _category(client, _group(client, "Canonical"), "Amounts")
    for raw, saved in [
        ("-500", "-500"),
        ("5000", "5000"),
        ("+1.50", "1.5"),
        ("  -450.00  ", "-450"),
        ("-1.5e3", "-1500"),
        ("-0", "0"),
        ("-0.00", "0"),
        ("-0.000000000000000001", "-0.000000000000000001"),
        ("-" + "9" * 38, "-" + "9" * 38),
    ]:
        before = _head(client)
        result = _put(client, "2040-01", cat, raw, "this_month")
        assert result["target_amount"] == saved, raw
        row = _rows(_month(client, "2040-01"))[cat]
        assert row["target_amount"] == row["planned"] == saved, raw
        # "-0.00" equals the "0" already saved by "-0".
        assert _head(client) == before + (raw != "-0.00"), raw


def test_override_replaces_asset_and_reverts_to_what_applied_before(
    client: httpx.Client, base: int
) -> None:
    cat = _category(client, _group(client, "Travel"), "Flights")
    miles = _asset(client, "Air miles")
    account = _account(client, "Travel card")
    _tx(client, account, "2040-06-01", "-125", cat)
    before = _head(client)
    result = _put(client, "2040-06", cat, "-450", "onward", reason="Summer flights")
    baseline = _target("-450", base, "onward", "2040-06")
    assert result == {"category_id": cat, "month": "2040-06", **baseline}
    patches = _patches(client, before, "Summer flights")
    assert {p["table_name"] for p in patches} == {"budget_amount"}
    assert _changes(patches, cat) == [("insert", "2040-06", "onward", "-450")]

    _put(client, "2040-07", cat, "-200", "this_month")
    override = _put(client, "2040-07", cat, "-12000.00", "this_month", asset_id=miles)
    expected = _target("-12000", miles, "this_month", "2040-06")
    assert override == {"month": "2040-07", "category_id": cat, **expected}
    _assert_targets(
        client, cat, {"2040-06": baseline, "2040-07": expected, "2040-08": baseline}
    )
    before = _head(client)
    repeat = _put(client, "2040-07", cat, "-12000", "this_month", asset_id=miles)
    assert repeat == override
    assert _head(client) == before

    # Replacing the first override left one row to remove.
    _revert(client, "2040-07", cat, reason="Cancel trip")
    patches = _patches(client, before, "Cancel trip")
    assert {p["table_name"] for p in patches} == {"budget_amount"}
    assert _changes(patches, cat) == [("delete", "2040-07", "this_month", "-12000")]
    before = _head(client)
    _revert(client, "2040-07", cat)
    _revert(client, "2040-06", cat)
    assert _head(client) == before
    _assert_targets(client, cat, {"2040-06": baseline, "2040-07": baseline})
    # The 325 left over in June does not roll into July.
    june, july = [_rows(_month(client, m))[cat] for m in ["2040-06", "2040-07"]]
    assert _amounts(june) == ("-450", "-125", "325")
    assert _amounts(july) == ("-450", "0", "450")

    # Reverting falls back to nothing, or to a baseline that is not budgeted.
    _put(client, "2040-05", cat, "12", "this_month")
    _assert_targets(client, cat, {"2040-05": _target("12", base, "this_month")})
    _revert(client, "2040-05", cat)
    _put(client, "2040-09", cat, None, "onward")
    _put(client, "2040-10", cat, "-9", "this_month")
    _revert(client, "2040-10", cat)
    stopped = _target(None, None, "onward", "2040-09")
    _assert_targets(client, cat, {"2040-05": NO_TARGET, "2040-10": stopped})


def test_onward_keeps_later_targets_unless_cleared(
    client: httpx.Client, base: int
) -> None:
    group = _group(client, "Commute")
    rail = _category(client, group, "Rail")
    taxi = _category(client, group, "Taxi")
    points = _asset(client, "Rail points")
    _put(client, "2041-01", rail, "-10", "onward")
    _put(client, "2041-06", rail, "-50", "onward", asset_id=points)
    _put(client, "2041-06", rail, "-60", "this_month")
    _put(client, "2041-08", rail, "-80", "onward")
    _put(client, "2041-09", rail, "0", "this_month")
    _put(client, "2041-10", rail, None, "onward")
    _put(client, "2041-09", taxi, "-8", "this_month")
    before = _head(client)
    _put(client, "2041-06", rail, "-70", "onward", reason="Change rail pass")
    # The override for the same month goes, in the same commit.
    assert any(
        p["op"] == "delete" and p["diff"]["applies"]["old"] == "this_month"
        for p in _patches(client, before, "Change rail pass")
    )
    june = _target("-70", base, "onward", "2041-06")
    _assert_targets(
        client,
        rail,
        {
            "2041-05": _target("-10", base, "onward", "2041-01"),
            "2041-06": june,
            "2041-07": june,
            "2041-08": _target("-80", base, "onward", "2041-08"),
            "2041-09": _target("0", base, "this_month", "2041-08"),
            "2041-10": _target(None, None, "onward", "2041-10"),
        },
    )
    before = _head(client)
    _put(client, "2041-06", rail, "-70", "onward", clear_future=False)
    assert _head(client) == before

    # The same target is still a change when there is something to remove.
    _put(client, "2041-06", rail, "-65", "this_month")
    before = _head(client)
    _put(client, "2041-06", rail, "-70", "onward")
    assert _changes(_patches(client, before), rail) == [
        ("delete", "2041-06", "this_month", "-65")
    ]
    before = _head(client)
    _put(
        client, "2041-06", rail, "-70", "onward", clear_future=True, reason="Reset rail"
    )
    assert _changes(_patches(client, before, "Reset rail"), rail) == [
        ("delete", "2041-08", "onward", "-80"),
        ("delete", "2041-09", "this_month", "0"),
        ("delete", "2041-10", "onward", None),
    ]
    _assert_targets(
        client,
        rail,
        {
            "2041-05": _target("-10", base, "onward", "2041-01"),
            **dict.fromkeys(["2041-06", "2041-08", "2041-09", "2041-10"], june),
        },
    )
    _assert_targets(client, taxi, {"2041-09": _target("-8", base, "this_month")})
    before = _head(client)
    _put(client, "2041-06", rail, "-70", "onward", clear_future=True)
    assert _head(client) == before

    # Not budgeted from a month on can clear later targets too.
    _put(client, "2041-11", rail, "-90", "this_month")
    _put(client, "2041-07", rail, None, "onward", clear_future=True)
    stopped = _target(None, None, "onward", "2041-07")
    _assert_targets(
        client, rail, {"2041-06": june, "2041-07": stopped, "2041-11": stopped}
    )


def test_month_bounds_and_strict_format(client: httpx.Client) -> None:
    cat = _category(client, _group(client, "Calendar"), "Annual fee")
    target = {"amount": "-17", "applies": "this_month"}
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
        bulk = {"targets": [{"category_id": cat, **target}]}
        for response in [
            client.get(prefix),
            client.put(f"{prefix}/categories/{cat}", json=target),
            client.put(f"{prefix}/targets", json=bulk),
            client.delete(f"{prefix}/categories/{cat}/override"),
        ]:
            assert response.status_code == 422, (invalid, response.request.method)
    assert _head(client) == before
    for boundary in ["1900-01", "9999-12"]:
        _put(client, boundary, cat, "-17", "this_month")
        assert _rows(_month(client, boundary))[cat]["planned"] == "-17"


def test_invalid_target_requests_write_nothing(client: httpx.Client, base: int) -> None:
    cat = _category(client, _group(client, "Maintenance"), "Repairs")
    unknown = _unknown_asset(client)
    prefix = "/api/budgets/2042-01"
    path = f"{prefix}/categories/{cat}"
    valid = {"amount": "-1", "applies": "onward"}
    before = _head(client)
    for amount in [
        -1,
        0,
        2.5,
        True,
        "",
        " ",
        "NaN",
        "-Infinity",
        "1,000",
        "1_000",
        "1e-19",
        "-0.0000000000000000001",
        "9" * 39,
        "-" + "9" * 39,
    ]:
        response = client.put(path, json={**valid, "amount": amount})
        assert response.status_code == 422, amount
    for payload in [
        {"applies": "this_month"},
        {"amount": "-30"},
        {**valid, "applies": "yearly"},
        {**valid, "applies": "this_month", "clear_future": True},
        {"amount": None, "applies": "this_month", "clear_future": True},
        {"amount": None, "applies": "this_month", "asset_id": base},
        {"amount": None, "applies": "onward", "asset_id": base},
        {**valid, "asset_id": unknown},
        {**valid, "amount": "0", "asset_id": unknown},
        {**valid, "category_id": cat},
        {**valid, "rollover": True},
    ]:
        assert client.put(path, json=payload).status_code == 422, payload
    entry = {"category_id": cat, **valid}
    for body in [
        {"targets": [entry], "rollover": True},
        {"targets": [{**entry, "rollover": True}]},
        {},
    ]:
        assert client.put(f"{prefix}/targets", json=body).status_code == 422, body
    for url, payload in [
        (path, {**valid, "asset_id": MISSING_ID}),
        (f"{prefix}/categories/{MISSING_ID}", valid),
        (f"{prefix}/categories/{MISSING_ID}", {**valid, "amount": None}),
    ]:
        assert client.put(url, json=payload).status_code == 404, (url, payload)
    for quote, status in [(MISSING_ID, 404), (unknown, 422)]:
        response = client.get(prefix, params={"quote_asset_id": quote})
        assert response.status_code == status
    assert _head(client) == before
    _assert_targets(client, cat, {"2042-01": NO_TARGET})


def test_null_asset_id_is_the_same_as_leaving_it_out(
    client: httpx.Client, base: int
) -> None:
    cat = _category(client, _group(client, "Null asset"), "Anything")
    path = "/api/budgets/2042-02"
    for amount, asset in [("-5", base), ("0", base), (None, None)]:
        saved = _put(client, "2042-02", cat, amount, "this_month", asset_id=None)
        expected = _target(amount, asset, "this_month")
        assert saved == {"month": "2042-02", "category_id": cat, **expected}
        before = _head(client)
        entry = {"category_id": cat, "amount": amount, "applies": "this_month"}
        for target in [entry, {**entry, "asset_id": None}]:
            response = client.put(f"{path}/targets", json={"targets": [target]})
            assert _ok(response) == [saved]
        assert _put(client, "2042-02", cat, amount, "this_month") == saved
        assert _head(client) == before


def test_reasons_are_trimmed_and_limited_on_every_write(client: httpx.Client) -> None:
    cat = _category(client, _group(client, "Reasons"), "Explained")
    account = _account(client, "Explained card")
    month = "/api/budgets/2042-03"
    target = {"amount": "-5", "applies": "this_month"}
    later = {"category_id": cat, "amount": "-6", "applies": "onward"}
    long = "r" * 200

    def send(method: str, url: str, body: dict[str, Any], reason: str) -> int:
        fields = {**body, "reason": reason}
        sent = {"params": fields} if method == "DELETE" else {"json": fields}
        return client.request(method, url, **sent).status_code

    for method, url, body in [
        ("PUT", f"{month}/categories/{cat}", target),
        ("DELETE", f"{month}/categories/{cat}/override", {}),
        ("PUT", f"{month}/targets", {"targets": [later]}),
        ("PUT", f"{SETTINGS}/{account}", {"included": False}),
    ]:
        before = _head(client)
        for reason in ["", " \t ", long + "r"]:
            assert send(method, url, body, reason) == 422, (method, url, reason)
        assert _head(client) == before
        # Each request is a real change, so a rejected one left it to be made.
        assert send(method, url, body, f"  {long}  ") in {200, 204}, (method, url)
        _patches(client, before, long)


def test_bulk_request_order_single_commit_and_noop(
    client: httpx.Client, base: int
) -> None:
    group = _group(client, "Activities")
    art = _category(client, group, "Art")
    music = _category(client, group, "Music")
    yoga = _category(client, group, "Yoga")
    token = _asset(client, "Studio credits")
    _put(client, "2045-03", art, "-99", "this_month")
    _put(client, "2045-03", yoga, "-5", "this_month")
    path = "/api/budgets/2045-01/targets"
    targets = [
        {
            "category_id": yoga,
            "amount": "-14.50",
            "asset_id": token,
            "applies": "this_month",
        },
        {"category_id": music, "amount": None, "applies": "onward"},
        {
            "category_id": art,
            "amount": "23",
            "applies": "onward",
            "clear_future": True,
        },
    ]
    payload = {"targets": targets, "reason": "Monthly plan"}
    before = _head(client)
    results = _ok(client.put(path, json=payload))
    assert results == [
        {
            "month": "2045-01",
            "category_id": yoga,
            **_target("-14.5", token, "this_month"),
        },
        {
            "month": "2045-01",
            "category_id": music,
            **_target(None, None, "onward", "2045-01"),
        },
        {
            "month": "2045-01",
            "category_id": art,
            **_target("23", base, "onward", "2045-01"),
        },
    ]
    patches = _patches(client, before, "Monthly plan")
    assert _changes(patches, yoga) == [("insert", "2045-01", "this_month", "-14.5")]
    assert _changes(patches, music) == [("insert", "2045-01", "onward", None)]
    assert _changes(patches, art) == [
        ("delete", "2045-03", "this_month", "-99"),
        ("insert", "2045-01", "onward", "23"),
    ]
    _assert_targets(client, art, {"2045-03": _target("23", base, "onward", "2045-01")})
    _assert_targets(client, yoga, {"2045-03": _target("-5", base, "this_month")})
    before = _head(client)
    assert _ok(client.put(path, json=payload)) == results
    assert _head(client) == before

    # Entries that are already saved add nothing to the commit.
    targets[1] = {"category_id": music, "amount": "-6", "applies": "this_month"}
    results = _ok(client.put(path, json=payload))
    assert [row["category_id"] for row in results] == [yoga, music, art]
    patches = _patches(client, before, "Monthly plan")
    assert _changes(patches, music) == [("insert", "2045-01", "this_month", "-6")]
    assert _changes(patches, yoga) == _changes(patches, art) == []


def test_bulk_fails_as_a_whole(client: httpx.Client, base: int) -> None:
    group = _group(client, "Seasonal")
    garden = _category(client, group, "Gardening")
    pool = _category(client, group, "Pool")
    archived = _category(client, group, "Skiing")
    _set_status(client, "categories", archived, "archived")
    unknown = _unknown_asset(client)
    _put(client, "2046-03", garden, "-25", "this_month")
    _put(client, "2046-04", garden, "-75", "onward")
    replace = {
        "category_id": garden,
        "amount": "-50",
        "applies": "onward",
        "clear_future": True,
    }
    entry = {"category_id": pool, "amount": "-3", "applies": "this_month"}
    before = _head(client)
    for targets, status in [
        ([], 422),
        ([replace, {**entry, "category_id": garden}], 422),
        ([replace, {**entry, "amount": "three"}], 422),
        ([replace, {**entry, "amount": None, "asset_id": base}], 422),
        ([replace, {**entry, "clear_future": True}], 422),
        ([replace, {**entry, "asset_id": unknown}], 422),
        ([replace, {**entry, "asset_id": MISSING_ID}], 404),
        ([replace, {**entry, "category_id": MISSING_ID}], 404),
        ([replace, {**entry, "category_id": archived}], 409),
    ]:
        response = client.put("/api/budgets/2046-03/targets", json={"targets": targets})
        assert response.status_code == status, (targets, response.text)
        assert _head(client) == before
    _assert_targets(
        client,
        garden,
        {
            "2046-03": _target("-25", base, "this_month"),
            "2046-04": _target("-75", base, "onward", "2046-04"),
        },
    )
    _assert_targets(client, pool, {"2046-03": NO_TARGET})


def test_archived_category_rejects_targets(client: httpx.Client) -> None:
    archived = _category(client, _group(client, "Pets"), "Grooming")
    group = _group(client, "Books")
    in_archived_group = _category(client, group, "Textbooks")
    for category in [archived, in_archived_group]:
        _set_status(client, "categories", category, "archived")
    _set_status(client, "category-groups", group, "archived")
    before = _head(client)
    for category in [archived, in_archived_group]:
        for month in ["2015-02", "2043-02"]:
            for payload in [
                {"amount": "-19", "applies": "this_month"},
                {"amount": "19", "applies": "onward"},
                {"amount": None, "applies": "onward"},
            ]:
                response = client.put(
                    f"/api/budgets/{month}/categories/{category}", json=payload
                )
                assert response.status_code == 409, response.text
    assert _head(client) == before


def test_reverting_an_override_does_not_check_the_category(
    client: httpx.Client, base: int, this_month: str
) -> None:
    earlier, last = _shift(this_month, -2), _shift(this_month, -1)
    group = _group(client, "Closed shop")
    cats = [_category(client, group, "Stock")]
    cats.append(_category(client, _group(client, "Old shop"), "Stock"))
    for cat in cats:
        _put(client, earlier, cat, "-100", "onward")
        _put(client, earlier, cat, "-30", "this_month")
        _put(client, last, cat, "-80", "this_month")
        _set_status(client, "categories", cat, "archived")
    _set_status(client, "category-groups", group, "archived")
    for cat in cats:
        before = _head(client)
        _revert(client, last, cat, reason="Drop override")
        patches = _patches(client, before, "Drop override")
        assert _changes(patches, cat) == [("delete", last, "this_month", "-80")]
        baseline = _target("-100", base, "onward", earlier)
        override = _target("-30", base, "this_month", earlier)
        _assert_targets(client, cat, {earlier: override, last: baseline})

    before = _head(client)
    for cat in [*cats, MISSING_ID]:
        _revert(client, last, cat)
    assert _head(client) == before


def test_category_keeps_targets_when_moved_to_any_active_group(
    client: httpx.Client, base: int
) -> None:
    spending = _group(client, "Project costs")
    income = _group(client, "Income")
    closed = _group(client, "Closed projects")
    _set_status(client, "category-groups", closed, "archived")
    cat = _category(client, spending, "Materials")
    _category(client, income, "Royalties")
    _tx(client, _account(client, "Project card"), "2047-02-03", "-30", cat)
    _put(client, "2047-01", cat, "-120", "onward")
    _put(client, "2047-02", cat, "40", "this_month")
    _put(client, "2047-03", cat, None, "onward")
    expected = {
        "2047-01": _target("-120", base, "onward", "2047-01"),
        "2047-02": _target("40", base, "this_month", "2047-01"),
        "2047-03": _target(None, None, "onward", "2047-03"),
    }
    for group, name in [(income, "Income"), (spending, "Project costs")]:
        before = _head(client)
        moved = _ok(client.patch(f"/api/categories/{cat}", json={"group_id": group}))
        assert moved["group_id"] == group
        assert {p["table_name"] for p in _patches(client, before)} == {"category"}
        _assert_targets(client, cat, expected)
        row = _rows(_month(client, "2047-02"))[cat]
        assert (row["group_id"], row["group_name"]) == (group, name)
        assert _amounts(row) == ("40", "-30", "-70")

    before = _head(client)
    for body in [
        {"group_id": closed},
        {"group_id": income, "name": "royalties"},
    ]:
        assert client.patch(f"/api/categories/{cat}", json=body).status_code == 409
    assert _head(client) == before
    _assert_targets(client, cat, expected)


# ---------------------------------------------------------------------------
# Archiving stops the budget
# ---------------------------------------------------------------------------


def test_archiving_unused_category_stops_budget_from_current_month(
    client: httpx.Client, base: int, this_month: str
) -> None:
    def month(offset: int) -> str:
        return _shift(this_month, offset)

    group = _group(client, "Memberships")
    cat = _category(client, group, "Gym")
    sibling = _category(client, group, "Library")
    _tx(client, _account(client, "Gym card"), f"{month(-1)}-01", "-60", cat)
    _put(client, month(-2), cat, "-100", "onward")
    _put(client, month(-1), cat, "-80", "this_month")
    _put(client, month(0), cat, "-70", "this_month")
    _put(client, month(1), cat, None, "this_month")
    _put(client, month(2), cat, "-90", "this_month")
    _put(client, month(3), cat, "-300", "onward")
    _put(client, month(-2), sibling, "-5", "onward")
    kept = {
        month(-3): NO_TARGET,
        month(-2): _target("-100", base, "onward", month(-2)),
        month(-1): _target("-80", base, "this_month", month(-2)),
    }
    _assert_targets(client, cat, kept)

    patches = _set_status(client, "categories", cat, "archived")
    assert _changes(patches, cat) == [
        ("delete", month(0), "this_month", "-70"),
        ("delete", month(1), "this_month", None),
        ("delete", month(2), "this_month", "-90"),
        ("delete", month(3), "onward", "-300"),
        ("insert", month(0), "onward", None),
    ]
    assert len(patches) == 6
    del kept[month(-3)]
    _assert_targets(client, cat, kept)
    for offset in [-3, 0, 1, 2, 3, 12]:
        assert cat not in _rows(_month(client, month(offset))), offset
    _assert_targets(
        client, sibling, {month(0): _target("-5", base, "onward", month(-2))}
    )

    # Unarchiving restores nothing.
    assert len(_set_status(client, "categories", cat, "active")) == 1
    stopped = _target(None, None, "onward", month(0))
    _assert_targets(
        client,
        cat,
        {**kept, **{month(offset): stopped for offset in [0, 1, 2, 3, 12]}},
    )
    _put(client, month(1), cat, "-40", "onward")
    resumed = _target("-40", base, "onward", month(1))
    _assert_targets(
        client, cat, {month(0): stopped, month(1): resumed, month(3): resumed}
    )


def test_archiving_category_used_this_month_stops_budget_next_month(
    client: httpx.Client, base: int, this_month: str
) -> None:
    last, following, after = [_shift(this_month, offset) for offset in [-1, 1, 2]]
    account = _account(client, "Streaming card")
    cat = _category(client, _group(client, "Streaming"), "Films")
    _put(client, last, cat, "-100", "onward")
    _put(client, this_month, cat, "-70", "this_month")
    _put(client, following, cat, "-300", "onward")
    _put(client, after, cat, "-5", "this_month")
    bought = _tx(client, account, f"{this_month}-01", "-20", cat)
    current = _target("-70", base, "this_month", last)

    _set_status(client, "categories", cat, "archived")
    _assert_targets(
        client, cat, {last: _target("-100", base, "onward", last), this_month: current}
    )
    row = _rows(_month(client, this_month))[cat]
    assert _amounts(row) == ("-70", "-20", "50")
    for month in [following, after]:
        assert cat not in _rows(_month(client, month))

    _set_status(client, "categories", cat, "active")
    stopped = _target(None, None, "onward", following)
    _assert_targets(
        client, cat, {this_month: current, following: stopped, after: stopped}
    )

    # Once its only transaction is gone, archiving again stops it a month earlier.
    _delete_tx(client, bought)
    _set_status(client, "categories", cat, "archived")
    assert cat not in _rows(_month(client, this_month))
    _set_status(client, "categories", cat, "active")
    stopped = _target(None, None, "onward", this_month)
    _assert_targets(
        client,
        cat,
        {
            last: _target("-100", base, "onward", last),
            **dict.fromkeys([this_month, following, after], stopped),
        },
    )


def test_stop_month_depends_only_on_counted_transactions(
    client: httpx.Client, base: int, this_month: str
) -> None:
    last, following = _shift(this_month, -1), _shift(this_month, 1)
    today = f"{this_month}-01"
    account = _account(client, "Everyday card")
    excluded = _account(client, "Ignored card")
    _ok(client.put(f"{SETTINGS}/{excluded}", json={"included": False}))
    group = _group(client, "Stop month")
    names = ["Deleted", "Excluded", "Split", "Next", "Child", "Unrated", "Zero"]
    cats = {name: _category(client, group, name) for name in names}

    _delete_tx(client, _tx(client, account, today, "-1", cats["Deleted"]))
    _tx(client, excluded, today, "-1", cats["Excluded"])
    parent = _tx(client, account, today, "-3", cats["Split"])
    _split(
        client,
        parent,
        {"amount": "-2", "category_id": cats["Child"]},
        {"amount": "-1"},
    )
    _tx(client, account, f"{following}-01", "-4", cats["Next"])
    unrated = _asset(client, "Unrated stop month asset")
    _tx(client, account, today, "-1", cats["Unrated"], asset_id=unrated)
    _tx(client, account, today, "0", cats["Zero"])

    for name, cat in cats.items():
        counted = name in {"Child", "Unrated", "Zero"}
        stop = following if counted else this_month
        # A plan to net zero is stopped like any other target.
        _put(client, last, cat, "0", "onward")
        patches = _set_status(client, "categories", cat, "archived")
        assert _changes(patches, cat) == [("insert", stop, "onward", None)], name
        row = _rows(_month(client, this_month)).get(cat)
        assert (row is not None) == counted, name
        _assert_targets(client, cat, {last: _target("0", base, "onward", last)})

    # A later month keeps its row for a counted transaction, but not its target.
    row = _rows(_month(client, following))[cats["Next"]]
    assert row["target_amount"] is None
    assert _amounts(row) == ("0", "-4", "-4")


def test_archiving_without_a_running_budget(
    client: httpx.Client, base: int, this_month: str
) -> None:
    def month(offset: int) -> str:
        return _shift(this_month, offset)

    group = _group(client, "Nothing to stop")
    never = _category(client, group, "Never")
    past = _category(client, group, "Past")
    ended = _category(client, group, "Ended")
    future = _category(client, group, "Future")
    later = _category(client, group, "Later")
    _put(client, month(-1), past, "-8", "this_month")
    _put(client, month(-3), ended, "-9", "onward")
    _put(client, month(-1), ended, None, "onward")
    _put(client, month(1), future, "-10", "this_month")
    _put(client, month(2), future, "-11", "onward")
    _put(client, month(-3), later, "-12", "onward")
    _put(client, month(-1), later, None, "onward")
    _put(client, month(1), later, "-13", "onward")
    stopped = _target(None, None, "onward", month(-1))
    for cat, changes, expected in [
        (never, [], {month(0): NO_TARGET}),
        (
            past,
            [],
            {month(-1): _target("-8", base, "this_month"), month(0): NO_TARGET},
        ),
        (
            ended,
            [],
            {
                month(-2): _target("-9", base, "onward", month(-3)),
                month(0): stopped,
            },
        ),
        (
            future,
            [
                ("delete", month(1), "this_month", "-10"),
                ("delete", month(2), "onward", "-11"),
            ],
            {month(1): NO_TARGET, month(2): NO_TARGET},
        ),
        (
            later,
            [("delete", month(1), "onward", "-13")],
            {
                month(-2): _target("-12", base, "onward", month(-3)),
                month(1): stopped,
            },
        ),
    ]:
        patches = _set_status(client, "categories", cat, "archived")
        assert _changes(patches, cat) == changes
        assert len(patches) == 1 + len(changes)
        assert len(_set_status(client, "categories", cat, "active")) == 1
        _assert_targets(client, cat, expected)


def test_archiving_group_never_changes_a_budget(
    client: httpx.Client, base: int, this_month: str
) -> None:
    last, following = _shift(this_month, -1), _shift(this_month, 1)
    months = [last, this_month, following]
    group = _group(client, "Second home")
    used = _category(client, group, "Utilities")
    unused = _category(client, group, "Rent received")
    account = _account(client, "Home card")
    paid = _tx(client, account, f"{this_month}-01", "-20", used)
    _put(client, last, used, "-100", "onward")
    _put(client, last, unused, "3000", "onward")

    def reports() -> list[dict[str, Any]]:
        return [_month(client, month) for month in months]

    # An active category keeps its group, and so its budget, from being archived.
    _set_status(client, "categories", unused, "archived")
    before, planned = _head(client), reports()
    refused = client.patch(f"/api/category-groups/{group}", json={"status": "archived"})
    assert refused.status_code == 409, refused.text
    assert _head(client) == before
    assert reports() == planned

    # `used` stops next month. Without its transaction it would stop this month, but
    # archiving the group does not look at it again.
    _set_status(client, "categories", used, "archived")
    _delete_tx(client, paid)
    planned = reports()
    assert _amounts(_rows(planned[1])[used]) == ("-100", "0", "100")
    for status in ["archived", "active"]:
        assert len(_set_status(client, "category-groups", group, status)) == 1
        assert reports() == planned
    _set_status(client, "categories", used, "active")
    kept = _target("-100", base, "onward", last)
    stopped = _target(None, None, "onward", following)
    _assert_targets(client, used, {last: kept, this_month: kept, following: stopped})


def test_concurrent_target_write_never_survives_archiving(
    client: httpx.Client, this_month: str
) -> None:
    group = _group(client, "Contended")
    with ThreadPoolExecutor(max_workers=2) as pool:
        for number in range(12):
            cat = _category(client, group, f"Contended {number}")
            write = pool.submit(
                client.put,
                f"/api/budgets/{this_month}/categories/{cat}",
                json={"amount": "-10", "applies": "onward"},
            )
            archive = pool.submit(
                client.patch, f"/api/categories/{cat}", json={"status": "archived"}
            )
            assert archive.result().status_code == 200, archive.result().text
            assert write.result().status_code in {200, 409}, write.result().text
            _set_status(client, "categories", cat, "active")
            _assert_targets(client, cat, {this_month: NO_TARGET})


# ---------------------------------------------------------------------------
# Monthly report
# ---------------------------------------------------------------------------


def test_active_categories_are_listed_in_order_without_targets(
    client: httpx.Client, base: int
) -> None:
    later = _group(client, "Zoology", order=20)
    first = _group(client, "Utilities and bills", order=10)
    middle = _group(client, "animals", order=20)
    last = _category(client, later, "Zoo")
    food = _category(client, middle, "Food")
    water = _category(client, first, "Water", order=5)
    electricity = _category(client, first, "electricity", order=5)
    waste = _category(client, first, "Waste", order=1)
    _put(client, "2016-01", food, "-5", "this_month")
    before = _head(client)
    report = _month(client, "2016-01")
    assert report["quote_asset_id"] == base
    groups = {later, first, middle}
    listed = [r["category_id"] for r in report["categories"] if r["group_id"] in groups]
    assert listed == [waste, electricity, water, food, last]
    assert _rows(report)[water] == {
        "category_id": water,
        "category_name": "Water",
        "group_id": first,
        "group_name": "Utilities and bills",
        **NO_TARGET,
        "planned": "0",
        "actual": "0",
        "difference": "0",
        "is_valuation_complete": True,
        "missing_rate_asset_ids": [],
        "unknown_asset_ids": [],
    }
    assert _month(client, "2016-02")["summary"] == _summary()
    assert _head(client) == before


def test_realistic_seed_keeps_its_groups_and_categories(
    live_stack: LiveStack, this_month: str
) -> None:
    with httpx.Client(base_url=live_stack.app_url, timeout=10) as client:
        report = _month(client, this_month)
    assert [(r["group_name"], r["category_name"]) for r in report["categories"]] == [
        ("Income", "Salary"),
        ("Income", "Interest & Dividends"),
        ("Essentials", "Groceries"),
        ("Essentials", "Housing & Utilities"),
        ("Essentials", "Taxes"),
        ("Essentials", "Health & Benefits"),
        ("Lifestyle", "Dining"),
        ("Lifestyle", "Travel"),
        ("Lifestyle", "Shopping"),
        ("Pass-Through", "Reimbursable"),
    ]


def test_realistic_seed_shows_every_budget_state(live_stack: LiveStack) -> None:
    with httpx.Client(base_url=live_stack.app_url, timeout=10) as client:
        assets = _ok(client.get("/api/assets"))
        euro = next(asset["id"] for asset in assets if asset["symbol"] == "EUR")
        previous, current, following, in_euros = [
            {row["category_name"]: row for row in _month(client, *args)["categories"]}
            for args in [("2026-11",), ("2026-12",), ("2027-01",), ("2026-12", euro)]
        ]
    assert {
        name: (row["target_amount"], *_amounts(row)) for name, row in current.items()
    } == {
        "Salary": ("5000", "5000", "5000", "0"),
        "Housing & Utilities": ("-1850", "-1850", "-1850", "0"),
        "Taxes": ("-1150", "-1150", "-1150", "0"),
        "Health & Benefits": ("-350", "-350", "-350", "0"),
        "Interest & Dividends": ("100", "100", "125.5", "25.5"),
        "Groceries": ("-600", "-600", "-87.5", "512.5"),
        "Dining": ("-60", "-60", "-64.2", "-4.2"),
        "Shopping": ("0", "0", "-55", "-55"),
        "Travel": ("-500", "-500", "0", "500"),  # The euro amount has no rate.
        "Reimbursable": (None, "0", "-189", "-189"),
    }
    assert in_euros["Travel"]["actual"] == "-48.5"
    for name, row in current.items():
        missing = [euro] if name == "Travel" else []
        assert _valuation(row) == (not missing, missing, []), name
    assert current["Travel"]["target_source"] == "this_month"
    for month in [previous, following]:
        assert month["Travel"]["target_amount"] == "-100"
        assert month["Travel"]["target_source"] == "onward"


def test_returned_purchase_counts_in_neither_inflow_nor_outflow(
    client: httpx.Client,
) -> None:
    account = _account(client, "Example checking")
    group = _group(client, "Example")
    paycheck = _category(client, group, "Paycheck")
    groceries = _category(client, group, "Groceries")
    electronics = _category(client, group, "Electronics")
    _tx(client, account, "2019-06-01", "5000", paycheck)
    _tx(client, account, "2019-06-02", "-400", groceries)
    _tx(client, account, "2019-06-03", "-900", electronics)
    _tx(client, account, "2019-06-20", "900", electronics)
    report = _month(client, "2019-06")
    assert _amounts(_rows(report)[electronics]) == ("0", "0", "0")
    assert report["summary"] == _summary(
        inflow="5000", outflow="-400", net="4600", outflow_difference="-400"
    )


def test_report_compares_signed_plans_and_nets_each_category(
    client: httpx.Client,
) -> None:
    account = _account(client, "Household checking")
    group = _group(client, "Household")
    plans: dict[str, str | None] = {
        "Groceries": "-500",
        "Dining": "-200",
        "Paycheck": None,
        "Returns": None,
        "Freelance": "300",
        "Bonus": "1000",
    }
    amounts = {
        "Groceries": ["-450", "50"],
        "Dining": ["-260"],
        "Paycheck": ["5000"],
        "Returns": ["-6", "25"],
        "Freelance": ["-40"],
        "Bonus": ["1200", "-30"],
    }
    cats = {name: _category(client, group, name) for name in plans}
    for name, cat in cats.items():
        if (plan := plans[name]) is not None:
            _put(client, "2019-05", cat, plan, "this_month")
        for amount in amounts[name]:
            _tx(client, account, "2019-05-11", amount, cat)
    for amount in ["9.25", "-17.5", "-20", "20"]:
        _tx(client, account, "2019-05-12", amount)

    report = _month(client, "2019-05")
    rows = _rows(report)
    assert {name: _amounts(rows[cat]) for name, cat in cats.items()} == {
        "Groceries": ("-500", "-400", "100"),
        "Dining": ("-200", "-260", "-60"),
        "Paycheck": ("0", "5000", "5000"),
        "Returns": ("0", "19", "19"),
        "Freelance": ("300", "-40", "-340"),
        "Bonus": ("1000", "1170", "170"),
    }
    assert report["summary"] == _summary(
        planned_inflow="1300",
        planned_outflow="-700",
        planned_net="600",
        uncategorized_inflow="29.25",
        uncategorized_outflow="-37.5",
        inflow="6218.25",  # 5000 + 19 + 1170 + 29.25
        outflow="-737.5",  # -400 - 260 - 40 - 37.5
        net="5480.75",
        outflow_difference="-37.5",
    )


def test_only_counted_transactions_of_the_month_are_included(
    client: httpx.Client,
) -> None:
    account = _account(client, "Joint checking")
    savings = _account(client, "Joint savings")
    group = _group(client, "Shopping")
    food = _category(client, group, "Food")
    clothes = _category(client, group, "Clothing")
    _tx(client, account, "2024-01-31", "-888", food)
    _tx(client, account, "2024-02-01", "-100", food, status="pending")
    _tx(client, account, "2024-02-29", "15", food, status="reconciled")
    _tx(client, account, "2024-03-01", "-777", food)
    _tx(client, account, "2024-02-11", "19", clothes)
    _tx(client, account, "2024-02-11", "-17.5")
    _tx(client, account, "2024-02-11", "9.25")
    _tx(client, account, "2024-02-11", "400", is_transfer=True)
    _tx(client, account, "2024-02-11", "-300", transfer_account_id=savings)
    _delete_tx(client, _tx(client, account, "2024-02-11", "-999", food))
    _split(
        client,
        _tx(client, account, "2024-02-12", "-60", food),
        {"amount": "-35", "category_id": food},
        {"amount": "-10", "category_id": clothes},
        {"amount": "-5"},
        {"amount": "-10", "is_transfer": True},
    )
    report = _month(client, "2024-02")
    rows = _rows(report)
    assert _amounts(rows[food]) == ("0", "-120", "-120")
    assert _amounts(rows[clothes]) == ("0", "9", "9")
    assert report["summary"] == _summary(
        uncategorized_inflow="9.25",
        uncategorized_outflow="-22.5",
        inflow="18.25",
        outflow="-142.5",
        net="-124.25",
        outflow_difference="-142.5",
    )


def test_archived_categories_listed_only_with_a_target_or_counted_transaction(
    client: httpx.Client,
) -> None:
    account = _account(client, "Old card")
    excluded = _account(client, "Old business card")
    _ok(client.put(f"{SETTINGS}/{excluded}", json={"included": False}))
    month = "2025-03"
    cats: dict[str, list[int]] = {}
    groups = [_group(client, name) for name in ["Former home", "Former job"]]
    for group in groups:
        for name in ["Paint", "Moving", "Tax", "Zero", "Null", "Ignored", "Empty"]:
            cats.setdefault(name, []).append(_category(client, group, name))
    for cat in cats["Paint"]:
        _tx(client, account, "2025-03-02", "-25", cat)
        _tx(client, account, "2025-03-03", "25", cat)
    for cat in cats["Moving"]:
        _put(client, month, cat, "-90", "this_month")
    for cat in cats["Tax"]:
        _tx(client, account, "2025-03-04", "-15", cat)
    for cat in cats["Zero"]:
        _put(client, month, cat, "0", "this_month")
    for cat in cats["Null"]:
        _put(client, month, cat, None, "this_month")
    for cat in cats["Ignored"]:
        _tx(client, excluded, "2025-03-04", "-4", cat)
        _delete_tx(client, _tx(client, account, "2025-03-04", "-4", cat))
    everything = {cat for pair in cats.values() for cat in pair}
    active = _month(client, month)
    assert everything <= set(_rows(active))

    # One group stays active with its archived categories, the other is archived too.
    for cat in everything:
        _set_status(client, "categories", cat, "archived")
    _set_status(client, "category-groups", groups[1], "archived")
    report = _month(client, month)
    rows = _rows(report)
    assert everything & set(rows) == {
        cat for name in ["Paint", "Moving", "Tax", "Zero"] for cat in cats[name]
    }
    for name, expected in [
        ("Paint", ("0", "0", "0")),
        ("Moving", ("-90", "0", "90")),
        ("Tax", ("0", "-15", "-15")),
        ("Zero", ("0", "0", "0")),
    ]:
        for cat in cats[name]:
            assert _amounts(rows[cat]) == expected, name
            assert rows[cat] == _rows(active)[cat], name
    assert active["summary"] == report["summary"]
    assert report["summary"] == _summary(
        planned_outflow="-180",
        planned_net="-180",
        outflow="-30",
        net="-30",
        outflow_difference="150",
    )
    assert everything.isdisjoint(_rows(_month(client, "2025-04")))


# ---------------------------------------------------------------------------
# Account settings
# ---------------------------------------------------------------------------


def test_account_settings_list_changes_and_errors(client: httpx.Client) -> None:
    second = _account(client, "Shared wallet")
    third = _account(client, "Shared wallet")
    first = _account(client, "Business account")
    names = {
        first: "Business account",
        second: "Shared wallet",
        third: "Shared wallet",
    }

    def listed() -> list[tuple[int, str, bool]]:
        rows = _ok(client.get(SETTINGS))
        assert all(
            set(row) == {"account_id", "account_name", "included"} for row in rows
        )
        return [
            (row["account_id"], row["account_name"], row["included"])
            for row in rows
            if row["account_id"] in names
        ]

    assert listed() == [(account, name, True) for account, name in names.items()]
    url = f"{SETTINGS}/{second}"
    setting = {"account_id": second, "account_name": "Shared wallet"}
    before = _head(client)
    assert _ok(client.put(url, json={"included": True})) == {
        **setting,
        "included": True,
    }
    assert _head(client) == before
    for included, op in [(False, "insert"), (True, "delete"), (False, "insert")]:
        body = {"included": included, "reason": "Change scope"}
        expected = {**setting, "included": included}
        assert _ok(client.put(url, json=body)) == expected
        (patch,) = _patches(client, before, "Change scope")
        assert (patch["table_name"], patch["op"], patch["row_pk"]) == (
            "budget_excluded_account",
            op,
            str(second),
        )
        assert listed() == [
            (first, names[first], True),
            (second, names[second], included),
            (third, names[third], True),
        ]
        before = _head(client)
        assert _ok(client.put(url, json=body)) == expected
        assert _head(client) == before

    for body in [{}, {"included": None}, {"included": True, "hidden": True}]:
        assert client.put(url, json=body).status_code == 422, body
    missing = client.put(f"{SETTINGS}/{MISSING_ID}", json={"included": False})
    assert missing.status_code == 404
    assert _head(client) == before

    # Archiving hides the setting and locks it, but keeps it.
    for account in [second, third]:
        _ok(client.patch(f"/api/accounts/{account}", json={"status": "archived"}))
    assert listed() == [(first, names[first], True)]
    before = _head(client)
    for account in [second, third]:
        for included in [True, False]:
            response = client.put(f"{SETTINGS}/{account}", json={"included": included})
            assert response.status_code == 409, (account, included)
    assert _head(client) == before
    for account in [second, third]:
        _ok(client.patch(f"/api/accounts/{account}", json={"status": "active"}))
    assert listed() == [
        (first, names[first], True),
        (second, names[second], False),
        (third, names[third], True),
    ]


def test_account_settings_are_ordered_like_funds(client: httpx.Client) -> None:
    names = ["order b", "Order a", "ORDER C", "Order a", "order A"]
    accounts = {_account(client, name) for name in names}
    budgets, funds = [
        [
            row["account_id"]
            for row in _ok(client.get(path))
            if row["account_id"] in accounts
        ]
        for path in [SETTINGS, "/api/funds/settings/accounts"]
    ]
    assert set(budgets) == accounts
    assert budgets == funds


def test_excluded_accounts_leave_the_report_and_archived_ones_stay(
    client: httpx.Client,
) -> None:
    wallet = _account(client, "Lunch wallet")
    business = _account(client, "Lunch business card")
    cat = _category(client, _group(client, "Eating out"), "Lunch")
    _tx(client, wallet, "2025-05-06", "-5", cat)
    _tx(client, business, "2025-05-06", "-12", cat)
    _tx(client, business, "2025-05-07", "45")
    _put(client, "2025-05", cat, "-20", "this_month")
    plan = {"planned_outflow": "-20", "planned_net": "-20"}
    everything = _summary(
        **plan,
        uncategorized_inflow="45",
        inflow="45",
        outflow="-17",
        net="28",
        outflow_difference="3",
    )
    initial = _month(client, "2025-05")
    assert _amounts(_rows(initial)[cat]) == ("-20", "-17", "3")
    assert initial["summary"] == everything

    _ok(client.put(f"{SETTINGS}/{business}", json={"included": False}))
    for status in ["active", "archived", "active"]:
        _ok(client.patch(f"/api/accounts/{business}", json={"status": status}))
        report = _month(client, "2025-05")
        assert _amounts(_rows(report)[cat]) == ("-20", "-5", "15")
        assert report["summary"] == _summary(
            **plan, outflow="-5", net="-5", outflow_difference="15"
        )
    _ok(client.put(f"{SETTINGS}/{business}", json={"included": True}))
    assert _month(client, "2025-05") == initial
    _ok(client.patch(f"/api/accounts/{business}", json={"status": "archived"}))
    assert _month(client, "2025-05") == initial


# ---------------------------------------------------------------------------
# Valuation
# ---------------------------------------------------------------------------


def test_rates_to_the_base_asset_convert_in_both_directions(
    client: httpx.Client, base: int
) -> None:
    account = _account(client, "Travel checking")
    euro = _asset(client, "Two-way euro")
    pound = _asset(client, "Two-way pound")
    group = _group(client, "Abroad")
    rent = _category(client, group, "Flat")
    hotel = _category(client, group, "Hotel")
    pay = _category(client, group, "Local pay")
    _rate(client, euro, base, "2021-01-01T00:00:00Z", "1.25")
    _rate(client, pound, base, "2021-01-01T00:00:00Z", "2.5")
    _tx(client, account, "2021-03-10", "-100", rent)
    _tx(client, account, "2021-03-10", "-10", hotel, asset_id=pound)
    _tx(client, account, "2021-03-10", "40", pay, asset_id=euro)
    _put(client, "2021-03", rent, "-50", "this_month")
    _put(client, "2021-03", hotel, "-30", "this_month", asset_id=pound)

    in_base = _month(client, "2021-03")
    rows = _rows(in_base)
    assert _amounts(rows[rent]) == ("-50", "-100", "-50")
    assert _amounts(rows[hotel]) == ("-75", "-25", "50")
    assert _amounts(rows[pay]) == ("0", "50", "50")
    assert in_base["summary"] == _summary(
        planned_outflow="-125",
        planned_net="-125",
        inflow="50",
        outflow="-125",
        net="-75",
    )
    in_euro = _month(client, "2021-03", euro)
    rows = _rows(in_euro)
    assert _amounts(rows[rent]) == ("-40", "-80", "-40")
    assert _amounts(rows[hotel]) == ("-60", "-20", "40")
    assert _amounts(rows[pay]) == ("0", "40", "40")
    assert rows[hotel]["target_amount"] == "-30"
    assert rows[hotel]["target_asset_id"] == pound
    assert in_euro["summary"] == _summary(
        planned_outflow="-100",
        planned_net="-100",
        inflow="40",
        outflow="-100",
        net="-60",
    )

    # A direct rate wins over the base rates, even when it is older.
    _rate(client, base, euro, "2020-12-01T00:00:00Z", "0.5")
    rows = _rows(_month(client, "2021-03", euro))
    assert _amounts(rows[rent]) == ("-25", "-50", "-25")
    assert _amounts(rows[hotel]) == ("-60", "-20", "40")


def test_rates_are_cut_off_at_the_transaction_day_and_month_end(
    client: httpx.Client, base: int
) -> None:
    account = _account(client, "Foreign card")
    euro = _asset(client, "Dated euro")
    pound = _asset(client, "Dated pound")
    cat = _category(client, _group(client, "Dated"), "Museums")
    _tx(client, account, "2020-02-14", "-10", cat, asset_id=euro)
    _tx(client, account, "2020-02-15", "-20", cat, asset_id=euro)
    _put(client, "2020-02", cat, "-30", "this_month", asset_id=euro)
    for as_of, rate in [
        ("2019-01-01T00:00:00Z", "1.5"),
        ("2020-02-15T23:59:59Z", "2"),
        ("2020-02-29T23:59:59Z", "4"),
    ]:
        _rate(client, euro, base, as_of, rate)
    for as_of, rate in [("2020-02-01T00:00:00Z", "2"), ("2020-02-16T00:00:00Z", "8")]:
        _rate(client, pound, base, as_of, rate)

    in_base = _month(client, "2020-02")
    # -10 * 1.5 - 20 * 2 against -30 * 4
    assert _amounts(_rows(in_base)[cat]) == ("-120", "-55", "65")
    in_pound = _month(client, "2020-02", pound)
    # -10 * 1.5 / 2 - 20 * 2 / 2 against -30 * 4 / 8
    assert _amounts(_rows(in_pound)[cat]) == ("-15", "-27.5", "-12.5")
    assert in_pound["summary"]["is_valuation_complete"] is True
    in_euro = _rows(_month(client, "2020-02", euro))[cat]
    assert _amounts(in_euro) == ("-30", "-30", "0")

    # Rates after the month change nothing.
    _rate(client, euro, base, "2020-03-01T00:00:00Z", "100")
    _rate(client, pound, base, "2020-03-01T00:00:00Z", "100")
    _rate(client, euro, pound, "2020-03-01T00:00:00Z", "100")
    assert _month(client, "2020-02") == in_base
    assert _month(client, "2020-02", pound) == in_pound

    # The earlier transaction predates this direct rate.
    _rate(client, euro, pound, "2020-02-15T00:00:00Z", "3")
    direct = _rows(_month(client, "2020-02", pound))[cat]
    assert _amounts(direct) == ("-90", "-67.5", "22.5")


def test_budgets_value_amounts_like_funds(client: httpx.Client, base: int) -> None:
    euro = _asset(client, "Shared euro")
    pound = _asset(client, "Shared pound")
    yen = _asset(client, "Shared yen")
    unknown = _unknown_asset(client)
    early, end = "2023-11-01T00:00:00Z", "2023-11-30T23:59:59Z"
    _rate(client, euro, base, early, "1.25")
    _rate(client, euro, base, "2023-12-01T00:00:00Z", "99")
    _rate(client, pound, base, early, "2.5")
    _rate(client, pound, euro, early, "3")
    # Nothing records what a yen is worth in dollars, and no rate is inverted.
    _rate(client, base, yen, early, "160")

    group = _group(client, "Same valuation")
    accounts, cats = {}, {}
    for asset in [base, euro, pound, yen, unknown]:
        holding = {"asset_id": asset, "quantity": "10", "as_of": early}
        accounts[asset] = _account(
            client, f"Valued {asset}", initial_holdings=[holding]
        )
        cats[asset] = _category(client, group, f"Valued {asset}")
        _tx(client, accounts[asset], "2023-11-30", "10", cats[asset], asset_id=asset)
        if asset != unknown:
            _put(client, "2023-11", cats[asset], "10", "this_month", asset_id=asset)

    for quote, expected in {
        base: {base: "10", euro: "12.5", pound: "25", yen: None},
        euro: {base: "8", euro: "10", pound: "30", yen: None},
        pound: {base: "4", euro: "5", pound: "10", yen: None},
        yen: {base: "1600", euro: None, pound: None, yen: "10"},
    }.items():
        graph = _ok(
            client.get(
                "/api/funds/evaluation",
                params={"quote_asset_id": quote, "as_of": end},
            )
        )
        funds = {row["id"]: row for row in graph["accounts"]}
        budget = _rows(_month(client, "2023-11", quote))
        for asset, value in {**expected, unknown: None}.items():
            fund, row = funds[accounts[asset]], budget[cats[asset]]
            case = (quote, asset)
            missing = [asset] if value is None and asset != unknown else []
            opaque = [unknown] if asset == unknown else []
            valuation = (value is not None, missing, opaque)
            assert fund["valued_total"] == row["actual"] == (value or "0"), case
            assert _valuation(fund) == _valuation(row) == valuation, case
            assert row["planned"] == row["actual"], case
            assert row["difference"] == "0", case


def test_zero_rates_are_rates_but_cannot_divide(
    client: httpx.Client, base: int
) -> None:
    account = _account(client, "Worthless")
    worthless = _asset(client, "Worthless token")
    cat = _category(client, _group(client, "Worthless"), "Tokens")
    _rate(client, worthless, base, "2017-01-01T00:00:00Z", "2")
    _rate(client, worthless, base, "2017-02-01T00:00:00Z", "0")
    _tx(client, account, "2017-03-01", "-7", cat, asset_id=worthless)
    _tx(client, account, "2017-03-01", "-5", cat)
    row = _rows(_month(client, "2017-03"))[cat]
    assert row["actual"] == "-5"
    assert _valuation(row) == (True, [], [])
    # The latest rate applies, so the earlier positive one cannot be used instead.
    row = _rows(_month(client, "2017-03", worthless))[cat]
    assert row["actual"] == "-7"
    assert _valuation(row) == (False, [base], [])


def test_missing_rates_count_as_zero_and_are_listed(
    client: httpx.Client, base: int
) -> None:
    account = _account(client, "Multi-asset")
    uncategorized, spent, earned, target_asset, idle = [
        _asset(client, f"Unrated {name}")
        for name in ["uncategorized", "spending", "income", "target", "idle"]
    ]
    group = _group(client, "Subscriptions")
    partial, complete, wages, zero, null = [
        _category(client, group, name)
        for name in ["Films", "Games", "Wages", "Zero", "Null"]
    ]
    month, day = "2023-07", "2023-07-01"
    _tx(client, account, day, "-6", partial, asset_id=spent)
    _tx(client, account, day, "-7", partial, asset_id=spent)
    _tx(client, account, day, "-8", partial)
    _tx(client, account, day, "-9", complete)
    _tx(client, account, day, "100", wages, asset_id=earned)
    _tx(client, account, day, "40", wages)
    _tx(client, account, day, "-15", asset_id=uncategorized)
    _tx(client, account, day, "-1")
    # These rates are too late for the affected transactions and target.
    _rate(client, spent, base, "2023-07-02T00:00:00Z", "10")
    _rate(client, target_asset, base, "2023-08-01T00:00:00Z", "10")
    _put(client, month, partial, "-12", "this_month", asset_id=target_asset)
    _put(client, month, complete, "-25", "this_month")
    _put(client, month, zero, "0", "this_month", asset_id=idle)
    _put(client, month, null, None, "this_month")
    report = _month(client, month)
    rows = _rows(report)
    assert rows[partial]["target_amount"] == "-12"
    assert rows[partial]["target_asset_id"] == target_asset
    assert _amounts(rows[partial]) == ("0", "-8", "-8")
    assert _valuation(rows[partial]) == (False, [spent, target_asset], [])
    assert _amounts(rows[complete]) == ("-25", "-9", "16")
    assert _amounts(rows[wages]) == ("0", "40", "40")
    assert _valuation(rows[wages]) == (False, [earned], [])
    assert rows[zero]["target_asset_id"] == idle
    for cat in [complete, zero, null]:
        assert _valuation(rows[cat]) == (True, [], [])
    assert report["summary"] == _summary(
        planned_outflow="-25",
        planned_net="-25",
        inflow="40",
        outflow="-18",
        net="22",
        outflow_difference="7",
        uncategorized_outflow="-1",
        is_valuation_complete=False,
        missing_rate_asset_ids=[uncategorized, spent, earned, target_asset],
    )

    for asset in [uncategorized, spent, earned, target_asset]:
        _rate(client, asset, base, "2023-07-01T23:59:59Z", "2")
    restored = _month(client, month)
    assert _amounts(_rows(restored)[partial]) == ("-24", "-34", "-10")
    assert _valuation(_rows(restored)[partial]) == (True, [], [])
    assert restored["summary"] == _summary(
        planned_outflow="-49",
        planned_net="-49",
        inflow="240",
        outflow="-74",
        net="166",
        outflow_difference="-25",
        uncategorized_outflow="-31",
    )

    # Quoted in an asset with no rates, the base asset is the one that is missing.
    unrated = _rows(_month(client, month, idle))
    assert _valuation(unrated[complete]) == (False, [base], [])
    assert _valuation(unrated[zero]) == (True, [], [])


def test_zero_transactions_need_no_rate_but_still_count(client: httpx.Client) -> None:
    account = _account(client, "Waived fees")
    unrated = _asset(client, "Unrated fees")
    group = _group(client, "Fees")
    active, archived = [_category(client, group, name) for name in ["Bank", "Broker"]]
    day = "2018-04-05"
    for asset in [unrated, _unknown_asset(client)]:
        for cat in [active, archived, None]:
            _tx(client, account, day, "0", cat, asset_id=asset)
    _tx(client, account, day, "-5", active)
    report = _month(client, "2018-04")
    rows = _rows(report)
    assert _amounts(rows[active]) == ("0", "-5", "-5")
    assert _amounts(rows[archived]) == ("0", "0", "0")
    for cat in [active, archived]:
        assert _valuation(rows[cat]) == (True, [], [])
    assert report["summary"] == _summary(
        outflow="-5", net="-5", outflow_difference="-5"
    )
    _set_status(client, "categories", archived, "archived")
    assert _month(client, "2018-04") == report


def test_unknown_asset_counts_as_zero_and_is_listed_separately(
    client: httpx.Client,
) -> None:
    account = _account(client, "Imported")
    unknown = _unknown_asset(client)
    unrated = _asset(client, "Unrated import")
    group = _group(client, "Imports")
    mixed, opaque, plain = [
        _category(client, group, name) for name in ["Mixed", "Opaque", "Plain"]
    ]
    day = "2023-09-04"
    _tx(client, account, day, "-6", mixed, asset_id=unknown)
    _tx(client, account, day, "-7", mixed, asset_id=unknown)
    _tx(client, account, day, "-3", mixed, asset_id=unrated)
    _tx(client, account, day, "-8", mixed)
    _tx(client, account, day, "50", opaque, asset_id=unknown)
    _tx(client, account, day, "10", plain)
    _tx(client, account, day, "-5", asset_id=unknown)
    _tx(client, account, day, "-2")
    report = _month(client, "2023-09")
    rows = _rows(report)
    assert _amounts(rows[mixed]) == ("0", "-8", "-8")
    assert _valuation(rows[mixed]) == (False, [unrated], [unknown])
    assert _amounts(rows[opaque]) == ("0", "0", "0")
    assert _valuation(rows[opaque]) == (False, [], [unknown])
    assert _valuation(rows[plain]) == (True, [], [])
    assert report["summary"] == _summary(
        inflow="10",
        outflow="-10",
        outflow_difference="-10",
        uncategorized_outflow="-2",
        is_valuation_complete=False,
        missing_rate_asset_ids=[unrated],
        unknown_asset_ids=[unknown],
    )
    # A transaction of unknown value still counts, so an archived row stays.
    _set_status(client, "categories", opaque, "archived")
    assert _month(client, "2023-09") == report

    _tx(client, account, "2023-10-01", "-5", asset_id=unknown)
    assert _month(client, "2023-10")["summary"] == _summary(
        is_valuation_complete=False, unknown_asset_ids=[unknown]
    )


def test_amounts_are_exact_and_rounded_once(client: httpx.Client, base: int) -> None:
    account = _account(client, "Exact units")
    group = _group(client, "Precision")
    half = _asset(client, "Half dollar token")
    _rate(client, half, base, "2022-01-01T00:00:00Z", "0.5")
    small, pair, single = [
        _category(client, group, name) for name in ["Small", "Pair", "Single"]
    ]
    unit = "0.000000000000000001"

    def units(number: int) -> str:
        return f"-{unit[:-1]}{-number}" if number < 0 else f"{unit[:-1]}{number}"

    for amount, cat in [
        (units(-5), small),
        (units(-1), pair),
        (units(-1), pair),
        (units(-1), single),
        (units(-1), None),
        (units(1), None),
        (units(1), None),
    ]:
        _tx(client, account, "2022-06-01", amount, cat, asset_id=half)
    _put(client, "2022-06", small, units(-9), "this_month", asset_id=half)
    report = _month(client, "2022-06")
    rows = _rows(report)
    # Halves round away from zero: -4.5 to -5 planned, and -2.5 to -3 actual.
    assert _amounts(rows[small]) == (units(-5), units(-3), units(2))
    # Two halves add up before rounding, so they stay one unit.
    assert rows[pair]["actual"] == units(-1)
    assert rows[single]["actual"] == units(-1)
    # The summary adds the rounded amounts.
    assert report["summary"] == _summary(
        planned_outflow=units(-5),
        planned_net=units(-5),
        uncategorized_inflow=units(1),
        uncategorized_outflow=units(-1),
        inflow=units(1),
        outflow=units(-6),
        net=units(-5),
        outflow_difference=units(-1),
    )

    large = "-12345678901234567890.12345678901234567"
    _tx(client, account, "2022-07-01", f"{large}7", single)
    _put(client, "2022-07", single, f"{large}8", "this_month")
    row = _rows(_month(client, "2022-07"))[single]
    assert _amounts(row) == (f"{large}8", f"{large}7", unit)

    three = _asset(client, "Three dollar token")
    _rate(client, three, base, "2022-01-01T00:00:00Z", "3")
    for _ in range(3):
        _tx(client, account, "2022-08-01", "-1", pair)
    _tx(client, account, "2022-08-01", "-2", small)
    _tx(client, account, "2022-08-01", "10", single)
    _put(client, "2022-08", single, "1", "this_month")
    report = _month(client, "2022-08", three)
    rows = _rows(report)
    assert rows[pair]["actual"] == "-1"
    assert rows[small]["actual"] == "-0.666666666666666667"
    assert _amounts(rows[single]) == (
        "0.333333333333333333",
        "3.333333333333333333",
        "3",
    )
    assert report["summary"]["outflow"] == "-1.666666666666666667"
    assert report["summary"]["net"] == "1.666666666666666666"
