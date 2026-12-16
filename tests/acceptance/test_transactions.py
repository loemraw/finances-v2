"""Black-box acceptance tests for Categories, Tags, Manual Transactions, Splits, Transfers, Bulk, and History API."""

from __future__ import annotations

import itertools
import re
import time
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any, TypeGuard

import httpx
import pytest

from .conftest import LiveStack, run_live_stack

ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1

CATEGORY_KEYS = {
    "id",
    "group_id",
    "group_name",
    "group_kind",
    "name",
    "exclude_from_totals",
    "sort_order",
    "status",
    "archived_at",
    "created_at",
    "updated_at",
}
CATEGORY_GROUP_KEYS = {
    "id",
    "name",
    "kind",
    "sort_order",
    "status",
    "archived_at",
    "created_at",
    "updated_at",
    "categories",
}
TAG_KEYS = {
    "id",
    "name",
    "status",
    "archived_at",
    "created_at",
    "updated_at",
}
TRANSFER_COUNTERPART_KEYS = {
    "transaction_id",
    "account_id",
    "account_name",
    "amount_cents",
    "currency",
    "date",
}
TRANSACTION_SPLIT_KEYS = {
    "id",
    "account_id",
    "account_name",
    "parent_transaction_id",
    "is_split_parent",
    "date",
    "amount_cents",
    "currency",
    "payee",
    "note",
    "category_id",
    "category",
    "status",
    "reviewed",
    "is_transfer",
    "transfer_transaction_id",
    "transfer_counterpart",
    "source",
    "deleted_at",
    "created_at",
    "updated_at",
    "tags",
}
TRANSACTION_KEYS = TRANSACTION_SPLIT_KEYS | {"splits"}
CURRENCY_TOTALS_KEYS = {
    "net_cents",
    "inflow_cents",
    "outflow_cents",
    "excluded_net_cents",
}
TRANSACTION_LIST_KEYS = {
    "items",
    "total_count",
    "limit",
    "offset",
    "totals_by_currency",
}
BULK_RESULT_KEYS = {"commit_id", "affected_count", "transaction_ids"}
HISTORY_ENTRY_KEYS = {
    "commit_id",
    "parent_commit_id",
    "created_at",
    "actor",
    "reason",
    "changes",
}
HISTORY_TX_CHANGE_KEYS = {
    "kind",
    "target_transaction_id",
    "is_split_child",
    "op",
    "fields",
}
HISTORY_TAG_CHANGE_KEYS = {
    "kind",
    "target_transaction_id",
    "is_split_child",
    "op",
    "tag_id",
    "tag_name",
}
HISTORY_FIELD_CHANGE_KEYS = {"old", "new", "old_label", "new_label"}

_COUNTER = itertools.count(1)


def _next_name(prefix: str) -> str:
    return f"{prefix}-{next(_COUNTER):04d}"


def _is_strict_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _merge_tx_fields(
    changes: list[dict[str, Any]], tx_id: int
) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for ch in changes:
        if ch["kind"] == "transaction" and ch["target_transaction_id"] == tx_id:
            for field_name, field_diff in ch["fields"].items():
                if field_name not in merged:
                    merged[field_name] = dict(field_diff)
                else:
                    merged[field_name]["new"] = field_diff["new"]
                    merged[field_name]["new_label"] = field_diff["new_label"]
    return merged


def _assert_utc_timestamp(value: object) -> None:
    assert isinstance(value, str), f"Expected UTC ISO string, got {value!r}"
    assert ISO_UTC_RE.match(value), (
        f"Timestamp {value!r} does not match YYYY-MM-DDTHH:MM:SSZ"
    )
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None


def _assert_iso_date(value: object) -> None:
    assert isinstance(value, str), f"Expected ISO date string, got {value!r}"
    assert ISO_DATE_RE.match(value), f"Date {value!r} does not match YYYY-MM-DD"
    date.fromisoformat(value)


def _assert_category_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == CATEGORY_KEYS
    assert _is_strict_int(data["id"])
    assert _is_strict_int(data["group_id"])
    assert isinstance(data["group_name"], str) and data["group_name"] != ""
    assert data["group_kind"] in {"expense", "income"}
    assert isinstance(data["name"], str) and 1 <= len(data["name"]) <= 80
    assert isinstance(data["exclude_from_totals"], bool)
    assert _is_strict_int(data["sort_order"])
    assert data["status"] in {"active", "archived"}
    if data["status"] == "active":
        assert data["archived_at"] is None
    else:
        _assert_utc_timestamp(data["archived_at"])
    _assert_utc_timestamp(data["created_at"])
    _assert_utc_timestamp(data["updated_at"])


def _assert_category_group_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == CATEGORY_GROUP_KEYS
    assert _is_strict_int(data["id"])
    assert isinstance(data["name"], str) and 1 <= len(data["name"]) <= 80
    assert data["kind"] in {"expense", "income"}
    assert _is_strict_int(data["sort_order"])
    assert data["status"] in {"active", "archived"}
    if data["status"] == "active":
        assert data["archived_at"] is None
    else:
        _assert_utc_timestamp(data["archived_at"])
    _assert_utc_timestamp(data["created_at"])
    _assert_utc_timestamp(data["updated_at"])
    categories = data["categories"]
    assert isinstance(categories, list)
    for cat in categories:
        _assert_category_shape(cat)
        assert cat["group_id"] == data["id"]
        assert cat["group_name"] == data["name"]
        assert cat["group_kind"] == data["kind"]
    cat_sort_keys = [(c["sort_order"], c["name"].lower(), c["id"]) for c in categories]
    assert cat_sort_keys == sorted(cat_sort_keys)


def _assert_tag_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == TAG_KEYS
    assert _is_strict_int(data["id"])
    assert isinstance(data["name"], str) and 1 <= len(data["name"]) <= 50
    assert data["status"] in {"active", "archived"}
    if data["status"] == "active":
        assert data["archived_at"] is None
    else:
        _assert_utc_timestamp(data["archived_at"])
    _assert_utc_timestamp(data["created_at"])
    _assert_utc_timestamp(data["updated_at"])


def _assert_transfer_counterpart_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == TRANSFER_COUNTERPART_KEYS
    assert _is_strict_int(data["transaction_id"])
    assert _is_strict_int(data["account_id"])
    assert isinstance(data["account_name"], str) and data["account_name"] != ""
    assert _is_strict_int(data["amount_cents"])
    assert isinstance(data["currency"], str) and CURRENCY_RE.match(data["currency"])
    _assert_iso_date(data["date"])


def _assert_transaction_common_fields(data: dict[str, Any]) -> None:
    assert _is_strict_int(data["id"])
    assert _is_strict_int(data["account_id"])
    assert isinstance(data["account_name"], str) and data["account_name"] != ""
    assert data["parent_transaction_id"] is None or _is_strict_int(
        data["parent_transaction_id"]
    )
    assert isinstance(data["is_split_parent"], bool)
    _assert_iso_date(data["date"])
    assert _is_strict_int(data["amount_cents"])
    assert isinstance(data["currency"], str) and CURRENCY_RE.match(data["currency"])
    assert data["payee"] is None or (
        isinstance(data["payee"], str) and data["payee"] != ""
    )
    assert data["note"] is None or (
        isinstance(data["note"], str) and data["note"] != ""
    )
    if data["category_id"] is None:
        assert data["category"] is None
    else:
        assert _is_strict_int(data["category_id"])
        assert isinstance(data["category"], dict)
        _assert_category_shape(data["category"])
        assert data["category"]["id"] == data["category_id"]
    assert data["status"] in {"pending", "cleared", "reconciled"}
    assert isinstance(data["reviewed"], bool)
    assert isinstance(data["is_transfer"], bool)
    if data["transfer_transaction_id"] is None:
        assert data["transfer_counterpart"] is None
    else:
        assert _is_strict_int(data["transfer_transaction_id"])
        assert data["is_transfer"] is True
        assert isinstance(data["transfer_counterpart"], dict)
        _assert_transfer_counterpart_shape(data["transfer_counterpart"])
        assert (
            data["transfer_counterpart"]["transaction_id"]
            == data["transfer_transaction_id"]
        )
    if data["is_transfer"]:
        assert data["category_id"] is None
        assert data["category"] is None
    assert data["source"] == "manual"
    if data["deleted_at"] is not None:
        _assert_utc_timestamp(data["deleted_at"])
    _assert_utc_timestamp(data["created_at"])
    _assert_utc_timestamp(data["updated_at"])
    tags = data["tags"]
    assert isinstance(tags, list)
    for tag in tags:
        _assert_tag_shape(tag)
    tag_keys = [(t["name"].lower(), t["id"]) for t in tags]
    assert tag_keys == sorted(tag_keys)


def _assert_transaction_split_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == TRANSACTION_SPLIT_KEYS
    _assert_transaction_common_fields(data)
    assert data["is_split_parent"] is False


def _assert_transaction_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == TRANSACTION_KEYS
    _assert_transaction_common_fields(data)
    splits = data["splits"]
    assert isinstance(splits, list)
    for child in splits:
        _assert_transaction_split_shape(child)
        assert child["parent_transaction_id"] == data["id"]
    split_ids = [s["id"] for s in splits]
    assert split_ids == sorted(split_ids)
    if not data["is_split_parent"]:
        assert splits == []
    elif data["deleted_at"] is None:
        assert len(splits) >= 2
        assert data["category_id"] is None
        assert data["category"] is None
        assert data["is_transfer"] is False
        assert data["transfer_transaction_id"] is None
        assert data["tags"] == []
        for child in splits:
            assert child["deleted_at"] is None
            assert child["account_id"] == data["account_id"]
            assert child["currency"] == data["currency"]
            assert child["date"] == data["date"]
            assert child["status"] == data["status"]
        assert sum(c["amount_cents"] for c in splits) == data["amount_cents"]


def _assert_currency_totals_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == CURRENCY_TOTALS_KEYS
    for key in CURRENCY_TOTALS_KEYS:
        assert _is_strict_int(data[key])
    assert data["inflow_cents"] >= 0
    assert data["outflow_cents"] <= 0
    assert data["net_cents"] == data["inflow_cents"] + data["outflow_cents"]


def _assert_transaction_list_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == TRANSACTION_LIST_KEYS
    assert isinstance(data["items"], list)
    for item in data["items"]:
        _assert_transaction_shape(item)
    assert _is_strict_int(data["total_count"]) and data["total_count"] >= 0
    assert _is_strict_int(data["limit"]) and 1 <= data["limit"] <= 200
    assert _is_strict_int(data["offset"]) and data["offset"] >= 0
    totals = data["totals_by_currency"]
    assert isinstance(totals, dict)
    for ccy, entry in totals.items():
        assert isinstance(ccy, str) and CURRENCY_RE.match(ccy)
        assert isinstance(entry, dict)
        _assert_currency_totals_shape(entry)


def _assert_bulk_result_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == BULK_RESULT_KEYS
    assert data["commit_id"] is None or _is_strict_int(data["commit_id"])
    assert _is_strict_int(data["affected_count"]) and data["affected_count"] >= 0
    assert isinstance(data["transaction_ids"], list)
    for tx_id in data["transaction_ids"]:
        assert _is_strict_int(tx_id)
    assert len(data["transaction_ids"]) == data["affected_count"]
    if data["affected_count"] == 0:
        assert data["commit_id"] is None
    else:
        assert _is_strict_int(data["commit_id"])


def _assert_history_entry_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == HISTORY_ENTRY_KEYS
    assert _is_strict_int(data["commit_id"])
    assert data["parent_commit_id"] is None or _is_strict_int(data["parent_commit_id"])
    _assert_utc_timestamp(data["created_at"])
    assert isinstance(data["actor"], str) and data["actor"].strip() != ""
    assert isinstance(data["reason"], str) and data["reason"].strip() != ""
    changes = data["changes"]
    assert isinstance(changes, list) and len(changes) >= 1
    for change in changes:
        assert isinstance(change, dict)
        kind = change.get("kind")
        if kind == "transaction":
            assert set(change.keys()) == HISTORY_TX_CHANGE_KEYS
            assert _is_strict_int(change["target_transaction_id"])
            assert isinstance(change["is_split_child"], bool)
            assert change["op"] in {"insert", "update", "delete"}
            fields = change["fields"]
            assert isinstance(fields, dict)
            assert "created_at" not in fields
            assert "updated_at" not in fields
            for field_name, field_change in fields.items():
                assert isinstance(field_name, str)
                assert isinstance(field_change, dict)
                assert set(field_change.keys()) == HISTORY_FIELD_CHANGE_KEYS
                assert field_change["old_label"] is None or isinstance(
                    field_change["old_label"], str
                )
                assert field_change["new_label"] is None or isinstance(
                    field_change["new_label"], str
                )
        elif kind == "tag":
            assert set(change.keys()) == HISTORY_TAG_CHANGE_KEYS
            assert _is_strict_int(change["target_transaction_id"])
            assert isinstance(change["is_split_child"], bool)
            assert change["op"] in {"added", "removed"}
            assert _is_strict_int(change["tag_id"])
            assert isinstance(change["tag_name"], str) and change["tag_name"] != ""
        else:
            pytest.fail(f"Unexpected history change kind: {kind!r}")


def _head_commit_id(client: httpx.Client) -> int | None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "ok"
    head_id = payload["head_commit_id"]
    assert head_id is None or _is_strict_int(head_id)
    return head_id


def _assert_new_commit(
    client: httpx.Client,
    prev_head_id: int | None,
    *,
    expected_reason: str | None = None,
) -> dict[str, Any]:
    expected_id = 1 if prev_head_id is None else prev_head_id + 1
    assert _head_commit_id(client) == expected_id
    commits_resp = client.get("/api/history/commits", params={"limit": 5})
    assert commits_resp.status_code == 200
    commits = commits_resp.json()
    assert len(commits) >= 1
    latest = commits[0]
    assert isinstance(latest, dict)
    assert latest["id"] == expected_id
    assert latest["parent_id"] == prev_head_id
    assert latest["actor"] == "user"
    if expected_reason is not None:
        assert latest["reason"] == expected_reason
    else:
        assert isinstance(latest["reason"], str) and latest["reason"].strip() != ""
    assert isinstance(latest["patches"], list) and len(latest["patches"]) >= 1
    return latest


def _create_account(
    client: httpx.Client,
    *,
    name: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name if name is not None else _next_name("Account"),
        **extra,
    }
    resp = client.post("/api/accounts", json=body)
    assert resp.status_code == 201, resp.text
    account = resp.json()
    assert isinstance(account, dict)
    return account


def _create_group(
    client: httpx.Client,
    *,
    name: str | None = None,
    kind: str = "expense",
    sort_order: int | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name if name is not None else _next_name("Group"),
        "kind": kind,
    }
    if sort_order is not None:
        body["sort_order"] = sort_order
    if reason is not None:
        body["reason"] = reason
    resp = client.post("/api/category-groups", json=body)
    assert resp.status_code == 201, resp.text
    group = resp.json()
    assert isinstance(group, dict)
    _assert_category_group_shape(group)
    return group


def _create_category(
    client: httpx.Client,
    group_id: int,
    *,
    name: str | None = None,
    exclude_from_totals: bool | None = None,
    sort_order: int | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "group_id": group_id,
        "name": name if name is not None else _next_name("Category"),
    }
    if exclude_from_totals is not None:
        body["exclude_from_totals"] = exclude_from_totals
    if sort_order is not None:
        body["sort_order"] = sort_order
    if reason is not None:
        body["reason"] = reason
    resp = client.post("/api/categories", json=body)
    assert resp.status_code == 201, resp.text
    cat = resp.json()
    assert isinstance(cat, dict)
    _assert_category_shape(cat)
    return cat


def _create_tag(
    client: httpx.Client,
    *,
    name: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"name": name if name is not None else _next_name("tag")}
    if reason is not None:
        body["reason"] = reason
    resp = client.post("/api/tags", json=body)
    assert resp.status_code == 201, resp.text
    tag = resp.json()
    assert isinstance(tag, dict)
    _assert_tag_shape(tag)
    return tag


def _create_tx(
    client: httpx.Client,
    account_id: int,
    *,
    tx_date: str = "2026-03-15",
    amount_cents: int = -1000,
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "account_id": account_id,
        "date": tx_date,
        "amount_cents": amount_cents,
        **extra,
    }
    resp = client.post("/api/transactions", json=body)
    assert resp.status_code == 201, resp.text
    tx = resp.json()
    assert isinstance(tx, dict)
    _assert_transaction_shape(tx)
    return tx


def _compute_expected_totals(
    leaf_items: list[dict[str, Any]],
) -> dict[str, dict[str, int]]:
    by_ccy: dict[str, dict[str, int]] = {}
    for item in leaf_items:
        ccy = item["currency"]
        bucket = by_ccy.setdefault(
            ccy,
            {
                "net_cents": 0,
                "inflow_cents": 0,
                "outflow_cents": 0,
                "excluded_net_cents": 0,
            },
        )
        amt = item["amount_cents"]
        is_excluded = item["is_transfer"] or (
            item["category"] is not None and item["category"]["exclude_from_totals"]
        )
        if is_excluded:
            bucket["excluded_net_cents"] += amt
        else:
            bucket["net_cents"] += amt
            if amt > 0:
                bucket["inflow_cents"] += amt
            elif amt < 0:
                bucket["outflow_cents"] += amt
    return by_ccy


@pytest.fixture(scope="module")
def mutable_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveStack]:
    """Isolated empty-seeded stack dedicated to mutating transaction acceptance tests."""
    with run_live_stack(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="acceptance-backend-transactions.log",
    ) as stack:
        yield stack


@pytest.fixture(scope="module")
def client(mutable_stack: LiveStack) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=mutable_stack.app_url, timeout=10.0) as http_client:
        yield http_client


@pytest.fixture(scope="module")
def listing_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveStack]:
    """Isolated empty-seeded stack dedicated to read-only listing/filter/totals tests."""
    with run_live_stack(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="acceptance-backend-transactions-listing.log",
    ) as stack:
        yield stack


@pytest.fixture(scope="module")
def listing_env(listing_stack: LiveStack) -> Iterator[dict[str, Any]]:
    """Seed a deterministic multi-currency, split, transfer, and soft-deleted dataset."""
    with httpx.Client(base_url=listing_stack.app_url, timeout=10.0) as c:
        acct_checking = _create_account(c, name="Listing Checking")
        acct_savings = _create_account(c, name="Listing Savings")
        acct_eur = _create_account(c, name="Listing EUR Card")

        grp_living = _create_group(c, name="Living", kind="expense", sort_order=10)
        grp_income = _create_group(c, name="Earnings", kind="income", sort_order=20)

        cat_groceries = _create_category(
            c, grp_living["id"], name="Groceries", sort_order=1
        )
        cat_dining = _create_category(c, grp_living["id"], name="Dining", sort_order=2)
        cat_reimbursable = _create_category(
            c,
            grp_living["id"],
            name="Reimbursable",
            exclude_from_totals=True,
            sort_order=3,
        )
        cat_salary = _create_category(c, grp_income["id"], name="Salary", sort_order=1)

        tag_work = _create_tag(c, name="work")
        tag_trip = _create_tag(c, name="trip")
        tag_tax = _create_tag(c, name="tax")

        tx_groceries = _create_tx(
            c,
            acct_checking["id"],
            tx_date="2026-05-01",
            amount_cents=-15000,
            currency="USD",
            category_id=cat_groceries["id"],
            payee="Whole Foods Market",
            note="Weekly produce",
            status="reconciled",
            reviewed=True,
            tag_ids=[tag_tax["id"]],
        )
        tx_dining_pending = _create_tx(
            c,
            acct_checking["id"],
            tx_date="2026-05-02",
            amount_cents=-4500,
            currency="USD",
            category_id=cat_dining["id"],
            payee="Bistro Roma",
            note="Client lunch",
            status="pending",
            reviewed=False,
            tag_ids=[tag_work["id"], tag_trip["id"]],
        )
        tx_salary = _create_tx(
            c,
            acct_checking["id"],
            tx_date="2026-05-03",
            amount_cents=500000,
            currency="USD",
            category_id=cat_salary["id"],
            payee="Acme Corp",
            note="May paycheck",
            status="cleared",
            reviewed=True,
            tag_ids=[tag_work["id"]],
        )
        tx_uncat = _create_tx(
            c,
            acct_checking["id"],
            tx_date="2026-05-04",
            amount_cents=-2500,
            currency="USD",
            payee="Corner Shop",
            status="cleared",
            reviewed=False,
        )
        tx_excluded_cat = _create_tx(
            c,
            acct_checking["id"],
            tx_date="2026-05-05",
            amount_cents=-12000,
            currency="USD",
            category_id=cat_reimbursable["id"],
            payee="Delta Airlines",
            note="Reimbursable flight",
            status="cleared",
            reviewed=True,
            tag_ids=[tag_work["id"], tag_trip["id"]],
        )
        tx_unlinked_xfer = _create_tx(
            c,
            acct_checking["id"],
            tx_date="2026-05-06",
            amount_cents=-30000,
            currency="USD",
            is_transfer=True,
            payee="External Brokerage",
            note="Cash move",
            status="cleared",
            reviewed=False,
        )
        tx_paired_out = _create_tx(
            c,
            acct_checking["id"],
            tx_date="2026-05-07",
            amount_cents=-100000,
            currency="USD",
            transfer_account_id=acct_savings["id"],
            payee="Vault Move",
            note="Emergency fund",
            status="cleared",
            reviewed=True,
        )
        tx_paired_in_resp = c.get(
            f"/api/transactions/{tx_paired_out['transfer_transaction_id']}"
        )
        assert tx_paired_in_resp.status_code == 200
        tx_paired_in = tx_paired_in_resp.json()

        tx_eur_expense = _create_tx(
            c,
            acct_eur["id"],
            tx_date="2026-05-08",
            amount_cents=-8500,
            currency="EUR",
            category_id=cat_dining["id"],
            payee="Paris Cafe",
            note="Espresso and croissant",
            status="cleared",
            reviewed=False,
            tag_ids=[tag_trip["id"]],
        )
        tx_eur_refund = _create_tx(
            c,
            acct_eur["id"],
            tx_date="2026-05-08",
            amount_cents=2000,
            currency="EUR",
            category_id=cat_dining["id"],
            payee="Paris Cafe",
            note="Overcharge refund",
            status="cleared",
            reviewed=True,
        )

        tx_split_base = _create_tx(
            c,
            acct_checking["id"],
            tx_date="2026-05-09",
            amount_cents=-20000,
            currency="USD",
            payee="MegaStore",
            note="Parent summary",
            status="cleared",
            reviewed=True,
        )
        split_resp = c.put(
            f"/api/transactions/{tx_split_base['id']}/splits",
            json={
                "splits": [
                    {
                        "amount_cents": -11000,
                        "category_id": cat_groceries["id"],
                        "payee": "MegaStore Groceries",
                        "note": "Pantry staples",
                        "reviewed": True,
                        "tag_ids": [tag_tax["id"]],
                    },
                    {
                        "amount_cents": -6000,
                        "category_id": cat_reimbursable["id"],
                        "payee": "MegaStore Office",
                        "note": "UniqueNeedleXYZ",
                        "reviewed": False,
                        "tag_ids": [tag_work["id"]],
                    },
                    {
                        "amount_cents": -3000,
                        "is_transfer": True,
                        "payee": "MegaStore Gift Card",
                        "note": "Wallet reload",
                        "reviewed": False,
                    },
                ],
                "reason": "Seed split for listing tests",
            },
        )
        assert split_resp.status_code == 200, split_resp.text
        tx_split_parent = split_resp.json()
        _assert_transaction_shape(tx_split_parent)
        child_groc, child_reimb, child_xfer = tx_split_parent["splits"]

        tx_deleted = _create_tx(
            c,
            acct_checking["id"],
            tx_date="2026-05-10",
            amount_cents=-9999,
            currency="USD",
            category_id=cat_groceries["id"],
            payee="Deleted Coffee",
            note="Mistake entry",
        )
        del_resp = c.delete(
            f"/api/transactions/{tx_deleted['id']}",
            params={"reason": "Soft delete for listing tests"},
        )
        assert del_resp.status_code == 204

        yield {
            "client": c,
            "accounts": {
                "checking": acct_checking,
                "savings": acct_savings,
                "eur": acct_eur,
            },
            "groups": {"living": grp_living, "income": grp_income},
            "categories": {
                "groceries": cat_groceries,
                "dining": cat_dining,
                "reimbursable": cat_reimbursable,
                "salary": cat_salary,
            },
            "tags": {"work": tag_work, "trip": tag_trip, "tax": tag_tax},
            "txs": {
                "groceries": tx_groceries,
                "dining_pending": tx_dining_pending,
                "salary": tx_salary,
                "uncat": tx_uncat,
                "excluded_cat": tx_excluded_cat,
                "unlinked_xfer": tx_unlinked_xfer,
                "paired_out": tx_paired_out,
                "paired_in": tx_paired_in,
                "eur_expense": tx_eur_expense,
                "eur_refund": tx_eur_refund,
                "split_parent": tx_split_parent,
                "child_groc": child_groc,
                "child_reimb": child_reimb,
                "child_xfer": child_xfer,
                "deleted": tx_deleted,
            },
        }


# ---------------------------------------------------------------------------
# 1. Seed profile tests (strictly read-only on empty_live_stack and live_stack)
# ---------------------------------------------------------------------------


def test_empty_seed_profile_starts_with_zero_categories_tags_and_transactions(
    empty_live_stack: LiveStack,
) -> None:
    with httpx.Client(base_url=empty_live_stack.app_url, timeout=10.0) as empty_client:
        health = empty_client.get("/api/health")
        assert health.status_code == 200
        health_payload = health.json()
        assert health_payload["status"] == "ok"
        assert health_payload["head_commit_id"] is None
        assert health_payload["commit_count"] == 0

        for path in (
            "/api/category-groups",
            "/api/categories",
            "/api/tags",
        ):
            default_resp = empty_client.get(path)
            assert default_resp.status_code == 200
            assert default_resp.json() == []
            archived_resp = empty_client.get(path, params={"include_archived": "true"})
            assert archived_resp.status_code == 200
            assert archived_resp.json() == []

        for params in (
            {},
            {"view": "leaf", "include_deleted": "true"},
            {"view": "top_level", "include_deleted": "true"},
        ):
            tx_resp = empty_client.get("/api/transactions", params=params)
            assert tx_resp.status_code == 200
            payload = tx_resp.json()
            _assert_transaction_list_shape(payload)
            assert payload["items"] == []
            assert payload["total_count"] == 0
            assert payload["limit"] == 50
            assert payload["offset"] == 0
            assert payload["totals_by_currency"] == {}


def test_realistic_seed_profile_single_commit_preserves_accounts_and_seeds_transactions(
    live_stack: LiveStack,
) -> None:
    with httpx.Client(base_url=live_stack.app_url, timeout=10.0) as seed_client:
        health = seed_client.get("/api/health").json()
        assert health["status"] == "ok"
        assert health["head_commit_id"] == 1
        assert health["commit_count"] == 1

        commits = seed_client.get("/api/history/commits", params={"limit": 10}).json()
        assert len(commits) == 1
        assert commits[0]["id"] == 1
        assert commits[0]["parent_id"] is None
        assert len(commits[0]["patches"]) > 0

        # Existing accounts are preserved.
        active_accounts = seed_client.get("/api/accounts").json()
        assert len(active_accounts) >= 4
        all_accounts = seed_client.get(
            "/api/accounts", params={"include_archived": "true"}
        ).json()
        assert len(all_accounts) >= 5

        # Category groups & categories: both expense and income, plus exclude_from_totals=true.
        groups_resp = seed_client.get(
            "/api/category-groups", params={"include_archived": "true"}
        )
        assert groups_resp.status_code == 200
        groups = groups_resp.json()
        assert len(groups) >= 2
        for group in groups:
            _assert_category_group_shape(group)
        group_keys = [(g["sort_order"], g["name"].lower(), g["id"]) for g in groups]
        assert group_keys == sorted(group_keys)
        kinds = {g["kind"] for g in groups}
        assert {"expense", "income"}.issubset(kinds)

        cats_resp = seed_client.get(
            "/api/categories", params={"include_archived": "true"}
        )
        assert cats_resp.status_code == 200
        categories = cats_resp.json()
        assert len(categories) >= 4
        for cat in categories:
            _assert_category_shape(cat)
        group_order_map = {
            g["id"]: (g["sort_order"], g["name"].lower(), g["id"]) for g in groups
        }
        cat_order_keys = [
            (
                group_order_map[c["group_id"]],
                c["sort_order"],
                c["name"].lower(),
                c["id"],
            )
            for c in categories
        ]
        assert cat_order_keys == sorted(cat_order_keys)
        assert any(c["exclude_from_totals"] is True for c in categories)
        assert any(c["exclude_from_totals"] is False for c in categories)

        # Tags
        tags_resp = seed_client.get("/api/tags", params={"include_archived": "true"})
        assert tags_resp.status_code == 200
        tags = tags_resp.json()
        assert len(tags) >= 2
        for tag in tags:
            _assert_tag_shape(tag)
        tag_keys = [(t["name"].lower(), t["id"]) for t in tags]
        assert tag_keys == sorted(tag_keys)

        # Transactions: leaf vs top_level vs include_deleted
        leaf_resp = seed_client.get(
            "/api/transactions", params={"view": "leaf", "limit": 200}
        )
        assert leaf_resp.status_code == 200
        leaf_data = leaf_resp.json()
        _assert_transaction_list_shape(leaf_data)
        leaf_items = leaf_data["items"]
        assert leaf_data["total_count"] == len(leaf_items)
        assert len(leaf_items) >= 10
        assert all(not item["is_split_parent"] for item in leaf_items)
        assert all(item["deleted_at"] is None for item in leaf_items)

        top_resp = seed_client.get(
            "/api/transactions", params={"view": "top_level", "limit": 200}
        )
        assert top_resp.status_code == 200
        top_data = top_resp.json()
        _assert_transaction_list_shape(top_data)
        top_items = top_data["items"]
        assert top_data["total_count"] == len(top_items)
        assert all(item["parent_transaction_id"] is None for item in top_items)
        assert all(item["deleted_at"] is None for item in top_items)

        # Totals match exact computation and match across leaf & top_level (zero double counting).
        expected_totals = _compute_expected_totals(leaf_items)
        assert leaf_data["totals_by_currency"] == expected_totals
        assert top_data["totals_by_currency"] == expected_totals

        # Representative transaction coverage:
        # Regular categorized expenses & income with notes/tags
        assert any(
            not tx["is_transfer"]
            and tx["amount_cents"] < 0
            and tx["category"] is not None
            and tx["category"]["group_kind"] == "expense"
            for tx in leaf_items
        )
        assert any(
            not tx["is_transfer"]
            and tx["amount_cents"] > 0
            and tx["category"] is not None
            and tx["category"]["group_kind"] == "income"
            for tx in leaf_items
        )
        assert any(tx["note"] is not None for tx in leaf_items)
        assert any(len(tx["tags"]) >= 1 for tx in leaf_items)

        # Uncategorized & unreviewed
        assert any(
            not tx["is_transfer"]
            and tx["category_id"] is None
            and tx["reviewed"] is False
            for tx in leaf_items
        )

        # Pending & reconciled statuses
        statuses = {tx["status"] for tx in leaf_items}
        assert "pending" in statuses
        assert "reconciled" in statuses

        # Non-USD EUR transaction
        assert any(tx["currency"] == "EUR" for tx in leaf_items)
        assert "EUR" in leaf_data["totals_by_currency"]
        assert "USD" in leaf_data["totals_by_currency"]

        # Regular split (all children same sign) AND mixed-sign split (both + and -)
        split_parents = [tx for tx in top_items if tx["is_split_parent"]]
        assert len(split_parents) >= 2
        has_regular_split = False
        has_mixed_sign_split = False
        for parent in split_parents:
            signs = {1 if c["amount_cents"] > 0 else -1 for c in parent["splits"]}
            if len(signs) == 1:
                has_regular_split = True
            elif signs == {-1, 1}:
                has_mixed_sign_split = True
        assert has_regular_split, (
            "Expected at least one regular same-sign split in realistic seed"
        )
        assert has_mixed_sign_split, (
            "Expected at least one mixed-sign split in realistic seed"
        )

        # Unlinked transfer
        assert any(
            tx["is_transfer"] and tx["transfer_transaction_id"] is None
            for tx in leaf_items
        )

        # Paired transfer across 2 distinct accounts
        leaf_by_id = {tx["id"]: tx for tx in leaf_items}
        has_paired_transfer = False
        for tx in leaf_items:
            cp_id = tx["transfer_transaction_id"]
            if cp_id is not None and cp_id in leaf_by_id:
                cp = leaf_by_id[cp_id]
                if (
                    cp["transfer_transaction_id"] == tx["id"]
                    and cp["account_id"] != tx["account_id"]
                ):
                    has_paired_transfer = True
                    break
        assert has_paired_transfer, (
            "Expected paired transfer across 2 accounts in realistic seed"
        )

        # Excluded-category transaction
        assert any(
            tx["category"] is not None and tx["category"]["exclude_from_totals"] is True
            for tx in leaf_items
        )

        # Soft-deleted transaction present only with include_deleted=true
        with_deleted_resp = seed_client.get(
            "/api/transactions",
            params={"view": "leaf", "include_deleted": "true", "limit": 200},
        )
        assert with_deleted_resp.status_code == 200
        with_deleted = with_deleted_resp.json()
        _assert_transaction_list_shape(with_deleted)
        deleted_txs = [
            tx for tx in with_deleted["items"] if tx["deleted_at"] is not None
        ]
        assert len(deleted_txs) >= 1
        active_leaf_ids = {tx["id"] for tx in leaf_items}
        for dtx in deleted_txs:
            assert dtx["id"] not in active_leaf_ids

        # History endpoint works on a seeded transaction (commit #1)
        sample_id = leaf_items[0]["id"]
        hist_resp = seed_client.get(f"/api/transactions/{sample_id}/history")
        assert hist_resp.status_code == 200
        hist = hist_resp.json()
        assert isinstance(hist, list) and len(hist) == 1
        _assert_history_entry_shape(hist[0])
        assert hist[0]["commit_id"] == 1


# ---------------------------------------------------------------------------
# 2. Category Groups CRUD, sorting, uniqueness, archive/restore, validation
# ---------------------------------------------------------------------------


def test_category_groups_crud_sorting_uniqueness_archive_and_noop(
    client: httpx.Client,
) -> None:
    base_name = _next_name("GrpSort")
    prev_head = _head_commit_id(client)
    create_resp = client.post(
        "/api/category-groups",
        json={
            "name": f"  {base_name} B  ",
            "kind": "expense",
            "sort_order": 50,
            "reason": "  Create expense group  ",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    grp_b = create_resp.json()
    _assert_category_group_shape(grp_b)
    assert grp_b["name"] == f"{base_name} B"
    assert grp_b["kind"] == "expense"
    assert grp_b["sort_order"] == 50
    assert grp_b["status"] == "active"
    assert grp_b["archived_at"] is None
    assert grp_b["categories"] == []
    _assert_new_commit(client, prev_head, expected_reason="Create expense group")

    # Default sort_order == 0, income kind, and tie-breaking groups
    grp_a = _create_group(client, name=f"{base_name} a", kind="income", sort_order=50)
    grp_early = _create_group(
        client, name=f"{base_name} Z", kind="expense", sort_order=-10
    )
    grp_default = _create_group(client, name=f"{base_name} Default", kind="expense")
    assert grp_default["sort_order"] == 0

    # Sorting check: sort_order ASC, LOWER(name) ASC, id ASC
    list_resp = client.get("/api/category-groups")
    assert list_resp.status_code == 200
    all_groups = list_resp.json()
    for g in all_groups:
        _assert_category_group_shape(g)
    list_keys = [(g["sort_order"], g["name"].lower(), g["id"]) for g in all_groups]
    assert list_keys == sorted(list_keys)
    by_id_pos = {g["id"]: idx for idx, g in enumerate(all_groups)}
    assert by_id_pos[grp_early["id"]] < by_id_pos[grp_default["id"]]
    assert by_id_pos[grp_default["id"]] < by_id_pos[grp_a["id"]]
    assert by_id_pos[grp_a["id"]] < by_id_pos[grp_b["id"]]

    # Case-insensitive uniqueness on create -> 409, zero commits
    prev_head = _head_commit_id(client)
    dup_resp = client.post(
        "/api/category-groups",
        json={"name": f"  {base_name.upper()} b  ", "kind": "income"},
    )
    assert dup_resp.status_code == 409
    assert _head_commit_id(client) == prev_head

    # Case-insensitive uniqueness on PATCH rename -> 409, zero commits
    dup_patch = client.patch(
        f"/api/category-groups/{grp_a['id']}",
        json={"name": f"{base_name.lower()} B"},
    )
    assert dup_patch.status_code == 409
    assert _head_commit_id(client) == prev_head

    # Self-casing update succeeds -> 200, 1 commit
    prev_head = _head_commit_id(client)
    casing_resp = client.patch(
        f"/api/category-groups/{grp_a['id']}",
        json={"name": f"  {base_name} A  ", "reason": "Fix group casing"},
    )
    assert casing_resp.status_code == 200
    grp_a = casing_resp.json()
    _assert_category_group_shape(grp_a)
    assert grp_a["name"] == f"{base_name} A"
    assert grp_a["kind"] == "income"
    assert grp_a["sort_order"] == 50
    _assert_new_commit(client, prev_head, expected_reason="Fix group casing")

    # Add 1 active category and 1 archived category to grp_b to verify include_archived nesting
    cat_active = _create_category(
        client, grp_b["id"], name=_next_name("ActiveCat"), sort_order=2
    )
    cat_arch = _create_category(
        client, grp_b["id"], name=_next_name("ArchCat"), sort_order=1
    )
    arch_cat_resp = client.patch(
        f"/api/categories/{cat_arch['id']}",
        json={"status": "archived"},
    )
    assert arch_cat_resp.status_code == 200

    # GET /api/category-groups?include_archived=false omits archived nested categories
    active_groups = client.get(
        "/api/category-groups", params={"include_archived": "false"}
    ).json()
    grp_b_active_view = next(g for g in active_groups if g["id"] == grp_b["id"])
    assert [c["id"] for c in grp_b_active_view["categories"]] == [cat_active["id"]]

    # GET /api/category-groups?include_archived=true includes archived nested categories
    all_groups_inc = client.get(
        "/api/category-groups", params={"include_archived": "true"}
    ).json()
    grp_b_all_view = next(g for g in all_groups_inc if g["id"] == grp_b["id"])
    assert [c["id"] for c in grp_b_all_view["categories"]] == [
        cat_arch["id"],
        cat_active["id"],
    ]

    # GET /api/category-groups/{id} returns ALL categories of the group (active + archived)
    get_grp_resp = client.get(f"/api/category-groups/{grp_b['id']}")
    assert get_grp_resp.status_code == 200
    grp_b_detail = get_grp_resp.json()
    _assert_category_group_shape(grp_b_detail)
    assert [c["id"] for c in grp_b_detail["categories"]] == [
        cat_arch["id"],
        cat_active["id"],
    ]

    # Archive group -> sets archived_at, omits from default list, includes in include_archived=true
    prev_head = _head_commit_id(client)
    arch_resp = client.patch(
        f"/api/category-groups/{grp_b['id']}",
        json={"status": "archived", "reason": "Archive test group"},
    )
    assert arch_resp.status_code == 200
    archived_grp = arch_resp.json()
    _assert_category_group_shape(archived_grp)
    assert archived_grp["status"] == "archived"
    _assert_utc_timestamp(archived_grp["archived_at"])
    _assert_new_commit(client, prev_head, expected_reason="Archive test group")

    default_ids = {g["id"] for g in client.get("/api/category-groups").json()}
    assert grp_b["id"] not in default_ids
    inc_ids = {
        g["id"]
        for g in client.get(
            "/api/category-groups", params={"include_archived": "true"}
        ).json()
    }
    assert grp_b["id"] in inc_ids
    assert client.get(f"/api/category-groups/{grp_b['id']}").status_code == 200

    # Idempotent no-op PATCH across second boundary -> 0 commits, updated_at & archived_at unchanged
    time.sleep(1.1)
    prev_head = _head_commit_id(client)
    noop_resp = client.patch(
        f"/api/category-groups/{grp_b['id']}",
        json={
            "name": archived_grp["name"],
            "kind": archived_grp["kind"],
            "sort_order": archived_grp["sort_order"],
            "status": "archived",
            "reason": "Should be a no-op",
        },
    )
    assert noop_resp.status_code == 200
    noop_body = noop_resp.json()
    assert noop_body["updated_at"] == archived_grp["updated_at"]
    assert noop_body["archived_at"] == archived_grp["archived_at"]
    assert _head_commit_id(client) == prev_head

    empty_patch_resp = client.patch(f"/api/category-groups/{grp_b['id']}", json={})
    assert empty_patch_resp.status_code == 200
    assert empty_patch_resp.json()["updated_at"] == archived_grp["updated_at"]
    assert _head_commit_id(client) == prev_head

    # Restore group -> clears archived_at, reappears in default list
    prev_head = _head_commit_id(client)
    restore_resp = client.patch(
        f"/api/category-groups/{grp_b['id']}",
        json={"status": "active", "reason": "Restore test group"},
    )
    assert restore_resp.status_code == 200
    restored = restore_resp.json()
    assert restored["status"] == "active"
    assert restored["archived_at"] is None
    _assert_new_commit(client, prev_head, expected_reason="Restore test group")
    assert grp_b["id"] in {g["id"] for g in client.get("/api/category-groups").json()}

    # 80-char max name boundary succeeds
    max_name = ("G" + _next_name("")).ljust(80, "x")[:80]
    max_resp = client.post(
        "/api/category-groups",
        json={"name": max_name, "kind": "expense", "sort_order": INT64_MAX},
    )
    assert max_resp.status_code == 201
    assert max_resp.json()["name"] == max_name
    assert max_resp.json()["sort_order"] == INT64_MAX

    # Unknown IDs -> 404
    prev_head = _head_commit_id(client)
    assert client.get("/api/category-groups/99999999").status_code == 404
    assert (
        client.patch("/api/category-groups/99999999", json={"name": "Nope"}).status_code
        == 404
    )
    assert _head_commit_id(client) == prev_head


def test_category_groups_validation_errors_create_zero_commits(
    client: httpx.Client,
) -> None:
    grp = _create_group(client)
    prev_head = _head_commit_id(client)

    bad_creates: list[dict[str, Any]] = [
        {"kind": "expense"},
        {"name": "MissingKind"},
        {"name": "", "kind": "expense"},
        {"name": "   \t  ", "kind": "expense"},
        {"name": "x" * 81, "kind": "expense"},
        {"name": _next_name("BadKind"), "kind": "transfer"},
        {"name": _next_name("BadKindUpper"), "kind": "EXPENSE"},
        {"name": _next_name("BoolOrder"), "kind": "expense", "sort_order": True},
        {"name": _next_name("FloatOrder"), "kind": "expense", "sort_order": 1.5},
        {
            "name": _next_name("BigOrder"),
            "kind": "expense",
            "sort_order": INT64_MAX + 1,
        },
        {
            "name": _next_name("SmallOrder"),
            "kind": "expense",
            "sort_order": INT64_MIN - 1,
        },
        {"name": _next_name("Extra"), "kind": "expense", "unknown_field": 123},
        {"name": _next_name("BlankReason"), "kind": "expense", "reason": "   "},
        {"name": _next_name("LongReason"), "kind": "expense", "reason": "r" * 201},
    ]
    for payload in bad_creates:
        resp = client.post("/api/category-groups", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for {payload!r}, got {resp.status_code}"
        )

    bad_patches: list[dict[str, Any]] = [
        {"name": None},
        {"kind": None},
        {"sort_order": None},
        {"status": None},
        {"name": "   "},
        {"name": "x" * 81},
        {"kind": "other"},
        {"status": "deleted"},
        {"sort_order": False},
        {"sort_order": INT64_MAX + 1},
        {"extra_key": "nope"},
        {"reason": ""},
        {"reason": "r" * 201},
    ]
    for payload in bad_patches:
        resp = client.patch(f"/api/category-groups/{grp['id']}", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for {payload!r}, got {resp.status_code}"
        )

    assert _head_commit_id(client) == prev_head


# ---------------------------------------------------------------------------
# 3. Categories CRUD, sorting, per-group uniqueness, archived group guards
# ---------------------------------------------------------------------------


def test_categories_crud_sorting_uniqueness_archived_group_and_noop(
    client: httpx.Client,
) -> None:
    prefix = _next_name("CatSuite")
    g1 = _create_group(
        client, name=f"{prefix} Group Alpha", kind="expense", sort_order=10
    )
    g2 = _create_group(
        client, name=f"{prefix} Group Beta", kind="income", sort_order=20
    )

    # Create categories in g1 and g2, including same name across DIFFERENT groups!
    shared_cat_name = _next_name("SharedName")
    prev_head = _head_commit_id(client)
    c1_resp = client.post(
        "/api/categories",
        json={
            "group_id": g1["id"],
            "name": f"  {shared_cat_name}  ",
            "exclude_from_totals": True,
            "sort_order": 5,
            "reason": "Create excluded category",
        },
    )
    assert c1_resp.status_code == 201, c1_resp.text
    c1 = c1_resp.json()
    _assert_category_shape(c1)
    assert c1["name"] == shared_cat_name
    assert c1["group_id"] == g1["id"]
    assert c1["group_name"] == g1["name"]
    assert c1["group_kind"] == "expense"
    assert c1["exclude_from_totals"] is True
    assert c1["sort_order"] == 5
    _assert_new_commit(client, prev_head, expected_reason="Create excluded category")

    # Exact same name in a different group is allowed!
    c2_same_name = _create_category(
        client, g2["id"], name=shared_cat_name, sort_order=1
    )
    assert c2_same_name["group_id"] == g2["id"]
    assert c2_same_name["group_kind"] == "income"
    assert c2_same_name["exclude_from_totals"] is False

    c1_earlier = _create_category(client, g1["id"], name=f"{prefix} AAA", sort_order=5)
    c1_first = _create_category(client, g1["id"], name=f"{prefix} ZZZ", sort_order=1)

    # Duplicate case-insensitive name in SAME group -> 409, zero commits
    prev_head = _head_commit_id(client)
    dup_resp = client.post(
        "/api/categories",
        json={"group_id": g1["id"], "name": f"  {shared_cat_name.upper()}  "},
    )
    assert dup_resp.status_code == 409
    assert _head_commit_id(client) == prev_head

    # Moving c1 into g2 where same name already exists -> 409, zero commits
    move_conflict = client.patch(
        f"/api/categories/{c1['id']}",
        json={"group_id": g2["id"]},
    )
    assert move_conflict.status_code == 409
    assert _head_commit_id(client) == prev_head

    # Unknown group_id on create/patch -> 404, zero commits
    assert (
        client.post(
            "/api/categories", json={"group_id": 99999999, "name": _next_name("Orphan")}
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/categories/{c1['id']}", json={"group_id": 99999999}
        ).status_code
        == 404
    )
    assert client.get("/api/categories/99999999").status_code == 404
    assert _head_commit_id(client) == prev_head

    # Sorting: group order first, then category order
    all_groups_map = {
        g["id"]: (g["sort_order"], g["name"].lower(), g["id"])
        for g in client.get(
            "/api/category-groups", params={"include_archived": "true"}
        ).json()
    }
    all_cats = client.get("/api/categories").json()
    for cat in all_cats:
        _assert_category_shape(cat)
    global_cat_keys = [
        (all_groups_map[c["group_id"]], c["sort_order"], c["name"].lower(), c["id"])
        for c in all_cats
    ]
    assert global_cat_keys == sorted(global_cat_keys)
    pos = {c["id"]: idx for idx, c in enumerate(all_cats)}
    assert pos[c1_first["id"]] < pos[c1_earlier["id"]]
    assert pos[c1_earlier["id"]] < pos[c1["id"]]
    assert pos[c1["id"]] < pos[c2_same_name["id"]]

    # group_id filter works and unknown group_id returns 200 []
    g1_cats = client.get("/api/categories", params={"group_id": g1["id"]}).json()
    assert [c["id"] for c in g1_cats] == [c1_first["id"], c1_earlier["id"], c1["id"]]
    unknown_group_cats = client.get("/api/categories", params={"group_id": 99999999})
    assert unknown_group_cats.status_code == 200
    assert unknown_group_cats.json() == []

    # Move c1_first from g1 -> g2 succeeds and updates group metadata
    prev_head = _head_commit_id(client)
    move_ok = client.patch(
        f"/api/categories/{c1_first['id']}",
        json={
            "group_id": g2["id"],
            "exclude_from_totals": True,
            "reason": "Move to income",
        },
    )
    assert move_ok.status_code == 200
    moved = move_ok.json()
    assert moved["group_id"] == g2["id"]
    assert moved["group_name"] == g2["name"]
    assert moved["group_kind"] == "income"
    assert moved["exclude_from_totals"] is True
    _assert_new_commit(client, prev_head, expected_reason="Move to income")

    # Archive g2 while c2_same_name is still active
    assert (
        client.patch(
            f"/api/category-groups/{g2['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )

    # GET /api/categories?include_archived=false omits categories inside archived groups!
    active_cat_ids = {
        c["id"]
        for c in client.get(
            "/api/categories", params={"include_archived": "false"}
        ).json()
    }
    assert c2_same_name["id"] not in active_cat_ids
    assert moved["id"] not in active_cat_ids
    assert c1["id"] in active_cat_ids

    # GET /api/categories?include_archived=true includes categories inside archived groups!
    all_cat_ids = {
        c["id"]
        for c in client.get(
            "/api/categories", params={"include_archived": "true"}
        ).json()
    }
    assert c2_same_name["id"] in all_cat_ids
    assert moved["id"] in all_cat_ids

    # 409 guards for archived group: create inside, move into, or activate inside archived group
    prev_head = _head_commit_id(client)
    assert (
        client.post(
            "/api/categories",
            json={"group_id": g2["id"], "name": _next_name("Blocked")},
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/categories/{c1_earlier['id']}", json={"group_id": g2["id"]}
        ).status_code
        == 409
    )
    assert _head_commit_id(client) == prev_head

    # Archiving c2_same_name inside archived g2 works, then re-activating while g2 is archived -> 409
    arch_c2 = client.patch(
        f"/api/categories/{c2_same_name['id']}", json={"status": "archived"}
    )
    assert arch_c2.status_code == 200
    assert arch_c2.json()["status"] == "archived"

    prev_head = _head_commit_id(client)
    reactivate_blocked = client.patch(
        f"/api/categories/{c2_same_name['id']}", json={"status": "active"}
    )
    assert reactivate_blocked.status_code == 409
    assert _head_commit_id(client) == prev_head

    # Restore g2, then restore c2_same_name -> succeeds and reappears in active list
    assert (
        client.patch(
            f"/api/category-groups/{g2['id']}", json={"status": "active"}
        ).status_code
        == 200
    )
    restore_c2 = client.patch(
        f"/api/categories/{c2_same_name['id']}", json={"status": "active"}
    )
    assert restore_c2.status_code == 200
    assert restore_c2.json()["archived_at"] is None
    assert c2_same_name["id"] in {c["id"] for c in client.get("/api/categories").json()}

    # Idempotent no-op PATCH on category -> 0 commits, updated_at unchanged
    latest_c1 = client.get(f"/api/categories/{c1['id']}").json()
    time.sleep(1.1)
    prev_head = _head_commit_id(client)
    noop_resp = client.patch(
        f"/api/categories/{c1['id']}",
        json={
            "group_id": latest_c1["group_id"],
            "name": latest_c1["name"],
            "exclude_from_totals": latest_c1["exclude_from_totals"],
            "sort_order": latest_c1["sort_order"],
            "status": latest_c1["status"],
        },
    )
    assert noop_resp.status_code == 200
    assert noop_resp.json()["updated_at"] == latest_c1["updated_at"]
    assert _head_commit_id(client) == prev_head


def test_categories_validation_errors_create_zero_commits(client: httpx.Client) -> None:
    grp = _create_group(client)
    cat = _create_category(client, grp["id"])
    prev_head = _head_commit_id(client)

    bad_creates: list[dict[str, Any]] = [
        {"name": "MissingGroup"},
        {"group_id": grp["id"], "name": ""},
        {"group_id": grp["id"], "name": "   "},
        {"group_id": grp["id"], "name": "x" * 81},
        {"group_id": True, "name": _next_name("BoolGroup")},
        {
            "group_id": grp["id"],
            "name": _next_name("BadExcl"),
            "exclude_from_totals": "true",
        },
        {
            "group_id": grp["id"],
            "name": _next_name("IntExcl"),
            "exclude_from_totals": 1,
        },
        {"group_id": grp["id"], "name": _next_name("BoolOrder"), "sort_order": True},
        {
            "group_id": grp["id"],
            "name": _next_name("BigOrder"),
            "sort_order": INT64_MAX + 1,
        },
        {"group_id": grp["id"], "name": _next_name("Extra"), "bogus": 1},
        {"group_id": grp["id"], "name": _next_name("BlankReason"), "reason": "  "},
    ]
    for payload in bad_creates:
        resp = client.post("/api/categories", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for {payload!r}, got {resp.status_code}"
        )

    bad_patches: list[dict[str, Any]] = [
        {"group_id": None},
        {"name": None},
        {"exclude_from_totals": None},
        {"sort_order": None},
        {"status": None},
        {"name": "   "},
        {"name": "x" * 81},
        {"status": "removed"},
        {"extra_key": True},
        {"reason": "r" * 201},
    ]
    for payload in bad_patches:
        resp = client.patch(f"/api/categories/{cat['id']}", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for {payload!r}, got {resp.status_code}"
        )

    assert _head_commit_id(client) == prev_head


# ---------------------------------------------------------------------------
# 4. Tags CRUD, sorting, uniqueness, archive/restore, validation, no-op
# ---------------------------------------------------------------------------


def test_tags_crud_sorting_uniqueness_archive_validation_and_noop(
    client: httpx.Client,
) -> None:
    prefix = _next_name("TagSuite")
    prev_head = _head_commit_id(client)
    create_resp = client.post(
        "/api/tags",
        json={"name": f"  {prefix}-zeta  ", "reason": "Create first tag"},
    )
    assert create_resp.status_code == 201
    t_zeta = create_resp.json()
    _assert_tag_shape(t_zeta)
    assert t_zeta["name"] == f"{prefix}-zeta"
    assert t_zeta["status"] == "active"
    assert t_zeta["archived_at"] is None
    _assert_new_commit(client, prev_head, expected_reason="Create first tag")

    t_alpha = _create_tag(client, name=f"{prefix}-Alpha")
    t_beta = _create_tag(client, name=f"{prefix}-beta")

    # Sorted LOWER(name) ASC, id ASC
    all_tags = client.get("/api/tags").json()
    for t in all_tags:
        _assert_tag_shape(t)
    keys = [(t["name"].lower(), t["id"]) for t in all_tags]
    assert keys == sorted(keys)
    pos = {t["id"]: idx for idx, t in enumerate(all_tags)}
    assert pos[t_alpha["id"]] < pos[t_beta["id"]] < pos[t_zeta["id"]]

    # Case-insensitive uniqueness -> 409, zero commits
    prev_head = _head_commit_id(client)
    assert (
        client.post(
            "/api/tags", json={"name": f"  {prefix.upper()}-ALPHA  "}
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/tags/{t_beta['id']}", json={"name": f"{prefix}-ZETA"}
        ).status_code
        == 409
    )
    assert _head_commit_id(client) == prev_head

    # Self-casing rename succeeds
    prev_head = _head_commit_id(client)
    recase = client.patch(
        f"/api/tags/{t_beta['id']}",
        json={"name": f"  {prefix}-Beta  ", "reason": "Capitalize tag"},
    )
    assert recase.status_code == 200
    assert recase.json()["name"] == f"{prefix}-Beta"
    _assert_new_commit(client, prev_head, expected_reason="Capitalize tag")

    # Archive & restore
    prev_head = _head_commit_id(client)
    arch_resp = client.patch(
        f"/api/tags/{t_zeta['id']}",
        json={"status": "archived", "reason": "Retire tag"},
    )
    assert arch_resp.status_code == 200
    archived = arch_resp.json()
    assert archived["status"] == "archived"
    _assert_utc_timestamp(archived["archived_at"])
    _assert_new_commit(client, prev_head, expected_reason="Retire tag")

    assert t_zeta["id"] not in {t["id"] for t in client.get("/api/tags").json()}
    assert t_zeta["id"] in {
        t["id"]
        for t in client.get("/api/tags", params={"include_archived": "true"}).json()
    }
    assert client.get(f"/api/tags/{t_zeta['id']}").status_code == 200

    # No-op PATCH across second boundary -> 0 commits, updated_at & archived_at unchanged
    time.sleep(1.1)
    prev_head = _head_commit_id(client)
    noop = client.patch(
        f"/api/tags/{t_zeta['id']}",
        json={"name": archived["name"], "status": "archived"},
    )
    assert noop.status_code == 200
    assert noop.json()["updated_at"] == archived["updated_at"]
    assert noop.json()["archived_at"] == archived["archived_at"]
    assert _head_commit_id(client) == prev_head

    # Restore
    prev_head = _head_commit_id(client)
    restored = client.patch(f"/api/tags/{t_zeta['id']}", json={"status": "active"})
    assert restored.status_code == 200
    assert restored.json()["archived_at"] is None
    _assert_new_commit(client, prev_head)
    assert t_zeta["id"] in {t["id"] for t in client.get("/api/tags").json()}

    # 50-char boundary succeeds; 51-char fails with 422
    max_tag_name = ("t" + _next_name("")).ljust(50, "a")[:50]
    assert client.post("/api/tags", json={"name": max_tag_name}).status_code == 201

    prev_head = _head_commit_id(client)
    for bad_create in (
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 51},
        {"name": 123},
        {"name": _next_name("Extra"), "extra": 1},
        {"name": _next_name("BadReason"), "reason": "  "},
    ):
        assert client.post("/api/tags", json=bad_create).status_code == 422
    for bad_patch in (
        {"name": None},
        {"status": None},
        {"name": ""},
        {"name": "x" * 51},
        {"status": "deleted"},
        {"extra": True},
        {"reason": "r" * 201},
    ):
        assert (
            client.patch(f"/api/tags/{t_alpha['id']}", json=bad_patch).status_code
            == 422
        )
    assert client.get("/api/tags/99999999").status_code == 404
    assert client.patch("/api/tags/99999999", json={"name": "Nope"}).status_code == 404
    assert _head_commit_id(client) == prev_head


# ---------------------------------------------------------------------------
# 5. Manual Transactions CRUD, validation, decoupling, archive & delete guards
# ---------------------------------------------------------------------------


def test_manual_transactions_crud_normalization_soft_delete_and_holding_decoupling(
    client: httpx.Client,
) -> None:
    # Create an asset + account with an initial holding to prove strict decoupling.
    asset_resp = client.post(
        "/api/assets",
        json={"name": _next_name("Cash"), "symbol": f"CASH{next(_COUNTER):04d}"},
    )
    assert asset_resp.status_code == 201
    asset = asset_resp.json()

    acct = _create_account(
        client,
        name=_next_name("Checking"),
        initial_holdings=[
            {
                "asset_id": asset["id"],
                "quantity": "5000",
                "market_value_cents": 500000,
                "valuation_currency": "USD",
                "as_of": "2026-03-01T00:00:00Z",
            }
        ],
    )
    holding_before = acct["holdings"][0]
    snaps_before = client.get(
        f"/api/accounts/{acct['id']}/holdings/{holding_before['id']}/snapshots"
    ).json()

    grp = _create_group(client, kind="expense")
    cat = _create_category(client, grp["id"])
    t_z = _create_tag(client, name=_next_name("z-tag"))
    t_a = _create_tag(client, name=_next_name("A-tag"))

    # Minimal POST -> defaults verified
    prev_head = _head_commit_id(client)
    min_resp = client.post(
        "/api/transactions",
        json={
            "account_id": acct["id"],
            "date": "2026-03-10",
            "amount_cents": -4250,
            "reason": "Manual coffee purchase",
        },
    )
    assert min_resp.status_code == 201, min_resp.text
    tx = min_resp.json()
    _assert_transaction_shape(tx)
    assert tx["account_id"] == acct["id"]
    assert tx["account_name"] == acct["name"]
    assert tx["date"] == "2026-03-10"
    assert tx["amount_cents"] == -4250
    assert tx["currency"] == "USD"
    assert tx["payee"] is None
    assert tx["note"] is None
    assert tx["category_id"] is None
    assert tx["category"] is None
    assert tx["status"] == "cleared"
    assert tx["reviewed"] is False
    assert tx["is_transfer"] is False
    assert tx["transfer_transaction_id"] is None
    assert tx["transfer_counterpart"] is None
    assert tx["source"] == "manual"
    assert tx["parent_transaction_id"] is None
    assert tx["is_split_parent"] is False
    assert tx["deleted_at"] is None
    assert tx["tags"] == []
    assert tx["splits"] == []
    _assert_new_commit(client, prev_head, expected_reason="Manual coffee purchase")

    assert client.get(f"/api/transactions/{tx['id']}").json() == tx

    # Full POST with currency normalization, payee/note trimming, tags sorted
    full_resp = client.post(
        "/api/transactions",
        json={
            "account_id": acct["id"],
            "date": "2026-03-11",
            "amount_cents": -1899,
            "currency": "  eur  ",
            "payee": "  Blue Bottle  ",
            "note": "  Oat latte  ",
            "category_id": cat["id"],
            "status": "pending",
            "reviewed": True,
            "tag_ids": [t_z["id"], t_a["id"]],
        },
    )
    assert full_resp.status_code == 201
    full_tx = full_resp.json()
    _assert_transaction_shape(full_tx)
    assert full_tx["currency"] == "EUR"
    assert full_tx["payee"] == "Blue Bottle"
    assert full_tx["note"] == "Oat latte"
    assert full_tx["category_id"] == cat["id"]
    assert full_tx["status"] == "pending"
    assert full_tx["reviewed"] is True
    assert [t["id"] for t in full_tx["tags"]] == [t_a["id"], t_z["id"]]

    # Blank payee & note normalize to null; int64 bounds and zero amount allowed on standalone tx
    blank_tx = _create_tx(
        client,
        acct["id"],
        tx_date="2026-03-12",
        amount_cents=0,
        payee="   ",
        note="",
    )
    assert blank_tx["payee"] is None
    assert blank_tx["note"] is None
    assert blank_tx["amount_cents"] == 0

    max_tx = _create_tx(client, acct["id"], amount_cents=INT64_MAX)
    min_tx = _create_tx(client, acct["id"], amount_cents=INT64_MIN)
    assert max_tx["amount_cents"] == INT64_MAX
    assert min_tx["amount_cents"] == INT64_MIN

    # PATCH updates fields + clears nullable fields via explicit null / blank
    prev_head = _head_commit_id(client)
    patch_resp = client.patch(
        f"/api/transactions/{full_tx['id']}",
        json={
            "payee": "   ",
            "note": None,
            "category_id": None,
            "currency": "gbp",
            "status": "reconciled",
            "reason": "Clear details and reconcile",
        },
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    _assert_transaction_shape(patched)
    assert patched["payee"] is None
    assert patched["note"] is None
    assert patched["category_id"] is None
    assert patched["category"] is None
    assert patched["currency"] == "GBP"
    assert patched["status"] == "reconciled"
    _assert_new_commit(client, prev_head, expected_reason="Clear details and reconcile")

    # Idempotent no-op PATCH -> 0 commits, updated_at unchanged
    time.sleep(1.1)
    prev_head = _head_commit_id(client)
    noop_patch = client.patch(
        f"/api/transactions/{patched['id']}",
        json={"currency": "GBP", "status": "reconciled", "reviewed": True},
    )
    assert noop_patch.status_code == 200
    assert noop_patch.json()["updated_at"] == patched["updated_at"]
    assert _head_commit_id(client) == prev_head

    # Soft delete -> 204, 1 commit; GET still returns 200 with deleted_at set
    prev_head = _head_commit_id(client)
    del_resp = client.delete(
        f"/api/transactions/{tx['id']}",
        params={"reason": "Duplicate manual entry"},
    )
    assert del_resp.status_code == 204
    assert del_resp.content == b""
    _assert_new_commit(client, prev_head, expected_reason="Duplicate manual entry")

    deleted_tx = client.get(f"/api/transactions/{tx['id']}").json()
    _assert_transaction_shape(deleted_tx)
    _assert_utc_timestamp(deleted_tx["deleted_at"])

    # Idempotent second DELETE -> 204, 0 commits, deleted_at unchanged
    prev_head = _head_commit_id(client)
    del_again = client.delete(f"/api/transactions/{tx['id']}")
    assert del_again.status_code == 204
    assert _head_commit_id(client) == prev_head
    assert (
        client.get(f"/api/transactions/{tx['id']}").json()["deleted_at"]
        == deleted_tx["deleted_at"]
    )

    # Mutations on soft-deleted tx -> 409, 0 commits
    prev_head = _head_commit_id(client)
    assert (
        client.patch(
            f"/api/transactions/{tx['id']}", json={"note": "Edit deleted"}
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/transactions/{tx['id']}/tags", json={"tag_ids": [t_a["id"]]}
        ).status_code
        == 409
    )
    assert (
        client.delete(f"/api/transactions/{tx['id']}/tags/{t_a['id']}").status_code
        == 409
    )
    assert (
        client.put(
            f"/api/transactions/{tx['id']}/splits",
            json={"splits": [{"amount_cents": -2000}, {"amount_cents": -2250}]},
        ).status_code
        == 409
    )
    assert _head_commit_id(client) == prev_head

    # Restore with custom reason -> 200, 1 commit, deleted_at cleared
    prev_head = _head_commit_id(client)
    restore_resp = client.post(
        f"/api/transactions/{tx['id']}/restore",
        json={"reason": "Restore accidentally deleted tx"},
    )
    assert restore_resp.status_code == 200
    restored = restore_resp.json()
    _assert_transaction_shape(restored)
    assert restored["deleted_at"] is None
    _assert_new_commit(
        client, prev_head, expected_reason="Restore accidentally deleted tx"
    )

    # Idempotent restore on already-active tx -> 200, 0 commits
    prev_head = _head_commit_id(client)
    restore_noop = client.post(f"/api/transactions/{tx['id']}/restore")
    assert restore_noop.status_code == 200
    assert restore_noop.json()["deleted_at"] is None
    assert _head_commit_id(client) == prev_head

    # Restore also accepts completely omitted body on a soft-deleted tx
    assert client.delete(f"/api/transactions/{blank_tx['id']}").status_code == 204
    restore_no_body = client.post(f"/api/transactions/{blank_tx['id']}/restore")
    assert restore_no_body.status_code == 200
    assert restore_no_body.json()["deleted_at"] is None

    # Decoupling check: account holding and snapshots are completely untouched!
    acct_after = client.get(f"/api/accounts/{acct['id']}").json()
    holding_after = acct_after["holdings"][0]
    snaps_after = client.get(
        f"/api/accounts/{acct['id']}/holdings/{holding_before['id']}/snapshots"
    ).json()
    assert holding_after == holding_before
    assert snaps_after == snaps_before


def test_manual_transactions_validation_and_not_found_zero_commits(
    client: httpx.Client,
) -> None:
    acct = _create_account(client)
    grp = _create_group(client)
    cat = _create_category(client, grp["id"])
    tag = _create_tag(client)
    tx = _create_tx(client, acct["id"])

    # Boundary max lengths succeed: payee=160, note=2000
    ok_max = _create_tx(client, acct["id"], payee="P" * 160, note="N" * 2000)
    assert ok_max["payee"] == "P" * 160
    assert ok_max["note"] == "N" * 2000

    prev_head = _head_commit_id(client)

    bad_creates: list[dict[str, Any]] = [
        {"account_id": acct["id"], "date": "2026-02-30", "amount_cents": -100},
        {"account_id": acct["id"], "date": "2026-13-01", "amount_cents": -100},
        {
            "account_id": acct["id"],
            "date": "2026-03-15T10:00:00Z",
            "amount_cents": -100,
        },
        {"account_id": acct["id"], "date": "2026/03/15", "amount_cents": -100},
        {"account_id": acct["id"], "date": "", "amount_cents": -100},
        {"account_id": acct["id"], "date": "2026-03-15", "amount_cents": True},
        {"account_id": acct["id"], "date": "2026-03-15", "amount_cents": 12.5},
        {"account_id": acct["id"], "date": "2026-03-15", "amount_cents": "-100"},
        {"account_id": acct["id"], "date": "2026-03-15", "amount_cents": INT64_MAX + 1},
        {"account_id": acct["id"], "date": "2026-03-15", "amount_cents": INT64_MIN - 1},
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "currency": "US",
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "currency": "USDD",
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "currency": "12A",
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "payee": "P" * 161,
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "note": "N" * 2001,
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "status": "posted",
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "reviewed": "true",
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "reviewed": 1,
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "is_transfer": True,
            "category_id": cat["id"],
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "tag_ids": [tag["id"], tag["id"]],
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "extra": 1,
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "reason": "   ",
        },
        {
            "account_id": acct["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "reason": "r" * 201,
        },
    ]
    for payload in bad_creates:
        resp = client.post("/api/transactions", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for {payload!r}, got {resp.status_code}"
        )

    # Explicit null rejected on non-nullable PATCH fields + extra forbid + bad reason
    bad_patches: list[dict[str, Any]] = [
        {"account_id": None},
        {"date": None},
        {"amount_cents": None},
        {"currency": None},
        {"status": None},
        {"reviewed": None},
        {"is_transfer": None},
        {"tag_ids": None},
        {"date": "2026-02-29"},
        {"amount_cents": False},
        {"amount_cents": 99.9},
        {"currency": "EURO"},
        {"payee": "P" * 161},
        {"note": "N" * 2001},
        {"extra_key": "nope"},
        {"reason": ""},
    ]
    for payload in bad_patches:
        resp = client.patch(f"/api/transactions/{tx['id']}", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for {payload!r}, got {resp.status_code}"
        )

    # Blank reason on DELETE query and restore body -> 422
    assert (
        client.delete(
            f"/api/transactions/{tx['id']}", params={"reason": "   "}
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/transactions/{tx['id']}/restore", json={"reason": "   "}
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/transactions/{tx['id']}/restore", json={"unknown": 1}
        ).status_code
        == 422
    )

    # 404 cases
    assert (
        client.post(
            "/api/transactions",
            json={"account_id": 99999999, "date": "2026-03-15", "amount_cents": -100},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/transactions",
            json={
                "account_id": acct["id"],
                "date": "2026-03-15",
                "amount_cents": -100,
                "category_id": 99999999,
            },
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/transactions",
            json={
                "account_id": acct["id"],
                "date": "2026-03-15",
                "amount_cents": -100,
                "tag_ids": [99999999],
            },
        ).status_code
        == 404
    )
    assert client.get("/api/transactions/99999999").status_code == 404
    assert (
        client.patch("/api/transactions/99999999", json={"note": "x"}).status_code
        == 404
    )
    assert client.delete("/api/transactions/99999999").status_code == 404
    assert client.post("/api/transactions/99999999/restore").status_code == 404

    assert _head_commit_id(client) == prev_head


def test_transactions_archived_account_category_group_and_tag_guards(
    client: httpx.Client,
) -> None:
    acct_active = _create_account(client, name=_next_name("ActiveAcct"))
    acct_will_archive = _create_account(client, name=_next_name("ArchAcct"))

    grp_active = _create_group(client, kind="expense")
    cat_will_archive = _create_category(client, grp_active["id"])
    cat_active = _create_category(client, grp_active["id"])

    grp_will_archive = _create_group(client, kind="expense")
    cat_in_archived_grp = _create_category(client, grp_will_archive["id"])

    tag_will_archive = _create_tag(client)
    tag_active = _create_tag(client)

    tx_on_arch_acct = _create_tx(client, acct_will_archive["id"], note="Keep readable")
    tx_del_on_arch_acct = _create_tx(client, acct_will_archive["id"])
    assert (
        client.delete(f"/api/transactions/{tx_del_on_arch_acct['id']}").status_code
        == 204
    )

    tx_holding_archived = _create_tx(
        client,
        acct_active["id"],
        category_id=cat_will_archive["id"],
        tag_ids=[tag_will_archive["id"]],
        note="Before archive",
    )
    tx_holding_arch_grp_cat = _create_tx(
        client,
        acct_active["id"],
        category_id=cat_in_archived_grp["id"],
    )
    tx_other = _create_tx(client, acct_active["id"])

    # Now archive account, category, group, and tag
    assert (
        client.patch(
            f"/api/accounts/{acct_will_archive['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/categories/{cat_will_archive['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/category-groups/{grp_will_archive['id']}",
            json={"status": "archived"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/tags/{tag_will_archive['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )

    # Reading tx on archived account still returns 200
    read_arch = client.get(f"/api/transactions/{tx_on_arch_acct['id']}")
    assert read_arch.status_code == 200
    assert read_arch.json()["note"] == "Keep readable"

    # Archived account write guards -> 409, zero commits
    prev_head = _head_commit_id(client)
    assert (
        client.post(
            "/api/transactions",
            json={
                "account_id": acct_will_archive["id"],
                "date": "2026-03-15",
                "amount_cents": -500,
            },
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/transactions/{tx_on_arch_acct['id']}", json={"note": "Blocked"}
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/transactions/{tx_other['id']}",
            json={"account_id": acct_will_archive["id"]},
        ).status_code
        == 409
    )
    assert (
        client.delete(f"/api/transactions/{tx_on_arch_acct['id']}").status_code == 409
    )
    assert (
        client.post(
            f"/api/transactions/{tx_del_on_arch_acct['id']}/restore"
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/transactions/{tx_on_arch_acct['id']}/tags",
            json={"tag_ids": [tag_active["id"]]},
        ).status_code
        == 409
    )

    # New assignment of archived category / archived-group category / archived tag -> 409, zero commits
    for bad_new in (
        {
            "account_id": acct_active["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "category_id": cat_will_archive["id"],
        },
        {
            "account_id": acct_active["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "category_id": cat_in_archived_grp["id"],
        },
        {
            "account_id": acct_active["id"],
            "date": "2026-03-15",
            "amount_cents": -100,
            "tag_ids": [tag_will_archive["id"]],
        },
    ):
        assert client.post("/api/transactions", json=bad_new).status_code == 409

    assert (
        client.patch(
            f"/api/transactions/{tx_other['id']}",
            json={"category_id": cat_will_archive["id"]},
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/transactions/{tx_other['id']}",
            json={"category_id": cat_in_archived_grp["id"]},
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/transactions/{tx_other['id']}",
            json={"tag_ids": [tag_will_archive["id"]]},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/transactions/{tx_other['id']}/tags",
            json={"tag_ids": [tag_will_archive["id"]]},
        ).status_code
        == 409
    )
    assert _head_commit_id(client) == prev_head

    # Editing UNRELATED fields on txs already holding archived category/group/tag SUCCEEDS!
    edit_unrelated = client.patch(
        f"/api/transactions/{tx_holding_archived['id']}",
        json={"note": "Edited while keeping archived refs", "reviewed": True},
    )
    assert edit_unrelated.status_code == 200
    edited = edit_unrelated.json()
    assert edited["note"] == "Edited while keeping archived refs"
    assert edited["category_id"] == cat_will_archive["id"]
    assert [t["id"] for t in edited["tags"]] == [tag_will_archive["id"]]

    edit_arch_grp = client.patch(
        f"/api/transactions/{tx_holding_arch_grp_cat['id']}",
        json={"note": "Keep cat from archived group"},
    )
    assert edit_arch_grp.status_code == 200
    assert edit_arch_grp.json()["category_id"] == cat_in_archived_grp["id"]

    # Retaining already-attached archived tag while adding an active tag via PATCH tag_ids succeeds
    retain_resp = client.patch(
        f"/api/transactions/{tx_holding_archived['id']}",
        json={"tag_ids": [tag_will_archive["id"], tag_active["id"]]},
    )
    assert retain_resp.status_code == 200
    assert {t["id"] for t in retain_resp.json()["tags"]} == {
        tag_will_archive["id"],
        tag_active["id"],
    }

    # Replacing archived category with active category and removing archived tag succeed
    swap_cat = client.patch(
        f"/api/transactions/{tx_holding_archived['id']}",
        json={"category_id": cat_active["id"]},
    )
    assert swap_cat.status_code == 200
    assert swap_cat.json()["category_id"] == cat_active["id"]

    detach_arch_tag = client.delete(
        f"/api/transactions/{tx_holding_archived['id']}/tags/{tag_will_archive['id']}"
    )
    assert detach_arch_tag.status_code == 200
    assert [t["id"] for t in detach_arch_tag.json()["tags"]] == [tag_active["id"]]

    # Re-attaching the archived tag now that it was removed -> 409
    prev_head = _head_commit_id(client)
    assert (
        client.post(
            f"/api/transactions/{tx_holding_archived['id']}/tags",
            json={"tag_ids": [tag_will_archive["id"]]},
        ).status_code
        == 409
    )
    assert _head_commit_id(client) == prev_head


# ---------------------------------------------------------------------------
# 6. Tag attachments (POST /tags, DELETE /tags/{id}, PATCH tag_ids)
# ---------------------------------------------------------------------------


def test_transaction_tag_attachments_ordering_idempotency_and_guards(
    client: httpx.Client,
) -> None:
    acct = _create_account(client)
    prefix = _next_name("TxTag")
    t_zeta = _create_tag(client, name=f"{prefix}-zeta")
    t_alpha = _create_tag(client, name=f"{prefix}-Alpha")
    t_beta = _create_tag(client, name=f"{prefix}-beta")
    tx = _create_tx(client, acct["id"])

    # Attach via POST /tags -> ordered LOWER(name) ASC, id ASC
    prev_head = _head_commit_id(client)
    add_resp = client.post(
        f"/api/transactions/{tx['id']}/tags",
        json={
            "tag_ids": [t_zeta["id"], t_alpha["id"]],
            "reason": "Attach initial tags",
        },
    )
    assert add_resp.status_code == 200
    added = add_resp.json()
    _assert_transaction_shape(added)
    assert [t["id"] for t in added["tags"]] == [t_alpha["id"], t_zeta["id"]]
    _assert_new_commit(client, prev_head, expected_reason="Attach initial tags")

    # Idempotent re-attach of already-attached tags -> 200, 0 commits, updated_at unchanged
    time.sleep(1.1)
    prev_head = _head_commit_id(client)
    noop_add = client.post(
        f"/api/transactions/{tx['id']}/tags",
        json={"tag_ids": [t_alpha["id"]]},
    )
    assert noop_add.status_code == 200
    assert noop_add.json()["updated_at"] == added["updated_at"]
    assert _head_commit_id(client) == prev_head

    # Partial re-attach (1 existing + 1 new) -> 1 commit, sorted
    prev_head = _head_commit_id(client)
    partial_add = client.post(
        f"/api/transactions/{tx['id']}/tags",
        json={"tag_ids": [t_alpha["id"], t_beta["id"]]},
    )
    assert partial_add.status_code == 200
    assert [t["id"] for t in partial_add.json()["tags"]] == [
        t_alpha["id"],
        t_beta["id"],
        t_zeta["id"],
    ]
    _assert_new_commit(client, prev_head)

    # Detach via DELETE /tags/{tag_id} -> 200, 1 commit with exact reason
    prev_head = _head_commit_id(client)
    rem_resp = client.delete(
        f"/api/transactions/{tx['id']}/tags/{t_beta['id']}",
        params={"reason": "Drop beta tag"},
    )
    assert rem_resp.status_code == 200
    _assert_transaction_shape(rem_resp.json())
    assert [t["id"] for t in rem_resp.json()["tags"]] == [t_alpha["id"], t_zeta["id"]]
    _assert_new_commit(client, prev_head, expected_reason="Drop beta tag")

    # Idempotent detach of unattached existing tag -> 200, 0 commits
    prev_head = _head_commit_id(client)
    rem_noop = client.delete(f"/api/transactions/{tx['id']}/tags/{t_beta['id']}")
    assert rem_noop.status_code == 200
    assert _head_commit_id(client) == prev_head

    # PATCH tag_ids full replacement
    prev_head = _head_commit_id(client)
    rep_resp = client.patch(
        f"/api/transactions/{tx['id']}",
        json={"tag_ids": [t_beta["id"], t_alpha["id"]], "reason": "Replace tags"},
    )
    assert rep_resp.status_code == 200
    assert [t["id"] for t in rep_resp.json()["tags"]] == [t_alpha["id"], t_beta["id"]]
    _assert_new_commit(client, prev_head, expected_reason="Replace tags")

    # Idempotent PATCH tag_ids in different order -> 0 commits
    prev_head = _head_commit_id(client)
    rep_noop = client.patch(
        f"/api/transactions/{tx['id']}",
        json={"tag_ids": [t_alpha["id"], t_beta["id"]]},
    )
    assert rep_noop.status_code == 200
    assert _head_commit_id(client) == prev_head

    # Clear all tags via PATCH tag_ids=[]
    prev_head = _head_commit_id(client)
    clear_resp = client.patch(f"/api/transactions/{tx['id']}", json={"tag_ids": []})
    assert clear_resp.status_code == 200
    assert clear_resp.json()["tags"] == []
    _assert_new_commit(client, prev_head)

    # Validation errors -> 422, 0 commits
    prev_head = _head_commit_id(client)
    assert (
        client.post(
            f"/api/transactions/{tx['id']}/tags", json={"tag_ids": []}
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/transactions/{tx['id']}/tags",
            json={"tag_ids": [t_alpha["id"], t_alpha["id"]]},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/transactions/{tx['id']}",
            json={"tag_ids": [t_alpha["id"], t_alpha["id"]]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/transactions/{tx['id']}/tags",
            json={"tag_ids": [t_alpha["id"]], "extra": True},
        ).status_code
        == 422
    )
    assert (
        client.delete(
            f"/api/transactions/{tx['id']}/tags/{t_alpha['id']}",
            params={"reason": "   "},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/transactions/99999999/tags", json={"tag_ids": [t_alpha["id"]]}
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/transactions/{tx['id']}/tags", json={"tag_ids": [99999999]}
        ).status_code
        == 404
    )
    assert (
        client.delete(f"/api/transactions/99999999/tags/{t_alpha['id']}").status_code
        == 404
    )
    assert _head_commit_id(client) == prev_head

    # Split parent rejects tag mutations -> 422, 0 commits
    split_base = _create_tx(client, acct["id"], amount_cents=-5000)
    assert (
        client.put(
            f"/api/transactions/{split_base['id']}/splits",
            json={"splits": [{"amount_cents": -3000}, {"amount_cents": -2000}]},
        ).status_code
        == 200
    )
    prev_head = _head_commit_id(client)
    assert (
        client.post(
            f"/api/transactions/{split_base['id']}/tags",
            json={"tag_ids": [t_alpha["id"]]},
        ).status_code
        == 422
    )
    assert (
        client.delete(
            f"/api/transactions/{split_base['id']}/tags/{t_alpha['id']}"
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/transactions/{split_base['id']}",
            json={"tag_ids": [t_alpha["id"]]},
        ).status_code
        == 422
    )
    assert _head_commit_id(client) == prev_head


# ---------------------------------------------------------------------------
# 7. Splits (PUT /splits) & Unsplit (POST /unsplit)
# ---------------------------------------------------------------------------


def test_splits_regular_and_mixed_sign_paycheck_with_transfer_leg(
    client: httpx.Client,
) -> None:
    acct_checking = _create_account(client, name=_next_name("SplitChecking"))
    acct_401k = _create_account(client, name=_next_name("Split401k"))

    grp_exp = _create_group(client, kind="expense")
    cat_groc = _create_category(client, grp_exp["id"])
    cat_health = _create_category(client, grp_exp["id"])
    cat_tax = _create_category(client, grp_exp["id"])
    grp_inc = _create_group(client, kind="income")
    cat_gross = _create_category(client, grp_inc["id"])

    tag_parent = _create_tag(client)
    tag_child = _create_tag(client)

    # Regular 3-way split on categorized + tagged parent clears parent category & tags in 1 commit
    parent = _create_tx(
        client,
        acct_checking["id"],
        tx_date="2026-04-01",
        amount_cents=-12000,
        payee="Target",
        note="Big run",
        category_id=cat_groc["id"],
        reviewed=True,
        tag_ids=[tag_parent["id"]],
    )
    prev_head = _head_commit_id(client)
    split_resp = client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {"amount_cents": -7000, "category_id": cat_groc["id"]},
                {
                    "amount_cents": -3000,
                    "category_id": cat_health["id"],
                    "payee": None,
                    "reviewed": False,
                },
                {
                    "amount_cents": -2000,
                    "payee": "  Target Optical  ",
                    "note": "  Contacts  ",
                    "tag_ids": [tag_child["id"]],
                },
            ],
            "reason": "Split Target receipt",
        },
    )
    assert split_resp.status_code == 200, split_resp.text
    sp = split_resp.json()
    _assert_transaction_shape(sp)
    assert sp["is_split_parent"] is True
    assert sp["category_id"] is None
    assert sp["category"] is None
    assert sp["is_transfer"] is False
    assert sp["tags"] == []
    assert len(sp["splits"]) == 3
    _assert_new_commit(client, prev_head, expected_reason="Split Target receipt")

    c1, c2, c3 = sp["splits"]
    # Line 1 omitted payee & reviewed -> inherited from parent
    assert c1["amount_cents"] == -7000
    assert c1["payee"] == "Target"
    assert c1["reviewed"] is True
    assert c1["category_id"] == cat_groc["id"]
    # Line 2 explicit null payee & reviewed=False
    assert c2["amount_cents"] == -3000
    assert c2["payee"] is None
    assert c2["reviewed"] is False
    # Line 3 custom payee, note, tags
    assert c3["amount_cents"] == -2000
    assert c3["payee"] == "Target Optical"
    assert c3["note"] == "Contacts"
    assert [t["id"] for t in c3["tags"]] == [tag_child["id"]]

    # Children are first-class transactions directly fetchable by ID
    c1_direct = client.get(f"/api/transactions/{c1['id']}").json()
    _assert_transaction_shape(c1_direct)
    assert c1_direct["parent_transaction_id"] == parent["id"]
    assert c1_direct["is_split_parent"] is False
    assert c1_direct["splits"] == []

    # Mixed-sign paycheck split: +$3000 = +$4500 - $900 - $400 (401k transfer) - $200
    paycheck = _create_tx(
        client,
        acct_checking["id"],
        tx_date="2026-04-15",
        amount_cents=300000,
        payee="Employer Inc",
    )
    prev_head = _head_commit_id(client)
    pay_resp = client.put(
        f"/api/transactions/{paycheck['id']}/splits",
        json={
            "splits": [
                {
                    "amount_cents": 450000,
                    "category_id": cat_gross["id"],
                    "note": "Gross pay",
                },
                {"amount_cents": -90000, "category_id": cat_tax["id"], "note": "Taxes"},
                {"amount_cents": -40000, "is_transfer": True, "note": "401k deferral"},
                {
                    "amount_cents": -20000,
                    "category_id": cat_health["id"],
                    "note": "Health",
                },
            ],
            "reason": "Itemize paycheck",
        },
    )
    assert pay_resp.status_code == 200, pay_resp.text
    pay_sp = pay_resp.json()
    _assert_transaction_shape(pay_sp)
    assert [c["amount_cents"] for c in pay_sp["splits"]] == [
        450000,
        -90000,
        -40000,
        -20000,
    ]
    _assert_new_commit(client, prev_head, expected_reason="Itemize paycheck")

    leg_401k = pay_sp["splits"][2]
    assert leg_401k["is_transfer"] is True

    # Pair the 401k split leg to a +$400 brokerage deposit!
    deposit_401k = _create_tx(
        client,
        acct_401k["id"],
        tx_date="2026-04-16",
        amount_cents=40000,
        is_transfer=True,
        payee="401k Contribution",
    )
    link_resp = client.post(
        f"/api/transactions/{leg_401k['id']}/transfer-link",
        json={
            "counterpart_transaction_id": deposit_401k["id"],
            "reason": "Pair 401k leg",
        },
    )
    assert link_resp.status_code == 200, link_resp.text
    linked_leg = link_resp.json()
    assert linked_leg["transfer_transaction_id"] == deposit_401k["id"]
    assert linked_leg["transfer_counterpart"]["account_id"] == acct_401k["id"]

    # Parent GET embeds child with its live transfer counterpart
    pay_reloaded = client.get(f"/api/transactions/{paycheck['id']}").json()
    assert pay_reloaded["splits"][2]["transfer_transaction_id"] == deposit_401k["id"]

    # Mixed-sign purchase + return split: -$50 = -$80 + $30
    purchase_return = _create_tx(
        client,
        acct_checking["id"],
        tx_date="2026-04-17",
        amount_cents=-5000,
        payee="Department Store",
    )
    pr_resp = client.put(
        f"/api/transactions/{purchase_return['id']}/splits",
        json={
            "splits": [
                {
                    "amount_cents": -8000,
                    "category_id": cat_groc["id"],
                    "note": "Jacket",
                },
                {
                    "amount_cents": 3000,
                    "category_id": cat_groc["id"],
                    "note": "Shirt return",
                },
            ]
        },
    )
    assert pr_resp.status_code == 200
    pr_sp = pr_resp.json()
    _assert_transaction_shape(pr_sp)
    assert [c["amount_cents"] for c in pr_sp["splits"]] == [-8000, 3000]

    # Splitting an unlinked transfer clears parent is_transfer to False
    unlinked_xfer = _create_tx(
        client, acct_checking["id"], amount_cents=-6000, is_transfer=True
    )
    split_xfer = client.put(
        f"/api/transactions/{unlinked_xfer['id']}/splits",
        json={"splits": [{"amount_cents": -4000}, {"amount_cents": -2000}]},
    )
    assert split_xfer.status_code == 200
    assert split_xfer.json()["is_split_parent"] is True
    assert split_xfer.json()["is_transfer"] is False


def test_splits_validation_child_restrictions_and_parent_propagation_guards(
    client: httpx.Client,
) -> None:
    acct1 = _create_account(client, name=_next_name("PropAcct1"))
    acct2 = _create_account(client, name=_next_name("PropAcct2"))
    acct3 = _create_account(client, name=_next_name("PropAcct3"))
    grp = _create_group(client)
    cat1 = _create_category(client, grp["id"])
    cat2 = _create_category(client, grp["id"])
    tag1 = _create_tag(client)

    tx = _create_tx(
        client,
        acct1["id"],
        tx_date="2026-04-05",
        amount_cents=-10000,
        currency="USD",
        status="pending",
    )

    # Split validation errors -> 422, zero commits
    prev_head = _head_commit_id(client)
    bad_splits: list[dict[str, Any]] = [
        {"splits": []},
        {"splits": [{"amount_cents": -10000}]},
        {"splits": [{"amount_cents": -6000}, {"amount_cents": -3000}]},
        {"splits": [{"amount_cents": -10000}, {"amount_cents": 0}]},
        {
            "splits": [
                {"amount_cents": -6000, "is_transfer": True, "category_id": cat1["id"]},
                {"amount_cents": -4000},
            ]
        },
        {"splits": [{"amount_cents": -6000}, {"amount_cents": -4000}], "extra": 1},
    ]
    for payload in bad_splits:
        resp = client.put(f"/api/transactions/{tx['id']}/splits", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for {payload!r}, got {resp.status_code}"
        )
    assert _head_commit_id(client) == prev_head

    # Create valid split
    sp = client.put(
        f"/api/transactions/{tx['id']}/splits",
        json={
            "splits": [
                {"amount_cents": -6000, "category_id": cat1["id"]},
                {"amount_cents": -4000, "is_transfer": True},
            ]
        },
    ).json()
    c1, c2 = sp["splits"]

    # Child direct edits: allowed fields succeed
    child_ok = client.patch(
        f"/api/transactions/{c1['id']}",
        json={
            "payee": "Child Payee",
            "note": "Child Note",
            "category_id": cat2["id"],
            "reviewed": True,
            "tag_ids": [tag1["id"]],
        },
    )
    assert child_ok.status_code == 200
    assert child_ok.json()["payee"] == "Child Payee"
    assert child_ok.json()["category_id"] == cat2["id"]
    assert [t["id"] for t in child_ok.json()["tags"]] == [tag1["id"]]

    # Child tag add/remove endpoints succeed
    tag2 = _create_tag(client)
    assert (
        client.post(
            f"/api/transactions/{c1['id']}/tags", json={"tag_ids": [tag2["id"]]}
        ).status_code
        == 200
    )
    assert (
        client.delete(f"/api/transactions/{c1['id']}/tags/{tag2['id']}").status_code
        == 200
    )

    # Child forbidden mutations: PATCH shared fields -> 422, DELETE/restore -> 409, split child -> 422
    prev_head = _head_commit_id(client)
    for bad_child_patch in (
        {"account_id": acct2["id"]},
        {"currency": "EUR"},
        {"date": "2026-04-06"},
        {"amount_cents": -5000},
        {"status": "reconciled"},
    ):
        resp = client.patch(f"/api/transactions/{c1['id']}", json=bad_child_patch)
        assert resp.status_code == 422, (
            f"Expected 422 for child PATCH {bad_child_patch!r}"
        )
    assert client.delete(f"/api/transactions/{c1['id']}").status_code == 409
    assert client.post(f"/api/transactions/{c1['id']}/restore").status_code == 409
    assert (
        client.put(
            f"/api/transactions/{c1['id']}/splits",
            json={"splits": [{"amount_cents": -3000}, {"amount_cents": -3000}]},
        ).status_code
        == 422
    )
    assert _head_commit_id(client) == prev_head

    # Parent PATCH of account_id, currency, date, status propagates atomically in 1 commit!
    prev_head = _head_commit_id(client)
    prop_resp = client.patch(
        f"/api/transactions/{tx['id']}",
        json={
            "account_id": acct2["id"],
            "currency": "EUR",
            "date": "2026-04-20",
            "status": "reconciled",
            "reason": "Propagate shared parent fields",
        },
    )
    assert prop_resp.status_code == 200, prop_resp.text
    prop = prop_resp.json()
    _assert_transaction_shape(prop)
    assert prop["account_id"] == acct2["id"]
    assert prop["currency"] == "EUR"
    assert prop["date"] == "2026-04-20"
    assert prop["status"] == "reconciled"
    for child in prop["splits"]:
        assert child["account_id"] == acct2["id"]
        assert child["currency"] == "EUR"
        assert child["date"] == "2026-04-20"
        assert child["status"] == "reconciled"
    _assert_new_commit(
        client, prev_head, expected_reason="Propagate shared parent fields"
    )

    # Parent forbidden PATCH fields -> 422, zero commits
    prev_head = _head_commit_id(client)
    for bad_parent_patch in (
        {"amount_cents": -12000},
        {"category_id": cat1["id"]},
        {"is_transfer": True},
        {"tag_ids": [tag1["id"]]},
    ):
        resp = client.patch(f"/api/transactions/{tx['id']}", json=bad_parent_patch)
        assert resp.status_code == 422, (
            f"Expected 422 for parent PATCH {bad_parent_patch!r}"
        )
    assert _head_commit_id(client) == prev_head

    # Pair child c2 (-4000 EUR in acct2) with +4000 EUR in acct3 -> parent propagation guard -> 409!
    cp_eur = _create_tx(
        client,
        acct3["id"],
        tx_date="2026-04-20",
        amount_cents=4000,
        currency="EUR",
        is_transfer=True,
    )
    assert (
        client.post(
            f"/api/transactions/{c2['id']}/transfer-link",
            json={"counterpart_transaction_id": cp_eur["id"]},
        ).status_code
        == 200
    )

    prev_head = _head_commit_id(client)
    # Moving parent into acct3 would put paired child in same account as its counterpart -> 409!
    assert (
        client.patch(
            f"/api/transactions/{tx['id']}", json={"account_id": acct3["id"]}
        ).status_code
        == 409
    )
    # Changing parent currency would mutate paired child's currency -> 409!
    assert (
        client.patch(
            f"/api/transactions/{tx['id']}", json={"currency": "USD"}
        ).status_code
        == 409
    )
    assert _head_commit_id(client) == prev_head


def test_resplit_in_place_same_second_delete_restore_and_unsplit(
    client: httpx.Client,
) -> None:
    acct1 = _create_account(client, name=_next_name("ResplitAcct1"))
    acct2 = _create_account(client, name=_next_name("ResplitAcct2"))
    grp = _create_group(client)
    cat1 = _create_category(client, grp["id"])
    cat2 = _create_category(client, grp["id"])
    tag1 = _create_tag(client)

    parent = _create_tx(client, acct1["id"], amount_cents=-10000, payee="ParentPayee")
    other_tx = _create_tx(client, acct1["id"], amount_cents=-1000)

    sp1 = client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {
                    "amount_cents": -6000,
                    "category_id": cat1["id"],
                    "payee": "KeepChildPayee",
                    "reviewed": True,
                },
                {"amount_cents": -4000, "is_transfer": True},
            ]
        },
    ).json()
    c1, c2 = sp1["splits"]

    # Pair c2 to counterpart in acct2
    cp = _create_tx(client, acct2["id"], amount_cents=4000, is_transfer=True)
    assert (
        client.post(
            f"/api/transactions/{c2['id']}/transfer-link",
            json={"counterpart_transaction_id": cp["id"]},
        ).status_code
        == 200
    )

    # Duplicate child id -> 422; archived category/tag on new split line -> 409
    cat_arch_split = _create_category(client, grp["id"])
    tag_arch_split = _create_tag(client)
    assert (
        client.patch(
            f"/api/categories/{cat_arch_split['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/tags/{tag_arch_split['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    prev_head = _head_commit_id(client)
    assert (
        client.put(
            f"/api/transactions/{parent['id']}/splits",
            json={
                "splits": [
                    {"id": c1["id"], "amount_cents": -5000},
                    {"id": c1["id"], "amount_cents": -5000},
                ]
            },
        ).status_code
        == 422
    )
    assert (
        client.put(
            f"/api/transactions/{parent['id']}/splits",
            json={
                "splits": [
                    {"amount_cents": -6000, "category_id": cat_arch_split["id"]},
                    {"amount_cents": -4000},
                ]
            },
        ).status_code
        == 409
    )
    assert (
        client.put(
            f"/api/transactions/{parent['id']}/splits",
            json={
                "splits": [
                    {"amount_cents": -6000, "tag_ids": [tag_arch_split["id"]]},
                    {"amount_cents": -4000},
                ]
            },
        ).status_code
        == 409
    )
    # Re-split guards: unknown/foreign child id -> 404; paired child amount or is_transfer=False -> 409
    prev_head = _head_commit_id(client)
    assert (
        client.put(
            f"/api/transactions/{parent['id']}/splits",
            json={
                "splits": [
                    {"id": 99999999, "amount_cents": -6000},
                    {"amount_cents": -4000},
                ]
            },
        ).status_code
        == 404
    )
    assert (
        client.put(
            f"/api/transactions/{parent['id']}/splits",
            json={
                "splits": [
                    {"id": other_tx["id"], "amount_cents": -6000},
                    {"amount_cents": -4000},
                ]
            },
        ).status_code
        == 404
    )
    # Changing amount on transfer-paired child c2 -> 409
    assert (
        client.put(
            f"/api/transactions/{parent['id']}/splits",
            json={
                "splits": [
                    {"id": c1["id"], "amount_cents": -5500},
                    {"id": c2["id"], "amount_cents": -4500, "is_transfer": True},
                ]
            },
        ).status_code
        == 409
    )
    # Setting is_transfer=False on transfer-paired child c2 -> 409
    assert (
        client.put(
            f"/api/transactions/{parent['id']}/splits",
            json={
                "splits": [
                    {"id": c1["id"], "amount_cents": -6000},
                    {"id": c2["id"], "amount_cents": -4000, "is_transfer": False},
                ]
            },
        ).status_code
        == 409
    )
    assert _head_commit_id(client) == prev_head

    # Valid re-split: update c1 in place (omitting payee/reviewed preserves existing!),
    # omit c2 (soft-deletes c2 AND unlinks cp!), add new child c3.
    prev_head = _head_commit_id(client)
    resplit = client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {"id": c1["id"], "amount_cents": -7000, "category_id": cat2["id"]},
                {
                    "amount_cents": -3000,
                    "category_id": cat1["id"],
                    "note": "Child 3 note",
                    "tag_ids": [tag1["id"]],
                },
            ],
            "reason": "Adjust split and drop transfer leg",
        },
    )
    assert resplit.status_code == 200, resplit.text
    sp2 = resplit.json()
    _assert_transaction_shape(sp2)
    _assert_new_commit(
        client, prev_head, expected_reason="Adjust split and drop transfer leg"
    )

    assert len(sp2["splits"]) == 2
    updated_c1 = sp2["splits"][0]
    new_c3 = sp2["splits"][1]
    assert updated_c1["id"] == c1["id"]
    assert updated_c1["amount_cents"] == -7000
    assert updated_c1["category_id"] == cat2["id"]
    assert updated_c1["payee"] == "KeepChildPayee"
    assert updated_c1["reviewed"] is True
    assert new_c3["id"] not in {c1["id"], c2["id"]}
    assert new_c3["note"] == "Child 3 note"
    assert [t["id"] for t in new_c3["tags"]] == [tag1["id"]]

    # Exact idempotent no-op re-split across second boundary -> 200, 0 commits, updated_at unchanged!
    time.sleep(1.1)
    prev_head = _head_commit_id(client)
    noop_resplit = client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {
                    "id": updated_c1["id"],
                    "amount_cents": updated_c1["amount_cents"],
                    "category_id": updated_c1["category_id"],
                    "payee": updated_c1["payee"],
                    "note": updated_c1["note"],
                    "reviewed": updated_c1["reviewed"],
                    "is_transfer": updated_c1["is_transfer"],
                    "tag_ids": [t["id"] for t in updated_c1["tags"]],
                },
                {
                    "id": new_c3["id"],
                    "amount_cents": new_c3["amount_cents"],
                    "category_id": new_c3["category_id"],
                    "payee": new_c3["payee"],
                    "note": new_c3["note"],
                    "reviewed": new_c3["reviewed"],
                    "is_transfer": new_c3["is_transfer"],
                    "tag_ids": [t["id"] for t in new_c3["tags"]],
                },
            ],
            "reason": "Idempotent no-op resplit",
        },
    )
    assert noop_resplit.status_code == 200, noop_resplit.text
    noop_sp = noop_resplit.json()
    _assert_transaction_shape(noop_sp)
    assert _head_commit_id(client) == prev_head
    assert noop_sp["updated_at"] == sp2["updated_at"]
    assert [c["updated_at"] for c in noop_sp["splits"]] == [
        c["updated_at"] for c in sp2["splits"]
    ]

    c2_after = client.get(f"/api/transactions/{c2['id']}").json()
    assert c2_after["deleted_at"] is not None
    assert c2_after["transfer_transaction_id"] is None

    cp_after = client.get(f"/api/transactions/{cp['id']}").json()
    assert cp_after["deleted_at"] is None
    assert cp_after["transfer_transaction_id"] is None
    assert cp_after["is_transfer"] is True

    # Same-second edge case: re-split -> immediate soft-delete -> immediate restore
    # MUST restore ONLY children active at delete time, NEVER previously superseded children!
    fast_parent = _create_tx(client, acct1["id"], amount_cents=-10000)
    gen1 = client.put(
        f"/api/transactions/{fast_parent['id']}/splits",
        json={"splits": [{"amount_cents": -6000}, {"amount_cents": -4000}]},
    ).json()
    old_ids = {c["id"] for c in gen1["splits"]}

    gen2 = client.put(
        f"/api/transactions/{fast_parent['id']}/splits",
        json={"splits": [{"amount_cents": -7500}, {"amount_cents": -2500}]},
    ).json()
    current_ids = {c["id"] for c in gen2["splits"]}
    assert old_ids.isdisjoint(current_ids)

    assert client.delete(f"/api/transactions/{fast_parent['id']}").status_code == 204
    # Unsplit on soft-deleted split parent -> 409, zero commits
    prev_head = _head_commit_id(client)
    assert (
        client.post(f"/api/transactions/{fast_parent['id']}/unsplit").status_code == 409
    )
    assert _head_commit_id(client) == prev_head

    restored_fast = client.post(f"/api/transactions/{fast_parent['id']}/restore")
    assert restored_fast.status_code == 200, restored_fast.text
    rf = restored_fast.json()
    _assert_transaction_shape(rf)
    assert rf["deleted_at"] is None
    assert {c["id"] for c in rf["splits"]} == current_ids
    assert sum(c["amount_cents"] for c in rf["splits"]) == -10000
    for old_id in old_ids:
        assert (
            client.get(f"/api/transactions/{old_id}").json()["deleted_at"] is not None
        )

    # Soft-deleting a split parent with a transfer-paired child unlinks the child's counterpart!
    del_split_parent = _create_tx(client, acct1["id"], amount_cents=-8000)
    del_sp = client.put(
        f"/api/transactions/{del_split_parent['id']}/splits",
        json={
            "splits": [
                {"amount_cents": -5000, "category_id": cat1["id"]},
                {"amount_cents": -3000, "is_transfer": True},
            ]
        },
    ).json()
    del_sp_leg = del_sp["splits"][1]
    del_sp_cp = _create_tx(client, acct2["id"], amount_cents=3000, is_transfer=True)
    assert (
        client.post(
            f"/api/transactions/{del_sp_leg['id']}/transfer-link",
            json={"counterpart_transaction_id": del_sp_cp["id"]},
        ).status_code
        == 200
    )
    assert (
        client.delete(f"/api/transactions/{del_split_parent['id']}").status_code == 204
    )
    del_sp_cp_after = client.get(f"/api/transactions/{del_sp_cp['id']}").json()
    assert del_sp_cp_after["deleted_at"] is None
    assert del_sp_cp_after["transfer_transaction_id"] is None
    assert del_sp_cp_after["is_transfer"] is True

    # Unsplit: pair one child first so we verify unsplit unlinks child transfers too!
    cp2 = _create_tx(client, acct2["id"], amount_cents=3000, is_transfer=True)
    assert (
        client.patch(
            f"/api/transactions/{new_c3['id']}", json={"is_transfer": True}
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/transactions/{new_c3['id']}/transfer-link",
            json={"counterpart_transaction_id": cp2["id"]},
        ).status_code
        == 200
    )

    prev_head = _head_commit_id(client)
    unsplit_resp = client.post(
        f"/api/transactions/{parent['id']}/unsplit",
        json={
            "category_id": cat1["id"],
            "note": "Recombined transaction",
            "tag_ids": [tag1["id"]],
            "reason": "Unsplit parent",
        },
    )
    assert unsplit_resp.status_code == 200, unsplit_resp.text
    unspl = unsplit_resp.json()
    _assert_transaction_shape(unspl)
    assert unspl["is_split_parent"] is False
    assert unspl["splits"] == []
    assert unspl["category_id"] == cat1["id"]
    assert unspl["note"] == "Recombined transaction"
    assert [t["id"] for t in unspl["tags"]] == [tag1["id"]]
    _assert_new_commit(client, prev_head, expected_reason="Unsplit parent")

    assert client.get(f"/api/transactions/{c1['id']}").json()["deleted_at"] is not None
    assert (
        client.get(f"/api/transactions/{new_c3['id']}").json()["deleted_at"] is not None
    )
    cp2_after = client.get(f"/api/transactions/{cp2['id']}").json()
    assert cp2_after["transfer_transaction_id"] is None
    assert cp2_after["is_transfer"] is True

    # Unsplit on non-split tx -> 422, 0 commits
    prev_head = _head_commit_id(client)
    assert client.post(f"/api/transactions/{parent['id']}/unsplit").status_code == 422
    assert (
        client.post(f"/api/transactions/{other_tx['id']}/unsplit", json={}).status_code
        == 422
    )
    assert _head_commit_id(client) == prev_head

    # Unsplit with omitted/empty body also works on fast_parent
    unsplit_empty = client.post(f"/api/transactions/{fast_parent['id']}/unsplit")
    assert unsplit_empty.status_code == 200
    assert unsplit_empty.json()["is_split_parent"] is False


# ---------------------------------------------------------------------------
# 8. Unlinked & Paired Transfers
# ---------------------------------------------------------------------------


def test_unlinked_and_upfront_paired_transfers(client: httpx.Client) -> None:
    acct_a = _create_account(client, name=_next_name("XferChecking"))
    acct_b = _create_account(client, name=_next_name("XferSavings"))
    acct_eur = _create_account(client, name=_next_name("XferEUR"))
    acct_archived = _create_account(client, name=_next_name("XferArch"))
    assert (
        client.patch(
            f"/api/accounts/{acct_archived['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )

    grp = _create_group(client)
    cat = _create_category(client, grp["id"])
    tag = _create_tag(client)

    # Unlinked transfer on create
    unlinked = _create_tx(client, acct_a["id"], amount_cents=-7500, is_transfer=True)
    assert unlinked["is_transfer"] is True
    assert unlinked["transfer_transaction_id"] is None
    assert unlinked["category_id"] is None

    # Categorized tx PATCH is_transfer=True clears category_id
    cat_tx = _create_tx(client, acct_a["id"], amount_cents=-5000, category_id=cat["id"])
    to_xfer = client.patch(
        f"/api/transactions/{cat_tx['id']}", json={"is_transfer": True}
    )
    assert to_xfer.status_code == 200
    assert to_xfer.json()["is_transfer"] is True
    assert to_xfer.json()["category_id"] is None
    assert to_xfer.json()["category"] is None

    # PATCH with is_transfer=True AND non-null category_id -> 422
    prev_head = _head_commit_id(client)
    assert (
        client.patch(
            f"/api/transactions/{cat_tx['id']}",
            json={"is_transfer": True, "category_id": cat["id"]},
        ).status_code
        == 422
    )
    assert _head_commit_id(client) == prev_head

    # Same-currency upfront paired transfer in 1 atomic commit
    prev_head = _head_commit_id(client)
    upfront_resp = client.post(
        "/api/transactions",
        json={
            "account_id": acct_a["id"],
            "transfer_account_id": acct_b["id"],
            "date": "2026-04-10",
            "amount_cents": -50000,
            "currency": "USD",
            "payee": "Monthly Savings",
            "note": "Reserve transfer",
            "status": "reconciled",
            "reviewed": True,
            "tag_ids": [tag["id"]],
            "reason": "Upfront paired transfer",
        },
    )
    assert upfront_resp.status_code == 201, upfront_resp.text
    primary = upfront_resp.json()
    _assert_transaction_shape(primary)
    _assert_new_commit(client, prev_head, expected_reason="Upfront paired transfer")

    assert primary["is_transfer"] is True
    assert primary["amount_cents"] == -50000
    assert primary["currency"] == "USD"
    assert [t["id"] for t in primary["tags"]] == [tag["id"]]
    cp_id = primary["transfer_transaction_id"]
    assert cp_id is not None
    assert primary["transfer_counterpart"] == {
        "transaction_id": cp_id,
        "account_id": acct_b["id"],
        "account_name": acct_b["name"],
        "amount_cents": 50000,
        "currency": "USD",
        "date": "2026-04-10",
    }

    counterpart = client.get(f"/api/transactions/{cp_id}").json()
    _assert_transaction_shape(counterpart)
    assert counterpart["account_id"] == acct_b["id"]
    assert counterpart["amount_cents"] == 50000
    assert counterpart["currency"] == "USD"
    assert counterpart["date"] == "2026-04-10"
    assert counterpart["payee"] == "Monthly Savings"
    assert counterpart["note"] == "Reserve transfer"
    assert counterpart["status"] == "reconciled"
    assert counterpart["reviewed"] is True
    assert counterpart["is_transfer"] is True
    assert counterpart["transfer_transaction_id"] == primary["id"]
    assert counterpart["tags"] == []

    # Cross-currency upfront paired transfer in 1 atomic commit
    prev_head = _head_commit_id(client)
    fx_resp = client.post(
        "/api/transactions",
        json={
            "account_id": acct_a["id"],
            "transfer_account_id": acct_eur["id"],
            "date": "2026-04-11",
            "amount_cents": -100000,
            "currency": "USD",
            "counterpart_amount_cents": 92000,
            "counterpart_currency": "  eur  ",
            "reason": "USD to EUR wire",
        },
    )
    assert fx_resp.status_code == 201, fx_resp.text
    fx_primary = fx_resp.json()
    _assert_transaction_shape(fx_primary)
    _assert_new_commit(client, prev_head, expected_reason="USD to EUR wire")
    assert fx_primary["transfer_counterpart"]["amount_cents"] == 92000
    assert fx_primary["transfer_counterpart"]["currency"] == "EUR"
    fx_cp = client.get(
        f"/api/transactions/{fx_primary['transfer_transaction_id']}"
    ).json()
    assert fx_cp["amount_cents"] == 92000
    assert fx_cp["currency"] == "EUR"
    assert fx_cp["transfer_transaction_id"] == fx_primary["id"]

    # Upfront paired transfer errors -> ZERO ledger commits
    prev_head = _head_commit_id(client)
    bad_upfront_422: list[dict[str, Any]] = [
        # Same account
        {
            "account_id": acct_a["id"],
            "transfer_account_id": acct_a["id"],
            "date": "2026-04-12",
            "amount_cents": -1000,
        },
        # Zero amount
        {
            "account_id": acct_a["id"],
            "transfer_account_id": acct_b["id"],
            "date": "2026-04-12",
            "amount_cents": 0,
        },
        # Same-currency MIN_INT64 where negated counterpart_amount_cents overflows int64 max
        {
            "account_id": acct_a["id"],
            "transfer_account_id": acct_b["id"],
            "date": "2026-04-12",
            "amount_cents": INT64_MIN,
        },
        # Explicit is_transfer=False
        {
            "account_id": acct_a["id"],
            "transfer_account_id": acct_b["id"],
            "date": "2026-04-12",
            "amount_cents": -1000,
            "is_transfer": False,
        },
        # Cross-currency missing counterpart_amount_cents
        {
            "account_id": acct_a["id"],
            "transfer_account_id": acct_eur["id"],
            "date": "2026-04-12",
            "amount_cents": -1000,
            "currency": "USD",
            "counterpart_currency": "EUR",
        },
        # Same currency wrong magnitude
        {
            "account_id": acct_a["id"],
            "transfer_account_id": acct_b["id"],
            "date": "2026-04-12",
            "amount_cents": -1000,
            "currency": "USD",
            "counterpart_amount_cents": 999,
            "counterpart_currency": "USD",
        },
        # Same sign on cross-currency
        {
            "account_id": acct_a["id"],
            "transfer_account_id": acct_eur["id"],
            "date": "2026-04-12",
            "amount_cents": -1000,
            "currency": "USD",
            "counterpart_amount_cents": -900,
            "counterpart_currency": "EUR",
        },
        # Non-null category_id
        {
            "account_id": acct_a["id"],
            "transfer_account_id": acct_b["id"],
            "date": "2026-04-12",
            "amount_cents": -1000,
            "category_id": cat["id"],
        },
    ]
    for payload in bad_upfront_422:
        resp = client.post("/api/transactions", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for {payload!r}, got {resp.status_code}"
        )

    # Archived target account -> 409
    assert (
        client.post(
            "/api/transactions",
            json={
                "account_id": acct_a["id"],
                "transfer_account_id": acct_archived["id"],
                "date": "2026-04-12",
                "amount_cents": -1000,
            },
        ).status_code
        == 409
    )
    # Unknown target account -> 404
    assert (
        client.post(
            "/api/transactions",
            json={
                "account_id": acct_a["id"],
                "transfer_account_id": 99999999,
                "date": "2026-04-12",
                "amount_cents": -1000,
            },
        ).status_code
        == 404
    )
    assert _head_commit_id(client) == prev_head


def test_late_transfer_linking_unlinking_soft_delete_and_patch_guards(
    client: httpx.Client,
) -> None:
    acct1 = _create_account(client, name=_next_name("LateXfer1"))
    acct2 = _create_account(client, name=_next_name("LateXfer2"))
    acct3 = _create_account(client, name=_next_name("LateXfer3"))
    grp = _create_group(client)
    cat = _create_category(client, grp["id"])

    # Tuesday unlinked transfer + Thursday counterpart -> late pair
    tue = _create_tx(
        client, acct1["id"], tx_date="2026-04-07", amount_cents=-25000, is_transfer=True
    )
    thu = _create_tx(
        client, acct2["id"], tx_date="2026-04-09", amount_cents=25000, is_transfer=True
    )

    prev_head = _head_commit_id(client)
    link_resp = client.post(
        f"/api/transactions/{tue['id']}/transfer-link",
        json={"counterpart_transaction_id": thu["id"], "reason": "Late pair ACH"},
    )
    assert link_resp.status_code == 200, link_resp.text
    linked_tue = link_resp.json()
    _assert_transaction_shape(linked_tue)
    assert linked_tue["transfer_transaction_id"] == thu["id"]
    assert linked_tue["transfer_counterpart"]["date"] == "2026-04-09"
    _assert_new_commit(client, prev_head, expected_reason="Late pair ACH")

    linked_thu = client.get(f"/api/transactions/{thu['id']}").json()
    assert linked_thu["transfer_transaction_id"] == tue["id"]
    assert linked_thu["transfer_counterpart"]["date"] == "2026-04-07"

    # Idempotent re-link of the same pair -> 200, 0 commits
    prev_head = _head_commit_id(client)
    relink = client.post(
        f"/api/transactions/{tue['id']}/transfer-link",
        json={"counterpart_transaction_id": thu["id"]},
    )
    assert relink.status_code == 200
    assert _head_commit_id(client) == prev_head

    # Pairing two categorized regular transactions clears BOTH categories atomically in 1 commit
    reg_a = _create_tx(client, acct1["id"], amount_cents=-15000, category_id=cat["id"])
    reg_b = _create_tx(client, acct2["id"], amount_cents=15000, category_id=cat["id"])
    prev_head = _head_commit_id(client)
    pair_reg = client.post(
        f"/api/transactions/{reg_a['id']}/transfer-link",
        json={
            "counterpart_transaction_id": reg_b["id"],
            "reason": "Convert pair to transfer",
        },
    )
    assert pair_reg.status_code == 200
    assert pair_reg.json()["is_transfer"] is True
    assert pair_reg.json()["category_id"] is None
    assert pair_reg.json()["transfer_transaction_id"] == reg_b["id"]
    _assert_new_commit(client, prev_head, expected_reason="Convert pair to transfer")
    reg_b_after = client.get(f"/api/transactions/{reg_b['id']}").json()
    assert reg_b_after["is_transfer"] is True
    assert reg_b_after["category_id"] is None
    assert reg_b_after["transfer_transaction_id"] == reg_a["id"]

    # Cross-currency late pairing
    fx_a = _create_tx(client, acct1["id"], amount_cents=-10000, currency="USD")
    fx_b = _create_tx(client, acct2["id"], amount_cents=9150, currency="EUR")
    assert (
        client.post(
            f"/api/transactions/{fx_a['id']}/transfer-link",
            json={"counterpart_transaction_id": fx_b["id"]},
        ).status_code
        == 200
    )

    # Paired transfer PATCH guards -> 409, zero commits
    prev_head = _head_commit_id(client)
    for bad_paired_patch in (
        {"is_transfer": False},
        {"amount_cents": -26000},
        {"currency": "EUR"},
        {"account_id": acct2["id"]},
    ):
        resp = client.patch(f"/api/transactions/{tue['id']}", json=bad_paired_patch)
        assert resp.status_code == 409, (
            f"Expected 409 for {bad_paired_patch!r}, got {resp.status_code}"
        )
    assert _head_commit_id(client) == prev_head

    # Moving paired transfer to a THIRD active account succeeds
    move_third = client.patch(
        f"/api/transactions/{tue['id']}",
        json={"account_id": acct3["id"], "note": "Reassigned to acct3"},
    )
    assert move_third.status_code == 200
    assert move_third.json()["account_id"] == acct3["id"]
    assert (
        client.get(f"/api/transactions/{thu['id']}").json()["transfer_counterpart"][
            "account_id"
        ]
        == acct3["id"]
    )

    # Error cases on transfer-link -> ZERO commits
    same_acct_pos = _create_tx(client, acct1["id"], amount_cents=25000)
    same_acct_neg = _create_tx(client, acct1["id"], amount_cents=-25000)
    same_sign_neg = _create_tx(client, acct2["id"], amount_cents=-25000)
    wrong_mag = _create_tx(client, acct2["id"], amount_cents=24999)
    zero_tx = _create_tx(client, acct2["id"], amount_cents=0)
    split_parent = _create_tx(client, acct1["id"], amount_cents=-2000)
    assert (
        client.put(
            f"/api/transactions/{split_parent['id']}/splits",
            json={"splits": [{"amount_cents": -1000}, {"amount_cents": -1000}]},
        ).status_code
        == 200
    )
    split_match = _create_tx(client, acct2["id"], amount_cents=2000)
    deleted_tx = _create_tx(client, acct2["id"], amount_cents=25000)
    assert client.delete(f"/api/transactions/{deleted_tx['id']}").status_code == 204
    third_free = _create_tx(client, acct1["id"], amount_cents=-25000)

    acct_arch = _create_account(client, name=_next_name("ArchLinkAcct"))
    tx_in_arch = _create_tx(client, acct_arch["id"], amount_cents=25000)
    assert (
        client.patch(
            f"/api/accounts/{acct_arch['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )

    prev_head = _head_commit_id(client)
    # Self -> 422
    assert (
        client.post(
            f"/api/transactions/{same_acct_neg['id']}/transfer-link",
            json={"counterpart_transaction_id": same_acct_neg["id"]},
        ).status_code
        == 422
    )
    # Same account -> 422
    assert (
        client.post(
            f"/api/transactions/{same_acct_neg['id']}/transfer-link",
            json={"counterpart_transaction_id": same_acct_pos["id"]},
        ).status_code
        == 422
    )
    # Split parent -> 422
    assert (
        client.post(
            f"/api/transactions/{split_parent['id']}/transfer-link",
            json={"counterpart_transaction_id": split_match["id"]},
        ).status_code
        == 422
    )
    # Same sign -> 422
    assert (
        client.post(
            f"/api/transactions/{same_acct_neg['id']}/transfer-link",
            json={"counterpart_transaction_id": same_sign_neg["id"]},
        ).status_code
        == 422
    )
    # Same currency wrong magnitude -> 422
    assert (
        client.post(
            f"/api/transactions/{same_acct_neg['id']}/transfer-link",
            json={"counterpart_transaction_id": wrong_mag["id"]},
        ).status_code
        == 422
    )
    # Zero amount -> 422
    assert (
        client.post(
            f"/api/transactions/{same_acct_neg['id']}/transfer-link",
            json={"counterpart_transaction_id": zero_tx["id"]},
        ).status_code
        == 422
    )
    # Already paired to another -> 409
    assert (
        client.post(
            f"/api/transactions/{third_free['id']}/transfer-link",
            json={"counterpart_transaction_id": thu["id"]},
        ).status_code
        == 409
    )
    # Soft-deleted side -> 409
    assert (
        client.post(
            f"/api/transactions/{same_acct_neg['id']}/transfer-link",
            json={"counterpart_transaction_id": deleted_tx["id"]},
        ).status_code
        == 409
    )
    # Archived account side -> 409
    assert (
        client.post(
            f"/api/transactions/{same_acct_neg['id']}/transfer-link",
            json={"counterpart_transaction_id": tx_in_arch["id"]},
        ).status_code
        == 409
    )
    # Unknown tx / counterpart -> 404
    assert (
        client.post(
            "/api/transactions/99999999/transfer-link",
            json={"counterpart_transaction_id": same_acct_pos["id"]},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/transactions/{same_acct_neg['id']}/transfer-link",
            json={"counterpart_transaction_id": 99999999},
        ).status_code
        == 404
    )
    assert _head_commit_id(client) == prev_head

    # Unlink via DELETE /transfer-link clears both transfer_transaction_id, leaves both is_transfer=True
    prev_head = _head_commit_id(client)
    unlink_resp = client.delete(
        f"/api/transactions/{tue['id']}/transfer-link",
        params={"reason": "Unpair transfer"},
    )
    assert unlink_resp.status_code == 200
    unlinked_tue = unlink_resp.json()
    _assert_transaction_shape(unlinked_tue)
    assert unlinked_tue["transfer_transaction_id"] is None
    assert unlinked_tue["transfer_counterpart"] is None
    assert unlinked_tue["is_transfer"] is True
    _assert_new_commit(client, prev_head, expected_reason="Unpair transfer")

    unlinked_thu = client.get(f"/api/transactions/{thu['id']}").json()
    assert unlinked_thu["transfer_transaction_id"] is None
    assert unlinked_thu["transfer_counterpart"] is None
    assert unlinked_thu["is_transfer"] is True

    # Idempotent unlink when already unlinked -> 200, 0 commits
    prev_head = _head_commit_id(client)
    assert (
        client.delete(f"/api/transactions/{tue['id']}/transfer-link").status_code == 200
    )
    assert _head_commit_id(client) == prev_head

    # Unlink guard when counterpart account is archived -> 409, 0 commits
    acct_will_arch = _create_account(client, name=_next_name("UnlinkArch"))
    pair_active = _create_tx(
        client,
        acct1["id"],
        amount_cents=-5000,
        transfer_account_id=acct_will_arch["id"],
    )
    assert (
        client.patch(
            f"/api/accounts/{acct_will_arch['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    prev_head = _head_commit_id(client)
    assert (
        client.delete(
            f"/api/transactions/{pair_active['id']}/transfer-link"
        ).status_code
        == 409
    )
    assert _head_commit_id(client) == prev_head

    # Soft-deleting one side of a paired transfer unlinks counterpart, leaving surviving side is_transfer=True
    prev_head = _head_commit_id(client)
    del_side = client.delete(
        f"/api/transactions/{reg_a['id']}",
        params={"reason": "Delete one transfer side"},
    )
    assert del_side.status_code == 204
    _assert_new_commit(client, prev_head, expected_reason="Delete one transfer side")

    reg_a_del = client.get(f"/api/transactions/{reg_a['id']}").json()
    assert reg_a_del["deleted_at"] is not None
    assert reg_a_del["transfer_transaction_id"] is None
    reg_b_surv = client.get(f"/api/transactions/{reg_b['id']}").json()
    assert reg_b_surv["deleted_at"] is None
    assert reg_b_surv["transfer_transaction_id"] is None
    assert reg_b_surv["transfer_counterpart"] is None
    assert reg_b_surv["is_transfer"] is True


# ---------------------------------------------------------------------------
# 9. Listing, Filtering, Sorting, Pagination & Per-Currency Totals
# ---------------------------------------------------------------------------


def test_listing_views_and_per_currency_totals_zero_double_counting(
    listing_env: dict[str, Any],
) -> None:
    c: httpx.Client = listing_env["client"]
    txs = listing_env["txs"]

    # Default view is "leaf": 13 active leaf rows (10 standalone + 3 split children), 0 split parents, 0 deleted
    leaf_resp = c.get("/api/transactions")
    assert leaf_resp.status_code == 200
    leaf = leaf_resp.json()
    _assert_transaction_list_shape(leaf)
    assert leaf["limit"] == 50
    assert leaf["offset"] == 0
    assert leaf["total_count"] == 13
    assert len(leaf["items"]) == 13
    leaf_ids = {item["id"] for item in leaf["items"]}
    assert txs["split_parent"]["id"] not in leaf_ids
    assert txs["deleted"]["id"] not in leaf_ids
    assert {
        txs["child_groc"]["id"],
        txs["child_reimb"]["id"],
        txs["child_xfer"]["id"],
    }.issubset(leaf_ids)

    expected_full_totals = {
        "USD": {
            "net_cents": 467000,
            "inflow_cents": 500000,
            "outflow_cents": -33000,
            "excluded_net_cents": -51000,
        },
        "EUR": {
            "net_cents": -6500,
            "inflow_cents": 2000,
            "outflow_cents": -8500,
            "excluded_net_cents": 0,
        },
    }
    assert leaf["totals_by_currency"] == expected_full_totals

    # view="top_level": 11 active top-level rows (10 standalone + 1 split parent with 3 embedded splits)
    top_resp = c.get("/api/transactions", params={"view": "top_level"})
    assert top_resp.status_code == 200
    top = top_resp.json()
    _assert_transaction_list_shape(top)
    assert top["total_count"] == 11
    assert len(top["items"]) == 11
    top_ids = {item["id"] for item in top["items"]}
    assert txs["split_parent"]["id"] in top_ids
    assert txs["child_groc"]["id"] not in top_ids
    assert txs["deleted"]["id"] not in top_ids

    parent_row = next(i for i in top["items"] if i["id"] == txs["split_parent"]["id"])
    assert [s["id"] for s in parent_row["splits"]] == [
        txs["child_groc"]["id"],
        txs["child_reimb"]["id"],
        txs["child_xfer"]["id"],
    ]
    # Identical multi-currency totals in top_level (no double counting!)
    assert top["totals_by_currency"] == expected_full_totals

    # include_excluded=false in leaf view removes excluded categories & transfers from items, count, and excluded_net_cents==0
    leaf_no_excl = c.get(
        "/api/transactions", params={"view": "leaf", "include_excluded": "false"}
    ).json()
    _assert_transaction_list_shape(leaf_no_excl)
    expected_non_excl_ids = {
        txs["groceries"]["id"],
        txs["dining_pending"]["id"],
        txs["salary"]["id"],
        txs["uncat"]["id"],
        txs["eur_expense"]["id"],
        txs["eur_refund"]["id"],
        txs["child_groc"]["id"],
    }
    assert {i["id"] for i in leaf_no_excl["items"]} == expected_non_excl_ids
    assert leaf_no_excl["total_count"] == 7
    assert leaf_no_excl["totals_by_currency"] == {
        "USD": {
            "net_cents": 467000,
            "inflow_cents": 500000,
            "outflow_cents": -33000,
            "excluded_net_cents": 0,
        },
        "EUR": {
            "net_cents": -6500,
            "inflow_cents": 2000,
            "outflow_cents": -8500,
            "excluded_net_cents": 0,
        },
    }

    # include_excluded=false in top_level keeps split parent (has non-excluded child) & sets excluded_net_cents==0
    top_no_excl = c.get(
        "/api/transactions", params={"view": "top_level", "include_excluded": "false"}
    ).json()
    _assert_transaction_list_shape(top_no_excl)
    assert txs["split_parent"]["id"] in {i["id"] for i in top_no_excl["items"]}
    assert txs["excluded_cat"]["id"] not in {i["id"] for i in top_no_excl["items"]}
    assert txs["unlinked_xfer"]["id"] not in {i["id"] for i in top_no_excl["items"]}
    assert top_no_excl["totals_by_currency"] == leaf_no_excl["totals_by_currency"]


def test_listing_all_filters_and_query_validation(listing_env: dict[str, Any]) -> None:
    c: httpx.Client = listing_env["client"]
    accts = listing_env["accounts"]
    groups = listing_env["groups"]
    cats = listing_env["categories"]
    tags = listing_env["tags"]
    txs = listing_env["txs"]

    def _ids(params: dict[str, Any] | list[tuple[str, Any]]) -> set[int]:
        resp = c.get("/api/transactions", params=params)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        _assert_transaction_list_shape(data)
        return {item["id"] for item in data["items"]}

    # account_id
    assert _ids({"account_id": accts["savings"]["id"]}) == {txs["paired_in"]["id"]}
    assert _ids({"account_id": accts["eur"]["id"]}) == {
        txs["eur_expense"]["id"],
        txs["eur_refund"]["id"],
    }

    # category_id (leaf & top_level)
    assert _ids({"category_id": cats["groceries"]["id"]}) == {
        txs["groceries"]["id"],
        txs["child_groc"]["id"],
    }
    assert _ids({"view": "top_level", "category_id": cats["groceries"]["id"]}) == {
        txs["groceries"]["id"],
        txs["split_parent"]["id"],
    }

    # category_group_id
    assert _ids({"category_group_id": groups["income"]["id"]}) == {txs["salary"]["id"]}
    assert _ids({"category_group_id": groups["living"]["id"]}) == {
        txs["groceries"]["id"],
        txs["dining_pending"]["id"],
        txs["excluded_cat"]["id"],
        txs["eur_expense"]["id"],
        txs["eur_refund"]["id"],
        txs["child_groc"]["id"],
        txs["child_reimb"]["id"],
    }

    # uncategorized
    uncat_data = c.get("/api/transactions", params={"uncategorized": "true"}).json()
    _assert_transaction_list_shape(uncat_data)
    uncat_ids = {i["id"] for i in uncat_data["items"]}
    assert uncat_ids == {txs["uncat"]["id"]}
    assert _ids({"uncategorized": "true", "transfer_status": "none"}) == {
        txs["uncat"]["id"]
    }
    not_uncat_data = c.get(
        "/api/transactions", params={"uncategorized": "false"}
    ).json()
    _assert_transaction_list_shape(not_uncat_data)
    not_uncat_ids = {i["id"] for i in not_uncat_data["items"]}
    assert txs["uncat"]["id"] not in not_uncat_ids
    assert {
        txs["groceries"]["id"],
        txs["dining_pending"]["id"],
        txs["salary"]["id"],
        txs["excluded_cat"]["id"],
        txs["eur_expense"]["id"],
        txs["eur_refund"]["id"],
        txs["child_groc"]["id"],
        txs["child_reimb"]["id"],
    }.issubset(not_uncat_ids)
    assert all(
        i["category_id"] is not None or i["is_transfer"]
        for i in not_uncat_data["items"]
    )

    # tag_id repeatable + tag_match all vs any
    assert _ids([("tag_id", tags["work"]["id"])]) == {
        txs["dining_pending"]["id"],
        txs["salary"]["id"],
        txs["excluded_cat"]["id"],
        txs["child_reimb"]["id"],
    }
    assert _ids(
        [
            ("tag_id", tags["work"]["id"]),
            ("tag_id", tags["trip"]["id"]),
            ("tag_match", "all"),
        ]
    ) == {
        txs["dining_pending"]["id"],
        txs["excluded_cat"]["id"],
    }
    assert _ids(
        [
            ("tag_id", tags["work"]["id"]),
            ("tag_id", tags["trip"]["id"]),
            ("tag_match", "any"),
        ]
    ) == {
        txs["dining_pending"]["id"],
        txs["salary"]["id"],
        txs["excluded_cat"]["id"],
        txs["eur_expense"]["id"],
        txs["child_reimb"]["id"],
    }

    # start_date / end_date
    assert _ids({"start_date": "2026-05-02", "end_date": "2026-05-04"}) == {
        txs["dining_pending"]["id"],
        txs["salary"]["id"],
        txs["uncat"]["id"],
    }
    assert _ids({"start_date": "2026-05-08", "end_date": "2026-05-08"}) == {
        txs["eur_expense"]["id"],
        txs["eur_refund"]["id"],
    }

    # min_amount_cents / max_amount_cents
    assert _ids({"min_amount_cents": -10000, "max_amount_cents": 5000}) == {
        txs["dining_pending"]["id"],
        txs["uncat"]["id"],
        txs["eur_expense"]["id"],
        txs["eur_refund"]["id"],
        txs["child_reimb"]["id"],
        txs["child_xfer"]["id"],
    }

    # currency (uppercase & lowercase normalized)
    assert _ids({"currency": "EUR"}) == {
        txs["eur_expense"]["id"],
        txs["eur_refund"]["id"],
    }
    assert _ids({"currency": "eur"}) == {
        txs["eur_expense"]["id"],
        txs["eur_refund"]["id"],
    }

    # status
    assert _ids({"status": "pending"}) == {txs["dining_pending"]["id"]}
    assert _ids({"status": "reconciled"}) == {txs["groceries"]["id"]}

    # reviewed
    assert _ids({"reviewed": "false"}) == {
        txs["dining_pending"]["id"],
        txs["uncat"]["id"],
        txs["unlinked_xfer"]["id"],
        txs["eur_expense"]["id"],
        txs["child_reimb"]["id"],
        txs["child_xfer"]["id"],
    }

    # is_split in both leaf and top_level
    assert _ids({"view": "leaf", "is_split": "true"}) == {
        txs["child_groc"]["id"],
        txs["child_reimb"]["id"],
        txs["child_xfer"]["id"],
    }
    assert len(_ids({"view": "leaf", "is_split": "false"})) == 10
    assert _ids({"view": "top_level", "is_split": "true"}) == {
        txs["split_parent"]["id"]
    }
    assert len(_ids({"view": "top_level", "is_split": "false"})) == 10

    # transfer_status: none, unlinked, paired, any_transfer
    assert _ids({"transfer_status": "unlinked"}) == {
        txs["unlinked_xfer"]["id"],
        txs["child_xfer"]["id"],
    }
    assert _ids({"transfer_status": "paired"}) == {
        txs["paired_out"]["id"],
        txs["paired_in"]["id"],
    }
    assert _ids({"transfer_status": "any_transfer"}) == {
        txs["unlinked_xfer"]["id"],
        txs["paired_out"]["id"],
        txs["paired_in"]["id"],
        txs["child_xfer"]["id"],
    }
    assert len(_ids({"transfer_status": "none"})) == 9

    # include_deleted
    assert txs["deleted"]["id"] not in _ids({})
    with_del = _ids({"include_deleted": "true"})
    assert txs["deleted"]["id"] in with_del
    assert len(with_del) == 14

    # q: case-insensitive substring on payee, note, and child match in top_level
    assert _ids({"q": "whole foods"}) == {txs["groceries"]["id"]}
    assert _ids({"q": "CROISSANT"}) == {txs["eur_expense"]["id"]}
    assert _ids({"view": "leaf", "q": "uniqueneedlexyz"}) == {txs["child_reimb"]["id"]}
    assert _ids({"view": "top_level", "q": "uniqueneedlexyz"}) == {
        txs["split_parent"]["id"]
    }
    empty_q = c.get(
        "/api/transactions", params={"q": "DefinitelyNoSuchPayeeOrNote999"}
    ).json()
    _assert_transaction_list_shape(empty_q)
    assert empty_q["items"] == []
    assert empty_q["total_count"] == 0
    assert empty_q["totals_by_currency"] == {}

    # Query validation errors -> 422
    invalid_queries: list[dict[str, Any]] = [
        {"uncategorized": "true", "category_id": cats["groceries"]["id"]},
        {"uncategorized": "true", "category_group_id": groups["living"]["id"]},
        {"start_date": "2026-05-10", "end_date": "2026-05-01"},
        {"start_date": "2026-02-30"},
        {"end_date": "2026-05-01T00:00:00Z"},
        {"min_amount_cents": 5000, "max_amount_cents": 1000},
        {"min_amount_cents": INT64_MIN - 1},
        {"max_amount_cents": INT64_MAX + 1},
        {"currency": "US"},
        {"status": "bogus"},
        {"transfer_status": "invalid"},
        {"tag_match": "none"},
        {"sort": "payee_asc"},
        {"view": "all"},
        {"limit": 0},
        {"limit": 201},
        {"offset": -1},
        {"offset": 999999999999999999999999},
    ]
    for params in invalid_queries:
        resp = c.get("/api/transactions", params=params)
        assert resp.status_code == 422, (
            f"Expected 422 for query {params!r}, got {resp.status_code}"
        )


def test_listing_sorting_tie_breaking_and_pagination_totals_independence(
    listing_env: dict[str, Any],
) -> None:
    c: httpx.Client = listing_env["client"]

    # Sort modes with deterministic ID tie-breaking
    desc_items = c.get("/api/transactions", params={"sort": "date_desc"}).json()[
        "items"
    ]
    assert [(i["date"], i["id"]) for i in desc_items] == sorted(
        [(i["date"], i["id"]) for i in desc_items], reverse=True
    )

    asc_items = c.get("/api/transactions", params={"sort": "date_asc"}).json()["items"]
    assert [(i["date"], i["id"]) for i in asc_items] == sorted(
        [(i["date"], i["id"]) for i in asc_items]
    )

    amt_desc = c.get("/api/transactions", params={"sort": "amount_desc"}).json()[
        "items"
    ]
    assert [(i["amount_cents"], i["id"]) for i in amt_desc] == sorted(
        [(i["amount_cents"], i["id"]) for i in amt_desc], reverse=True
    )

    amt_asc = c.get("/api/transactions", params={"sort": "amount_asc"}).json()["items"]
    assert [(i["amount_cents"], i["id"]) for i in amt_asc] == sorted(
        [(i["amount_cents"], i["id"]) for i in amt_asc]
    )

    # Pagination across all 13 rows (limit=3) preserves order & keeps totals_by_currency constant across every page!
    full = c.get("/api/transactions", params={"sort": "date_desc"}).json()
    full_ids = [i["id"] for i in full["items"]]
    assert len(full_ids) == 13
    expected_totals = full["totals_by_currency"]

    collected_ids: list[int] = []
    for offset, expected_page_len in ((0, 3), (3, 3), (6, 3), (9, 3), (12, 1)):
        page = c.get(
            "/api/transactions",
            params={"sort": "date_desc", "limit": 3, "offset": offset},
        ).json()
        _assert_transaction_list_shape(page)
        assert page["limit"] == 3
        assert page["offset"] == offset
        assert page["total_count"] == 13
        assert len(page["items"]) == expected_page_len
        assert page["totals_by_currency"] == expected_totals
        collected_ids.extend(i["id"] for i in page["items"])
    assert collected_ids == full_ids

    # Past-the-end offset returns empty items, but total_count & totals_by_currency remain full-match!
    tail_page = c.get(
        "/api/transactions",
        params={"sort": "date_desc", "limit": 3, "offset": 13},
    ).json()
    _assert_transaction_list_shape(tail_page)
    assert tail_page["items"] == []
    assert tail_page["total_count"] == 13
    assert tail_page["totals_by_currency"] == expected_totals


# ---------------------------------------------------------------------------
# 10. Atomic Bulk Mutations (POST /api/transactions/bulk)
# ---------------------------------------------------------------------------


def test_bulk_mutations_all_actions_single_commit_and_noop(
    client: httpx.Client,
) -> None:
    acct = _create_account(client, name=_next_name("BulkAcct"))
    acct2 = _create_account(client, name=_next_name("BulkAcct2"))
    grp = _create_group(client)
    cat1 = _create_category(client, grp["id"])
    tag_a = _create_tag(client)
    tag_b = _create_tag(client)

    t1 = _create_tx(client, acct["id"], amount_cents=-1000)
    t2 = _create_tx(client, acct["id"], amount_cents=-2000)
    t3 = _create_tx(client, acct["id"], amount_cents=-3000)
    all_ids = [t1["id"], t2["id"], t3["id"]]

    # 1. set_category
    prev_head = _head_commit_id(client)
    r_cat = client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": all_ids,
            "action": "set_category",
            "category_id": cat1["id"],
            "reason": "Bulk categorize trio",
        },
    )
    assert r_cat.status_code == 200, r_cat.text
    res_cat = r_cat.json()
    _assert_bulk_result_shape(res_cat)
    commit = _assert_new_commit(
        client, prev_head, expected_reason="Bulk categorize trio"
    )
    assert res_cat["commit_id"] == commit["id"]
    assert res_cat["affected_count"] == 3
    assert set(res_cat["transaction_ids"]) == set(all_ids)
    for tx_id in all_ids:
        assert (
            client.get(f"/api/transactions/{tx_id}").json()["category_id"] == cat1["id"]
        )

    # No-op bulk -> commit_id=None, affected_count=0, ZERO new commits
    prev_head = _head_commit_id(client)
    noop_cat = client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": all_ids,
            "action": "set_category",
            "category_id": cat1["id"],
        },
    )
    assert noop_cat.status_code == 200
    assert noop_cat.json() == {
        "commit_id": None,
        "affected_count": 0,
        "transaction_ids": [],
    }
    assert _head_commit_id(client) == prev_head

    # Clear category via category_id=None
    prev_head = _head_commit_id(client)
    clear_cat = client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [t1["id"], t2["id"]],
            "action": "set_category",
            "category_id": None,
        },
    )
    assert clear_cat.status_code == 200
    assert clear_cat.json()["affected_count"] == 2
    _assert_new_commit(client, prev_head)
    assert client.get(f"/api/transactions/{t1['id']}").json()["category_id"] is None
    assert (
        client.get(f"/api/transactions/{t3['id']}").json()["category_id"] == cat1["id"]
    )

    # 2. add_tags
    prev_head = _head_commit_id(client)
    r_add_tags = client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": all_ids,
            "action": "add_tags",
            "tag_ids": [tag_a["id"], tag_b["id"]],
            "reason": "Bulk add tags",
        },
    )
    assert r_add_tags.status_code == 200
    res_add = r_add_tags.json()
    _assert_bulk_result_shape(res_add)
    assert res_add["affected_count"] == 3
    _assert_new_commit(client, prev_head, expected_reason="Bulk add tags")

    # No-op add_tags
    prev_head = _head_commit_id(client)
    assert client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": all_ids,
            "action": "add_tags",
            "tag_ids": [tag_a["id"]],
        },
    ).json() == {"commit_id": None, "affected_count": 0, "transaction_ids": []}
    assert _head_commit_id(client) == prev_head

    # 3. remove_tags
    prev_head = _head_commit_id(client)
    r_rem_tags = client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [t1["id"], t2["id"]],
            "action": "remove_tags",
            "tag_ids": [tag_a["id"]],
            "reason": "Bulk remove tag_a",
        },
    )
    assert r_rem_tags.status_code == 200
    assert r_rem_tags.json()["affected_count"] == 2
    _assert_new_commit(client, prev_head, expected_reason="Bulk remove tag_a")
    assert [
        t["id"] for t in client.get(f"/api/transactions/{t1['id']}").json()["tags"]
    ] == [tag_b["id"]]
    assert {
        t["id"] for t in client.get(f"/api/transactions/{t3['id']}").json()["tags"]
    } == {
        tag_a["id"],
        tag_b["id"],
    }

    # No-op remove_tags
    prev_head = _head_commit_id(client)
    assert client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [t1["id"], t2["id"]],
            "action": "remove_tags",
            "tag_ids": [tag_a["id"]],
        },
    ).json() == {"commit_id": None, "affected_count": 0, "transaction_ids": []}
    assert _head_commit_id(client) == prev_head

    # 4. set_reviewed
    prev_head = _head_commit_id(client)
    r_rev = client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [t1["id"], t2["id"]],
            "action": "set_reviewed",
            "reviewed": True,
            "reason": "Bulk review",
        },
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["affected_count"] == 2
    _assert_new_commit(client, prev_head, expected_reason="Bulk review")

    # Partial no-op: t1 & t2 already True, t3 is False -> affects ONLY t3 in 1 commit!
    prev_head = _head_commit_id(client)
    r_rev_partial = client.post(
        "/api/transactions/bulk",
        json={"transaction_ids": all_ids, "action": "set_reviewed", "reviewed": True},
    )
    assert r_rev_partial.status_code == 200
    assert r_rev_partial.json()["affected_count"] == 1
    assert r_rev_partial.json()["transaction_ids"] == [t3["id"]]
    _assert_new_commit(client, prev_head)

    # 5. set_status
    prev_head = _head_commit_id(client)
    r_stat = client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": all_ids,
            "action": "set_status",
            "status": "reconciled",
            "reason": "Bulk reconcile",
        },
    )
    assert r_stat.status_code == 200
    assert r_stat.json()["affected_count"] == 3
    _assert_new_commit(client, prev_head, expected_reason="Bulk reconcile")
    for tx_id in all_ids:
        assert client.get(f"/api/transactions/{tx_id}").json()["status"] == "reconciled"

    # 6. soft_delete (also verifies paired transfer unlinking & split parent child deletion!)
    paired = _create_tx(
        client, acct["id"], amount_cents=-4000, transfer_account_id=acct2["id"]
    )
    cp_id = paired["transfer_transaction_id"]
    bulk_split_parent = _create_tx(client, acct["id"], amount_cents=-2000)
    bulk_sp = client.put(
        f"/api/transactions/{bulk_split_parent['id']}/splits",
        json={"splits": [{"amount_cents": -1200}, {"amount_cents": -800}]},
    ).json()
    bulk_sp_child_ids = [ch["id"] for ch in bulk_sp["splits"]]

    prev_head = _head_commit_id(client)
    r_del = client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [*all_ids, paired["id"], bulk_split_parent["id"]],
            "action": "soft_delete",
            "reason": "Bulk soft delete",
        },
    )
    assert r_del.status_code == 200
    res_del = r_del.json()
    _assert_bulk_result_shape(res_del)
    assert res_del["affected_count"] == 5
    _assert_new_commit(client, prev_head, expected_reason="Bulk soft delete")
    for tx_id in (*all_ids, paired["id"], bulk_split_parent["id"], *bulk_sp_child_ids):
        assert client.get(f"/api/transactions/{tx_id}").json()["deleted_at"] is not None
    cp_after = client.get(f"/api/transactions/{cp_id}").json()
    assert cp_after["deleted_at"] is None
    assert cp_after["transfer_transaction_id"] is None
    assert cp_after["is_transfer"] is True


def test_bulk_mutations_all_or_nothing_atomicity_and_validation(
    client: httpx.Client,
) -> None:
    acct_ok = _create_account(client, name=_next_name("AtomOk"))
    acct_arch = _create_account(client, name=_next_name("AtomArch"))
    grp = _create_group(client)
    cat_ok = _create_category(client, grp["id"])
    cat_arch = _create_category(client, grp["id"])
    tag_ok = _create_tag(client)
    tag_arch = _create_tag(client)

    t_valid = _create_tx(client, acct_ok["id"], amount_cents=-1000, reviewed=False)
    t_del = _create_tx(client, acct_ok["id"], amount_cents=-1000)
    assert client.delete(f"/api/transactions/{t_del['id']}").status_code == 204
    t_arch_acct = _create_tx(client, acct_arch["id"], amount_cents=-1000)
    t_xfer = _create_tx(client, acct_ok["id"], amount_cents=-1000, is_transfer=True)
    t_parent = _create_tx(client, acct_ok["id"], amount_cents=-2000)
    sp = client.put(
        f"/api/transactions/{t_parent['id']}/splits",
        json={"splits": [{"amount_cents": -1000}, {"amount_cents": -1000}]},
    ).json()
    t_child = sp["splits"][0]

    assert (
        client.patch(
            f"/api/accounts/{acct_arch['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/categories/{cat_arch['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/tags/{tag_arch['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )

    prev_head = _head_commit_id(client)

    # All-or-nothing atomicity: 1 bad target in batch fails entire request with ZERO commits & ZERO mutations!
    atomicity_cases: list[tuple[dict[str, Any], int]] = [
        # Nonexistent target -> 404
        (
            {
                "transaction_ids": [t_valid["id"], 99999999],
                "action": "set_reviewed",
                "reviewed": True,
            },
            404,
        ),
        # Soft-deleted target -> 409
        (
            {
                "transaction_ids": [t_valid["id"], t_del["id"]],
                "action": "set_reviewed",
                "reviewed": True,
            },
            409,
        ),
        # Archived account target -> 409
        (
            {
                "transaction_ids": [t_valid["id"], t_arch_acct["id"]],
                "action": "set_reviewed",
                "reviewed": True,
            },
            409,
        ),
        # Archived category -> 409
        (
            {
                "transaction_ids": [t_valid["id"]],
                "action": "set_category",
                "category_id": cat_arch["id"],
            },
            409,
        ),
        # Archived tag -> 409
        (
            {
                "transaction_ids": [t_valid["id"]],
                "action": "add_tags",
                "tag_ids": [tag_arch["id"]],
            },
            409,
        ),
        # Split parent on set_category / add_tags / remove_tags -> 422
        (
            {
                "transaction_ids": [t_valid["id"], t_parent["id"]],
                "action": "set_category",
                "category_id": cat_ok["id"],
            },
            422,
        ),
        (
            {
                "transaction_ids": [t_valid["id"], t_parent["id"]],
                "action": "add_tags",
                "tag_ids": [tag_ok["id"]],
            },
            422,
        ),
        (
            {
                "transaction_ids": [t_valid["id"], t_parent["id"]],
                "action": "remove_tags",
                "tag_ids": [tag_ok["id"]],
            },
            422,
        ),
        # Transfer on set_category -> 422
        (
            {
                "transaction_ids": [t_valid["id"], t_xfer["id"]],
                "action": "set_category",
                "category_id": cat_ok["id"],
            },
            422,
        ),
        # Split child on set_status -> 422; on soft_delete -> 409
        (
            {
                "transaction_ids": [t_valid["id"], t_child["id"]],
                "action": "set_status",
                "status": "reconciled",
            },
            422,
        ),
        (
            {
                "transaction_ids": [t_valid["id"], t_child["id"]],
                "action": "soft_delete",
            },
            409,
        ),
    ]
    for payload, expected_status in atomicity_cases:
        resp = client.post("/api/transactions/bulk", json=payload)
        assert resp.status_code == expected_status, (
            f"Expected {expected_status} for {payload!r}, got {resp.status_code}: {resp.text}"
        )

    # Validation errors -> 422
    bad_422: list[dict[str, Any]] = [
        {"transaction_ids": [], "action": "soft_delete"},
        {"transaction_ids": [t_valid["id"], t_valid["id"]], "action": "soft_delete"},
        {"transaction_ids": list(range(1, 502)), "action": "soft_delete"},
        {"transaction_ids": [t_valid["id"]], "action": "set_category"},
        {
            "transaction_ids": [t_valid["id"]],
            "action": "set_category",
            "category_id": cat_ok["id"],
            "reviewed": True,
        },
        {"transaction_ids": [t_valid["id"]], "action": "add_tags", "tag_ids": []},
        {
            "transaction_ids": [t_valid["id"]],
            "action": "add_tags",
            "tag_ids": [tag_ok["id"], tag_ok["id"]],
        },
        {"transaction_ids": [t_valid["id"]], "action": "remove_tags"},
        {"transaction_ids": [t_valid["id"]], "action": "set_reviewed"},
        {
            "transaction_ids": [t_valid["id"]],
            "action": "set_reviewed",
            "reviewed": True,
            "status": "cleared",
        },
        {"transaction_ids": [t_valid["id"]], "action": "set_status"},
        {"transaction_ids": [t_valid["id"]], "action": "set_status", "status": "bad"},
        {
            "transaction_ids": [t_valid["id"]],
            "action": "soft_delete",
            "reviewed": True,
        },
        {"transaction_ids": [t_valid["id"]], "action": "hard_delete"},
        {"transaction_ids": [t_valid["id"]], "action": "soft_delete", "extra": 1},
        {"transaction_ids": [t_valid["id"]], "action": "soft_delete", "reason": "  "},
    ]
    for payload in bad_422:
        resp = client.post("/api/transactions/bulk", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for {payload!r}, got {resp.status_code}"
        )

    # Zero commits created and t_valid was NEVER partially mutated!
    assert _head_commit_id(client) == prev_head
    t_valid_after = client.get(f"/api/transactions/{t_valid['id']}").json()
    assert t_valid_after["reviewed"] is False
    assert t_valid_after["category_id"] is None
    assert t_valid_after["tags"] == []
    assert t_valid_after["status"] == "cleared"
    assert t_valid_after["deleted_at"] is None


# ---------------------------------------------------------------------------
# 11. Per-Transaction History (GET /api/transactions/{id}/history)
# ---------------------------------------------------------------------------


def test_transaction_history_lifecycle_labels_tags_deleted_and_limit(
    client: httpx.Client,
) -> None:
    acct_a = _create_account(client, name=_next_name("HistAcctA"))
    acct_b = _create_account(client, name=_next_name("HistAcctB"))
    grp = _create_group(client, name=_next_name("HistGrp"))
    cat1 = _create_category(client, grp["id"], name=_next_name("HistCat1"))
    cat2 = _create_category(client, grp["id"], name=_next_name("HistCat2"))
    tag_x = _create_tag(client, name=_next_name("hist-x"))
    tag_y = _create_tag(client, name=_next_name("hist-y"))

    cat1_label = f"{grp['name']} / {cat1['name']}"
    cat2_label = f"{grp['name']} / {cat2['name']}"

    # 1. Create with category, note, initial tag
    tx = _create_tx(
        client,
        acct_a["id"],
        tx_date="2026-04-01",
        amount_cents=-5500,
        category_id=cat1["id"],
        note="Initial note",
        tag_ids=[tag_x["id"]],
        reason="H1: create tx",
    )
    c1_id = _head_commit_id(client)
    assert c1_id is not None

    # 2. PATCH category, account, note
    assert (
        client.patch(
            f"/api/transactions/{tx['id']}",
            json={
                "category_id": cat2["id"],
                "account_id": acct_b["id"],
                "note": "Updated note",
                "reason": "H2: recategorize and move",
            },
        ).status_code
        == 200
    )
    c2_id = _head_commit_id(client)

    # 3. Add tag_y
    assert (
        client.post(
            f"/api/transactions/{tx['id']}/tags",
            json={"tag_ids": [tag_y["id"]], "reason": "H3: add tag y"},
        ).status_code
        == 200
    )
    c3_id = _head_commit_id(client)

    # 4. Remove tag_x
    assert (
        client.delete(
            f"/api/transactions/{tx['id']}/tags/{tag_x['id']}",
            params={"reason": "H4: remove tag x"},
        ).status_code
        == 200
    )
    c4_id = _head_commit_id(client)

    # 5. Pair transfer with counterpart in acct_a
    cp = _create_tx(
        client, acct_a["id"], tx_date="2026-04-01", amount_cents=5500, is_transfer=True
    )
    assert (
        client.post(
            f"/api/transactions/{tx['id']}/transfer-link",
            json={
                "counterpart_transaction_id": cp["id"],
                "reason": "H5: pair transfer",
            },
        ).status_code
        == 200
    )
    c5_id = _head_commit_id(client)
    cp_label = f"#{cp['id']} ({acct_a['name']})"

    # 6. Soft-delete
    assert (
        client.delete(
            f"/api/transactions/{tx['id']}", params={"reason": "H6: soft delete"}
        ).status_code
        == 204
    )
    c6_id = _head_commit_id(client)

    # Soft-deleted transaction history still returns 200!
    deleted_hist_resp = client.get(f"/api/transactions/{tx['id']}/history")
    assert deleted_hist_resp.status_code == 200
    assert len(deleted_hist_resp.json()) == 6

    # 7. Restore
    assert (
        client.post(
            f"/api/transactions/{tx['id']}/restore",
            json={"reason": "H7: restore tx"},
        ).status_code
        == 200
    )
    c7_id = _head_commit_id(client)

    hist_resp = client.get(f"/api/transactions/{tx['id']}/history")
    assert hist_resp.status_code == 200
    history = hist_resp.json()
    assert isinstance(history, list)
    for entry in history:
        _assert_history_entry_shape(entry)
        assert entry["actor"] == "user"

    assert [e["commit_id"] for e in history] == [
        c7_id,
        c6_id,
        c5_id,
        c4_id,
        c3_id,
        c2_id,
        c1_id,
    ]
    assert [e["reason"] for e in history] == [
        "H7: restore tx",
        "H6: soft delete",
        "H5: pair transfer",
        "H4: remove tag x",
        "H3: add tag y",
        "H2: recategorize and move",
        "H1: create tx",
    ]
    by_commit = {e["commit_id"]: e for e in history}

    # Verify c1: insert + initial tag_x added with resolved labels
    c1_changes = by_commit[c1_id]["changes"]
    c1_tx = next(ch for ch in c1_changes if ch["kind"] == "transaction")
    assert c1_tx["op"] == "insert"
    assert c1_tx["target_transaction_id"] == tx["id"]
    assert c1_tx["is_split_child"] is False
    assert c1_tx["fields"]["account_id"] == {
        "old": None,
        "new": acct_a["id"],
        "old_label": None,
        "new_label": acct_a["name"],
    }
    assert c1_tx["fields"]["category_id"] == {
        "old": None,
        "new": cat1["id"],
        "old_label": None,
        "new_label": cat1_label,
    }
    assert {
        "kind": "tag",
        "target_transaction_id": tx["id"],
        "is_split_child": False,
        "op": "added",
        "tag_id": tag_x["id"],
        "tag_name": tag_x["name"],
    } in c1_changes

    # Verify c2: category, account, note diffs with resolved labels (and None labels for note)
    c2_tx = next(
        ch for ch in by_commit[c2_id]["changes"] if ch["kind"] == "transaction"
    )
    assert c2_tx["op"] == "update"
    assert c2_tx["fields"]["category_id"] == {
        "old": cat1["id"],
        "new": cat2["id"],
        "old_label": cat1_label,
        "new_label": cat2_label,
    }
    assert c2_tx["fields"]["account_id"] == {
        "old": acct_a["id"],
        "new": acct_b["id"],
        "old_label": acct_a["name"],
        "new_label": acct_b["name"],
    }
    assert c2_tx["fields"]["note"] == {
        "old": "Initial note",
        "new": "Updated note",
        "old_label": None,
        "new_label": None,
    }

    # Verify c3 (add tag_y) and c4 (remove tag_x)
    assert by_commit[c3_id]["changes"] == [
        {
            "kind": "tag",
            "target_transaction_id": tx["id"],
            "is_split_child": False,
            "op": "added",
            "tag_id": tag_y["id"],
            "tag_name": tag_y["name"],
        }
    ]
    assert by_commit[c4_id]["changes"] == [
        {
            "kind": "tag",
            "target_transaction_id": tx["id"],
            "is_split_child": False,
            "op": "removed",
            "tag_id": tag_x["id"],
            "tag_name": tag_x["name"],
        }
    ]

    # Verify c5: transfer_transaction_id label "#<id> (<account_name>)" + category cleared
    c5_fields = _merge_tx_fields(by_commit[c5_id]["changes"], tx["id"])
    assert c5_fields["transfer_transaction_id"] == {
        "old": None,
        "new": cp["id"],
        "old_label": None,
        "new_label": cp_label,
    }
    assert c5_fields["category_id"] == {
        "old": cat2["id"],
        "new": None,
        "old_label": cat2_label,
        "new_label": None,
    }

    # Verify c6 (soft delete) & c7 (restore)
    c6_fields = _merge_tx_fields(by_commit[c6_id]["changes"], tx["id"])
    assert c6_fields["deleted_at"]["old"] is None
    _assert_utc_timestamp(c6_fields["deleted_at"]["new"])
    assert c6_fields["transfer_transaction_id"] == {
        "old": cp["id"],
        "new": None,
        "old_label": cp_label,
        "new_label": None,
    }

    c7_fields = _merge_tx_fields(by_commit[c7_id]["changes"], tx["id"])
    _assert_utc_timestamp(c7_fields["deleted_at"]["old"])
    assert c7_fields["deleted_at"]["new"] is None

    # limit param respected; invalid limit -> 422; never-existed ID -> 404
    limited = client.get(
        f"/api/transactions/{tx['id']}/history", params={"limit": 3}
    ).json()
    assert [e["commit_id"] for e in limited] == [c7_id, c6_id, c5_id]
    assert (
        client.get(
            f"/api/transactions/{tx['id']}/history", params={"limit": 0}
        ).status_code
        == 422
    )
    assert client.get("/api/transactions/99999999/history").status_code == 404


def test_transaction_history_bulk_scoping_and_split_parent_child_scoping(
    client: httpx.Client,
) -> None:
    acct = _create_account(client, name=_next_name("ScopeAcct"))
    t1 = _create_tx(client, acct["id"], amount_cents=-1000)
    t2 = _create_tx(client, acct["id"], amount_cents=-2000)
    t3 = _create_tx(client, acct["id"], amount_cents=-3000)
    tag_bulk = _create_tag(client, name=_next_name("bulk-tag"))

    # Bulk review & bulk tag across 3 txs
    r_bulk_rev = client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [t1["id"], t2["id"], t3["id"]],
            "action": "set_reviewed",
            "reviewed": True,
            "reason": "Bulk review 3",
        },
    ).json()
    r_bulk_tag = client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [t1["id"], t2["id"], t3["id"]],
            "action": "add_tags",
            "tag_ids": [tag_bulk["id"]],
            "reason": "Bulk tag 3",
        },
    ).json()

    t1_hist = client.get(f"/api/transactions/{t1['id']}/history").json()
    for entry in t1_hist:
        _assert_history_entry_shape(entry)
        for ch in entry["changes"]:
            assert ch["target_transaction_id"] == t1["id"]
    t1_commit_ids = {e["commit_id"] for e in t1_hist}
    assert r_bulk_rev["commit_id"] in t1_commit_ids
    assert r_bulk_tag["commit_id"] in t1_commit_ids

    # Split parent & child history scoping across full split -> edit -> tag -> re-split -> unsplit lifecycle
    tag_pre = _create_tag(client, name=_next_name("pre-tag"))
    tag_c1 = _create_tag(client, name=_next_name("c1-tag"))
    tag_c2 = _create_tag(client, name=_next_name("c2-tag"))

    parent = _create_tx(
        client, acct["id"], amount_cents=-10000, reason="S1: create parent"
    )
    s1_id = _head_commit_id(client)

    assert (
        client.post(
            f"/api/transactions/{parent['id']}/tags",
            json={"tag_ids": [tag_pre["id"]], "reason": "S2: pre-split tag"},
        ).status_code
        == 200
    )
    s2_id = _head_commit_id(client)

    sp1 = client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {"amount_cents": -6000, "tag_ids": [tag_c1["id"]]},
                {"amount_cents": -4000},
            ],
            "reason": "S3: initial split",
        },
    ).json()
    s3_id = _head_commit_id(client)
    c1, c2 = sp1["splits"]

    assert (
        client.patch(
            f"/api/transactions/{c1['id']}",
            json={"note": "Edited child 1", "reason": "S4: edit c1"},
        ).status_code
        == 200
    )
    s4_id = _head_commit_id(client)

    assert (
        client.post(
            f"/api/transactions/{c1['id']}/tags",
            json={"tag_ids": [tag_c2["id"]], "reason": "S5: add tag to c1"},
        ).status_code
        == 200
    )
    s5_id = _head_commit_id(client)

    assert (
        client.delete(
            f"/api/transactions/{c1['id']}/tags/{tag_c1['id']}",
            params={"reason": "S6: remove tag from c1"},
        ).status_code
        == 200
    )
    s6_id = _head_commit_id(client)

    sp2 = client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {"id": c1["id"], "amount_cents": -7000},
                {"amount_cents": -3000},
            ],
            "reason": "S7: resplit replace c2 with c3",
        },
    ).json()
    s7_id = _head_commit_id(client)
    c3 = sp2["splits"][1]

    assert (
        client.post(
            f"/api/transactions/{parent['id']}/unsplit",
            json={"reason": "S8: unsplit parent"},
        ).status_code
        == 200
    )
    s8_id = _head_commit_id(client)

    # Parent history includes ALL 8 commits: parent changes, pre-split tag, child creates/edits/tags, resplit, unsplit
    parent_hist = client.get(f"/api/transactions/{parent['id']}/history").json()
    for entry in parent_hist:
        _assert_history_entry_shape(entry)
    assert [e["commit_id"] for e in parent_hist] == [
        s8_id,
        s7_id,
        s6_id,
        s5_id,
        s4_id,
        s3_id,
        s2_id,
        s1_id,
    ]
    p_by_commit = {e["commit_id"]: e for e in parent_hist}
    assert any(
        ch["kind"] == "tag"
        and ch["target_transaction_id"] == parent["id"]
        and ch["is_split_child"] is False
        and ch["op"] == "added"
        and ch["tag_id"] == tag_pre["id"]
        for ch in p_by_commit[s2_id]["changes"]
    )
    assert any(
        ch["kind"] == "tag"
        and ch["target_transaction_id"] == parent["id"]
        and ch["is_split_child"] is False
        and ch["op"] == "removed"
        and ch["tag_id"] == tag_pre["id"]
        for ch in p_by_commit[s3_id]["changes"]
    )
    assert any(
        ch["kind"] == "transaction"
        and ch["target_transaction_id"] == c1["id"]
        and ch["is_split_child"] is True
        and ch["op"] == "insert"
        for ch in p_by_commit[s3_id]["changes"]
    )
    assert any(
        ch["kind"] == "tag"
        and ch["target_transaction_id"] == c1["id"]
        and ch["is_split_child"] is True
        and ch["op"] == "added"
        and ch["tag_id"] == tag_c2["id"]
        for ch in p_by_commit[s5_id]["changes"]
    )
    assert any(
        ch["kind"] == "tag"
        and ch["target_transaction_id"] == c1["id"]
        and ch["is_split_child"] is True
        and ch["op"] == "removed"
        and ch["tag_id"] == tag_c1["id"]
        for ch in p_by_commit[s6_id]["changes"]
    )
    assert any(
        ch["kind"] == "transaction"
        and ch["target_transaction_id"] == c3["id"]
        and ch["is_split_child"] is True
        and ch["op"] == "insert"
        for ch in p_by_commit[s7_id]["changes"]
    )
    assert any(
        ch["kind"] == "transaction"
        and ch["target_transaction_id"] == parent["id"]
        and ch["is_split_child"] is False
        and ch["fields"].get("is_split_parent", {}).get("new") is False
        for ch in p_by_commit[s8_id]["changes"]
    )

    # Child c1 history shows ONLY c1's own commits & tags (never parent pre-split, never c2/c3!)
    c1_hist = client.get(f"/api/transactions/{c1['id']}/history").json()
    for entry in c1_hist:
        _assert_history_entry_shape(entry)
        for ch in entry["changes"]:
            assert ch["target_transaction_id"] == c1["id"]
            assert ch["is_split_child"] is True
    assert [e["commit_id"] for e in c1_hist] == [
        s8_id,
        s7_id,
        s6_id,
        s5_id,
        s4_id,
        s3_id,
    ]

    # Superseded child c2 history shows ONLY its creation (s3) and soft-deletion (s7)!
    c2_hist = client.get(f"/api/transactions/{c2['id']}/history").json()
    for entry in c2_hist:
        _assert_history_entry_shape(entry)
        for ch in entry["changes"]:
            assert ch["target_transaction_id"] == c2["id"]
            assert ch["is_split_child"] is True
    assert [e["commit_id"] for e in c2_hist] == [s7_id, s3_id]
